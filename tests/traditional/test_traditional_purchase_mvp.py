"""
Comprehensive Test Suite: Traditional Billing Purchase MVP.

Covers all required Purchase workflows, invariants, concurrency, isolation, and WebBridge IPC:
1. Successful purchase (CREDIT, CASH, BANK)
2. Multiple products with free_qty, discount_percent, freight/handling landed cost apportionment
3. GST (intra-state CGST+SGST, inter-state IGST) and Non-GST purchases
4. Branch stock increase (exact once per purchase line, StockMovement type='PURCHASE', multi-branch isolation,
   PurchasePriceHistory preservation, rate precedence, and Weighted Average Cost valuation)
5. Supplier payable integration (get_supplier_outstanding, get_payables_report, get_supplier_bills_for_payment,
   create_supplier_payment against purchase_voucher_id, over-allocation rejection, reconcile_supplier_ap == 0.00)
6. Purchase history (list_purchase_vouchers filtering & dynamic payment_status, get_purchase_voucher_details)
7. Invalid inputs (missing supplier, non-creditor account, inactive supplier/item, missing item, invalid qty/rate/disc,
   closed accounting period)
8. Duplicate submission protection (idempotency_key replay & duplicate supplier_invoice_no rejection)
9. Atomic transaction rollback on failures (no partial voucher, stock, or GL state)
10. Company and branch isolation
11. Concurrent submissions (distinct sequential voucher numbers & exact cumulative stock/AP)
12. WebBridge IPC authentication, RBAC, and production database preservation
"""

import hashlib
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import and_, select

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Account,
    AccountingPeriod,
    AuditLog,
    Branch,
    Company,
    Item,
    JournalEntry,
    JournalEntryLine,
    PurchasePriceHistory,
    PurchaseVoucher,
    PurchaseVoucherItem,
    StockBalance,
    StockMovement,
    User,
    utc_now,
)
from desktop.web_bridge import BackendBridge
from services.traditional_accounting_service import (
    ClosedPeriodError,
    TraditionalAccountingService,
)
from services.traditional_auth_service import session_registry as trad_session_registry
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_customer_service import TraditionalCustomerService
from services.traditional_financial_reconciliation_service import (
    TraditionalFinancialReconciliationService,
)
from services.traditional_inventory_service import TraditionalInventoryService
from services.traditional_payment_service import (
    OverAllocationError,
    TraditionalPaymentService,
)
from services.traditional_product_service import (
    DuplicatePurchaseError,
    PurchaseValidationError,
    TraditionalProductService,
)

FAST_PROD_DB = Path("data/anti_matrix_billing.db").resolve()
TRAD_PROD_DB = Path("data/traditional_billing.db").resolve()
FAST_PROD_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRAD_PROD_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"


def _sha256(path: Path) -> str:
    if not path.exists():
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture
def pur_env(tmp_path):
    """Creates an isolated disposable Traditional SQLite database upgraded to Alembic head."""
    db_file = tmp_path / "test_traditional_purchase_mvp.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    db_mgr = TraditionalDatabaseManager(database_url=db_url)
    acct_svc = TraditionalAccountingService(db_manager=db_mgr)
    comp_svc = TraditionalCompanyService(db_manager=db_mgr)
    cust_svc = TraditionalCustomerService(db_manager=db_mgr)
    inv_svc = TraditionalInventoryService(db_manager=db_mgr)
    pay_svc = TraditionalPaymentService(db_manager=db_mgr, accounting_service=acct_svc)
    prod_svc = TraditionalProductService(
        db_manager=db_mgr,
        inventory_service=inv_svc,
        accounting_service=acct_svc,
        payment_service=pay_svc,
    )
    recon_svc = TraditionalFinancialReconciliationService(
        db_manager=db_mgr,
        accounting_service=acct_svc,
        payment_service=pay_svc,
    )

    comp_a = comp_svc.initial_setup({
        "code": "COMP_PUR_A",
        "name": "Alpha Traditional Stores",
        "finYear": "2026-2027",
        "taxNo": "33AAAPL1234F1Z1",
        "state": "Tamilnadu",
        "adminUsername": "pur_admin",
        "adminPassword": "Password@2026",
    })
    cid = comp_a["companyId"]
    bid = comp_a["branchId"]
    uid = comp_a["adminUserId"]

    acct_svc.ensure_standard_accounts(cid)

    # Suppliers & non-creditor customer in Company A
    supp_intra = cust_svc.save_customer(cid, {
        "name": "Chennai Wholesalers",
        "account_type": "Creditor",
        "state": "Tamilnadu",
        "gstin": "33AABCC1234D1Z5",
        "phone": "9876543210",
    })
    supp_inter = cust_svc.save_customer(cid, {
        "name": "Mumbai Industrial Distributors",
        "account_type": "Creditor",
        "state": "Maharashtra",
        "gstin": "27AABCM9999K1Z2",
        "phone": "9876543211",
    })
    cust_debtor = cust_svc.save_customer(cid, {
        "name": "Retail Buyer Account",
        "account_type": "Debtor",
        "state": "Tamilnadu",
    })

    # Catalogue items in Company A
    item1 = prod_svc.save_product(cid, uid, {
        "sku": "PUR-SKU-01",
        "name": "Steel Bolt M10",
        "unit": "Pcs.",
        "sellingPrice": "150.00",
        "cogsAmount": "0.00",
        "taxRatePercent": "18.00",
        "hsn": "731815",
    })
    item2 = prod_svc.save_product(cid, uid, {
        "sku": "PUR-SKU-02",
        "name": "Copper Gasket 12mm",
        "unit": "Box",
        "sellingPrice": "300.00",
        "cogsAmount": "0.00",
        "taxRatePercent": "12.00",
        "hsn": "848410",
    })
    service_item = prod_svc.save_product(cid, uid, {
        "sku": "PUR-SRV-01",
        "name": "Calibration Service",
        "unit": "Service",
        "category": "Service",
        "sellingPrice": "500.00",
        "cogsAmount": "0.00",
        "taxRatePercent": "18.00",
    })

    # Company B for tenant isolation (seeded directly via ORM since initial_setup is single-bootstrap)
    cid_b = str(uuid.uuid4())
    bid_b = str(uuid.uuid4())
    uid_b = str(uuid.uuid4())
    with db_mgr.session_scope() as sess:
        sess.add(
            Company(
                id=cid_b,
                code="COMP_PUR_B",
                name="Beta Traders",
                fin_year="2026-2027",
                gstin="29AABCB2222B1Z1",
                state="Karnataka",
                is_active=True,
                created_at=utc_now(),
            )
        )
        sess.add(
            Branch(
                id=bid_b,
                company_id=cid_b,
                code="BR01",
                name="Main Branch",
                is_active=True,
                created_at=utc_now(),
            )
        )
        sess.add(
            User(
                id=uid_b,
                company_id=cid_b,
                username="beta_admin",
                full_name="Beta Admin",
                password_hash="not_used_in_direct_service_test",
                role_name="Administrator",
                is_active=True,
                created_at=utc_now(),
            )
        )
    acct_svc.ensure_standard_accounts(cid_b)
    supp_b = cust_svc.save_customer(cid_b, {
        "name": "Bangalore Suppliers",
        "account_type": "Creditor",
        "state": "Karnataka",
    })
    item_b = prod_svc.save_product(cid_b, uid_b, {
        "sku": "BETA-SKU-01",
        "name": "Beta Item",
        "unit": "Pcs.",
        "sellingPrice": "200.00",
        "cogsAmount": "0.00",
        "taxRatePercent": "18.00",
    })

    yield {
        "db_mgr": db_mgr,
        "acct_svc": acct_svc,
        "comp_svc": comp_svc,
        "cust_svc": cust_svc,
        "inv_svc": inv_svc,
        "pay_svc": pay_svc,
        "prod_svc": prod_svc,
        "recon_svc": recon_svc,
        "company_id": cid,
        "branch_id": bid,
        "user_id": uid,
        "supp_intra": supp_intra,
        "supp_inter": supp_inter,
        "cust_debtor": cust_debtor,
        "item1": item1,
        "item2": item2,
        "service_item": service_item,
        "company_b_id": cid_b,
        "branch_b_id": bid_b,
        "user_b_id": uid_b,
        "supp_b": supp_b,
        "item_b": item_b,
    }
    db_mgr.close()


# ==============================================================================
# 1. Core Purchase, Multi-Item, GST/Non-GST, Landed Cost & Valuation Tests
# ==============================================================================

def test_successful_credit_purchase_and_gst_decimal_accuracy(pur_env):
    """Successful intra-state credit purchase posts voucher, lines, stock, history, and balanced GL."""
    ps = pur_env["prod_svc"]
    inv = pur_env["inv_svc"]
    acct = pur_env["acct_svc"]
    cid = pur_env["company_id"]
    bid = pur_env["branch_id"]
    uid = pur_env["user_id"]
    supp = pur_env["supp_intra"]
    item1 = pur_env["item1"]

    preview = ps.get_next_purchase_voucher_number(cid, branch_id=bid)
    assert preview["voucher_number"] == "PUR-000001"

    res = ps.save_purchase_voucher(
        cid,
        uid,
        {
            "supplier_id": supp["id"],
            "supplier_invoice_no": "INV-TN-001",
            "supplier_invoice_date": "2026-05-10",
            "vch_date": "2026-05-10",
            "payment_type": "CREDIT",
            "items": [
                {
                    "item_id": item1["id"],
                    "qty": "10",
                    "purchase_rate": "100.00",
                    "discount_percent": "10.00",
                    "tax_rate": "18.00",
                }
            ],
        },
        branch_id=bid,
    )

    # Gross = 1000.00, Disc = 100.00, Taxable = 900.00, GST 18% = 162.00 (CGST 81 + SGST 81), Grand = 1062.00
    assert res["vch_no"] == "PUR-000001"
    assert res["gross_amount"] == "1000.00"
    assert res["discount_total"] == "100.00"
    assert res["taxable_amount"] == "900.00"
    assert res["cgst_amount"] == "81.00"
    assert res["sgst_amount"] == "81.00"
    assert res["igst_amount"] == "0.00"
    assert res["grand_total"] == "1062.00"
    assert res["amount_paid"] == "0.00"
    assert res["outstanding_balance"] == "1062.00"
    assert res["payment_status"] == "UNPAID"
    assert res["stock_movements_count"] == 1
    assert res["journal_id"] is not None

    # Stock increased once on correct branch, isolated from Company B branch
    bal = inv.get_stock_balance(cid, item1["id"], branch_id=bid)
    assert bal["current_qty"] == Decimal("10.000")
    bal_b = inv.get_stock_balance(pur_env["company_b_id"], pur_env["item_b"]["id"], branch_id=pur_env["branch_b_id"])
    assert bal_b["current_qty"] == Decimal("0.000")

    # Stock movement ledger
    with pur_env["db_mgr"].read_session_scope() as sess:
        movs = sess.scalars(
            select(StockMovement).where(
                and_(
                    StockMovement.company_id == cid,
                    StockMovement.reference_id == res["id"],
                )
            )
        ).all()
        assert len(movs) == 1
        assert movs[0].movement_type == "PURCHASE"
        assert movs[0].qty_scaled == 10000
        assert movs[0].unit_cost == Decimal("90.00")

        # Balanced GL journal
        je = sess.scalar(select(JournalEntry).where(JournalEntry.id == res["journal_id"]))
        assert je is not None
        assert je.voucher_type == "PURCHASE"
        assert je.total_debit == je.total_credit == Decimal("1062.00")

    # Supplier ledger balance = 1062.00 Cr
    led = acct.get_general_ledger(cid, supp["id"])
    assert led["closing_balance"] == "1062.00"
    assert led["closing_balance_type"] == "Cr"


def test_multiple_products_interstate_igst_free_qty_and_landed_cost_wac(pur_env):
    """Multi-line inter-state IGST purchase with free qty, freight/handling apportionment, and WAC."""
    ps = pur_env["prod_svc"]
    inv = pur_env["inv_svc"]
    cid = pur_env["company_id"]
    bid = pur_env["branch_id"]
    uid = pur_env["user_id"]
    supp = pur_env["supp_inter"]  # Maharashtra vs Tamilnadu -> IGST
    item1 = pur_env["item1"]
    item2 = pur_env["item2"]
    srv = pur_env["service_item"]

    res = ps.save_purchase_voucher(
        cid,
        uid,
        {
            "supplier_id": supp["id"],
            "supplier_invoice_no": "MH-881",
            "vch_date": "2026-05-12",
            "payment_type": "CREDIT",
            "freight_charges": "150.00",
            "handling_charges": "50.00",
            "items": [
                {
                    "item_id": item1["id"],
                    "qty": "10",
                    "free_qty": "2",  # effective qty = 12
                    "purchase_rate": "100.00",
                    "tax_rate": "18.00",
                },
                {
                    "item_id": item2["id"],
                    "qty": "5",
                    "purchase_rate": "200.00",
                    "tax_rate": "12.00",
                },
                {
                    "item_id": srv["id"],
                    "qty": "1",
                    "purchase_rate": "500.00",
                    "tax_rate": "18.00",
                },
            ],
        },
        branch_id=bid,
    )

    # Line1 taxable=1000, IGST=180; Line2 taxable=1000, IGST=120; Line3 taxable=500, IGST=90
    # Taxable total = 2500.00, IGST = 390.00, Additional = 200.00, Grand Total = 3090.00
    assert res["taxable_amount"] == "2500.00"
    assert res["cgst_amount"] == "0.00"
    assert res["sgst_amount"] == "0.00"
    assert res["igst_amount"] == "390.00"
    assert res["additional_expenses"] == "200.00"
    assert res["grand_total"] == "3090.00"
    assert res["item_count"] == 3
    # Service item must NOT produce a stock movement
    assert res["stock_movements_count"] == 2

    # Stock balances include paid + free_qty for stock items, 0 for service item
    assert inv.get_stock_balance(cid, item1["id"], branch_id=bid)["current_qty"] == Decimal("12.000")
    assert inv.get_stock_balance(cid, item2["id"], branch_id=bid)["current_qty"] == Decimal("5.000")
    assert inv.get_stock_balance(cid, srv["id"], branch_id=bid)["current_qty"] == Decimal("0.000")

    # Landed cost share for Line1: 200 * (1000/2500) = 80 -> (1000 + 80) / 12 = 90.00
    # Landed cost share for Line2: 200 * (1000/2500) = 80 -> (1000 + 80) / 5 = 216.00
    assert res["items"][0]["landed_cost"] == "90.00"
    assert res["items"][1]["landed_cost"] == "216.00"

    # Subsequent purchase of item1 @ 120.00 (qty=12) updates WAC to (12*90 + 12*120)/24 = 105.00
    # while preserving historical rates in PurchasePriceHistory
    res2 = ps.save_purchase_voucher(
        cid,
        uid,
        {
            "supplier_id": supp["id"],
            "supplier_invoice_no": "MH-882",
            "vch_date": "2026-05-15",
            "payment_type": "CASH",
            "items": [
                {
                    "item_id": item1["id"],
                    "qty": "12",
                    "purchase_rate": "120.00",
                    "tax_rate": "18.00",
                }
            ],
        },
        branch_id=bid,
    )
    assert res2["payment_status"] == "PAID"
    assert res2["outstanding_balance"] == "0.00"

    prod1 = ps.get_product(cid, item1["id"])
    assert prod1["cogs_amount"] == "105.00"

    # Rate precedence & history check
    rate_info = ps.get_latest_purchase_rate(cid, item1["id"], supplier_id=supp["id"])
    assert rate_info["source"] == "same_supplier_history"
    assert rate_info["rate"] == "120.00"

    hist = ps.get_item_purchase_history(cid, item1["id"])
    assert len(hist) == 2
    assert hist[0]["purchase_rate"] == "120.00"
    assert hist[0]["previous_rate"] == "100.00"
    assert hist[1]["purchase_rate"] == "100.00"


def test_nongst_and_cash_bank_purchases(pur_env):
    """Non-GST purchase strips GST taxes and CASH/BANK purchases settle immediately without inflating AP."""
    ps = pur_env["prod_svc"]
    pay_svc = pur_env["pay_svc"]
    cid = pur_env["company_id"]
    bid = pur_env["branch_id"]
    uid = pur_env["user_id"]
    supp = pur_env["supp_intra"]
    item1 = pur_env["item1"]

    res = ps.save_purchase_voucher(
        cid,
        uid,
        {
            "supplier_id": supp["id"],
            "supplier_invoice_no": "URP-01",
            "vch_date": "2026-05-16",
            "payment_type": "BANK",
            "purchase_type": "Non-GST Purchase",
            "items": [
                {
                    "item_id": item1["id"],
                    "qty": "4",
                    "purchase_rate": "125.00",
                    "tax_rate": "18.00",  # Ignored under Non-GST Purchase
                }
            ],
        },
        branch_id=bid,
    )

    assert res["taxable_amount"] == "500.00"
    assert res["cgst_amount"] == "0.00"
    assert res["sgst_amount"] == "0.00"
    assert res["igst_amount"] == "0.00"
    assert res["grand_total"] == "500.00"
    assert res["payment_status"] == "PAID"

    # Cash/Bank immediate purchase leaves Supplier AP at 0.00 and generates 0 unpaid bills
    supp_out = pay_svc.get_supplier_outstanding(cid, supp["id"])
    assert supp_out["net_ledger_payable"] == "0.00"
    bills = pay_svc.get_supplier_bills_for_payment(cid, supp["id"])
    assert bills["bills"] == []

    # Attempting to allocate a SupplierPayment against an immediate-paid BANK purchase voucher is rejected
    with pur_env["db_mgr"].read_session_scope() as sess:
        cash_acc = sess.scalar(select(Account).where(and_(Account.company_id == cid, Account.code == "CASH")))
        cash_id = cash_acc.id
    with pytest.raises(ValueError, match="already settled"):
        pay_svc.create_supplier_payment(
            company_id=cid,
            supplier_account_id=supp["id"],
            source_account_id=cash_id,
            total_amount=Decimal("100.00"),
            payment_date="2026-05-16",
            allocations=[{"purchase_voucher_id": res["id"], "allocated_amount": Decimal("100.00")}],
            user_id=uid,
        )


# ==============================================================================
# 2. Supplier Payable, Bill Allocation, History & Reconciliation
# ==============================================================================

def test_supplier_payable_bill_allocation_reconciliation_and_history(pur_env):
    """Credit purchase appears in supplier bills & history, settles via SupplierPayment, reconciles to 0.00."""
    ps = pur_env["prod_svc"]
    pay_svc = pur_env["pay_svc"]
    recon = pur_env["recon_svc"]
    cid = pur_env["company_id"]
    bid = pur_env["branch_id"]
    uid = pur_env["user_id"]
    supp = pur_env["supp_intra"]
    item1 = pur_env["item1"]
    item2 = pur_env["item2"]

    pv1 = ps.save_purchase_voucher(
        cid,
        uid,
        {
            "supplier_id": supp["id"],
            "supplier_invoice_no": "SUP-B1",
            "vch_date": "2026-05-05",
            "payment_type": "CREDIT",
            "items": [{"item_id": item1["id"], "qty": "10", "purchase_rate": "100.00", "tax_rate": "18.00"}],
        },
        branch_id=bid,
    )
    pv2 = ps.save_purchase_voucher(
        cid,
        uid,
        {
            "supplier_id": supp["id"],
            "supplier_invoice_no": "SUP-B2",
            "vch_date": "2026-05-06",
            "payment_type": "CREDIT",
            "items": [{"item_id": item2["id"], "qty": "5", "purchase_rate": "200.00", "tax_rate": "0.00"}],
        },
        branch_id=bid,
    )

    # 1. Supplier bills retrieval
    bills_res = pay_svc.get_supplier_bills_for_payment(cid, supp["id"])
    assert bills_res["unpaid_count"] == 2
    assert bills_res["total_bills_outstanding"] == "2180.00"

    # 2. Partial payment on PV1 (500.00) + full payment on PV2 (1000.00)
    with pur_env["db_mgr"].read_session_scope() as sess:
        cash_acc = sess.scalar(select(Account).where(and_(Account.company_id == cid, Account.code == "CASH")))
        cash_id = cash_acc.id

    with pytest.raises(OverAllocationError):
        pay_svc.create_supplier_payment(
            company_id=cid,
            supplier_account_id=supp["id"],
            source_account_id=cash_id,
            total_amount=Decimal("2000.00"),
            payment_date="2026-05-07",
            allocations=[{"purchase_voucher_id": pv1["id"], "allocated_amount": Decimal("1500.00")}],
            user_id=uid,
        )

    pay_svc.create_supplier_payment(
        company_id=cid,
        supplier_account_id=supp["id"],
        source_account_id=cash_id,
        total_amount=Decimal("1500.00"),
        payment_date="2026-05-07",
        allocations=[
            {"purchase_voucher_id": pv1["id"], "allocated_amount": Decimal("500.00")},
            {"purchase_voucher_id": pv2["id"], "allocated_amount": Decimal("1000.00")},
        ],
        user_id=uid,
    )

    # 3. Remaining unpaid bills & AP reconciliation
    bills_after = pay_svc.get_supplier_bills_for_payment(cid, supp["id"])
    assert bills_after["unpaid_count"] == 1
    assert bills_after["bills"][0]["purchase_voucher_id"] == pv1["id"]
    assert bills_after["bills"][0]["outstanding_amount"] == "680.00"
    assert bills_after["bills"][0]["payment_status"] == "PARTIALLY PAID"

    ap_rec = recon.reconcile_supplier_ap(cid, supplier_account_id=supp["id"])
    assert ap_rec["status"] == "BALANCED"
    assert ap_rec["total_difference"] == "0.00"

    # 4. Purchase history list & details
    all_vchs = ps.list_purchase_vouchers(cid)
    assert len(all_vchs) == 2
    partial_only = ps.list_purchase_vouchers(cid, status="PARTIAL")
    assert len(partial_only) == 1
    assert partial_only[0]["id"] == pv1["id"]
    paid_only = ps.list_purchase_vouchers(cid, status="PAID")
    assert len(paid_only) == 1
    assert paid_only[0]["id"] == pv2["id"]

    det = ps.get_purchase_voucher_details(cid, pv1["id"])
    assert det["vch_no"] == pv1["vch_no"]
    assert det["amount_paid"] == "500.00"
    assert det["outstanding_balance"] == "680.00"
    assert len(det["items"]) == 1
    assert det["items"][0]["item_id"] == item1["id"]


# ==============================================================================
# 3. Validation, Duplicate Protection, Rollback & Isolation Tests
# ==============================================================================

def test_invalid_inputs_rejected(pur_env):
    """Rejects missing supplier, Debtor account, inactive items, negative values, and missing items."""
    ps = pur_env["prod_svc"]
    cid = pur_env["company_id"]
    uid = pur_env["user_id"]
    supp = pur_env["supp_intra"]
    item1 = pur_env["item1"]

    with pytest.raises(PurchaseValidationError):
        ps.save_purchase_voucher(cid, uid, {"supplier_invoice_no": "X1", "items": [{"item_id": item1["id"], "qty": 1}]})

    with pytest.raises(PurchaseValidationError):
        ps.save_purchase_voucher(
            cid,
            uid,
            {
                "supplier_id": pur_env["cust_debtor"]["id"],
                "supplier_invoice_no": "X2",
                "items": [{"item_id": item1["id"], "qty": 1, "purchase_rate": 10}],
            },
        )

    with pytest.raises(PurchaseValidationError):
        ps.save_purchase_voucher(
            cid,
            uid,
            {
                "supplier_id": supp["id"],
                "supplier_invoice_no": "X3",
                "items": [{"item_id": item1["id"], "qty": "0", "purchase_rate": "10"}],
            },
        )

    with pytest.raises(PurchaseValidationError):
        ps.save_purchase_voucher(
            cid,
            uid,
            {
                "supplier_id": supp["id"],
                "supplier_invoice_no": "X4",
                "items": [{"item_id": item1["id"], "qty": "2", "purchase_rate": "-5.00"}],
            },
        )

    with pytest.raises(PurchaseValidationError):
        ps.save_purchase_voucher(
            cid,
            uid,
            {
                "supplier_id": supp["id"],
                "supplier_invoice_no": "X5",
                "items": [{"item_id": str(uuid.uuid4()), "qty": "2", "purchase_rate": "10.00"}],
            },
        )

    ps.set_product_active(cid, item1["id"], False)
    with pytest.raises(PurchaseValidationError):
        ps.save_purchase_voucher(
            cid,
            uid,
            {
                "supplier_id": supp["id"],
                "supplier_invoice_no": "X6",
                "items": [{"item_id": item1["id"], "qty": "2", "purchase_rate": "10.00"}],
            },
        )


def test_duplicate_submission_and_idempotency_protection(pur_env):
    """Idempotency key returns original voucher cleanly; duplicate supplier bill without key fails."""
    ps = pur_env["prod_svc"]
    inv = pur_env["inv_svc"]
    cid = pur_env["company_id"]
    bid = pur_env["branch_id"]
    uid = pur_env["user_id"]
    supp = pur_env["supp_intra"]
    item1 = pur_env["item1"]

    payload = {
        "supplier_id": supp["id"],
        "supplier_invoice_no": "DUP-INV-100",
        "vch_date": "2026-05-11",
        "payment_type": "CREDIT",
        "idempotency_key": "idemp-pur-001",
        "items": [{"item_id": item1["id"], "qty": "5", "purchase_rate": "50.00", "tax_rate": "18.00"}],
    }

    r1 = ps.save_purchase_voucher(cid, uid, payload, branch_id=bid)
    r2 = ps.save_purchase_voucher(cid, uid, payload, branch_id=bid)
    assert r1["id"] == r2["id"]
    assert r2["is_idempotent_replay"] is True
    assert inv.get_stock_balance(cid, item1["id"], branch_id=bid)["current_qty"] == Decimal("5.000")

    # Resubmitting same supplier_invoice_no with a different/no idempotency key raises DuplicatePurchaseError
    with pytest.raises(DuplicatePurchaseError):
        ps.save_purchase_voucher(
            cid,
            uid,
            {
                "supplier_id": supp["id"],
                "supplier_invoice_no": "dup-inv-100",
                "vch_date": "2026-05-11",
                "items": [{"item_id": item1["id"], "qty": "5", "purchase_rate": "50.00"}],
            },
            branch_id=bid,
        )
    assert inv.get_stock_balance(cid, item1["id"], branch_id=bid)["current_qty"] == Decimal("5.000")


def test_atomic_rollback_on_closed_period_and_mid_tx_error(pur_env, monkeypatch):
    """Failures during closed period or GL posting roll back voucher, lines, stock, and journals completely."""
    ps = pur_env["prod_svc"]
    acct = pur_env["acct_svc"]
    inv = pur_env["inv_svc"]
    cid = pur_env["company_id"]
    bid = pur_env["branch_id"]
    uid = pur_env["user_id"]
    supp = pur_env["supp_intra"]
    item1 = pur_env["item1"]

    p = acct.create_accounting_period(
        company_id=cid,
        financial_year="2026-2027",
        period_name="MAY-LOCK",
        start_date="2026-05-01",
        end_date="2026-05-31",
    )
    acct.close_accounting_period(cid, p["id"])

    with pytest.raises(ClosedPeriodError):
        ps.save_purchase_voucher(
            cid,
            uid,
            {
                "supplier_id": supp["id"],
                "supplier_invoice_no": "LOCK-01",
                "vch_date": "2026-05-15",
                "items": [{"item_id": item1["id"], "qty": "3", "purchase_rate": "100.00"}],
            },
            branch_id=bid,
        )

    # Reopen period, then simulate mid-transaction GL failure AFTER stock inward
    acct.reopen_accounting_period(cid, p["id"])

    def _boom(*args, **kwargs):
        raise RuntimeError("Simulated GL posting crash")

    monkeypatch.setattr(ps.accounting_service, "record_purchase_journal", _boom)

    with pytest.raises(RuntimeError, match="Simulated GL posting crash"):
        ps.save_purchase_voucher(
            cid,
            uid,
            {
                "supplier_id": supp["id"],
                "supplier_invoice_no": "ROLLBACK-01",
                "vch_date": "2026-05-15",
                "items": [{"item_id": item1["id"], "qty": "7", "purchase_rate": "100.00"}],
            },
            branch_id=bid,
        )

    assert inv.get_stock_balance(cid, item1["id"], branch_id=bid)["current_qty"] == Decimal("0.000")
    assert ps.list_purchase_vouchers(cid) == []
    with pur_env["db_mgr"].read_session_scope() as sess:
        assert sess.scalar(select(PurchaseVoucherItem).limit(1)) is None
        assert sess.scalar(select(PurchasePriceHistory).limit(1)) is None
        assert sess.scalar(select(StockMovement).where(StockMovement.company_id == cid).limit(1)) is None


def test_company_and_branch_isolation(pur_env):
    """Cross-company suppliers/items are rejected and histories remain tenant-isolated."""
    ps = pur_env["prod_svc"]
    cid_a = pur_env["company_id"]
    uid_a = pur_env["user_id"]
    cid_b = pur_env["company_b_id"]
    uid_b = pur_env["user_b_id"]

    # Company A cannot use Company B's supplier
    with pytest.raises(PurchaseValidationError):
        ps.save_purchase_voucher(
            cid_a,
            uid_a,
            {
                "supplier_id": pur_env["supp_b"]["id"],
                "supplier_invoice_no": "CROSS-01",
                "items": [{"item_id": pur_env["item1"]["id"], "qty": "1", "purchase_rate": "10.00"}],
            },
        )

    # Company B cannot purchase Company A's item
    with pytest.raises(PurchaseValidationError):
        ps.save_purchase_voucher(
            cid_b,
            uid_b,
            {
                "supplier_id": pur_env["supp_b"]["id"],
                "supplier_invoice_no": "CROSS-02",
                "items": [{"item_id": pur_env["item1"]["id"], "qty": "1", "purchase_rate": "10.00"}],
            },
        )

    # Company A cannot post purchase into Company B's branch
    with pytest.raises(PurchaseValidationError):
        ps.save_purchase_voucher(
            cid_a,
            uid_a,
            {
                "supplier_id": pur_env["supp_intra"]["id"],
                "supplier_invoice_no": "CROSS-BR-01",
                "items": [{"item_id": pur_env["item1"]["id"], "qty": "1", "purchase_rate": "10.00"}],
            },
            branch_id=pur_env["branch_b_id"],
        )

    pv_a = ps.save_purchase_voucher(
        cid_a,
        uid_a,
        {
            "supplier_id": pur_env["supp_intra"]["id"],
            "supplier_invoice_no": "TENANT-A-1",
            "vch_date": "2026-05-18",
            "items": [{"item_id": pur_env["item1"]["id"], "qty": "4", "purchase_rate": "50.00"}],
        },
        branch_id=pur_env["branch_id"],
    )
    assert len(ps.list_purchase_vouchers(cid_a)) == 1
    assert ps.list_purchase_vouchers(cid_b) == []
    assert ps.get_purchase_voucher_details(cid_b, pv_a["id"]) is None


def test_concurrent_purchase_submissions(pur_env):
    """Concurrent purchase creation allocates unique voucher numbers and accumulates exact stock."""
    ps = pur_env["prod_svc"]
    inv = pur_env["inv_svc"]
    cid = pur_env["company_id"]
    bid = pur_env["branch_id"]
    uid = pur_env["user_id"]
    supp = pur_env["supp_intra"]
    item1 = pur_env["item1"]

    def _submit(i: int):
        return ps.save_purchase_voucher(
            cid,
            uid,
            {
                "supplier_id": supp["id"],
                "supplier_invoice_no": f"CONC-BILL-{i}",
                "vch_date": "2026-05-20",
                "payment_type": "CREDIT",
                "items": [{"item_id": item1["id"], "qty": "2", "purchase_rate": "100.00", "tax_rate": "18.00"}],
            },
            branch_id=bid,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_submit, range(1, 6)))

    vch_nos = {r["vch_no"] for r in results}
    assert len(vch_nos) == 5
    assert inv.get_stock_balance(cid, item1["id"], branch_id=bid)["current_qty"] == Decimal("10.000")
    assert pur_env["pay_svc"].get_supplier_outstanding(cid, supp["id"])["net_ledger_payable"] == "1180.00"


# ==============================================================================
# 4. WebBridge IPC Authorization & Production Isolation
# ==============================================================================

def test_web_bridge_traditional_purchase_ipc_and_prod_isolation(pur_env, monkeypatch):
    """Validates WebBridge Traditional Purchase slots, RBAC, print HTML, and pristine prod DBs."""
    fast_before = _sha256(FAST_PROD_DB)
    trad_before = _sha256(TRAD_PROD_DB)

    # Prevent BackendBridge.__init__ from running migrations against production traditional_billing.db
    import desktop.web_bridge as wb_mod
    monkeypatch.setattr(wb_mod.traditional_db_manager, "ensure_initialized", lambda: None)

    bridge = BackendBridge(parent=None)
    bridge._traditional_company_service = pur_env["comp_svc"]
    bridge._traditional_customer_service = pur_env["cust_svc"]
    bridge._traditional_product_service = pur_env["prod_svc"]
    bridge._traditional_accounting_service = pur_env["acct_svc"]
    bridge._traditional_payment_service = pur_env["pay_svc"]
    bridge._traditional_recon_service = pur_env["recon_svc"]

    # Unauthenticated calls fail closed
    unauth = json.loads(bridge.traditional_createPurchaseVoucher("{}"))
    assert unauth["success"] is False

    # Authenticate Administrator
    token = trad_session_registry.create_session(
        user_id=pur_env["user_id"],
        company_id=pur_env["company_id"],
        branch_id=pur_env["branch_id"],
        role_name="Administrator",
        username="pur_admin",
        display_name="Purchase Admin",
    )
    bridge._traditional_session = trad_session_registry.get_session(token)

    try:
        # 1. Save supplier via bridge
        sup_resp = json.loads(
            bridge.traditional_saveSupplier(json.dumps({"name": "Bridge Vendor", "phone": "9988776655", "state": "Tamilnadu"}))
        )
        assert sup_resp["success"] is True
        sup_id = sup_resp["data"]["id"]

        # 2. Next voucher number
        nxt = json.loads(bridge.traditional_getNextPurchaseVoucherNumber("Main"))
        assert nxt["success"] is True
        assert nxt["data"] == "PUR-000001"

        # 3. Create purchase via bridge
        create_resp = json.loads(
            bridge.traditional_createPurchaseVoucher(
                json.dumps({
                    "supplier_id": sup_id,
                    "supplier_invoice_no": "BRG-101",
                    "vch_date": "2026-05-21",
                    "payment_type": "CREDIT",
                    "items": [{"item_id": pur_env["item1"]["id"], "qty": 3, "purchase_rate": 100, "tax_rate": 18}],
                })
            )
        )
        assert create_resp["success"] is True
        pv_id = create_resp["data"]["id"]
        assert create_resp["data"]["grand_total"] == "354.00"

        # 4. List, details, rate precedence, price history, print HTML & supplier bills
        lst = json.loads(bridge.traditional_listPurchaseVouchers("", "", "", "", ""))
        assert lst["success"] is True and len(lst["data"]) == 1

        det = json.loads(bridge.traditional_getPurchaseVoucherDetails(pv_id))
        assert det["success"] is True and len(det["data"]["items"]) == 1

        rate = json.loads(bridge.traditional_getLatestPurchaseRate(pur_env["item1"]["id"], sup_id))
        assert rate["success"] is True and rate["data"]["rate"] == "100.00"

        hist = json.loads(bridge.traditional_getPurchasePriceHistory(pur_env["item1"]["id"]))
        assert hist["success"] is True and len(hist["data"]) == 1

        prt = json.loads(bridge.traditional_getPurchaseVoucherPrintHtml(pv_id))
        assert prt["success"] is True and "BRG-101" in prt["html"]

        bills = json.loads(bridge.traditional_getSupplierBills(sup_id, ""))
        assert bills["success"] is True and bills["data"]["unpaid_count"] == 1

        # 5. Cashier denied supplier master creation
        cashier_tok = trad_session_registry.create_session(
            user_id=str(uuid.uuid4()),
            company_id=pur_env["company_id"],
            branch_id=pur_env["branch_id"],
            role_name="Cashier",
            username="cashier",
            display_name="Cashier",
        )
        bridge._traditional_session = trad_session_registry.get_session(cashier_tok)
        denied = json.loads(bridge.traditional_saveSupplier(json.dumps({"name": "Unauthorized Supp"})))
        assert denied["success"] is False
    finally:
        trad_session_registry.revoke_session(token)
        trad_session_registry.revoke_session(cashier_tok)

    assert _sha256(FAST_PROD_DB) == fast_before == FAST_PROD_HASH
    assert _sha256(TRAD_PROD_DB) == trad_before == TRAD_PROD_HASH
