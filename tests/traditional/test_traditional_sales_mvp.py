"""
Stage 1 — Traditional Billing Sales MVP Verification Suite.

Validates complete end-to-end Traditional Sales flows on isolated disposable databases:
- Customer & product selection (Traditional DB only)
- CASH, BANK/UPI, and CREDIT sales & GL account separation
- Decimal GST (CGST/SGST, IGST) and Non-GST/Exempt calculations
- Exact once stock deduction & service-item exemption
- Idempotency key duplicate-submission protection
- Atomic rollback on closed accounting periods & mid-transaction errors
- Company, branch & Fast Billing isolation
- BackendBridge IPC slots & printable Tax Invoice HTML
"""

import hashlib
import json
import os
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, and_, func

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Company,
    Branch,
    Account,
    User,
    SaleInvoice,
    SaleInvoiceItem,
    StockMovement,
    JournalEntry,
    JournalEntryLine,
    VoucherSequence,
    utc_now,
)
from services.traditional_accounting_service import TraditionalAccountingService, ClosedPeriodError
from services.traditional_inventory_service import TraditionalInventoryService, InsufficientStockError
from services.traditional_product_service import TraditionalProductService
from services.traditional_customer_service import TraditionalCustomerService
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_auth_service import session_registry as traditional_session_registry, hash_password
from desktop.web_bridge import BackendBridge


FAST_PROD_DB = Path(PROJECT_ROOT) / "data" / "anti_matrix_billing.db"
TRAD_PROD_DB = Path(PROJECT_ROOT) / "data" / "traditional_billing.db"
FAST_PROD_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRAD_PROD_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture
def sales_env(tmp_path):
    db_file = tmp_path / "trad_sales_mvp.db"
    db_url = f"sqlite:///{db_file}"
    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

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

    comp_a = comp_svc.initial_setup({
        "code": "ALPHA_SAL",
        "name": "Alpha Sales Trad Co",
        "finYear": "2026-2027",
        "taxNo": "33AABCU9603R1ZM",
        "state": "Tamilnadu",
        "adminUsername": "sal_admin",
        "adminPassword": "Password123!",
    })
    cid = comp_a["companyId"]
    bid = comp_a["branchId"]
    uid = comp_a["adminUserId"]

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
            "name": "Metro Traders",
            "code": "CUST01",
            "account_type": "Debtor",
            "state": "Tamilnadu",
            "gstin": "33AAACM1111A1Z5",
        },
    )
    supp = cust_svc.save_customer(
        cid,
        {
            "name": "Vendor Only Co",
            "code": "SUPP01",
            "account_type": "Creditor",
            "state": "Tamilnadu",
        },
    )

    item1 = prod_svc.save_product(
        cid,
        uid,
        {
            "name": "Brass Valve",
            "sku": "BV-100",
            "unit": "Pcs.",
            "selling_price": "100.00",
            "cogs_amount": "60.00",
            "tax_rate_percent": "18.00",
            "hsn": "8481",
            "barcodes": ["BV100BC"],
        },
    )
    item2 = prod_svc.save_product(
        cid,
        uid,
        {
            "name": "Copper Pipe",
            "sku": "CP-200",
            "unit": "Mtr",
            "selling_price": "250.00",
            "cogs_amount": "150.00",
            "tax_rate_percent": "18.00",
            "hsn": "7411",
        },
    )
    svc_item = prod_svc.save_product(
        cid,
        uid,
        {
            "name": "Fitting Service",
            "sku": "SRV-01",
            "category": "Services",
            "unit": "Service",
            "selling_price": "500.00",
            "tax_rate_percent": "18.00",
        },
    )

    # Seed opening stock via Purchase inward (50 Brass Valves, 20 Copper Pipes)
    inv_svc.record_stock_inward(
        company_id=cid,
        branch_id=bid,
        item_id=item1["id"],
        qty=Decimal("50.000"),
        unit_cost=Decimal("60.00"),
        reference_type="OPENING",
        reference_id="OP-1",
    )
    inv_svc.record_stock_inward(
        company_id=cid,
        branch_id=bid,
        item_id=item2["id"],
        qty=Decimal("20.000"),
        unit_cost=Decimal("150.00"),
        reference_type="OPENING",
        reference_id="OP-2",
    )

    # Secondary isolated Tenant B
    cid_b = str(uuid.uuid4())
    bid_b = str(uuid.uuid4())
    uid_b = str(uuid.uuid4())
    with db_mgr.session_scope() as sess:
        sess.add(Company(id=cid_b, name="Beta Sales Co", code="BETA_SAL", state="Karnataka", fin_year="2026-2027"))
        sess.add(Branch(id=bid_b, company_id=cid_b, code="BR01", name="Main Branch", is_active=True, created_at=utc_now()))
        sess.add(User(
            id=uid_b,
            company_id=cid_b,
            username="beta_admin",
            password_hash=hash_password("Pass123!"),
            full_name="Beta Admin",
            role_name="Administrator",
            is_active=True,
        ))
    acct_svc.ensure_standard_accounts(cid_b)
    cust_b = cust_svc.save_customer(cid_b, {"name": "Beta Customer", "account_type": "Debtor"})
    item_b = prod_svc.save_product(cid_b, uid_b, {"name": "Beta Item", "sku": "BI-1", "selling_price": "80.00"})

    return {
        "db_mgr": db_mgr,
        "acct_svc": acct_svc,
        "inv_svc": inv_svc,
        "comp_svc": comp_svc,
        "cust_svc": cust_svc,
        "pay_svc": pay_svc,
        "prod_svc": prod_svc,
        "company_id": cid,
        "branch_id": bid,
        "user_id": uid,
        "cust": cust,
        "supp": supp,
        "item1": item1,
        "item2": item2,
        "svc_item": svc_item,
        "company_b_id": cid_b,
        "branch_b_id": bid_b,
        "user_b_id": uid_b,
        "cust_b": cust_b,
        "item_b": item_b,
    }


def test_cash_sale_gst_stock_deduction_and_gl(sales_env):
    """Cash sale with GST deducts branch stock once and posts balanced GL to CASH."""
    ps = sales_env["prod_svc"]
    inv = sales_env["inv_svc"]
    cid = sales_env["company_id"]
    bid = sales_env["branch_id"]
    uid = sales_env["user_id"]

    res = ps.save_sale_invoice(
        cid,
        uid,
        {
            "party_name": "CASH",
            "payment_method": "CASH",
            "sale_type": "L/GST-18%",
            "vch_date": "10-05-2026",
            "items": [{"item_id": sales_env["item1"]["id"], "qty": "3", "price": "100.00"}],
        },
        branch_id=bid,
    )

    assert res["status"] == "PAID"
    assert res["payment_method"] == "CASH"
    assert res["subtotal"] == "300.00"
    assert res["cgst_amount"] == "27.00"
    assert res["sgst_amount"] == "27.00"
    assert res["igst_amount"] == "0.00"
    assert res["grand_total"] == "354" or res["grand_total"] == "354.00"
    assert Decimal(res["grand_total"]) == Decimal("354.00")
    assert res["stock_movements_count"] == 1
    assert res["journal_posted"] is True

    bal = inv.get_stock_balance(cid, sales_env["item1"]["id"], branch_id=bid)
    assert bal["current_qty"] == Decimal("47.000")

    fetched = ps.get_sale_invoice(cid, res["id"], branch_id=bid)
    assert fetched["payment_status"] == "PAID"
    assert fetched["outstanding_amount"] == "0.00"
    assert fetched["is_settled"] is True

    with sales_env["db_mgr"].read_session_scope() as sess:
        cash_acc = sess.scalar(select(Account).where(and_(Account.company_id == cid, Account.code == "CASH")))
        je = sess.scalar(select(JournalEntry).where(JournalEntry.id == res["journal_id"]))
        assert je.total_debit == je.total_credit == Decimal("354.00")
        lines = sess.scalars(select(JournalEntryLine).where(JournalEntryLine.journal_id == je.id)).all()
        assert lines[0].account_id == cash_acc.id
        assert lines[0].debit == Decimal("354.00")


def test_bank_sale_with_named_customer_debits_bank_not_ar(sales_env):
    """Bank/UPI sale for a registered customer records customer on invoice while debiting BANK GL."""
    ps = sales_env["prod_svc"]
    acct = sales_env["acct_svc"]
    cid = sales_env["company_id"]
    bid = sales_env["branch_id"]
    uid = sales_env["user_id"]
    cust = sales_env["cust"]

    res = ps.save_sale_invoice(
        cid,
        uid,
        {
            "party_name": cust["name"],
            "account_id": cust["id"],
            "payment_method": "BANK",
            "sale_type": "L/GST-18%",
            "vch_date": "11-05-2026",
            "items": [{"item_id": sales_env["item1"]["id"], "qty": "2", "price": "100.00"}],
        },
        branch_id=bid,
    )

    assert res["status"] == "PAID"
    assert res["account_id"] == cust["id"]
    assert res["payment_method"] == "BANK"

    # Must debit BANK GL account, NOT Customer AR!
    with sales_env["db_mgr"].read_session_scope() as sess:
        bank_acc = sess.scalar(select(Account).where(and_(Account.company_id == cid, Account.code == "BANK")))
        lines = sess.scalars(
            select(JournalEntryLine).where(JournalEntryLine.journal_id == res["journal_id"]).order_by(JournalEntryLine.line_number)
        ).all()
        assert lines[0].account_id == bank_acc.id
        assert lines[0].debit == Decimal("236.00")

    led = acct.get_general_ledger(cid, cust["id"])
    assert Decimal(led["closing_balance"]) == Decimal("0.00")


def test_credit_sale_ar_balance_receipt_and_gl(sales_env):
    """Credit sale creates UNPAID receivable, updates customer outstanding, and settles via CustomerReceipt."""
    ps = sales_env["prod_svc"]
    pay = sales_env["pay_svc"]
    cid = sales_env["company_id"]
    bid = sales_env["branch_id"]
    uid = sales_env["user_id"]
    cust = sales_env["cust"]

    # Reject missing account or supplier account on credit sale
    with pytest.raises(ValueError, match="customer debtor account_id"):
        ps.save_sale_invoice(
            cid,
            uid,
            {"payment_method": "CREDIT", "items": [{"item_id": sales_env["item1"]["id"], "qty": "1", "price": "100.00"}]},
            branch_id=bid,
        )
    with pytest.raises(ValueError, match="not a valid customer"):
        ps.save_sale_invoice(
            cid,
            uid,
            {
                "account_id": sales_env["supp"]["id"],
                "payment_method": "CREDIT",
                "items": [{"item_id": sales_env["item1"]["id"], "qty": "1", "price": "100.00"}],
            },
            branch_id=bid,
        )

    res = ps.save_sale_invoice(
        cid,
        uid,
        {
            "party_name": cust["name"],
            "account_id": cust["id"],
            "payment_method": "CREDIT",
            "sale_type": "L/GST-18%",
            "vch_date": "12-05-2026",
            "items": [{"item_id": sales_env["item2"]["id"], "qty": "2", "price": "250.00"}],
        },
        branch_id=bid,
    )

    assert res["status"] == "UNPAID"
    assert Decimal(res["grand_total"]) == Decimal("590.00")

    out = pay.get_customer_outstanding(cid, cust["id"])
    assert Decimal(out["net_ledger_outstanding"]) == Decimal("590.00")

    with sales_env["db_mgr"].read_session_scope() as sess:
        cash_acc = sess.scalar(select(Account).where(and_(Account.company_id == cid, Account.code == "CASH")))
        cash_id = cash_acc.id

    pay.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        receipt_date="13-05-2026",
        customer_account_id=cust["id"],
        deposit_account_id=cash_id,
        payment_method="CASH",
        total_amount=Decimal("200.00"),
        allocations=[{"invoice_id": res["id"], "allocated_amount": Decimal("200.00")}],
        user_id=uid,
    )

    inv_after = ps.get_sale_invoice(cid, res["id"], branch_id=bid)
    assert inv_after["payment_status"] == "PARTIALLY PAID"
    assert inv_after["outstanding_amount"] == "390.00"


def test_nongst_exempt_interstate_and_multi_product_sales(sales_env):
    """Supports Non-GST/Exempt (0% tax), I/GST-18%, and multi-product including service item."""
    ps = sales_env["prod_svc"]
    inv = sales_env["inv_svc"]
    cid = sales_env["company_id"]
    bid = sales_env["branch_id"]
    uid = sales_env["user_id"]
    cust = sales_env["cust"]

    # Multi-product Inter-State IGST + service item
    res_igst = ps.save_sale_invoice(
        cid,
        uid,
        {
            "party_name": cust["name"],
            "account_id": cust["id"],
            "payment_method": "BANK",
            "sale_type": "I/GST-18%",
            "vch_date": "14-05-2026",
            "items": [
                {"item_id": sales_env["item1"]["id"], "qty": "5", "price": "100.00"},
                {"item_id": sales_env["svc_item"]["id"], "qty": "1", "price": "500.00"},
            ],
        },
        branch_id=bid,
    )
    assert res_igst["cgst_amount"] == "0.00"
    assert res_igst["sgst_amount"] == "0.00"
    assert res_igst["igst_amount"] == "180.00"
    assert Decimal(res_igst["grand_total"]) == Decimal("1180.00")
    assert res_igst["stock_movements_count"] == 1  # Service item excluded
    assert inv.get_stock_balance(cid, sales_env["item1"]["id"], branch_id=bid)["current_qty"] == Decimal("45.000")

    # Non-GST Sale (0% tax)
    res_ng = ps.save_sale_invoice(
        cid,
        uid,
        {
            "party_name": "CASH",
            "payment_method": "CASH",
            "sale_type": "Non-GST",
            "vch_date": "14-05-2026",
            "items": [{"item_id": sales_env["item2"]["id"], "qty": "2", "price": "250.00"}],
        },
        branch_id=bid,
    )
    assert res_ng["taxable_amount"] == "500.00"
    assert res_ng["cgst_amount"] == "0.00"
    assert res_ng["igst_amount"] == "0.00"
    assert Decimal(res_ng["grand_total"]) == Decimal("500.00")


def test_idempotency_closed_period_and_atomic_rollback(sales_env, monkeypatch):
    """Idempotency returns original invoice; closed period & mid-TX crash roll back completely."""
    ps = sales_env["prod_svc"]
    inv = sales_env["inv_svc"]
    acct = sales_env["acct_svc"]
    cid = sales_env["company_id"]
    bid = sales_env["branch_id"]
    uid = sales_env["user_id"]

    payload = {
        "party_name": "CASH",
        "payment_method": "CASH",
        "sale_type": "L/GST-18%",
        "vch_date": "15-05-2026",
        "idempotency_key": "sal-idemp-1",
        "items": [{"item_id": sales_env["item1"]["id"], "qty": "4", "price": "100.00"}],
    }
    r1 = ps.save_sale_invoice(cid, uid, payload, branch_id=bid)
    r2 = ps.save_sale_invoice(cid, uid, payload, branch_id=bid)
    assert r1["id"] == r2["id"]
    assert r2["is_idempotent_replay"] is True
    assert inv.get_stock_balance(cid, sales_env["item1"]["id"], branch_id=bid)["current_qty"] == Decimal("46.000")

    # Close period & verify rollback + sequence preserved
    p = acct.create_accounting_period(
        company_id=cid,
        financial_year="2026-2027",
        period_name="MAY-LOCK",
        start_date="2026-05-01",
        end_date="2026-05-31",
    )
    acct.close_accounting_period(cid, p["id"])
    with pytest.raises(ClosedPeriodError):
        ps.save_sale_invoice(
            cid,
            uid,
            {
                "party_name": "CASH",
                "payment_method": "CASH",
                "vch_date": "16-05-2026",
                "items": [{"item_id": sales_env["item1"]["id"], "qty": "5", "price": "100.00"}],
            },
            branch_id=bid,
        )
    assert inv.get_stock_balance(cid, sales_env["item1"]["id"], branch_id=bid)["current_qty"] == Decimal("46.000")

    # Reopen period and force mid-tx crash during GL posting
    acct.reopen_accounting_period(cid, p["id"])

    def _boom(*args, **kwargs):
        raise RuntimeError("Simulated sales GL crash")

    monkeypatch.setattr(ps.accounting_service, "record_sales_journal", _boom)
    with pytest.raises(RuntimeError, match="Simulated sales GL crash"):
        ps.save_sale_invoice(
            cid,
            uid,
            {
                "party_name": "CASH",
                "payment_method": "CASH",
                "vch_date": "17-05-2026",
                "items": [{"item_id": sales_env["item1"]["id"], "qty": "6", "price": "100.00"}],
            },
            branch_id=bid,
        )
    assert inv.get_stock_balance(cid, sales_env["item1"]["id"], branch_id=bid)["current_qty"] == Decimal("46.000")
    assert len(ps.list_sale_invoices(cid)) == 1


def test_company_branch_and_fast_billing_isolation(sales_env):
    """Cross-company customer/item/branch fails; listings remain strictly tenant-scoped."""
    ps = sales_env["prod_svc"]
    cid_a = sales_env["company_id"]
    uid_a = sales_env["user_id"]

    with pytest.raises(ValueError, match="does not belong to company"):
        ps.save_sale_invoice(
            cid_a,
            uid_a,
            {"payment_method": "CASH", "items": [{"item_id": sales_env["item1"]["id"], "qty": "1", "price": "100.00"}]},
            branch_id=sales_env["branch_b_id"],
        )

    with pytest.raises(ValueError):
        ps.save_sale_invoice(
            cid_a,
            uid_a,
            {
                "account_id": sales_env["cust_b"]["id"],
                "payment_method": "CREDIT",
                "items": [{"item_id": sales_env["item1"]["id"], "qty": "1", "price": "100.00"}],
            },
        )

    inv_a = ps.save_sale_invoice(
        cid_a,
        uid_a,
        {"payment_method": "CASH", "vch_date": "18-05-2026", "items": [{"item_id": sales_env["item1"]["id"], "qty": "1", "price": "100.00"}]},
        branch_id=sales_env["branch_id"],
    )
    assert len(ps.list_sale_invoices(cid_a)) == 1
    assert ps.list_sale_invoices(sales_env["company_b_id"]) == []
    assert ps.get_sale_invoice(sales_env["company_b_id"], inv_a["id"]) is None


def test_web_bridge_traditional_sales_ipc_print_and_prod_isolation(sales_env, monkeypatch):
    """WebBridge Traditional Sales IPC, print HTML, RBAC fail-closed, and prod DB hash check."""
    fast_before = _sha256(FAST_PROD_DB)
    trad_before = _sha256(TRAD_PROD_DB)

    import desktop.web_bridge as wb_mod
    monkeypatch.setattr(wb_mod.traditional_db_manager, "ensure_initialized", lambda: None)

    bridge = BackendBridge(parent=None)
    bridge._traditional_company_service = sales_env["comp_svc"]
    bridge._traditional_customer_service = sales_env["cust_svc"]
    bridge._traditional_product_service = sales_env["prod_svc"]
    bridge._traditional_accounting_service = sales_env["acct_svc"]
    bridge._traditional_payment_service = sales_env["pay_svc"]

    # Unauthenticated fails closed
    unauth = json.loads(bridge.traditional_saveSaleInvoice("{}"))
    assert unauth["success"] is False

    tok = traditional_session_registry.create_session(
        user_id=sales_env["user_id"],
        company_id=sales_env["company_id"],
        branch_id=sales_env["branch_id"],
        role_name="Cashier",
        username="sal_cashier",
        display_name="Cashier",
        company_code="ALPHA_SAL",
    )
    bridge._traditional_session = traditional_session_registry.get_session(tok)
    try:
        custs = json.loads(bridge.traditional_listCustomers("", True))
        assert custs["success"] is True and len(custs["data"]) == 1
        assert custs["data"][0]["id"] == sales_env["cust"]["id"]

        prods = json.loads(bridge.traditional_listProducts("Brass", "", True))
        assert prods["success"] is True and len(prods["data"]) >= 1

        nxt = json.loads(bridge.traditional_getNextVoucherNumber("Main"))
        assert nxt["success"] is True

        created = json.loads(
            bridge.traditional_saveSaleInvoice(
                json.dumps({
                    "party_name": sales_env["cust"]["name"],
                    "account_id": sales_env["cust"]["id"],
                    "payment_method": "CREDIT",
                    "sale_type": "L/GST-18%",
                    "vch_date": "19-05-2026",
                    "idempotency_key": "wb-sal-1",
                    "items": [{"item_id": sales_env["item1"]["id"], "qty": "2", "price": "100.00"}],
                })
            )
        )
        assert created["success"] is True
        inv_id = created["data"]["id"]
        assert created["data"]["payment_method"] == "CREDIT"

        lst = json.loads(bridge.traditional_listSaleInvoices("", "", "", "", ""))
        assert lst["success"] is True and len(lst["data"]) == 1

        det = json.loads(bridge.traditional_getSaleInvoice(inv_id))
        assert det["success"] is True and len(det["data"]["items"]) == 1

        prt = json.loads(bridge.traditional_getSaleInvoicePrintHtml(inv_id))
        assert prt["success"] is True
        assert "TAX INVOICE" in prt["html"]
        assert sales_env["cust"]["name"] in prt["html"]
    finally:
        traditional_session_registry.revoke_session(tok)

    assert _sha256(FAST_PROD_DB) == fast_before == FAST_PROD_HASH
    assert _sha256(TRAD_PROD_DB) == trad_before == TRAD_PROD_HASH
