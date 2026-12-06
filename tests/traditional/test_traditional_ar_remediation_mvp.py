"""
MVP Remediation Verification Suite — Customer AR Payment Status & Immediate Sales Defect.

Tests on isolated disposable SQLite databases only:
1. Immediate CASH & BANK sales (named + unnamed customer) -> zero outstanding, PAID,
   Cash/Bank GL debited (not Customer AR), zero duplicate journals, AR reconciliation BALANCED.
2. Disposable clone of pristine_traditional_billing.db -> immediate CASH + new BANK sale
   reconciles cleanly (`BALANCED`, 0.00 discrepancy) across reconcile_ar_ageing_with_gl & reconcile_customer_ar.
3. CREDIT sales, partial payments, multiple payments, full allocation & exact AR/GL invariants.
4. Refunds & Credit Note applications against immediate BANK sales and CREDIT invoices.
5. Duplicate payment / over-allocation blocking, idempotent receipt replay, company/branch isolation,
   closed-period / crash rollback, and production DB SHA-256 immutability.
"""

import hashlib
import shutil
import uuid
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import and_, func, select

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Account,
    AccountingPeriod,
    Branch,
    Company,
    CustomerReceipt,
    JournalEntry,
    JournalEntryLine,
    ReceiptAllocation,
    SaleInvoice,
    StockBalance,
    User,
)
from services.traditional_accounting_service import ClosedPeriodError, TraditionalAccountingService
from services.traditional_ar_ageing_service import TraditionalARAgeingService
from services.traditional_ar_control_service import TraditionalARControlService
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_customer_service import TraditionalCustomerService
from services.traditional_financial_reconciliation_service import TraditionalFinancialReconciliationService
from services.traditional_inventory_service import TraditionalInventoryService
from services.traditional_payment_service import (
    InvoiceAlreadySettledError,
    TraditionalPaymentService,
)
from services.traditional_product_service import TraditionalProductService


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture
def ar_env(tmp_path):
    """Creates an isolated migrated Traditional SQLite database with multi-branch & multi-company setup."""
    db_file = tmp_path / "ar_remediation.db"
    db_url = f"sqlite:///{db_file}"

    cfg = Config(str(Path("traditional_alembic.ini").resolve()))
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
    ageing_svc = TraditionalARAgeingService(
        db_manager=db_mgr,
        accounting_service=acct_svc,
        payment_service=pay_svc,
    )
    recon_svc = TraditionalFinancialReconciliationService(
        db_manager=db_mgr,
        accounting_service=acct_svc,
        payment_service=pay_svc,
    )
    ctrl_svc = TraditionalARControlService(
        db_manager=db_mgr,
        payment_service=pay_svc,
        accounting_service=acct_svc,
        ar_ageing_service=ageing_svc,
    )

    s1 = comp_svc.initial_setup({
        "name": "AR Remediation Co",
        "code": "ARCO1",
        "finYear": "2026-2027",
        "taxNo": "33AABCU9603R1ZM",
        "state": "Tamilnadu",
        "adminUsername": "admin1",
        "adminPassword": "Password123!",
    })
    cid1, bid1, uid1 = s1["companyId"], s1["branchId"], s1["adminUserId"]

    with db_mgr.session_scope() as sess:
        cid2 = str(uuid.uuid4())
        bid2 = str(uuid.uuid4())
        comp2 = Company(
            id=cid2,
            name="Other Tenant Co",
            code="OTHER2",
            fin_year="2026-2027",
            state="Karnataka",
            is_active=True,
        )
        comp2_branch = Branch(id=bid2, company_id=cid2, code="BR01", name="Main", is_active=True)
        sess.add_all([comp2, comp2_branch])

    acct_svc.ensure_standard_accounts(cid1)
    acct_svc.ensure_standard_accounts(cid2)
    bank1_id = acct_svc.ensure_default_bank_account(cid1)
    with db_mgr.read_session_scope() as sess:
        cash1_id = sess.scalar(select(Account.id).where(and_(Account.company_id == cid1, Account.code == "CASH")))

    cust1 = cust_svc.save_customer(cid1, {"name": "Named Buyer Ltd", "account_type": "Debtor", "state": "Tamilnadu"})
    cust2 = cust_svc.save_customer(cid2, {"name": "Other Co Buyer", "account_type": "Debtor", "state": "Karnataka"})
    item1 = prod_svc.save_product(cid1, uid1, {"name": "Precision Motor", "sku": "PM-100", "selling_price": "150.00"})
    item2 = prod_svc.save_product(cid1, uid1, {"name": "Sensor Probe", "sku": "SP-200", "selling_price": "250.00"})

    # Opening stock in Branch 1
    inv_svc.record_stock_inward(cid1, bid1, item1["id"], Decimal("100.000"), Decimal("90.00"), "OPENING", "op-1", user_id=uid1)
    inv_svc.record_stock_inward(cid1, bid1, item2["id"], Decimal("100.000"), Decimal("160.00"), "OPENING", "op-2", user_id=uid1)

    return {
        "db_mgr": db_mgr,
        "acct_svc": acct_svc,
        "inv_svc": inv_svc,
        "cust_svc": cust_svc,
        "pay_svc": pay_svc,
        "prod_svc": prod_svc,
        "ageing_svc": ageing_svc,
        "recon_svc": recon_svc,
        "ctrl_svc": ctrl_svc,
        "cid1": cid1,
        "bid1": bid1,
        "uid1": uid1,
        "cid2": cid2,
        "bid2": bid2,
        "cash1_id": cash1_id,
        "bank1_id": bank1_id,
        "cust1": cust1,
        "cust2": cust2,
        "item1": item1,
        "item2": item2,
    }


def _assert_journal_balanced_and_unique(db_mgr, company_id, reference_type, reference_id, journal_id=None):
    with db_mgr.read_session_scope() as sess:
        if journal_id:
            journals = sess.scalars(
                select(JournalEntry).where(
                    and_(
                        JournalEntry.company_id == company_id,
                        JournalEntry.id == journal_id,
                    )
                )
            ).all()
        else:
            journals = sess.scalars(
                select(JournalEntry).where(
                    and_(
                        JournalEntry.company_id == company_id,
                        JournalEntry.reference_type == reference_type,
                        JournalEntry.reference_id == reference_id,
                    )
                )
            ).all()
        assert len(journals) == 1
        j = journals[0]
        lines = sess.scalars(select(JournalEntryLine).where(JournalEntryLine.journal_id == j.id)).all()
        dr = sum((Decimal(str(l.debit)) for l in lines), Decimal("0.00"))
        cr = sum((Decimal(str(l.credit)) for l in lines), Decimal("0.00"))
        assert dr == cr and dr > Decimal("0.00")
        return j, lines


def test_immediate_cash_and_bank_sales_named_and_unnamed_reconcile_cleanly(ar_env):
    """Immediate CASH and BANK sales (named + unnamed) have zero AR outstanding and reconcile BALANCED."""
    prod = ar_env["prod_svc"]
    pay = ar_env["pay_svc"]
    acct = ar_env["acct_svc"]
    ageing = ar_env["ageing_svc"]
    recon = ar_env["recon_svc"]
    ctrl = ar_env["ctrl_svc"]
    cid, bid, uid = ar_env["cid1"], ar_env["bid1"], ar_env["uid1"]
    cust_id = ar_env["cust1"]["id"]

    # 1. Unnamed CASH sale: 1 * 150 + 18% = 177.00
    inv_cash_walkin = prod.save_sale_invoice(
        cid, uid,
        {
            "party_name": "CASH",
            "payment_method": "CASH",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-10",
            "items": [{"item_id": ar_env["item1"]["id"], "qty": "1", "price": "150.00"}],
        },
        branch_id=bid,
    )
    expected_cash_walkin = Decimal(inv_cash_walkin["grand_total"])

    # 2. Named customer immediate CASH sale: 1 * 250 + 18% = 295.00
    inv_cash_named = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": ar_env["cust1"]["name"],
            "payment_method": "CASH",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-11",
            "items": [{"item_id": ar_env["item2"]["id"], "qty": "1", "price": "250.00"}],
        },
        branch_id=bid,
    )
    expected_cash_named = Decimal(inv_cash_named["grand_total"])

    # 3. Named customer immediate BANK sale: 2 * 150 + 18% = 354.00
    inv_bank_named = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": ar_env["cust1"]["name"],
            "payment_method": "BANK",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-12",
            "items": [{"item_id": ar_env["item1"]["id"], "qty": "2", "price": "150.00"}],
        },
        branch_id=bid,
    )
    expected_bank_named = Decimal(inv_bank_named["grand_total"])

    # 4. Unnamed BANK/UPI sale: 1 * 150 + 18% = 177.00
    inv_upi_walkin = prod.save_sale_invoice(
        cid, uid,
        {
            "party_name": "Walk-In UPI",
            "payment_method": "UPI",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-12",
            "items": [{"item_id": ar_env["item1"]["id"], "qty": "1", "price": "150.00"}],
        },
        branch_id=bid,
    )
    expected_upi_walkin = Decimal(inv_upi_walkin["grand_total"])

    for inv in (inv_cash_walkin, inv_cash_named, inv_bank_named, inv_upi_walkin):
        assert inv["status"] == "PAID"
        out = pay.get_customer_invoice_outstanding(cid, inv["id"])
        assert Decimal(out["outstanding_amount"]) == Decimal("0.00")
        assert out["is_settled"] is True
        assert out["payment_status"] == "PAID"
        assert Decimal(out["total_allocated"]) == Decimal("0.00")
        with ar_env["db_mgr"].read_session_scope() as sess:
            inv_row = sess.scalar(select(SaleInvoice).where(SaleInvoice.id == inv["id"]))
            assert pay.derive_invoice_payment_status(inv_row, Decimal("0.00"), Decimal("0.00"), Decimal(str(inv["grand_total"]))) == "PAID"
        _assert_journal_balanced_and_unique(ar_env["db_mgr"], cid, "SALES_INVOICE", inv["id"])

    # Customer AR subledger and GL must both be 0.00
    cust_out = pay.get_customer_outstanding(cid, cust_id)
    assert Decimal(cust_out["net_ledger_outstanding"]) == Decimal("0.00")
    assert Decimal(cust_out["total_unpaid_invoices_amount"]) == Decimal("0.00")
    assert cust_out["unpaid_invoices_count"] == 0
    assert cust_out["unpaid_invoices"] == []

    # Verify Cash & Bank GL ledgers absorbed exact immediate payments (zero Customer AR debits)
    cash_gl = acct.get_general_ledger(cid, ar_env["cash1_id"])
    bank_gl = acct.get_general_ledger(cid, ar_env["bank1_id"])
    assert Decimal(cash_gl["closing_balance"]) == expected_cash_walkin + expected_cash_named
    assert Decimal(bank_gl["closing_balance"]) == expected_bank_named + expected_upi_walkin

    # AR Ageing & AR Controls & Financial Reconciliation must all report BALANCED / CLEAN
    age_res = ageing.reconcile_ar_ageing_with_gl(cid)
    rec_res = recon.reconcile_customer_ar(cid)
    audit_res = pay.audit_sales_invoices_payment_status(cid)
    ctrl_res = ctrl.audit_invoices(cid)
    assert age_res["status"] == "BALANCED" and age_res["is_balanced"] is True
    assert Decimal(age_res["discrepancy"]) == Decimal("0.00")
    assert rec_res["status"] == "BALANCED" and Decimal(rec_res["total_difference"]) == Decimal("0.00")
    assert audit_res["status"] == "CLEAN" and audit_res["discrepancies_count"] == 0
    assert not any(e["code"] == "INV_STATUS_MISMATCH" for e in ctrl_res)


def test_disposable_production_clone_with_immediate_cash_and_bank_reconciles(tmp_path):
    """Upgrading a disposable clone of pristine_traditional_billing.db + immediate BANK sale reconciles 0.00."""
    src_db = Path("backups/pristine_traditional_billing.db")
    if not src_db.exists():
        pytest.skip("pristine_traditional_billing.db not available")

    disp = tmp_path / "disp_prod_clone.db"
    shutil.copy2(src_db, disp)
    db_url = f"sqlite:///{disp}"

    cfg = Config(str(Path("traditional_alembic.ini").resolve()))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    db_mgr = TraditionalDatabaseManager(database_url=db_url)
    acct_svc = TraditionalAccountingService(db_manager=db_mgr)
    inv_svc = TraditionalInventoryService(db_manager=db_mgr)
    cust_svc = TraditionalCustomerService(db_manager=db_mgr)
    pay_svc = TraditionalPaymentService(db_manager=db_mgr, accounting_service=acct_svc)
    prod_svc = TraditionalProductService(db_manager=db_mgr, inventory_service=inv_svc, accounting_service=acct_svc, payment_service=pay_svc)
    ageing_svc = TraditionalARAgeingService(db_manager=db_mgr, accounting_service=acct_svc, payment_service=pay_svc)
    recon_svc = TraditionalFinancialReconciliationService(db_manager=db_mgr, accounting_service=acct_svc, payment_service=pay_svc)

    with db_mgr.read_session_scope() as sess:
        c = sess.scalar(select(Company))
        b = sess.scalar(select(Branch).where(Branch.company_id == c.id))
        u = sess.scalar(select(User).where(User.company_id == c.id))
        cid, bid, uid = c.id, b.id, u.id

    cust = cust_svc.save_customer(cid, {"name": "Clone Bank Buyer", "account_type": "Debtor", "state": "Tamilnadu"})
    item = prod_svc.save_product(cid, uid, {"name": "Clone Widget", "sku": "CW-01", "selling_price": "150.00"})
    inv_bank = prod_svc.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust["id"],
            "party_name": cust["name"],
            "payment_method": "BANK",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-15",
            "items": [{"item_id": item["id"], "qty": "2", "price": "150.00"}],
        },
        branch_id=bid,
    )
    assert Decimal(pay_svc.get_customer_invoice_outstanding(cid, inv_bank["id"])["outstanding_amount"]) == Decimal("0.00")

    age_rec = ageing_svc.reconcile_ar_ageing_with_gl(cid)
    cust_rec = recon_svc.reconcile_customer_ar(cid)
    assert age_rec["status"] == "BALANCED" and Decimal(age_rec["discrepancy"]) == Decimal("0.00")
    assert cust_rec["status"] == "BALANCED" and Decimal(cust_rec["total_difference"]) == Decimal("0.00")


def test_credit_sale_partial_multiple_and_full_payments_with_gl_parity(ar_env):
    """CREDIT sale -> UNPAID -> partial receipt -> PARTIALLY PAID -> second receipt -> PAID + GL/AR parity."""
    prod = ar_env["prod_svc"]
    pay = ar_env["pay_svc"]
    acct = ar_env["acct_svc"]
    ageing = ar_env["ageing_svc"]
    recon = ar_env["recon_svc"]
    cid, bid, uid = ar_env["cid1"], ar_env["bid1"], ar_env["uid1"]
    cust_id = ar_env["cust1"]["id"]

    # Create CREDIT invoice: 4 * 250 + 18% = 1180.00
    inv = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": ar_env["cust1"]["name"],
            "payment_method": "CREDIT",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-14",
            "items": [{"item_id": ar_env["item2"]["id"], "qty": "4", "price": "250.00"}],
        },
        branch_id=bid,
    )
    gross_amt = Decimal(inv["grand_total"])
    assert gross_amt > Decimal("0.00")

    out0 = pay.get_customer_invoice_outstanding(cid, inv["id"])
    assert Decimal(out0["outstanding_amount"]) == gross_amt
    assert out0["payment_status"] == "UNPAID"
    assert out0["is_settled"] is False
    _assert_journal_balanced_and_unique(ar_env["db_mgr"], cid, "SALES_INVOICE", inv["id"])

    # 1. Partial CASH receipt
    pay1_amt = (gross_amt * Decimal("0.40")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    r1 = pay.create_customer_receipt(
        company_id=cid,
        customer_account_id=cust_id,
        deposit_account_id=ar_env["cash1_id"],
        total_amount=pay1_amt,
        payment_method="CASH",
        branch_id=bid,
        receipt_date="2026-05-15",
        allocations=[{"invoice_id": inv["id"], "allocated_amount": pay1_amt}],
        idempotency_key="rcpt-part-1",
        user_id=uid,
    )
    rem1 = gross_amt - pay1_amt
    out1 = pay.get_customer_invoice_outstanding(cid, inv["id"])
    assert Decimal(out1["total_allocated"]) == pay1_amt
    assert Decimal(out1["outstanding_amount"]) == rem1
    assert out1["payment_status"] == "PARTIALLY PAID"
    assert out1["is_settled"] is False
    _assert_journal_balanced_and_unique(ar_env["db_mgr"], cid, "CUSTOMER_RECEIPT", r1["id"], journal_id=r1["journal_id"])

    # Check AR & GL mid-settlement
    cust_mid = pay.get_customer_outstanding(cid, cust_id)
    assert Decimal(cust_mid["total_unpaid_invoices_amount"]) == rem1
    assert Decimal(cust_mid["net_ledger_outstanding"]) == rem1
    assert ageing.reconcile_ar_ageing_with_gl(cid)["status"] == "BALANCED"
    assert recon.reconcile_customer_ar(cid)["status"] == "BALANCED"

    # 2. Second partial/final BANK receipt completing cumulative settlement
    r2 = pay.create_customer_receipt(
        company_id=cid,
        customer_account_id=cust_id,
        deposit_account_id=ar_env["bank1_id"],
        total_amount=rem1,
        payment_method="BANK",
        branch_id=bid,
        receipt_date="2026-05-16",
        allocations=[{"invoice_id": inv["id"], "allocated_amount": rem1}],
        idempotency_key="rcpt-part-2",
        user_id=uid,
    )
    out2 = pay.get_customer_invoice_outstanding(cid, inv["id"])
    assert Decimal(out2["total_allocated"]) == pay1_amt + rem1 == gross_amt
    assert Decimal(out2["outstanding_amount"]) == Decimal("0.00")
    assert out2["payment_status"] == "PAID"
    assert out2["is_settled"] is True
    _assert_journal_balanced_and_unique(ar_env["db_mgr"], cid, "CUSTOMER_RECEIPT", r2["id"], journal_id=r2["journal_id"])

    # Verify GL control balances across Cash, Bank, and Customer AR
    assert Decimal(acct.get_general_ledger(cid, cust_id)["closing_balance"]) == Decimal("0.00")
    assert Decimal(acct.get_general_ledger(cid, ar_env["cash1_id"])["closing_balance"]) == pay1_amt
    assert Decimal(acct.get_general_ledger(cid, ar_env["bank1_id"])["closing_balance"]) == rem1
    assert ageing.reconcile_ar_ageing_with_gl(cid)["status"] == "BALANCED"
    assert recon.reconcile_customer_ar(cid)["status"] == "BALANCED"


def test_immediate_bank_return_credit_note_application_and_cash_refund(ar_env):
    """Return on immediate BANK sale unlocks full AVAILABLE credit for credit application + refund settlement."""
    prod = ar_env["prod_svc"]
    pay = ar_env["pay_svc"]
    acct = ar_env["acct_svc"]
    ageing = ar_env["ageing_svc"]
    recon = ar_env["recon_svc"]
    cid, bid, uid = ar_env["cid1"], ar_env["bid1"], ar_env["uid1"]
    cust_id = ar_env["cust1"]["id"]

    # 1. Immediate BANK sale: 4 * 150 + 18% = 708.00
    bank_inv = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": ar_env["cust1"]["name"],
            "payment_method": "BANK",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-10",
            "items": [{"item_id": ar_env["item1"]["id"], "qty": "4", "price": "150.00"}],
        },
        branch_id=bid,
    )
    assert Decimal(pay.get_customer_invoice_outstanding(cid, bank_inv["id"])["outstanding_amount"]) == Decimal("0.00")

    # 2. Open CREDIT sale for same customer: 2 * 250 + 18% = 590.00
    credit_inv = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": ar_env["cust1"]["name"],
            "payment_method": "CREDIT",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-11",
            "items": [{"item_id": ar_env["item2"]["id"], "qty": "2", "price": "250.00"}],
        },
        branch_id=bid,
    )
    credit_total = Decimal(credit_inv["grand_total"])

    # Fetch line id of bank_inv for exact return
    bank_details = prod.get_sale_invoice(cid, bank_inv["id"])
    line_id = bank_details["items"][0]["id"]

    # 3. Return 2 units of immediate BANK sale (354.00) -> Customer AR credited, full 354.00 AVAILABLE credit
    ret = prod.create_sales_return(
        cid, uid,
        {
            "original_invoice_id": bank_inv["id"],
            "reason": "Defective units returned from Bank sale",
            "return_date": "2026-05-12",
            "items": [{"invoice_line_id": line_id, "quantity": "2"}],
        },
        branch_id=bid,
    )
    ret_total = Decimal(ret["grand_total"])
    c_stat = pay.get_sales_return_credit_status(cid, ret["id"])
    assert Decimal(c_stat["applied_to_original"]) == Decimal("0.00")
    assert Decimal(c_stat["unapplied_credit"]) == ret_total
    assert Decimal(c_stat["available_credit"]) == ret_total
    assert c_stat["status"] == "AVAILABLE"
    assert Decimal(pay.get_customer_invoice_outstanding(cid, bank_inv["id"])["outstanding_amount"]) == Decimal("0.00")
    assert ageing.reconcile_ar_ageing_with_gl(cid)["status"] == "BALANCED"

    # 4. Apply partial credit (154.00) to open CREDIT invoice; refund remaining (200.00) via CASH
    apply_amt = Decimal("154.00")
    refund_amt = ret_total - apply_amt
    pay.apply_credit_to_invoice(
        company_id=cid,
        return_id=ret["id"],
        invoice_id=credit_inv["id"],
        amount=apply_amt,
        allocation_date="2026-05-13",
        user_id=uid,
    )
    cred_after_apply = pay.get_customer_invoice_outstanding(cid, credit_inv["id"])
    assert Decimal(cred_after_apply["total_credit_allocated"]) == apply_amt
    assert Decimal(cred_after_apply["outstanding_amount"]) == credit_total - apply_amt
    assert cred_after_apply["payment_status"] == "PARTIALLY PAID"

    pay.create_customer_refund(
        company_id=cid,
        source_return_id=ret["id"],
        refund_date="2026-05-14",
        amount=refund_amt,
        payment_method="CASH",
        payment_account_id=ar_env["cash1_id"],
        user_id=uid,
    )

    c_stat_final = pay.get_sales_return_credit_status(cid, ret["id"])
    assert Decimal(c_stat_final["available_credit"]) == Decimal("0.00")

    # Both reconcile_ar_ageing_with_gl and reconcile_customer_ar must balance to 0.00
    age_final = ageing.reconcile_ar_ageing_with_gl(cid)
    rec_final = recon.reconcile_customer_ar(cid)
    assert age_final["status"] == "BALANCED" and Decimal(age_final["discrepancy"]) == Decimal("0.00")
    assert rec_final["status"] == "BALANCED" and Decimal(rec_final["total_difference"]) == Decimal("0.00")
    assert Decimal(acct.get_general_ledger(cid, cust_id)["closing_balance"]) == credit_total - apply_amt


def test_duplicate_prevention_isolation_and_atomic_rollback(ar_env, monkeypatch):
    """Blocks duplicate receipts/allocations on immediate CASH/BANK invoices, enforces isolation, and rolls back errors."""
    prod = ar_env["prod_svc"]
    pay = ar_env["pay_svc"]
    ageing = ar_env["ageing_svc"]
    recon = ar_env["recon_svc"]
    cid1, bid1, uid1 = ar_env["cid1"], ar_env["bid1"], ar_env["uid1"]
    cust1_id = ar_env["cust1"]["id"]

    inv_cash = prod.save_sale_invoice(
        cid1, uid1,
        {
            "account_id": cust1_id,
            "party_name": ar_env["cust1"]["name"],
            "payment_method": "CASH",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-10",
            "items": [{"item_id": ar_env["item1"]["id"], "qty": "1", "price": "150.00"}],
        },
        branch_id=bid1,
    )

    # Allocating a CustomerReceipt onto an already-settled CASH invoice must fail
    with pytest.raises(InvoiceAlreadySettledError):
        pay.create_customer_receipt(
            company_id=cid1,
            customer_account_id=cust1_id,
            deposit_account_id=ar_env["cash1_id"],
            total_amount=Decimal(inv_cash["grand_total"]),
            payment_method="CASH",
            branch_id=bid1,
            receipt_date="2026-05-10",
            allocations=[{"invoice_id": inv_cash["id"], "allocated_amount": Decimal(inv_cash["grand_total"])}],
            user_id=uid1,
        )

    # CREDIT sale in Company 1 for idempotency & tenant/branch isolation checks
    inv_credit_c1 = prod.save_sale_invoice(
        cid1, uid1,
        {
            "account_id": cust1_id,
            "party_name": ar_env["cust1"]["name"],
            "payment_method": "CREDIT",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-11",
            "items": [{"item_id": ar_env["item1"]["id"], "qty": "2", "price": "150.00"}],
        },
        branch_id=bid1,
    )
    inv_c1_total = Decimal(inv_credit_c1["grand_total"])

    # Company & branch isolation: Company 2 AR ageing and Branch 2 filter must not leak Company 1 receivable
    c2_age = ageing.get_invoice_wise_ageing(ar_env["cid2"])
    assert all(row["invoice_id"] != inv_credit_c1["id"] for row in c2_age["invoices"])
    wrong_branch_age = ageing.get_invoice_wise_ageing(cid1, branch_id=ar_env["bid2"])
    assert wrong_branch_age["invoices"] == []

    # Cross-company receipt allocation rejected
    with pytest.raises(ValueError, match="does not belong"):
        pay.create_customer_receipt(
            company_id=ar_env["cid2"],
            customer_account_id=ar_env["cust2"]["id"],
            deposit_account_id=ar_env["acct_svc"].ensure_default_bank_account(ar_env["cid2"]),
            total_amount=Decimal("100.00"),
            payment_method="BANK",
            branch_id=ar_env["bid2"],
            receipt_date="2026-05-12",
            allocations=[{"invoice_id": inv_credit_c1["id"], "allocated_amount": Decimal("100.00")}],
        )

    # Idempotency replay on CustomerReceipt prevents double-allocation / double-journal
    rcpt1 = pay.create_customer_receipt(
        company_id=cid1,
        customer_account_id=cust1_id,
        deposit_account_id=ar_env["cash1_id"],
        total_amount=Decimal("100.00"),
        payment_method="CASH",
        branch_id=bid1,
        receipt_date="2026-05-12",
        allocations=[{"invoice_id": inv_credit_c1["id"], "allocated_amount": Decimal("100.00")}],
        idempotency_key="idem-rcpt-001",
        user_id=uid1,
    )
    rcpt1_replay = pay.create_customer_receipt(
        company_id=cid1,
        customer_account_id=cust1_id,
        deposit_account_id=ar_env["cash1_id"],
        total_amount=Decimal("100.00"),
        payment_method="CASH",
        branch_id=bid1,
        receipt_date="2026-05-12",
        allocations=[{"invoice_id": inv_credit_c1["id"], "allocated_amount": Decimal("100.00")}],
        idempotency_key="idem-rcpt-001",
        user_id=uid1,
    )
    assert rcpt1_replay["id"] == rcpt1["id"]
    assert rcpt1_replay["voucher_number"] == rcpt1["voucher_number"]
    assert rcpt1_replay["journal_id"] == rcpt1["journal_id"]
    assert Decimal(pay.get_customer_invoice_outstanding(cid1, inv_credit_c1["id"])["total_allocated"]) == Decimal("100.00")

    # Closed-period + mid-transaction crash rollback leaves zero partial receipts/allocations/journals
    with ar_env["db_mgr"].session_scope() as sess:
        sess.add(
            AccountingPeriod(
                id="closed-apr-2026",
                company_id=cid1,
                financial_year="2026-2027",
                period_name="April 2026",
                start_date="2026-04-01",
                end_date="2026-04-30",
                is_closed=True,
            )
        )
    with pytest.raises(ClosedPeriodError):
        pay.create_customer_receipt(
            company_id=cid1,
            customer_account_id=cust1_id,
            deposit_account_id=ar_env["cash1_id"],
            total_amount=Decimal("50.00"),
            payment_method="CASH",
            branch_id=bid1,
            receipt_date="2026-04-15",
            allocations=[{"invoice_id": inv_credit_c1["id"], "allocated_amount": Decimal("50.00")}],
            user_id=uid1,
        )

    def _boom(*args, **kwargs):
        raise RuntimeError("Simulated mid-TX GL crash")

    monkeypatch.setattr(ar_env["acct_svc"], "record_customer_receipt", _boom)
    with pytest.raises(RuntimeError, match="Simulated mid-TX GL crash"):
        pay.create_customer_receipt(
            company_id=cid1,
            customer_account_id=cust1_id,
            deposit_account_id=ar_env["cash1_id"],
            total_amount=Decimal("50.00"),
            payment_method="CASH",
            branch_id=bid1,
            receipt_date="2026-05-14",
            allocations=[{"invoice_id": inv_credit_c1["id"], "allocated_amount": Decimal("50.00")}],
            user_id=uid1,
        )

    # Remaining outstanding stays exact (inv_c1_total - 100.00), only 1 receipt row persisted, AR BALANCED
    out_after = pay.get_customer_invoice_outstanding(cid1, inv_credit_c1["id"])
    assert Decimal(out_after["outstanding_amount"]) == inv_c1_total - Decimal("100.00")
    assert out_after["payment_status"] == "PARTIALLY PAID"
    with ar_env["db_mgr"].read_session_scope() as sess:
        assert sess.scalar(select(func.count(CustomerReceipt.id)).where(CustomerReceipt.company_id == cid1)) == 1
    assert ageing.reconcile_ar_ageing_with_gl(cid1)["status"] == "BALANCED"
    assert recon.reconcile_customer_ar(cid1)["status"] == "BALANCED"


def test_production_databases_remain_untouched():
    """Verifies production SQLite files were never modified by tests."""
    fast_db = Path("data/anti_matrix_billing.db")
    trad_db = Path("data/traditional_billing.db")
    assert _sha256(fast_db) == "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
    assert _sha256(trad_db) == "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
