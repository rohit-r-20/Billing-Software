"""
Stage 2 — Traditional Billing Separate Quotation Module Test Suite.

Validates:
- Create, edit (`DRAFT` / `SENT`), list, get, print HTML
- Strict zero stock / zero GL / zero AR side effects prior to conversion
- Customer acceptance with immutable `acceptance_snapshot_json` preservation
- Atomic Sales Bill conversion reusing `TraditionalProductService.save_sale_invoice`
- Duplicate conversion rejection & idempotent conversion replay
- Concurrent conversion safety (1 winner, 0 duplicate invoices/stock/GL)
- Full rollback on conversion failure (insufficient stock / closed period / GL crash)
- Rejected, expired, draft, and sent state enforcement
- Migration `018_add_quotations` upgrade/downgrade
- Company/branch isolation, WebBridge RBAC & production DB hash preservation
"""

import hashlib
import json
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import and_, func, inspect, select

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Branch,
    Company,
    JournalEntry,
    Quotation,
    SaleInvoice,
    StockMovement,
    User,
    utc_now,
)
from desktop.web_bridge import BackendBridge
from services.traditional_accounting_service import (
    ClosedPeriodError,
    TraditionalAccountingService,
)
from services.traditional_auth_service import (
    hash_password,
    session_registry as traditional_session_registry,
)
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_customer_service import TraditionalCustomerService
from services.traditional_inventory_service import (
    InsufficientStockError,
    TraditionalInventoryService,
)
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_product_service import TraditionalProductService
from services.traditional_quotation_service import (
    DuplicateConversionError,
    QuotationNotFoundError,
    QuotationStateError,
    QuotationValidationError,
    TraditionalQuotationService,
)


FAST_PROD_DB = Path("data/anti_matrix_billing.db").resolve()
TRAD_PROD_DB = Path("data/traditional_billing.db").resolve()
FAST_PROD_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRAD_PROD_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture
def qtn_env(tmp_path):
    db_file = tmp_path / "trad_quotations_mvp.db"
    db_url = f"sqlite:///{db_file}"
    ini_path = Path("traditional_alembic.ini").resolve()
    cfg = Config(str(ini_path))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    db_mgr = TraditionalDatabaseManager(database_url=db_url)
    acct_svc = TraditionalAccountingService(db_manager=db_mgr)
    inv_svc = TraditionalInventoryService(db_manager=db_mgr)
    comp_svc = TraditionalCompanyService(db_manager=db_mgr)
    cust_svc = TraditionalCustomerService(db_manager=db_mgr)
    pay_svc = TraditionalPaymentService(db_manager=db_mgr, accounting_service=acct_svc)
    prod_svc = TraditionalProductService(
        db_manager=db_mgr,
        inventory_service=inv_svc,
        accounting_service=acct_svc,
        payment_service=pay_svc,
    )
    qtn_svc = TraditionalQuotationService(db_manager=db_mgr, product_service=prod_svc)

    comp = comp_svc.initial_setup({
        "code": "ALPHA_QTN",
        "name": "Alpha Quotations Co",
        "finYear": "2026-2027",
        "taxNo": "33AABCU9603R1ZM",
        "state": "Tamilnadu",
        "adminUsername": "qtn_admin",
        "adminPassword": "Password123!",
    })
    cid = comp["companyId"]
    bid = comp["branchId"]
    uid = comp["adminUserId"]

    acct_svc.ensure_standard_accounts(cid)
    acct_svc.create_accounting_period(
        company_id=cid,
        financial_year="2026-2027",
        period_name="FY26-27",
        start_date="2026-04-01",
        end_date="2027-03-31",
    )

    cust = cust_svc.save_customer(
        cid,
        {
            "name": "Apex Builders",
            "code": "APEX01",
            "account_type": "Debtor",
            "state": "Tamilnadu",
            "gstin": "33AAACA2222B1Z5",
        },
    )
    item1 = prod_svc.save_product(
        cid,
        uid,
        {
            "name": "Steel Rod 12mm",
            "sku": "SR-12",
            "unit": "Pcs.",
            "selling_price": "100.00",
            "cogs_amount": "70.00",
            "tax_rate_percent": "18.00",
            "hsn": "7214",
        },
    )
    inv_svc.record_stock_inward(
        company_id=cid,
        branch_id=bid,
        item_id=item1["id"],
        qty=Decimal("30.000"),
        unit_cost=Decimal("70.00"),
        reference_type="OPENING",
        reference_id="OP-QTN-1",
    )

    # Secondary isolated Tenant B
    cid_b = str(uuid.uuid4())
    bid_b = str(uuid.uuid4())
    uid_b = str(uuid.uuid4())
    with db_mgr.session_scope() as sess:
        sess.add(Company(id=cid_b, name="Beta Quote Co", code="BETA_QTN", state="Karnataka", fin_year="2026-2027"))
        sess.add(Branch(id=bid_b, company_id=cid_b, code="BR01", name="Main Branch", is_active=True, created_at=utc_now()))
        sess.add(User(
            id=uid_b,
            company_id=cid_b,
            username="beta_qtn",
            password_hash=hash_password("Pass123!"),
            full_name="Beta Admin",
            role_name="Administrator",
            is_active=True,
        ))
    acct_svc.ensure_standard_accounts(cid_b)
    cust_b = cust_svc.save_customer(cid_b, {"name": "Beta Buyer", "account_type": "Debtor"})
    item_b = prod_svc.save_product(cid_b, uid_b, {"name": "Beta Steel", "sku": "BS-1", "selling_price": "200.00"})

    return {
        "alembic_cfg": cfg,
        "db_mgr": db_mgr,
        "acct_svc": acct_svc,
        "inv_svc": inv_svc,
        "comp_svc": comp_svc,
        "cust_svc": cust_svc,
        "pay_svc": pay_svc,
        "prod_svc": prod_svc,
        "qtn_svc": qtn_svc,
        "company_id": cid,
        "branch_id": bid,
        "user_id": uid,
        "cust": cust,
        "item1": item1,
        "company_b_id": cid_b,
        "branch_b_id": bid_b,
        "user_b_id": uid_b,
        "cust_b": cust_b,
        "item_b": item_b,
    }


def test_create_edit_and_zero_side_effects_before_conversion(qtn_env):
    """Creating, editing, sending, and accepting a quotation creates zero stock, GL, or AR effects."""
    qs = qtn_env["qtn_svc"]
    inv = qtn_env["inv_svc"]
    pay = qtn_env["pay_svc"]
    cid = qtn_env["company_id"]
    bid = qtn_env["branch_id"]
    uid = qtn_env["user_id"]
    cust = qtn_env["cust"]
    item1 = qtn_env["item1"]

    nxt = qs.get_next_quotation_number(cid, branch_id=bid)
    assert nxt["quotation_number"] == "QTN-000001"

    q1 = qs.save_quotation(
        cid,
        uid,
        {
            "quotation_date": "2026-05-10",
            "valid_until": "2026-05-31",
            "account_id": cust["id"],
            "party_name": cust["name"],
            "sale_type": "L/GST-18%",
            "payment_terms": "CREDIT",
            "items": [{"item_id": item1["id"], "qty": "5", "price": "100.00", "discount_percent": "10.00"}],
        },
        branch_id=bid,
    )
    assert q1["quotation_number"] == "QTN-000001"
    assert q1["status"] == "DRAFT"
    assert q1["taxable_amount"] == "450.00"
    assert Decimal(q1["grand_total"]) == Decimal("531.00")

    # Edit while DRAFT
    q1_ed = qs.save_quotation(
        cid,
        uid,
        {
            "quotation_date": "2026-05-10",
            "valid_until": "2026-05-31",
            "account_id": cust["id"],
            "party_name": cust["name"],
            "sale_type": "L/GST-18%",
            "payment_terms": "CREDIT",
            "items": [{"item_id": item1["id"], "qty": "10", "price": "95.00", "discount_percent": "0.00"}],
        },
        branch_id=bid,
        quotation_id=q1["id"],
    )
    assert q1_ed["taxable_amount"] == "950.00"
    assert Decimal(q1_ed["grand_total"]) == Decimal("1121.00")

    q_sent = qs.send_quotation(cid, q1["id"], user_id=uid, branch_id=bid)
    assert q_sent["status"] == "SENT"

    q_acc = qs.accept_quotation(cid, q1["id"], accepted_by="Procurement Head", acceptance_date="2026-05-15", user_id=uid, branch_id=bid)
    assert q_acc["status"] == "ACCEPTED"
    assert q_acc["acceptance_snapshot"] is not None
    assert q_acc["acceptance_snapshot"]["grand_total"] == "1121.00"

    # Zero side effects across stock, invoices, GL, AR
    assert inv.get_stock_balance(cid, item1["id"], branch_id=bid)["current_qty"] == Decimal("30.000")
    assert Decimal(pay.get_customer_outstanding(cid, cust["id"])["net_ledger_outstanding"]) == Decimal("0.00")
    with qtn_env["db_mgr"].read_session_scope() as sess:
        assert sess.scalar(select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == cid)) == 0
        assert sess.scalar(select(func.count(JournalEntry.id)).where(JournalEntry.company_id == cid)) == 0


def test_accept_and_convert_preserves_quote_and_posts_sales_once(qtn_env):
    """Converting ACCEPTED quotation preserves accepted commercial snapshot & updates stock/GL/AR once."""
    qs = qtn_env["qtn_svc"]
    ps = qtn_env["prod_svc"]
    inv = qtn_env["inv_svc"]
    pay = qtn_env["pay_svc"]
    cid = qtn_env["company_id"]
    bid = qtn_env["branch_id"]
    uid = qtn_env["user_id"]
    cust = qtn_env["cust"]
    item1 = qtn_env["item1"]

    # Quote with negotiated rate 90.00 (catalog selling_price is 100.00)
    q = qs.save_quotation(
        cid,
        uid,
        {
            "quotation_date": "2026-05-10",
            "valid_until": "2026-05-30",
            "account_id": cust["id"],
            "party_name": cust["name"],
            "sale_type": "L/GST-18%",
            "payment_terms": "CREDIT",
            "items": [{"item_id": item1["id"], "qty": "10", "price": "90.00"}],
        },
        branch_id=bid,
    )
    qs.send_quotation(cid, q["id"], user_id=uid, branch_id=bid)
    qs.accept_quotation(cid, q["id"], accepted_by="Director", acceptance_date="2026-05-12", user_id=uid, branch_id=bid)

    # Catalog price later changes to 150.00 — conversion MUST preserve accepted 90.00!
    ps.save_product(
        cid,
        uid,
        {
            "id": item1["id"],
            "name": "Steel Rod 12mm",
            "sku": "SR-12",
            "unit": "Pcs.",
            "selling_price": "150.00",
        },
    )

    conv = qs.convert_quotation_to_sale_invoice(
        cid,
        q["id"],
        uid,
        conversion_options={"vch_date": "15-05-2026", "idempotency_key": "conv-key-1"},
        branch_id=bid,
    )
    assert conv["is_idempotent_replay"] is False
    invoice = conv["invoice"]
    quote_after = conv["quotation"]

    assert Decimal(invoice["grand_total"]) == Decimal("1062.00")
    assert invoice["status"] == "UNPAID"
    assert quote_after["status"] == "CONVERTED"
    assert quote_after["converted_invoice_id"] == invoice["id"]
    assert quote_after["converted_invoice_number"] == invoice["voucher_number"]
    assert Decimal(quote_after["grand_total"]) == Decimal("1062.00")

    # Stock deducted once (30 -> 20), AR updated once (1062.00), GL posted once
    assert inv.get_stock_balance(cid, item1["id"], branch_id=bid)["current_qty"] == Decimal("20.000")
    assert Decimal(pay.get_customer_outstanding(cid, cust["id"])["net_ledger_outstanding"]) == Decimal("1062.00")

    # Original quotation remains readable
    fetched_q = qs.get_quotation(cid, q["id"], branch_id=bid)
    assert fetched_q["status"] == "CONVERTED"
    assert fetched_q["acceptance_snapshot"]["items"][0]["rate"] == "90.00"


def test_duplicate_and_concurrent_conversion_prevention(qtn_env):
    """Idempotent replay succeeds safely; duplicate and concurrent conversions only convert once."""
    qs = qtn_env["qtn_svc"]
    inv = qtn_env["inv_svc"]
    cid = qtn_env["company_id"]
    bid = qtn_env["branch_id"]
    uid = qtn_env["user_id"]
    cust = qtn_env["cust"]
    item1 = qtn_env["item1"]

    q = qs.save_quotation(
        cid,
        uid,
        {
            "quotation_date": "2026-05-10",
            "account_id": cust["id"],
            "party_name": cust["name"],
            "payment_terms": "CASH",
            "items": [{"item_id": item1["id"], "qty": "4", "price": "100.00"}],
        },
        branch_id=bid,
    )
    qs.accept_quotation(cid, q["id"], user_id=uid, branch_id=bid)

    def _try_convert(i: int):
        try:
            res = qs.convert_quotation_to_sale_invoice(
                cid, q["id"], uid, conversion_options={"vch_date": "16-05-2026"}, branch_id=bid
            )
            return ("OK", res["invoice"]["id"])
        except DuplicateConversionError:
            return ("DUP", None)

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(_try_convert, range(4)))

    winners = [o for o in outcomes if o[0] == "OK"]
    dups = [o for o in outcomes if o[0] == "DUP"]
    assert len(winners) == 1
    assert len(dups) == 3

    # Stock deducted exactly once (30 -> 26), only 1 SaleInvoice exists
    assert inv.get_stock_balance(cid, item1["id"], branch_id=bid)["current_qty"] == Decimal("26.000")
    with qtn_env["db_mgr"].read_session_scope() as sess:
        assert sess.scalar(select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == cid)) == 1

    # Duplicate conversion without matching key fails
    with pytest.raises(DuplicateConversionError):
        qs.convert_quotation_to_sale_invoice(cid, q["id"], uid, conversion_options={"vch_date": "16-05-2026"}, branch_id=bid)

    # Separate idempotent replay check on a second quotation
    q2 = qs.save_quotation(
        cid,
        uid,
        {"quotation_date": "2026-05-11", "payment_terms": "CASH", "items": [{"item_id": item1["id"], "qty": "2", "price": "100.00"}]},
        branch_id=bid,
    )
    qs.accept_quotation(cid, q2["id"], user_id=uid, branch_id=bid)
    c1 = qs.convert_quotation_to_sale_invoice(cid, q2["id"], uid, conversion_options={"idempotency_key": "same-k", "vch_date": "16-05-2026"}, branch_id=bid)
    c2 = qs.convert_quotation_to_sale_invoice(cid, q2["id"], uid, conversion_options={"idempotency_key": "same-k", "vch_date": "16-05-2026"}, branch_id=bid)
    assert c1["invoice"]["id"] == c2["invoice"]["id"]
    assert c2["is_idempotent_replay"] is True


def test_failed_conversion_rollback_preserves_accepted_quotation(qtn_env, monkeypatch):
    """Failures during invoice creation (insufficient stock / closed period / GL crash) roll back completely."""
    qs = qtn_env["qtn_svc"]
    acct = qtn_env["acct_svc"]
    inv = qtn_env["inv_svc"]
    cid = qtn_env["company_id"]
    bid = qtn_env["branch_id"]
    uid = qtn_env["user_id"]
    item1 = qtn_env["item1"]

    # Quote for 50 units (only 30 in stock) — quotation succeeds because quote checks no stock
    q_big = qs.save_quotation(
        cid,
        uid,
        {"quotation_date": "2026-05-10", "items": [{"item_id": item1["id"], "qty": "50", "price": "100.00"}]},
        branch_id=bid,
    )
    qs.accept_quotation(cid, q_big["id"], user_id=uid, branch_id=bid)

    with pytest.raises(InsufficientStockError):
        qs.convert_quotation_to_sale_invoice(cid, q_big["id"], uid, conversion_options={"vch_date": "17-05-2026"}, branch_id=bid)

    assert qs.get_quotation(cid, q_big["id"])["status"] == "ACCEPTED"
    assert qs.get_quotation(cid, q_big["id"])["converted_invoice_id"] is None

    # Normal quote fails during closed period -> rolls back cleanly
    q_ok = qs.save_quotation(
        cid,
        uid,
        {"quotation_date": "2026-05-10", "items": [{"item_id": item1["id"], "qty": "3", "price": "100.00"}]},
        branch_id=bid,
    )
    qs.accept_quotation(cid, q_ok["id"], user_id=uid, branch_id=bid)
    p = acct.create_accounting_period(cid, "2026-2027", "MAY-LOCK", "2026-05-01", "2026-05-31")
    acct.close_accounting_period(cid, p["id"])
    with pytest.raises(ClosedPeriodError):
        qs.convert_quotation_to_sale_invoice(cid, q_ok["id"], uid, conversion_options={"vch_date": "18-05-2026"}, branch_id=bid)

    assert qs.get_quotation(cid, q_ok["id"])["status"] == "ACCEPTED"
    assert inv.get_stock_balance(cid, item1["id"], branch_id=bid)["current_qty"] == Decimal("30.000")

    # Reopen period and verify mid-TX GL crash rolls back quotation state + stock
    acct.reopen_accounting_period(cid, p["id"])

    def _crash(*args, **kwargs):
        raise RuntimeError("Simulated conversion GL failure")

    monkeypatch.setattr(qs.product_service.accounting_service, "record_sales_journal", _crash)
    with pytest.raises(RuntimeError, match="Simulated conversion GL failure"):
        qs.convert_quotation_to_sale_invoice(cid, q_ok["id"], uid, conversion_options={"vch_date": "18-05-2026"}, branch_id=bid)

    assert qs.get_quotation(cid, q_ok["id"])["status"] == "ACCEPTED"
    assert qs.get_quotation(cid, q_ok["id"])["converted_invoice_id"] is None
    assert inv.get_stock_balance(cid, item1["id"], branch_id=bid)["current_qty"] == Decimal("30.000")


def test_status_lifecycle_rejected_expired_and_unaccepted_blocked(qtn_env):
    """DRAFT, SENT, REJECTED, EXPIRED cannot convert; terminal quotes cannot be edited."""
    qs = qtn_env["qtn_svc"]
    cid = qtn_env["company_id"]
    bid = qtn_env["branch_id"]
    uid = qtn_env["user_id"]
    item1 = qtn_env["item1"]

    # DRAFT cannot convert
    qd = qs.save_quotation(cid, uid, {"quotation_date": "2026-05-01", "valid_until": "2026-05-05", "items": [{"item_id": item1["id"], "qty": "1", "price": "100.00"}]}, branch_id=bid)
    with pytest.raises(QuotationStateError):
        qs.convert_quotation_to_sale_invoice(cid, qd["id"], uid, branch_id=bid)

    # Acceptance past valid_until rejected
    with pytest.raises(QuotationStateError, match="expired"):
        qs.accept_quotation(cid, qd["id"], acceptance_date="2026-05-10", user_id=uid, branch_id=bid)

    # Mark EXPIRED -> cannot convert or edit
    q_exp = qs.expire_quotation(cid, qd["id"], user_id=uid, branch_id=bid)
    assert q_exp["status"] == "EXPIRED"
    with pytest.raises(QuotationStateError):
        qs.convert_quotation_to_sale_invoice(cid, qd["id"], uid, branch_id=bid)
    with pytest.raises(QuotationStateError):
        qs.save_quotation(cid, uid, {"quotation_date": "2026-05-01", "items": [{"item_id": item1["id"], "qty": "2", "price": "100.00"}]}, branch_id=bid, quotation_id=qd["id"])

    # SENT -> REJECTED -> cannot accept or convert
    qr = qs.save_quotation(cid, uid, {"quotation_date": "2026-05-02", "mark_sent": True, "items": [{"item_id": item1["id"], "qty": "1", "price": "100.00"}]}, branch_id=bid)
    assert qr["status"] == "SENT"
    with pytest.raises(QuotationStateError):
        qs.convert_quotation_to_sale_invoice(cid, qr["id"], uid, branch_id=bid)
    qr_rej = qs.reject_quotation(cid, qr["id"], reason="Price too high", user_id=uid, branch_id=bid)
    assert qr_rej["status"] == "REJECTED"
    with pytest.raises(QuotationStateError):
        qs.accept_quotation(cid, qr["id"], user_id=uid, branch_id=bid)


def test_migration_018_isolation_web_bridge_and_prod_db_safety(qtn_env, monkeypatch):
    """Verifies Migration 018 downgrade/upgrade, tenant/branch isolation, WebBridge RBAC & print, and prod DB hashes."""
    fast_before = _sha256(FAST_PROD_DB)
    trad_before = _sha256(TRAD_PROD_DB)

    # Migration 018 symmetrical downgrade -> 017 -> upgrade -> 018 on fresh isolated engine
    cfg = qtn_env["alembic_cfg"]
    command.downgrade(cfg, "017_add_credit_note_allocations_and_refunds")
    insp_down = inspect(qtn_env["db_mgr"].engine)
    assert "quotations" not in insp_down.get_table_names()
    command.upgrade(cfg, "018_add_quotations")
    insp_up = inspect(qtn_env["db_mgr"].engine)
    assert {"quotations", "quotation_items"}.issubset(insp_up.get_table_names())

    qs = qtn_env["qtn_svc"]
    cid_a = qtn_env["company_id"]
    uid_a = qtn_env["user_id"]
    cid_b = qtn_env["company_b_id"]

    # Cross-branch/company rejected
    with pytest.raises(QuotationValidationError):
        qs.save_quotation(
            cid_a,
            uid_a,
            {"quotation_date": "2026-05-20", "items": [{"item_id": qtn_env["item1"]["id"], "qty": "1", "price": "100.00"}]},
            branch_id=qtn_env["branch_b_id"],
        )

    import desktop.web_bridge as wb_mod
    monkeypatch.setattr(wb_mod.traditional_db_manager, "ensure_initialized", lambda: None)

    bridge = BackendBridge(parent=None)
    bridge._traditional_company_service = qtn_env["comp_svc"]
    bridge._traditional_customer_service = qtn_env["cust_svc"]
    bridge._traditional_product_service = qtn_env["prod_svc"]
    bridge._traditional_accounting_service = qtn_env["acct_svc"]
    bridge._traditional_payment_service = qtn_env["pay_svc"]
    bridge._traditional_quotation_service = qs

    cashier_tok = traditional_session_registry.create_session(
        user_id=str(uuid.uuid4()),
        company_id=cid_a,
        branch_id=qtn_env["branch_id"],
        role_name="Cashier",
        username="q_cashier",
        display_name="Cashier",
        company_code="ALPHA_QTN",
    )
    mgr_tok = traditional_session_registry.create_session(
        user_id=uid_a,
        company_id=cid_a,
        branch_id=qtn_env["branch_id"],
        role_name="Manager",
        username="q_mgr",
        display_name="Manager",
        company_code="ALPHA_QTN",
    )
    try:
        bridge._traditional_session = traditional_session_registry.get_session(cashier_tok)
        saved = json.loads(bridge.traditional_saveQuotation(json.dumps({
            "quotation_date": "2026-05-20",
            "valid_until": "2026-06-20",
            "account_id": qtn_env["cust"]["id"],
            "party_name": qtn_env["cust"]["name"],
            "payment_terms": "CREDIT",
            "items": [{"item_id": qtn_env["item1"]["id"], "qty": "2", "price": "100.00"}],
        })))
        assert saved["success"] is True
        qid = saved["data"]["id"]

        # Cashier denied Manager-level acceptance approval
        denied = json.loads(bridge.traditional_acceptQuotation(qid, "Self"))
        assert denied["success"] is False and denied.get("authenticated") is False

        # Manager approves, prints, and converts
        bridge._traditional_session = traditional_session_registry.get_session(mgr_tok)
        prt = json.loads(bridge.traditional_getQuotationPrintHtml(qid))
        assert prt["success"] is True and "SALES QUOTATION (ESTIMATE)" in prt["html"]

        acc = json.loads(bridge.traditional_acceptQuotation(qid, "Procurement"))
        assert acc["success"] is True and acc["data"]["status"] == "ACCEPTED"

        conv = json.loads(bridge.traditional_convertQuotationToSaleInvoice(qid, json.dumps({"vch_date": "20-05-2026"})))
        assert conv["success"] is True
        assert conv["data"]["quotation"]["status"] == "CONVERTED"
        assert conv["data"]["invoice"]["voucher_number"]

        assert qs.get_quotation(cid_b, qid) is None
    finally:
        traditional_session_registry.revoke_session(cashier_tok)
        traditional_session_registry.revoke_session(mgr_tok)

    assert _sha256(FAST_PROD_DB) == fast_before == FAST_PROD_HASH
    assert _sha256(TRAD_PROD_DB) == trad_before == TRAD_PROD_HASH
