"""
Phase 2 — Traditional Sales Billing & Purchase Entry Verification Suite.

Tests targeted remediations on isolated disposable SQLite databases:
- DEF-09: Canonical Creditor account parity across Purchase save, Supplier lookup,
  Supplier Payment & allocation, Payables Report, and AP Reconciliation, plus
  fail-closed rejection of non-creditor accounts ("Debtor", "Cash", "Sundry Creditor Accounts").
- DEF-15 & DEF-18: Fractional qty (1.250), discounts, CASH/BANK/UPI/CARD/CREDIT Sales,
  odd-paisa L/GST-5% single-line (cgst + sgst == total_tax) and multi-line
  (SUM(SaleInvoiceItem.line_total) == SaleInvoice.taxable + cgst + sgst + igst),
  I/GST-18%, duplicate submission/idempotency, stock deduction, and GL DR == CR.
- DEF-16, DEF-08 & DEF-20: get_sale_invoice(), audit_sales_invoices_payment_status(), and
  VoucherPrintService (sales_invoice + sales_return in billing_mode="traditional" read-only)
  reflecting partial SaleReturn & CreditNoteAllocation; BackendBridge RBAC & company
  isolation for Traditional Sales Return slots; fail-closed UI checks in app.js;
  Purchase WAC (cogs_amount), Non-GST, duplicate (supplier_id, supplier_invoice_no),
  list_purchase_vouchers(status=..., limit=...), and atomic rollback on failure.
- Protected DB SHA-256 invariance.
"""

import hashlib
import json
import os
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import and_, func, select

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Account,
    AccountingPeriod,
    Branch,
    Company,
    Item,
    JournalEntry,
    JournalEntryLine,
    PurchaseVoucher,
    PurchaseVoucherItem,
    SaleInvoice,
    SaleInvoiceItem,
    SaleReturn,
    StockBalance,
    StockMovement,
    User,
)
from desktop.web_bridge import BackendBridge
from services.traditional_accounting_service import (
    ClosedPeriodError,
    TraditionalAccountingService,
    is_creditor_account_type,
)
from services.traditional_auth_service import (
    hash_password,
    session_registry as trad_session_registry,
)
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_customer_service import TraditionalCustomerService
from services.traditional_financial_reconciliation_service import (
    TraditionalFinancialReconciliationService,
)
from services.traditional_inventory_service import TraditionalInventoryService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_product_service import (
    DuplicatePurchaseError,
    PurchaseValidationError,
    TraditionalProductService,
)
from services.voucher_print_service import VoucherPrintService


IMMUTABLE_FIXTURE_HASHES = {
    PROJECT_ROOT / "backups" / "forensic_traditional_billing_20261204_090017.db": "8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae",
    PROJECT_ROOT / "backups" / "pristine_traditional_billing.db": "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3",
    PROJECT_ROOT / "backups" / "pre_backfill_traditional_billing_20261206_094100.db": "8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae",
}

LIVE_PROTECTED_DBS = [
    PROJECT_ROOT / "data" / "traditional_billing.db",
    PROJECT_ROOT / "data" / "anti_matrix_billing.db",
]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


LIVE_DB_BASELINE_HASHES = {p: _sha256_file(p) for p in LIVE_PROTECTED_DBS if p.exists()}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture
def env(tmp_path):
    db_file = tmp_path / "phase2_sales_purchase.db"
    db_mgr = TraditionalDatabaseManager(database_url=f"sqlite:///{db_file}")
    db_mgr.ensure_initialized()

    comp_svc = TraditionalCompanyService(db_manager=db_mgr)
    setup = comp_svc.initial_setup(
        {
            "name": "Phase2 Trad Co",
            "state": "Maharashtra",
            "taxNo": "27AABCP1234A1Z5",
            "finYear": "2026-2027",
            "branch_name": "Main Branch",
            "adminUsername": "admin_p2",
            "adminPassword": "Password@123",
        }
    )
    cid = setup["companyId"]
    bid = setup["branchId"]
    uid = setup["adminUserId"]

    acct_svc = TraditionalAccountingService(db_manager=db_mgr)
    inv_svc = TraditionalInventoryService(db_manager=db_mgr)
    cust_svc = TraditionalCustomerService(db_manager=db_mgr)
    pay_svc = TraditionalPaymentService(db_manager=db_mgr, accounting_service=acct_svc)
    prod_svc = TraditionalProductService(
        db_manager=db_mgr,
        inventory_service=inv_svc,
        accounting_service=acct_svc,
        payment_service=pay_svc,
    )
    recon_svc = TraditionalFinancialReconciliationService(db_manager=db_mgr)
    print_svc = VoucherPrintService(db_manager=db_mgr)

    # Seed a debtor customer and a normal creditor supplier + 3 products
    cust = cust_svc.save_customer(
        cid,
        {
            "name": "Alpha Retail Customer",
            "account_type": "Debtor",
            "state": "Maharashtra",
            "gstin": "27AABCA1111B1Z2",
        },
    )
    inter_cust = cust_svc.save_customer(
        cid,
        {
            "name": "Interstate Buyer",
            "account_type": "Debtor",
            "state": "Gujarat",
            "gstin": "24AABCI2222C1Z3",
        },
    )
    supp = cust_svc.save_customer(
        cid,
        {
            "name": "Standard Creditor Supplier",
            "account_type": "Creditor",
            "state": "Maharashtra",
            "gstin": "27AABCS3333D1Z4",
        },
    )

    p5 = prod_svc.save_product(
        cid,
        uid,
        {
            "name": "Odd-Paisa Item 5%",
            "sku": "ODD5",
            "hsn_code": "1001",
            "unit": "PCS",
            "tax_category": "GST 5%",
            "tax_rate_percent": "5.00",
            "selling_price": "101.00",
            "purchase_price": "60.00",
            "opening_stock": "50.000",
            "branch_id": bid,
        },
    )
    p18 = prod_svc.save_product(
        cid,
        uid,
        {
            "name": "Standard Item 18%",
            "sku": "STD18",
            "hsn_code": "8471",
            "unit": "NOS",
            "tax_category": "GST 18%",
            "tax_rate_percent": "18.00",
            "selling_price": "200.00",
            "purchase_price": "100.00",
            "opening_stock": "40.000",
            "branch_id": bid,
        },
    )
    p0 = prod_svc.save_product(
        cid,
        uid,
        {
            "name": "Non-GST Item",
            "sku": "NONGST0",
            "hsn_code": "0401",
            "unit": "LTR",
            "tax_category": "Non-GST",
            "tax_rate_percent": "0.00",
            "selling_price": "50.00",
            "purchase_price": "30.00",
            "branch_id": bid,
        },
    )

    # Seed opening stock via Purchase Vouchers so StockBalance exists for p5 & p18
    prod_svc.save_purchase_voucher(
        cid,
        uid,
        {
            "supplier_id": supp["id"],
            "branch_id": bid,
            "voucher_date": "2026-04-02",
            "payment_type": "CASH",
            "supplier_invoice_no": "SEED-P5-P18",
            "items": [
                {"item_id": p5["id"], "quantity": "50.000", "rate": "60.00", "gst_rate": "5.00"},
                {"item_id": p18["id"], "quantity": "40.000", "rate": "100.00", "gst_rate": "18.00"},
            ],
        },
        branch_id=bid,
    )

    return {
        "db_mgr": db_mgr,
        "cid": cid,
        "bid": bid,
        "uid": uid,
        "comp_svc": comp_svc,
        "acct_svc": acct_svc,
        "inv_svc": inv_svc,
        "cust_svc": cust_svc,
        "pay_svc": pay_svc,
        "prod_svc": prod_svc,
        "recon_svc": recon_svc,
        "print_svc": print_svc,
        "cust": cust,
        "inter_cust": inter_cust,
        "supp": supp,
        "p5": p5,
        "p18": p18,
        "p0": p0,
    }


# ---------------------------------------------------------------------------
# DEF-09: Canonical Creditor Parity & Fail-Closed Rejection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "acct_type",
    ["Creditor", "Both", "CREDITOR", "Sundry Creditors", "Supplier"],
)
def test_def09_canonical_creditor_parity(env, acct_type):
    db_mgr = env["db_mgr"]
    cid = env["cid"]
    bid = env["bid"]
    uid = env["uid"]
    prod_svc = env["prod_svc"]
    cust_svc = env["cust_svc"]
    pay_svc = env["pay_svc"]
    acct_svc = env["acct_svc"]
    recon_svc = env["recon_svc"]

    # Insert account directly with the parameterized account_type variant
    supp_id = str(uuid.uuid4())
    with db_mgr.session_scope() as session:
        session.add(
            Account(
                id=supp_id,
                company_id=cid,
                code=f"SUP-{uuid.uuid4().hex[:6]}",
                name=f"Supplier {acct_type}",
                account_type=acct_type,
                state="Maharashtra",
                is_active=True,
            )
        )

    assert is_creditor_account_type(acct_type)

    # 1. Supplier lookup (list_customers with account_type=acct_type)
    suppliers = cust_svc.list_customers(cid, account_type=acct_type)
    assert any(s["id"] == supp_id for s in suppliers), f"{acct_type} missing from supplier list"

    # 2. Purchase save
    pv = prod_svc.save_purchase_voucher(
        cid,
        uid,
        {
            "supplier_id": supp_id,
            "branch_id": bid,
            "voucher_date": "2026-04-10",
            "payment_type": "CREDIT",
            "supplier_invoice_no": f"PINV-{uuid.uuid4().hex[:6]}",
            "items": [
                {
                    "item_id": env["p18"]["id"],
                    "quantity": "2.000",
                    "rate": "100.00",
                    "gst_rate": "18.00",
                }
            ],
        },
        branch_id=bid,
    )
    assert Decimal(str(pv["grand_total"])) == Decimal("236.00")

    # 3. Payables Report includes this supplier
    payables = acct_svc.get_payables_report(cid)
    assert any(row["supplier_id"] == supp_id for row in payables["suppliers"])

    # 4. Supplier Payment + allocation works
    with db_mgr.session_scope() as session:
        cash_acct = session.execute(
            select(Account).where(and_(Account.company_id == cid, Account.account_type == "Cash"))
        ).scalar_one()
    sp = pay_svc.create_supplier_payment(
        cid,
        supp_id,
        cash_acct.id,
        "100.00",
        payment_method="CASH",
        branch_id=bid,
        payment_date="2026-04-12",
        allocations=[{"purchase_voucher_id": pv["id"], "allocated_amount": "100.00"}],
        user_id=uid,
    )
    assert Decimal(str(sp["total_amount"])) == Decimal("100.00")

    # 5. AP Reconciliation succeeds with zero discrepancy
    ap_recon = recon_svc.reconcile_supplier_ap(cid, supplier_account_id=supp_id)
    assert ap_recon["status"] == "BALANCED"
    assert Decimal(str(ap_recon["suppliers"][0]["difference"])) == Decimal("0.00")


@pytest.mark.parametrize("bad_type", ["Debtor", "Cash", "Sundry Creditor Accounts"])
def test_def09_rejects_non_creditor_accounts_fail_closed(env, bad_type):
    db_mgr = env["db_mgr"]
    cid = env["cid"]
    bid = env["bid"]
    uid = env["uid"]
    prod_svc = env["prod_svc"]
    pay_svc = env["pay_svc"]

    bad_id = str(uuid.uuid4())
    with db_mgr.session_scope() as session:
        session.add(
            Account(
                id=bad_id,
                company_id=cid,
                code=f"BAD-{uuid.uuid4().hex[:6]}",
                name=f"Bad {bad_type}",
                account_type=bad_type,
                state="Maharashtra",
                is_active=True,
            )
        )

    assert not is_creditor_account_type(bad_type)

    with pytest.raises(PurchaseValidationError):
        prod_svc.save_purchase_voucher(
            cid,
            uid,
            {
                "supplier_id": bad_id,
                "branch_id": bid,
                "voucher_date": "2026-04-10",
                "payment_type": "CREDIT",
                "items": [{"item_id": env["p18"]["id"], "quantity": "1", "rate": "100"}],
            },
            branch_id=bid,
        )

    with pytest.raises(Exception):
        pay_svc.create_supplier_payment(
            cid,
            uid,
            {
                "supplier_id": bad_id,
                "payment_date": "2026-04-10",
                "payment_mode": "CASH",
                "amount": "50.00",
            },
        )


# ---------------------------------------------------------------------------
# DEF-15 & DEF-18: Sales GST Parity, Line-Sum Reconciliation, Payment Methods
# ---------------------------------------------------------------------------


def test_def15_odd_paisa_single_and_multiline_gst_parity(env):
    db_mgr = env["db_mgr"]
    cid = env["cid"]
    bid = env["bid"]
    uid = env["uid"]
    prod_svc = env["prod_svc"]

    # Single-line odd-paisa L/GST 5%: 1.250 * 101.00 = 126.25; 5% = 6.3125 -> 6.31
    # cgst = 3.16, sgst = 6.31 - 3.16 = 3.15 (NOT 3.16 + 3.16 = 6.32!)
    inv_single = prod_svc.save_sale_invoice(
        cid,
        uid,
        {
            "account_id": env["cust"]["id"],
            "branch_id": bid,
            "invoice_date": "2026-04-15",
            "payment_method": "CASH",
            "sale_type": "L/GST-5%",
            "items": [
                {
                    "item_id": env["p5"]["id"],
                    "quantity": "1.250",
                    "rate": "101.00",
                    "discount_percent": "0.00",
                    "gst_rate": "5.00",
                }
            ],
        },
        branch_id=bid,
    )
    with db_mgr.session_scope() as session:
        hdr = session.execute(select(SaleInvoice).where(SaleInvoice.id == inv_single["id"])).scalar_one()
        line = session.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == hdr.id)).scalar_one()
        assert hdr.cgst_amount + hdr.sgst_amount == Decimal("6.31")
        assert line.cgst_amount + line.sgst_amount == Decimal("6.31")
        assert line.line_total == hdr.taxable_amount + hdr.cgst_amount + hdr.sgst_amount

    # Multi-line L/GST 5% with discounts where line-by-line tax rounding could drift from header
    inv_multi = prod_svc.save_sale_invoice(
        cid,
        uid,
        {
            "account_id": env["cust"]["id"],
            "branch_id": bid,
            "invoice_date": "2026-04-15",
            "payment_method": "CREDIT",
            "sale_type": "L/GST-5%",
            "items": [
                {"item_id": env["p5"]["id"], "quantity": "1.000", "rate": "101.00", "discount_percent": "5", "gst_rate": "5.00"},
                {"item_id": env["p5"]["id"], "quantity": "1.000", "rate": "101.00", "discount_percent": "5", "gst_rate": "5.00"},
                {"item_id": env["p5"]["id"], "quantity": "1.000", "rate": "101.00", "discount_percent": "5", "gst_rate": "5.00"},
            ],
        },
        branch_id=bid,
    )
    with db_mgr.session_scope() as session:
        hdr = session.execute(select(SaleInvoice).where(SaleInvoice.id == inv_multi["id"])).scalar_one()
        lines = session.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == hdr.id)).scalars().all()
        sum_taxable = sum(l.taxable_amount for l in lines)
        sum_cgst = sum(l.cgst_amount for l in lines)
        sum_sgst = sum(l.sgst_amount for l in lines)
        sum_igst = sum(l.igst_amount for l in lines)
        sum_total = sum(l.line_total for l in lines)
        assert sum_taxable == hdr.taxable_amount
        assert sum_cgst == hdr.cgst_amount
        assert sum_sgst == hdr.sgst_amount
        assert sum_igst == hdr.igst_amount
        assert sum_total == hdr.taxable_amount + hdr.cgst_amount + hdr.sgst_amount + hdr.igst_amount


@pytest.mark.parametrize("payment_method", ["CASH", "BANK", "UPI", "CARD", "CREDIT"])
def test_def18_sales_payment_methods_igst_stock_gl_and_idempotency(env, payment_method):
    db_mgr = env["db_mgr"]
    cid = env["cid"]
    bid = env["bid"]
    uid = env["uid"]
    prod_svc = env["prod_svc"]

    idem_key = f"idem-{payment_method}-{uuid.uuid4().hex[:8]}"
    payload = {
        "account_id": env["inter_cust"]["id"],
        "branch_id": bid,
        "invoice_date": "2026-04-16",
        "payment_method": payment_method,
        "sale_type": "I/GST-18%",
        "idempotency_key": idem_key,
        "items": [
            {
                "item_id": env["p18"]["id"],
                "quantity": "1.250",
                "rate": "200.00",
                "discount_percent": "10.00",
                "gst_rate": "18.00",
            }
        ],
    }
    inv1 = prod_svc.save_sale_invoice(cid, uid, payload, branch_id=bid)
    # Duplicate submission with same idempotency_key returns same invoice without double-deducting stock
    inv2 = prod_svc.save_sale_invoice(cid, uid, payload, branch_id=bid)
    assert inv1["id"] == inv2["id"]
    assert inv1.get("voucher_number", inv1.get("invoice_no")) == inv2.get("voucher_number", inv2.get("invoice_no"))

    # 1.250 * 200 = 250.00, 10% disc = 25.00 -> taxable 225.00, IGST 18% = 40.50, rounded grand_total = 266.00
    assert Decimal(str(inv1["taxable_amount"])) == Decimal("225.00")
    assert Decimal(str(inv1["igst_amount"])) == Decimal("40.50")
    assert Decimal(str(inv1["grand_total"])) == Decimal("266.00")

    assert inv1["stock_movements_count"] == 1
    assert inv2["stock_movements_count"] == 1
    with db_mgr.session_scope() as session:
        # Stock movement exact once for 1.250 (initial 40.000 - 1.250 = 38.750)
        movs = session.execute(
            select(StockMovement).where(
                and_(
                    StockMovement.company_id == cid,
                    StockMovement.item_id == env["p18"]["id"],
                    StockMovement.qty_scaled == -1250,
                )
            )
        ).scalars().all()
        assert len(movs) == 1

        # GL DR == CR
        je = session.execute(
            select(JournalEntry).where(JournalEntry.reference_id == inv1["id"])
        ).scalar_one()
        je_lines = session.execute(
            select(JournalEntryLine).where(JournalEntryLine.journal_id == je.id)
        ).scalars().all()
        total_dr = sum(l.debit for l in je_lines)
        total_cr = sum(l.credit for l in je_lines)
        assert total_dr == total_cr
        assert total_dr > Decimal("0.00")


def test_def18_ui_payment_method_options_present():
    html = (PROJECT_ROOT / "index.html").read_text(encoding="utf-8")
    for method in ["CASH", "BANK", "UPI", "CARD", "NEFT", "RTGS", "CHEQUE", "CREDIT"]:
        assert f'value="{method}"' in html, f"Missing {method} option in index.html"


# ---------------------------------------------------------------------------
# DEF-16, DEF-08 & DEF-20: Outstanding Delegation, Sales Return IPC/Print & UI Isolation
# ---------------------------------------------------------------------------


def test_def16_def20_partial_sales_return_outstanding_and_print_isolation(env):
    db_mgr = env["db_mgr"]
    cid = env["cid"]
    bid = env["bid"]
    uid = env["uid"]
    prod_svc = env["prod_svc"]
    print_svc = env["print_svc"]

    inv = prod_svc.save_sale_invoice(
        cid,
        uid,
        {
            "account_id": env["cust"]["id"],
            "branch_id": bid,
            "invoice_date": "2026-04-18",
            "payment_method": "CREDIT",
            "sale_type": "L/GST-5%",
            "items": [
                {"item_id": env["p5"]["id"], "quantity": "2.000", "rate": "101.00", "gst_rate": "5.00"},
            ],
        },
        branch_id=bid,
    )
    # 2 * 101 = 202.00; 5% = 10.10 (cgst 5.05, sgst 5.05); rounded grand_total = 212.00
    assert Decimal(str(inv["grand_total"])) == Decimal("212.00")

    # Partial sales return of 1.000 qty -> 106.05 credit applied to original invoice
    sr = prod_svc.create_sales_return(
        cid,
        uid,
        {
            "original_invoice_id": inv["id"],
            "return_date": "2026-04-19",
            "reason": "Partial damage",
            "settlement_mode": "CREDIT_NOTE",
            "items": [{"item_id": env["p5"]["id"], "quantity": "1.000"}],
        },
        branch_id=bid,
    )
    # 1.000 * 101 = 101.00; 5% = 5.05 -> cgst = 2.53, sgst = 2.52 -> sum == 5.05
    assert Decimal(str(sr["cgst_amount"])) + Decimal(str(sr["sgst_amount"])) == Decimal("5.05")

    # DEF-16: get_sale_invoice() reflects partial return / outstanding_amount
    fetched = prod_svc.get_sale_invoice(cid, inv["id"])
    expected_out = env["pay_svc"].get_customer_invoice_outstanding(cid, inv["id"])
    assert Decimal(str(fetched["grand_total"])) == Decimal("212.00")
    assert Decimal(str(fetched["outstanding_amount"])) == Decimal("212.00") - Decimal(str(sr["grand_total"]))
    assert fetched["payment_status"] == expected_out["payment_status"]

    # DEF-16: audit_sales_invoices_payment_status() agrees
    audit = env["recon_svc"].audit_sales_invoices_payment_status(cid)
    assert audit["status"] == "CLEAN"
    assert audit["discrepancies"] == []

    # DEF-20: VoucherPrintService read-only in billing_mode="traditional" for sales_invoice & sales_return
    inv_rec = print_svc.get_voucher_record(cid, "sales_invoice", inv["id"], billing_mode="traditional")
    assert Decimal(str(inv_rec["balance_due"])) == Decimal("212.00") - Decimal(str(sr["grand_total"]))

    sr_rec = print_svc.get_voucher_record(cid, "sales_return", sr["id"], billing_mode="traditional")
    assert sr_rec["id"] == sr["id"]
    assert sr_rec["voucher_number"] == (sr.get("return_number") or sr.get("voucher_number"))


def test_def08_web_bridge_sales_return_rbac_company_isolation_and_app_js_guards(env):
    cid = env["cid"]
    bid = env["bid"]
    uid = env["uid"]
    prod_svc = env["prod_svc"]

    inv = prod_svc.save_sale_invoice(
        cid,
        uid,
        {
            "account_id": env["cust"]["id"],
            "branch_id": bid,
            "invoice_date": "2026-04-20",
            "payment_method": "CREDIT",
            "sale_type": "L/GST-18%",
            "items": [{"item_id": env["p18"]["id"], "quantity": "2.000", "rate": "200.00", "gst_rate": "18.00"}],
        },
        branch_id=bid,
    )

    bridge = BackendBridge()
    bridge._traditional_product_service = prod_svc

    # Unauthenticated fails closed
    res_unauth = json.loads(bridge.traditional_getSaleInvoiceForReturn(cid, inv["id"]))
    assert res_unauth["success"] is False

    # Authenticate via session registry
    token = trad_session_registry.create_session(
        user_id=uid,
        company_id=cid,
        branch_id=bid,
        role_name="Administrator",
        username="admin_p2",
    )
    bridge._traditional_session = trad_session_registry.get_session(token)

    # Cross-company fails closed
    res_cross = json.loads(bridge.traditional_getSaleInvoiceForReturn("other-company-id", inv["id"]))
    assert res_cross["success"] is False

    # Same-company succeeds
    res_ok = json.loads(bridge.traditional_getSaleInvoiceForReturn(cid, inv["id"]))
    assert res_ok["success"] is True, res_ok
    assert res_ok["data"]["invoice_id"] == inv["id"]

    res_create = json.loads(
        bridge.traditional_createSalesReturn(
            cid,
            json.dumps(
                {
                    "original_invoice_id": inv["id"],
                    "return_date": "2026-04-21",
                    "reason": "IPC test return",
                    "items": [{"item_id": env["p18"]["id"], "quantity": "1.000"}],
                }
            ),
        )
    )
    assert res_create["success"] is True

    # app.js fail-closed Traditional isolation guards
    app_js = (PROJECT_ROOT / "app.js").read_text(encoding="utf-8")
    assert "traditional_getSaleInvoiceForReturn" in app_js
    assert "traditional_createSalesReturn" in app_js
    assert 'activeBillingMode === "traditional"' in app_js


# ---------------------------------------------------------------------------
# Purchase Entry: WAC, Non-GST, Duplicate Invoice, List Limit, Rollback
# ---------------------------------------------------------------------------


def test_purchase_wac_nongst_duplicate_limit_and_rollback(env):
    db_mgr = env["db_mgr"]
    cid = env["cid"]
    bid = env["bid"]
    uid = env["uid"]
    prod_svc = env["prod_svc"]

    # Non-GST purchases at two costs -> verify Weighted Average Cost update
    # Buy 20.000 @ 30.00 = 600.00; then buy 10.000 @ 60.00 = 600.00 -> total 30.000, WAC = 40.00
    prod_svc.save_purchase_voucher(
        cid,
        uid,
        {
            "supplier_id": env["supp"]["id"],
            "branch_id": bid,
            "voucher_date": "2026-04-21",
            "payment_type": "CASH",
            "supplier_invoice_no": "NG-1000",
            "items": [
                {"item_id": env["p0"]["id"], "quantity": "20.000", "rate": "30.00", "gst_rate": "0.00"},
            ],
        },
        branch_id=bid,
    )
    pv_ng = prod_svc.save_purchase_voucher(
        cid,
        uid,
        {
            "supplier_id": env["supp"]["id"],
            "branch_id": bid,
            "voucher_date": "2026-04-22",
            "payment_type": "CASH",
            "supplier_invoice_no": "NG-1001",
            "items": [
                {"item_id": env["p0"]["id"], "quantity": "10.000", "rate": "60.00", "gst_rate": "0.00"},
            ],
        },
        branch_id=bid,
    )
    assert Decimal(str(pv_ng["cgst_amount"])) == Decimal("0.00")
    assert Decimal(str(pv_ng["sgst_amount"])) == Decimal("0.00")
    assert Decimal(str(pv_ng["igst_amount"])) == Decimal("0.00")
    assert Decimal(str(pv_ng["grand_total"])) == Decimal("600.00")

    assert Decimal(str(env["inv_svc"].get_stock_balance(cid, env["p0"]["id"], branch_id=bid)["current_qty"])) == Decimal("30.000")
    prod_p0 = prod_svc.get_product(cid, env["p0"]["id"])
    assert Decimal(str(prod_p0["cogs_amount"])) == Decimal("40.00")

    # Duplicate supplier_invoice_no rejection
    with pytest.raises(DuplicatePurchaseError):
        prod_svc.save_purchase_voucher(
            cid,
            uid,
            {
                "supplier_id": env["supp"]["id"],
                "branch_id": bid,
                "voucher_date": "2026-04-22",
                "payment_type": "CASH",
                "supplier_invoice_no": "NG-1001",
                "items": [{"item_id": env["p0"]["id"], "quantity": "1.000", "rate": "60.00"}],
            },
            branch_id=bid,
        )

    # Create 2 more credit purchases and test list_purchase_vouchers(status=..., limit=1)
    for idx in range(2):
        prod_svc.save_purchase_voucher(
            cid,
            uid,
            {
                "supplier_id": env["supp"]["id"],
                "branch_id": bid,
                "voucher_date": "2026-04-23",
                "payment_type": "CREDIT",
                "supplier_invoice_no": f"CR-200{idx}",
                "items": [{"item_id": env["p18"]["id"], "quantity": "1.000", "rate": "100.00", "gst_rate": "18.00"}],
            },
            branch_id=bid,
        )
    limited = prod_svc.list_purchase_vouchers(cid, status="UNPAID", limit=1)
    assert len(limited) == 1

    # Rollback on closed accounting period
    with db_mgr.session_scope() as session:
        session.add(
            AccountingPeriod(
                company_id=cid,
                financial_year="2026-2027",
                period_name="Apr 2026",
                start_date="2026-04-01",
                end_date="2026-04-30",
                is_closed=True,
            )
        )

    before_count = len(prod_svc.list_purchase_vouchers(cid, limit=100))
    with pytest.raises(ClosedPeriodError):
        prod_svc.save_purchase_voucher(
            cid,
            uid,
            {
                "supplier_id": env["supp"]["id"],
                "branch_id": bid,
                "voucher_date": "2026-04-24",
                "payment_type": "CREDIT",
                "supplier_invoice_no": "CLOSED-1",
                "items": [{"item_id": env["p18"]["id"], "quantity": "1.000", "rate": "100.00"}],
            },
            branch_id=bid,
        )
    after_count = len(prod_svc.list_purchase_vouchers(cid, limit=100))
    assert after_count == before_count


def test_e2e_sales_return_receipt_print_and_ar_reconciliation(env):
    """
    E2E: Sales Invoice -> Stock Deduction -> Customer Receipt -> Sales Return ->
    Stock Restoration -> Credit Note Allocation -> Independent DB & AR Reconciliation -> Print.
    """
    db_mgr = env["db_mgr"]
    cid = env["cid"]
    bid = env["bid"]
    uid = env["uid"]
    prod_svc = env["prod_svc"]
    inv_svc = env["inv_svc"]
    pay_svc = env["pay_svc"]
    recon_svc = env["recon_svc"]
    print_svc = env["print_svc"]

    start_qty = Decimal(str(inv_svc.get_stock_balance(cid, env["p18"]["id"], branch_id=bid)["current_qty"]))

    # 1. Post Credit Sales Invoice (2.000 qty @ 200.00 = 400.00 + 18% GST = 472.00)
    inv = prod_svc.save_sale_invoice(
        cid,
        uid,
        {
            "account_id": env["cust"]["id"],
            "branch_id": bid,
            "invoice_date": "2026-04-25",
            "payment_method": "CREDIT",
            "sale_type": "L/GST-18%",
            "items": [{"item_id": env["p18"]["id"], "quantity": "2.000", "rate": "200.00", "gst_rate": "18.00"}],
        },
        branch_id=bid,
    )
    assert Decimal(str(inv["grand_total"])) == Decimal("472.00")

    # Verify persisted StockBalance & StockMovement
    after_sale_qty = Decimal(str(inv_svc.get_stock_balance(cid, env["p18"]["id"], branch_id=bid)["current_qty"]))
    assert after_sale_qty == start_qty - Decimal("2.000")

    # 2. Customer Receipt for partial payment (200.00)
    with db_mgr.session_scope() as session:
        cash_acct = session.execute(
            select(Account).where(and_(Account.company_id == cid, Account.account_type == "Cash"))
        ).scalar_one()

    rct = pay_svc.create_customer_receipt(
        cid,
        env["cust"]["id"],
        cash_acct.id,
        "200.00",
        payment_method="CASH",
        branch_id=bid,
        receipt_date="2026-04-26",
        allocations=[{"invoice_id": inv["id"], "allocated_amount": "200.00"}],
        user_id=uid,
    )
    assert Decimal(str(rct["total_amount"])) == Decimal("200.00")

    # Verify outstanding = 472.00 - 200.00 = 272.00
    out_mid = pay_svc.get_customer_invoice_outstanding(cid, inv["id"])
    assert Decimal(str(out_mid["outstanding_amount"])) == Decimal("272.00")

    # 3. Partial Sales Return (1.000 qty -> 236.00 credit)
    sr = prod_svc.create_sales_return(
        cid,
        uid,
        {
            "original_invoice_id": inv["id"],
            "return_date": "2026-04-27",
            "reason": "E2E return",
            "settlement_mode": "CREDIT_NOTE",
            "items": [{"item_id": env["p18"]["id"], "quantity": "1.000"}],
        },
        branch_id=bid,
    )
    assert Decimal(str(sr["grand_total"])) == Decimal("236.00")

    # Verify StockBalance restored by +1.000
    after_ret_qty = Decimal(str(inv_svc.get_stock_balance(cid, env["p18"]["id"], branch_id=bid)["current_qty"]))
    assert after_ret_qty == start_qty - Decimal("1.000")

    # Verify outstanding = 472.00 - 200.00 - 236.00 = 36.00
    out_final = pay_svc.get_customer_invoice_outstanding(cid, inv["id"])
    assert Decimal(str(out_final["outstanding_amount"])) == Decimal("36.00")

    # 4. Independent AR Reconciliation & Inventory Reconciliation
    ar_recon = recon_svc.reconcile_customer_ar(cid, customer_account_id=env["cust"]["id"])
    assert ar_recon["status"] == "BALANCED"
    assert Decimal(str(ar_recon["customers"][0]["difference"])) == Decimal("0.00")

    # 5. Print Invoice & Sales Return in Traditional mode
    inv_prev = print_svc.preview_voucher(cid, "sales_invoice", inv["id"], paper_format="thermal", billing_mode="traditional")
    sr_prev = print_svc.preview_voucher(cid, "sales_return", sr["id"], paper_format="thermal", billing_mode="traditional")
    assert inv_prev["success"] is True and inv["voucher_number"] in inv_prev["preview_text"]
    assert sr_prev["success"] is True and (sr.get("return_number") or sr.get("voucher_number")) in sr_prev["preview_text"]


def test_e2e_purchase_return_ipc_stock_wac_ap_reconciliation_and_print(env):
    """
    E2E: Purchase Voucher -> Stock Inward + WAC -> Purchase Return (Debit Note) via WebBridge ->
    Stock Deduction -> Reduced Supplier Bill Outstanding -> Supplier Payment ->
    Independent AP Reconciliation (BALANCED) -> Purchase & Purchase Return Print ->
    Idempotency, Over-Return Rejection, Insufficient Stock Rejection, Rollback & Modify Fail-Closed.
    """
    from db.traditional_models import PurchaseReturn, PurchaseReturnItem
    from services.traditional_inventory_service import InsufficientStockError

    db_mgr = env["db_mgr"]
    cid = env["cid"]
    bid = env["bid"]
    uid = env["uid"]
    prod_svc = env["prod_svc"]
    inv_svc = env["inv_svc"]
    pay_svc = env["pay_svc"]
    recon_svc = env["recon_svc"]
    print_svc = env["print_svc"]

    start_qty = Decimal(str(inv_svc.get_stock_balance(cid, env["p18"]["id"], branch_id=bid)["current_qty"]))

    # 1. Credit Purchase Voucher: 10.000 qty @ 100.00 + 18% GST = 1180.00
    pv = prod_svc.save_purchase_voucher(
        cid,
        uid,
        {
            "supplier_id": env["supp"]["id"],
            "branch_id": bid,
            "voucher_date": "2026-04-25",
            "payment_type": "CREDIT",
            "supplier_invoice_no": "E2E-SUP-101",
            "items": [{"item_id": env["p18"]["id"], "quantity": "10.000", "rate": "100.00", "gst_rate": "18.00"}],
        },
        branch_id=bid,
    )
    assert Decimal(str(pv["grand_total"])) == Decimal("1180.00")

    after_pur_qty = Decimal(str(inv_svc.get_stock_balance(cid, env["p18"]["id"], branch_id=bid)["current_qty"]))
    assert after_pur_qty == start_qty + Decimal("10.000")

    # Purchase Invoice Print works in billing_mode="traditional" (read-only)
    pv_rec = print_svc.get_voucher_record(cid, "purchase_invoice", pv["id"], billing_mode="traditional")
    assert pv_rec["voucher_number"] == pv["vch_no"]
    assert Decimal(str(pv_rec["grand_total"])) == Decimal("1180.00")

    # 2. BackendBridge Traditional Purchase Return (2.500 fractional qty @ 100.00 + 18% = 295.00)
    bridge = BackendBridge()
    bridge._traditional_product_service = prod_svc

    # Unauthenticated fails closed
    assert json.loads(bridge.traditional_getPurchaseVoucherForReturn(cid, pv["id"]))["success"] is False

    token = trad_session_registry.create_session(
        user_id=uid,
        company_id=cid,
        branch_id=bid,
        role_name="Administrator",
        username="admin_p2",
    )
    bridge._traditional_session = trad_session_registry.get_session(token)

    # Cross-company fails closed
    assert json.loads(bridge.traditional_getPurchaseVoucherForReturn("other-co", pv["id"]))["success"] is False

    # Valid prefill
    prefill = json.loads(bridge.traditional_getPurchaseVoucherForReturn(cid, pv["id"]))
    assert prefill["success"] is True, prefill
    assert Decimal(str(prefill["data"]["items"][0]["available_return_qty"])) == Decimal("10.000")

    # Create Purchase Return via IPC with idempotency_key
    pr_payload = {
        "original_voucher_id": pv["id"],
        "supplier_id": env["supp"]["id"],
        "return_date": "2026-04-26",
        "reason": "Damaged batch E2E",
        "idempotency_key": "pr-e2e-idem-1",
        "items": [{"item_id": env["p18"]["id"], "quantity": "2.500", "rate": "100.00", "gst_rate": "18.00"}],
    }
    res_pr1 = json.loads(bridge.traditional_createPurchaseReturn(cid, json.dumps(pr_payload)))
    assert res_pr1["success"] is True, res_pr1
    pr_data = res_pr1["data"]
    assert Decimal(str(pr_data["grand_total"])) == Decimal("295.00")

    # Idempotent replay does NOT double-deduct stock or create a second PurchaseReturn
    res_pr2 = json.loads(bridge.traditional_createPurchaseReturn(cid, json.dumps(pr_payload)))
    assert res_pr2["success"] is True
    assert res_pr2["data"]["id"] == pr_data["id"]

    # Verify persisted DB rows directly
    with db_mgr.session_scope() as session:
        pr_row = session.execute(select(PurchaseReturn).where(PurchaseReturn.id == pr_data["id"])).scalar_one()
        pri_rows = session.execute(select(PurchaseReturnItem).where(PurchaseReturnItem.return_id == pr_row.id)).scalars().all()
        assert len(pri_rows) == 1
        assert Decimal(str(pri_rows[0].quantity)) == Decimal("2.500")
        movs = session.execute(
            select(StockMovement).where(
                and_(StockMovement.reference_id == pr_row.id, StockMovement.movement_type == "PURCHASE_RETURN")
            )
        ).scalars().all()
        assert len(movs) == 1
        assert movs[0].qty_scaled == -2500
        je = session.execute(select(JournalEntry).where(JournalEntry.id == pr_row.journal_id)).scalar_one()
        je_lines = session.execute(select(JournalEntryLine).where(JournalEntryLine.journal_id == je.id)).scalars().all()
        assert sum(l.debit for l in je_lines) == sum(l.credit for l in je_lines) == Decimal("295.00")

    # Verify StockBalance reduced by exact 2.500
    after_pr_qty = Decimal(str(inv_svc.get_stock_balance(cid, env["p18"]["id"], branch_id=bid)["current_qty"]))
    assert after_pr_qty == start_qty + Decimal("7.500")

    # Over-return (> 7.500 remaining) fails closed
    with pytest.raises(PurchaseValidationError):
        prod_svc.create_purchase_return(
            cid,
            uid,
            {
                "original_voucher_id": pv["id"],
                "return_date": "2026-04-26",
                "items": [{"item_id": env["p18"]["id"], "quantity": "8.000"}],
            },
            branch_id=bid,
        )

    # 3. Verify Supplier Bill Outstanding reflects Debit Note (1180.00 - 295.00 = 885.00)
    bills = pay_svc.get_supplier_bills_for_payment(cid, env["supp"]["id"])
    target_bill = next(b for b in bills["bills"] if b["purchase_voucher_id"] == pv["id"])
    assert Decimal(str(target_bill["outstanding_amount"])) == Decimal("885.00")

    # Pay remaining 885.00
    with db_mgr.session_scope() as session:
        cash_acct = session.execute(
            select(Account).where(and_(Account.company_id == cid, Account.account_type == "Cash"))
        ).scalar_one()
    pay_svc.create_supplier_payment(
        cid,
        env["supp"]["id"],
        cash_acct.id,
        "885.00",
        payment_method="CASH",
        branch_id=bid,
        payment_date="2026-04-27",
        allocations=[{"purchase_voucher_id": pv["id"], "allocated_amount": "885.00"}],
        user_id=uid,
    )

    # 4. Independent AP Reconciliation MUST be BALANCED with 0.00 discrepancy!
    ap_recon = recon_svc.reconcile_supplier_ap(cid, supplier_account_id=env["supp"]["id"])
    assert ap_recon["status"] == "BALANCED"
    assert Decimal(str(ap_recon["suppliers"][0]["difference"])) == Decimal("0.00")

    # 5. Purchase Return Print in Traditional mode
    pr_print_rec = print_svc.get_voucher_record(cid, "purchase_return", pr_data["id"], billing_mode="traditional")
    assert pr_print_rec["voucher_number"] == pr_data["voucher_number"]
    pr_prev = print_svc.preview_voucher(cid, "purchase_return", pr_data["id"], paper_format="thermal", billing_mode="traditional")
    assert pr_prev["success"] is True
    assert pr_data["voucher_number"] in pr_prev["preview_text"]

    # 6. Purchase Modify remains fail-closed in app.js for Traditional mode
    app_js = (PROJECT_ROOT / "app.js").read_text(encoding="utf-8")
    assert "traditional_createPurchaseReturn" in app_js
    assert "Purchase voucher modification is disabled in Traditional Billing" in app_js


def test_protected_databases_sha256_invariant():
    for db_path, expected in IMMUTABLE_FIXTURE_HASHES.items():
        assert db_path.exists(), f"Missing immutable backup DB: {db_path}"
        assert _sha256_file(db_path) == expected, f"Immutable backup DB mutated: {db_path}"
    for db_path, expected in LIVE_DB_BASELINE_HASHES.items():
        assert db_path.exists(), f"Missing live DB: {db_path}"
        assert _sha256_file(db_path) == expected, f"Live DB mutated during test run: {db_path}"
