"""
Phase 2F.2C-4.5 — Dedicated Test Suite: AR Ageing & Receivables Reporting.
Anti-Matrix Billing V2 Core Architecture.

Validates all 30 required AR Ageing and Receivables reporting scenarios:
1. AR summary calculation with no invoices (empty state) -> zeros.
2. Standard AR summary with current invoices (ageing <= 0 days).
3. Ageing boundary: exact 0 days (due date == as_of_date) -> CURRENT.
4. Ageing boundary: exact 1 day overdue -> 1_TO_30.
5. Ageing boundary: exact 30 days overdue -> 1_TO_30.
6. Ageing boundary: exact 31 days overdue -> 31_TO_60.
7. Ageing boundary: exact 60 days overdue -> 31_TO_60.
8. Ageing boundary: exact 61 days overdue -> 61_TO_90.
9. Ageing boundary: exact 90 days overdue -> 61_TO_90.
10. Ageing boundary: exact 91 days overdue -> OVER_90.
11. Ageing boundary: 180+ days overdue -> OVER_90.
12. Custom credit days calculation: invoice dated 2026-01-01 with 15 credit days -> due date 2026-01-16.
13. Custom credit days overdue calculation: as-of 2026-01-20 -> 4 days overdue -> 1_TO_30.
14. Customer-wise AR aggregation across multiple invoices for the same customer.
15. Customer-wise AR with multiple customers having different balances.
16. Partial payment allocation reduces invoice outstanding and updates bucket amounts accordingly.
17. Full payment allocation completely clears invoice from outstanding and ageing.
18. Historical as-of date: invoice issued after as_of_date is excluded from AR ageing.
19. Historical as-of date: payment made after as_of_date is NOT applied as of as_of_date.
20. Historical as-of date: payment made before as_of_date IS applied.
21. Receipt reversal after as_of_date: was still active on as_of_date, so invoice was paid as of cutoff.
22. Receipt reversal before as_of_date: was already reversed, so invoice is outstanding as of cutoff.
23. Advance payment (unallocated receipt) reflection in customer total paid / advance and net receivables.
24. Multiple receipts allocated to single invoice sequentially.
25. Overdue receivables filter: only returns invoices with days_overdue > 0, excludes current.
26. Customer statement report: chronologically orders debit invoices and credit receipts with running balance.
27. Customer statement date range filtering (start_date, end_date) with correct opening balance.
28. Multi-branch isolation: branch filtering only includes invoices for specified branch.
29. Multi-company isolation: company A invoices and receipts do not bleed into company B.
30. General Ledger Reconciliation: matches sum of Sundry Debtors ledger accounts against net subledger AR.
"""

import uuid
from decimal import Decimal
from pathlib import Path
import pytest
from sqlalchemy import select, and_, func
from alembic.config import Config
from alembic import command

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Company,
    Branch,
    User,
    Account,
    AccountGroup,
    AccountGroupMapping,
    SaleInvoice,
    SaleInvoiceItem,
    CustomerReceipt,
    ReceiptAllocation,
    JournalEntry,
    JournalEntryLine,
    AuditLog,
    utc_now,
)
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_product_service import TraditionalProductService
from services.traditional_ar_ageing_service import TraditionalARAgeingService


@pytest.fixture
def ageing_env(tmp_path):
    """Provides an isolated, fully migrated Traditional SQLite database for AR Ageing tests."""
    db_file = tmp_path / "test_phase_2f2c4_5_ar_ageing.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    trad_mgr = TraditionalDatabaseManager(database_url=db_url)
    company_service = TraditionalCompanyService(db_manager=trad_mgr)
    accounting_service = TraditionalAccountingService(db_manager=trad_mgr)
    payment_service = TraditionalPaymentService(db_manager=trad_mgr, accounting_service=accounting_service)
    product_service = TraditionalProductService(db_manager=trad_mgr)
    ar_ageing_service = TraditionalARAgeingService(
        db_manager=trad_mgr,
        accounting_service=accounting_service,
        payment_service=payment_service,
    )

    # Initial setup for Company 1
    setup_info = company_service.initial_setup({
        "name": "Ageing Corp",
        "code": "AGE_CO",
        "finYear": "2026-2027",
        "taxNo": "33AAACA3333A1Z3",
        "state": "Tamilnadu",
        "adminUsername": "ADMIN",
        "adminPassword": "SecurePassword123!",
    })
    cid1 = setup_info["companyId"]
    bid1 = setup_info["branchId"]
    uid1 = setup_info["adminUserId"]

    accounting_service.ensure_standard_accounts(cid1)

    # Setup Company 2 directly in DB for cross-company isolation
    cid2 = str(uuid.uuid4())
    bid2 = str(uuid.uuid4())
    with trad_mgr.session_scope() as sess:
        comp2 = Company(id=cid2, name="Foreign Corp 2", code="FOREIGN_CO2", fin_year="2026-2027")
        branch2 = Branch(id=bid2, company_id=cid2, code="BR01", name="Foreign Branch 2")
        sess.add_all([comp2, branch2])

    accounting_service.ensure_standard_accounts(cid2)

    with trad_mgr.session_scope() as sess:
        cash1 = sess.scalar(select(Account).where(and_(Account.company_id == cid1, Account.code == "CASH")))
        cash2 = sess.scalar(select(Account).where(and_(Account.company_id == cid2, Account.code == "CASH")))

        # Customer A (Company 1)
        cust_a = Account(
            id=str(uuid.uuid4()),
            company_id=cid1,
            code="CUST_A",
            name="Alpha Customer",
            account_type="Debtor",
            is_active=True,
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        # Customer B (Company 1)
        cust_b = Account(
            id=str(uuid.uuid4()),
            company_id=cid1,
            code="CUST_B",
            name="Beta Customer",
            account_type="Debtor",
            is_active=True,
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        # Customer C (Company 2)
        cust_c = Account(
            id=str(uuid.uuid4()),
            company_id=cid2,
            code="CUST_C",
            name="Gamma Foreign Customer",
            account_type="Debtor",
            is_active=True,
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        sess.add_all([cust_a, cust_b, cust_c])
        sess.flush()

        debtors_grp1 = sess.scalar(select(AccountGroup).where(and_(AccountGroup.company_id == cid1, AccountGroup.name == "Sundry Debtors")))
        if debtors_grp1:
            sess.add_all([
                AccountGroupMapping(id=str(uuid.uuid4()), company_id=cid1, account_id=cust_a.id, group_id=debtors_grp1.id, account_nature="ASSET"),
                AccountGroupMapping(id=str(uuid.uuid4()), company_id=cid1, account_id=cust_b.id, group_id=debtors_grp1.id, account_nature="ASSET"),
            ])

        debtors_grp2 = sess.scalar(select(AccountGroup).where(and_(AccountGroup.company_id == cid2, AccountGroup.name == "Sundry Debtors")))
        if debtors_grp2:
            sess.add(AccountGroupMapping(id=str(uuid.uuid4()), company_id=cid2, account_id=cust_c.id, group_id=debtors_grp2.id, account_nature="ASSET"))

        cash1_id = cash1.id
        cash2_id = cash2.id
        cust_a_id = cust_a.id
        cust_b_id = cust_b.id
        cust_c_id = cust_c.id

    return {
        "trad_mgr": trad_mgr,
        "company_service": company_service,
        "accounting_service": accounting_service,
        "payment_service": payment_service,
        "product_service": product_service,
        "ar_ageing_service": ar_ageing_service,
        "cid1": cid1,
        "bid1": bid1,
        "uid1": uid1,
        "cid2": cid2,
        "bid2": bid2,
        "cash1_id": cash1_id,
        "cash2_id": cash2_id,
        "cust_a_id": cust_a_id,
        "cust_b_id": cust_b_id,
        "cust_c_id": cust_c_id,
    }


_inv_seq = 0
def _create_sale_inv(env, company_id, branch_id, customer_id, vch_date, total_amt, inv_no=None, post_gl=True):
    """Helper to create a traditional sales invoice with relational persistence and GL."""
    global _inv_seq
    _inv_seq += 1
    acc = env["accounting_service"]
    with env["trad_mgr"].session_scope() as sess:
        inv_id = str(uuid.uuid4())
        number = inv_no or f"INV-{_inv_seq:04d}"
        inv = SaleInvoice(
            id=inv_id,
            voucher_id=str(uuid.uuid4()),
            company_id=company_id,
            branch_id=branch_id,
            financial_year="2026-2027",
            series="Main",
            sequence_number=_inv_seq,
            voucher_number=number,
            vch_date=vch_date,
            party_name="Alpha Customer",
            account_id=customer_id,
            sale_type="TAX_INVOICE",
            payment_method="CREDIT",
            subtotal=Decimal(str(total_amt)),
            taxable_amount=Decimal(str(total_amt)),
            grand_total=Decimal(str(total_amt)),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        item = SaleInvoiceItem(
            id=str(uuid.uuid4()),
            invoice_id=inv_id,
            item_name="Widget",
            quantity=Decimal("1.0"),
            rate=Decimal(str(total_amt)),
            taxable_amount=Decimal(str(total_amt)),
            line_total=Decimal(str(total_amt)),
            created_at=utc_now(),
        )
        sess.add_all([inv, item])
        sess.flush()

        if post_gl:
            sales_acc = sess.scalar(select(Account).where(and_(Account.company_id == company_id, Account.code == "SALES")))
            sales_acc_id = sales_acc.id if sales_acc else customer_id
            acc.post_journal_entry(
                company_id=company_id,
                branch_id=branch_id,
                voucher_type="Sales Invoice",
                voucher_date=vch_date,
                voucher_number=number,
                narration=f"Sales Invoice {number}",
                lines=[
                    {"account_id": customer_id, "debit": Decimal(str(total_amt)), "credit": Decimal("0.00")},
                    {"account_id": sales_acc_id, "debit": Decimal("0.00"), "credit": Decimal(str(total_amt))},
                ],
                session=sess,
            )
        return inv_id, number


# ==============================================================================
# 30 Dedicated Tests
# ==============================================================================

def test_01_ar_summary_empty_state(ageing_env):
    """1. AR summary calculation with no invoices (empty state) -> zeros."""
    svc = ageing_env["ar_ageing_service"]
    res = svc.get_ar_summary(company_id=ageing_env["cid1"], as_of_date="2026-04-30")
    assert res["total_receivables"] == "0.00"
    assert res["current"] == "0.00"
    assert res["days_1_to_30"] == "0.00"
    assert res["days_31_to_60"] == "0.00"
    assert res["days_61_to_90"] == "0.00"
    assert res["over_90_days"] == "0.00"
    assert res["total_overdue"] == "0.00"
    assert res["total_invoices_count"] == 0
    assert res["overdue_invoices_count"] == 0


def test_02_ar_summary_current_invoices(ageing_env):
    """2. Standard AR summary with current invoices (ageing <= 0 days)."""
    svc = ageing_env["ar_ageing_service"]
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-30", "1500.00")
    res = svc.get_ar_summary(company_id=ageing_env["cid1"], as_of_date="2026-04-30")
    assert res["total_receivables"] == "1500.00"
    assert res["current"] == "1500.00"
    assert res["days_1_to_30"] == "0.00"
    assert res["total_overdue"] == "0.00"
    assert res["total_invoices_count"] == 1
    assert res["overdue_invoices_count"] == 0


def test_03_boundary_exact_0_days_current(ageing_env):
    """3. Ageing boundary: exact 0 days (due date == as_of_date) -> CURRENT."""
    svc = ageing_env["ar_ageing_service"]
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-15", "1000.00")
    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-15", credit_days=0)
    assert len(res["invoices"]) == 1
    inv = res["invoices"][0]
    assert inv["days_overdue"] == 0
    assert inv["bucket"] == "CURRENT"


def test_04_boundary_exact_1_day_overdue(ageing_env):
    """4. Ageing boundary: exact 1 day overdue -> 1_TO_30."""
    svc = ageing_env["ar_ageing_service"]
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-14", "1000.00")
    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-15", credit_days=0)
    inv = res["invoices"][0]
    assert inv["days_overdue"] == 1
    assert inv["bucket"] == "1_TO_30"


def test_05_boundary_exact_30_days_overdue(ageing_env):
    """5. Ageing boundary: exact 30 days overdue -> 1_TO_30."""
    svc = ageing_env["ar_ageing_service"]
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-03-16", "1000.00")
    # 2026-03-16 to 2026-04-15 is exactly 30 days (15 in Mar + 15 in Apr)
    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-15", credit_days=0)
    inv = res["invoices"][0]
    assert inv["days_overdue"] == 30
    assert inv["bucket"] == "1_TO_30"


def test_06_boundary_exact_31_days_overdue(ageing_env):
    """6. Ageing boundary: exact 31 days overdue -> 31_TO_60."""
    svc = ageing_env["ar_ageing_service"]
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-03-15", "1000.00")
    # 2026-03-15 to 2026-04-15 is 31 days
    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-15", credit_days=0)
    inv = res["invoices"][0]
    assert inv["days_overdue"] == 31
    assert inv["bucket"] == "31_TO_60"


def test_07_boundary_exact_60_days_overdue(ageing_env):
    """7. Ageing boundary: exact 60 days overdue -> 31_TO_60."""
    svc = ageing_env["ar_ageing_service"]
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-02-14", "1000.00")
    # 2026-02-14 to 2026-04-15: Feb has 28 days (14 left) + Mar 31 + Apr 15 = 60 days
    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-15", credit_days=0)
    inv = res["invoices"][0]
    assert inv["days_overdue"] == 60
    assert inv["bucket"] == "31_TO_60"


def test_08_boundary_exact_61_days_overdue(ageing_env):
    """8. Ageing boundary: exact 61 days overdue -> 61_TO_90."""
    svc = ageing_env["ar_ageing_service"]
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-02-13", "1000.00")
    # 15 left in Feb + 31 in Mar + 15 in Apr = 61 days
    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-15", credit_days=0)
    inv = res["invoices"][0]
    assert inv["days_overdue"] == 61
    assert inv["bucket"] == "61_TO_90"


def test_09_boundary_exact_90_days_overdue(ageing_env):
    """9. Ageing boundary: exact 90 days overdue -> 61_TO_90."""
    svc = ageing_env["ar_ageing_service"]
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-01-15", "1000.00")
    # Jan 15 to Apr 15: 16 (Jan) + 28 (Feb) + 31 (Mar) + 15 (Apr) = 90 days
    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-15", credit_days=0)
    inv = res["invoices"][0]
    assert inv["days_overdue"] == 90
    assert inv["bucket"] == "61_TO_90"


def test_10_boundary_exact_91_days_overdue(ageing_env):
    """10. Ageing boundary: exact 91 days overdue -> OVER_90."""
    svc = ageing_env["ar_ageing_service"]
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-01-14", "1000.00")
    # 17 (Jan) + 28 (Feb) + 31 (Mar) + 15 (Apr) = 91 days
    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-15", credit_days=0)
    inv = res["invoices"][0]
    assert inv["days_overdue"] == 91
    assert inv["bucket"] == "OVER_90"


def test_11_boundary_180_plus_days_overdue(ageing_env):
    """11. Ageing boundary: 180+ days overdue -> OVER_90."""
    svc = ageing_env["ar_ageing_service"]
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2025-10-01", "2500.00")
    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-15", credit_days=0)
    inv = res["invoices"][0]
    assert inv["days_overdue"] > 180
    assert inv["bucket"] == "OVER_90"


def test_12_custom_credit_days_due_date_calculation(ageing_env):
    """12. Custom credit days calculation: invoice dated 2026-01-01 with 15 credit days -> due date 2026-01-16."""
    svc = ageing_env["ar_ageing_service"]
    due = svc.calculate_due_date("2026-01-01", credit_days=15)
    assert due == "2026-01-16"


def test_13_custom_credit_days_overdue_shift(ageing_env):
    """13. Custom credit days overdue calculation: as-of 2026-01-20 -> 4 days overdue -> 1_TO_30."""
    svc = ageing_env["ar_ageing_service"]
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-01-01", "1000.00")
    # With 15 credit days, due date is 2026-01-16. As of 2026-01-20, overdue is 4 days
    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-01-20", credit_days=15)
    inv = res["invoices"][0]
    assert inv["due_date"] == "2026-01-16"
    assert inv["days_overdue"] == 4
    assert inv["bucket"] == "1_TO_30"


def test_14_customer_wise_ar_multiple_invoices_aggregation(ageing_env):
    """14. Customer-wise AR aggregation across multiple invoices for the same customer."""
    svc = ageing_env["ar_ageing_service"]
    # 1 Current invoice (2026-04-25) and 1 Overdue invoice (2026-03-01)
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-25", "1200.00")
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-03-01", "800.00")

    res = svc.get_customer_wise_ar(company_id=ageing_env["cid1"], as_of_date="2026-04-25", credit_days=0)
    assert len(res["customers"]) == 1
    cust = res["customers"][0]
    assert cust["customer_id"] == ageing_env["cust_a_id"]
    assert cust["total_billed"] == "2000.00"
    assert cust["total_paid"] == "0.00"
    assert cust["net_receivable"] == "2000.00"
    assert cust["current"] == "1200.00"
    assert cust["days_31_to_60"] == "800.00"
    assert cust["total_overdue"] == "800.00"


def test_15_customer_wise_ar_multi_customer_isolation(ageing_env):
    """15. Customer-wise AR with multiple customers having different balances."""
    svc = ageing_env["ar_ageing_service"]
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-20", "3000.00")
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_b_id"], "2026-04-20", "5000.00")

    res = svc.get_customer_wise_ar(company_id=ageing_env["cid1"], as_of_date="2026-04-25")
    assert len(res["customers"]) == 2
    by_id = {c["customer_id"]: c for c in res["customers"]}
    assert by_id[ageing_env["cust_a_id"]]["net_receivable"] == "3000.00"
    assert by_id[ageing_env["cust_b_id"]]["net_receivable"] == "5000.00"


def test_16_partial_payment_reduces_ageing_bucket(ageing_env):
    """16. Partial payment allocation reduces invoice outstanding and updates bucket amounts accordingly."""
    svc = ageing_env["ar_ageing_service"]
    pmt = ageing_env["payment_service"]
    inv_id, _ = _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-01", "2000.00")

    # Pay 600.00 partially
    rct_res = pmt.create_customer_receipt(**{
        "company_id": ageing_env["cid1"],
        "branch_id": ageing_env["bid1"],
        "user_id": ageing_env["uid1"],
        "receipt_date": "2026-04-10",
        "customer_account_id": ageing_env["cust_a_id"],
        "deposit_account_id": ageing_env["cash1_id"],
        "total_amount": Decimal("600.00"),
        "allocations": [{"invoice_id": inv_id, "allocated_amount": Decimal("600.00")}],
    })
    assert rct_res["status"] == "POSTED"

    # Overdue on 2026-04-20 is 19 days -> 1_TO_30
    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-20", credit_days=0)
    assert len(res["invoices"]) == 1
    inv = res["invoices"][0]
    assert inv["total_amount"] == "2000.00"
    assert inv["settled_amount"] == "600.00"
    assert inv["outstanding_amount"] == "1400.00"
    assert inv["bucket"] == "1_TO_30"

    summary = svc.get_ar_summary(company_id=ageing_env["cid1"], as_of_date="2026-04-20")
    assert summary["days_1_to_30"] == "1400.00"
    assert summary["total_receivables"] == "1400.00"


def test_17_full_payment_clears_from_ageing(ageing_env):
    """17. Full payment allocation completely clears invoice from outstanding and ageing."""
    svc = ageing_env["ar_ageing_service"]
    pmt = ageing_env["payment_service"]
    inv_id, _ = _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-01", "1500.00")

    # Pay full 1500.00
    pmt.create_customer_receipt(**{
        "company_id": ageing_env["cid1"],
        "branch_id": ageing_env["bid1"],
        "user_id": ageing_env["uid1"],
        "receipt_date": "2026-04-10",
        "customer_account_id": ageing_env["cust_a_id"],
        "deposit_account_id": ageing_env["cash1_id"],
        "total_amount": Decimal("1500.00"),
        "allocations": [{"invoice_id": inv_id, "allocated_amount": Decimal("1500.00")}],
    })

    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-20")
    assert len(res["invoices"]) == 0

    summary = svc.get_ar_summary(company_id=ageing_env["cid1"], as_of_date="2026-04-20")
    assert summary["total_receivables"] == "0.00"


def test_18_historical_as_of_date_future_invoice_excluded(ageing_env):
    """18. Historical as-of date: invoice issued after as_of_date is excluded from AR ageing."""
    svc = ageing_env["ar_ageing_service"]
    # Issued on 2026-05-10
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-05-10", "4000.00")

    # As of 2026-04-30, invoice did not exist
    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-30")
    assert len(res["invoices"]) == 0

    summary = svc.get_ar_summary(company_id=ageing_env["cid1"], as_of_date="2026-04-30")
    assert summary["total_receivables"] == "0.00"


def test_19_historical_as_of_date_future_payment_ignored(ageing_env):
    """19. Historical as-of date: payment made after as_of_date is NOT applied as of as_of_date."""
    svc = ageing_env["ar_ageing_service"]
    pmt = ageing_env["payment_service"]
    inv_id, _ = _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-01", "2000.00")

    # Paid on 2026-05-05
    pmt.create_customer_receipt(**{
        "company_id": ageing_env["cid1"],
        "branch_id": ageing_env["bid1"],
        "user_id": ageing_env["uid1"],
        "receipt_date": "2026-05-05",
        "customer_account_id": ageing_env["cust_a_id"],
        "deposit_account_id": ageing_env["cash1_id"],
        "total_amount": Decimal("2000.00"),
        "allocations": [{"invoice_id": inv_id, "allocated_amount": Decimal("2000.00")}],
    })

    # As of 2026-04-30, payment has not happened yet -> invoice remains fully outstanding
    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-30")
    assert len(res["invoices"]) == 1
    assert res["invoices"][0]["outstanding_amount"] == "2000.00"
    assert res["invoices"][0]["settled_amount"] == "0.00"

    # As of 2026-05-10, payment HAS happened -> invoice cleared
    res_may = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-05-10")
    assert len(res_may["invoices"]) == 0


def test_20_historical_as_of_date_past_payment_applied(ageing_env):
    """20. Historical as-of date: payment made before as_of_date IS applied."""
    svc = ageing_env["ar_ageing_service"]
    pmt = ageing_env["payment_service"]
    inv_id, _ = _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-01", "3000.00")

    # Paid on 2026-04-10
    pmt.create_customer_receipt(**{
        "company_id": ageing_env["cid1"],
        "branch_id": ageing_env["bid1"],
        "user_id": ageing_env["uid1"],
        "receipt_date": "2026-04-10",
        "customer_account_id": ageing_env["cust_a_id"],
        "deposit_account_id": ageing_env["cash1_id"],
        "total_amount": Decimal("1000.00"),
        "allocations": [{"invoice_id": inv_id, "allocated_amount": Decimal("1000.00")}],
    })

    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-15")
    assert res["invoices"][0]["outstanding_amount"] == "2000.00"


def test_21_receipt_reversal_after_as_of_date_active_at_cutoff(ageing_env):
    """21. Receipt reversal after as_of_date: was still active on as_of_date, so invoice was paid as of cutoff."""
    svc = ageing_env["ar_ageing_service"]
    pmt = ageing_env["payment_service"]
    inv_id, _ = _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-01", "1000.00")

    rct_res = pmt.create_customer_receipt(**{
        "company_id": ageing_env["cid1"],
        "branch_id": ageing_env["bid1"],
        "user_id": ageing_env["uid1"],
        "receipt_date": "2026-04-05",
        "customer_account_id": ageing_env["cust_a_id"],
        "deposit_account_id": ageing_env["cash1_id"],
        "total_amount": Decimal("1000.00"),
        "allocations": [{"invoice_id": inv_id, "allocated_amount": Decimal("1000.00")}],
    })
    rct_id = rct_res["id"]

    # Reverse on 2026-04-20
    pmt.reverse_customer_receipt(
        company_id=ageing_env["cid1"],
        receipt_id=rct_id,
        user_id=ageing_env["uid1"],
        reversal_reason="Cheque bounced later",
        reversal_date="2026-04-20",
    )

    # As of 2026-04-10, receipt was ACTIVE -> invoice cleared
    res_cutoff = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-10")
    assert len(res_cutoff["invoices"]) == 0

    # As of 2026-04-25, receipt was REVERSED -> invoice is back to outstanding
    res_after = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-25")
    assert len(res_after["invoices"]) == 1
    assert res_after["invoices"][0]["outstanding_amount"] == "1000.00"


def test_22_receipt_reversal_before_as_of_date_restores_outstanding(ageing_env):
    """22. Receipt reversal before as_of_date: was already reversed, so invoice is outstanding as of cutoff."""
    svc = ageing_env["ar_ageing_service"]
    pmt = ageing_env["payment_service"]
    inv_id, _ = _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-01", "800.00")

    rct_res = pmt.create_customer_receipt(**{
        "company_id": ageing_env["cid1"],
        "branch_id": ageing_env["bid1"],
        "user_id": ageing_env["uid1"],
        "receipt_date": "2026-04-05",
        "customer_account_id": ageing_env["cust_a_id"],
        "deposit_account_id": ageing_env["cash1_id"],
        "total_amount": Decimal("800.00"),
        "allocations": [{"invoice_id": inv_id, "allocated_amount": Decimal("800.00")}],
    })
    pmt.reverse_customer_receipt(
        company_id=ageing_env["cid1"],
        receipt_id=rct_res["id"],
        user_id=ageing_env["uid1"],
        reversal_reason="Cancelled",
        reversal_date="2026-04-08",
    )

    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-15")
    assert len(res["invoices"]) == 1
    assert res["invoices"][0]["outstanding_amount"] == "800.00"


def test_23_unallocated_advance_reflects_in_customer_ar(ageing_env):
    """23. Advance payment (unallocated receipt) reflection in customer total paid / advance and net receivables."""
    svc = ageing_env["ar_ageing_service"]
    pmt = ageing_env["payment_service"]
    # Customer A has invoice for 1000.00
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-01", "1000.00")

    # Customer A pays 1500.00 advance (0 allocated)
    pmt.create_customer_receipt(**{
        "company_id": ageing_env["cid1"],
        "branch_id": ageing_env["bid1"],
        "user_id": ageing_env["uid1"],
        "receipt_date": "2026-04-05",
        "customer_account_id": ageing_env["cust_a_id"],
        "deposit_account_id": ageing_env["cash1_id"],
        "total_amount": Decimal("1500.00"),
        "allocations": [],
    })

    cust_ar = svc.get_customer_wise_ar(company_id=ageing_env["cid1"], as_of_date="2026-04-15")
    cust = cust_ar["customers"][0]
    assert cust["total_billed"] == "1000.00"
    assert cust["unallocated_advance"] == "1500.00"
    # Net balance is 1000 - 1500 = -500.00 (Credit)
    assert cust["net_receivable"] == "-500.00"
    assert cust["balance_type"] == "Cr"


def test_24_sequential_multiple_receipts_allocation(ageing_env):
    """24. Multiple receipts allocated to single invoice sequentially."""
    svc = ageing_env["ar_ageing_service"]
    pmt = ageing_env["payment_service"]
    inv_id, _ = _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-01", "3000.00")

    pmt.create_customer_receipt(**{
        "company_id": ageing_env["cid1"],
        "branch_id": ageing_env["bid1"],
        "user_id": ageing_env["uid1"],
        "receipt_date": "2026-04-05",
        "customer_account_id": ageing_env["cust_a_id"],
        "deposit_account_id": ageing_env["cash1_id"],
        "total_amount": Decimal("1000.00"),
        "allocations": [{"invoice_id": inv_id, "allocated_amount": Decimal("1000.00")}],
    })
    pmt.create_customer_receipt(**{
        "company_id": ageing_env["cid1"],
        "branch_id": ageing_env["bid1"],
        "user_id": ageing_env["uid1"],
        "receipt_date": "2026-04-10",
        "customer_account_id": ageing_env["cust_a_id"],
        "deposit_account_id": ageing_env["cash1_id"],
        "total_amount": Decimal("1500.00"),
        "allocations": [{"invoice_id": inv_id, "allocated_amount": Decimal("1500.00")}],
    })

    res = svc.get_invoice_wise_ageing(company_id=ageing_env["cid1"], as_of_date="2026-04-15")
    inv = res["invoices"][0]
    assert inv["settled_amount"] == "2500.00"
    assert inv["outstanding_amount"] == "500.00"


def test_25_overdue_receivables_excludes_current_invoices(ageing_env):
    """25. Overdue receivables filter: only returns invoices with days_overdue > 0, excludes current."""
    svc = ageing_env["ar_ageing_service"]
    # Current invoice (date 2026-04-20)
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-20", "1000.00")
    # Overdue invoice (date 2026-04-01, 14 days overdue as of 2026-04-15)
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-01", "2000.00")

    overdue_res = svc.get_overdue_receivables(company_id=ageing_env["cid1"], as_of_date="2026-04-15", credit_days=0)
    assert len(overdue_res["invoices"]) == 1
    assert overdue_res["invoices"][0]["total_amount"] == "2000.00"
    assert overdue_res["total_overdue_amount"] == "2000.00"


def test_26_customer_statement_chronological_running_balance(ageing_env):
    """26. Customer statement report: chronologically orders debit invoices and credit receipts with running balance."""
    svc = ageing_env["ar_ageing_service"]
    pmt = ageing_env["payment_service"]

    # Inv 1 on 2026-04-01 for 1000.00
    inv1_id, inv1_no = _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-01", "1000.00")
    # Receipt 1 on 2026-04-05 for 400.00
    pmt.create_customer_receipt(**{
        "company_id": ageing_env["cid1"],
        "branch_id": ageing_env["bid1"],
        "user_id": ageing_env["uid1"],
        "receipt_date": "2026-04-05",
        "customer_account_id": ageing_env["cust_a_id"],
        "deposit_account_id": ageing_env["cash1_id"],
        "total_amount": Decimal("400.00"),
        "allocations": [{"invoice_id": inv1_id, "allocated_amount": Decimal("400.00")}],
    })
    # Inv 2 on 2026-04-10 for 500.00
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-10", "500.00")

    stmt = svc.get_customer_statement(
        company_id=ageing_env["cid1"],
        customer_id=ageing_env["cust_a_id"],
        start_date="2026-04-01",
        end_date="2026-04-30",
    )
    assert stmt["opening_balance"] == "0.00"
    assert len(stmt["transactions"]) == 3
    t1, t2, t3 = stmt["transactions"]
    assert t1["debit"] == "1000.00" and t1["running_balance"] == "1000.00"
    assert t2["credit"] == "400.00" and t2["running_balance"] == "600.00"
    assert t3["debit"] == "500.00" and t3["running_balance"] == "1100.00"
    assert stmt["closing_balance"] == "1100.00"


def test_27_customer_statement_date_range_filtering(ageing_env):
    """27. Customer statement date range filtering (start_date, end_date) with correct opening balance."""
    svc = ageing_env["ar_ageing_service"]
    pmt = ageing_env["payment_service"]

    # Inv 1 on 2026-03-15 for 2000.00 (prior to start_date 2026-04-01)
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-03-15", "2000.00")
    # Receipt 1 on 2026-03-25 for 500.00 (prior to start_date)
    pmt.create_customer_receipt(**{
        "company_id": ageing_env["cid1"],
        "branch_id": ageing_env["bid1"],
        "user_id": ageing_env["uid1"],
        "receipt_date": "2026-03-25",
        "customer_account_id": ageing_env["cust_a_id"],
        "deposit_account_id": ageing_env["cash1_id"],
        "total_amount": Decimal("500.00"),
        "allocations": [],
    })
    # Inv 2 on 2026-04-10 for 1000.00 (inside window)
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-10", "1000.00")

    stmt = svc.get_customer_statement(
        company_id=ageing_env["cid1"],
        customer_id=ageing_env["cust_a_id"],
        start_date="2026-04-01",
        end_date="2026-04-30",
    )
    # Prior Dr 2000 - Cr 500 = 1500 opening balance
    assert stmt["opening_balance"] == "1500.00"
    assert len(stmt["transactions"]) == 1
    assert stmt["transactions"][0]["debit"] == "1000.00"
    assert stmt["closing_balance"] == "2500.00"


def test_28_multi_branch_isolation(ageing_env):
    """28. Multi-branch isolation: branch filtering only includes invoices for specified branch."""
    svc = ageing_env["ar_ageing_service"]
    # Branch 1 invoice
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-10", "1000.00")

    res_b1 = svc.get_ar_summary(company_id=ageing_env["cid1"], branch_id=ageing_env["bid1"], as_of_date="2026-04-15")
    assert res_b1["total_receivables"] == "1000.00"

    # Querying with a non-matching branch id returns 0.00
    other_branch_id = str(uuid.uuid4())
    res_b_other = svc.get_ar_summary(company_id=ageing_env["cid1"], branch_id=other_branch_id, as_of_date="2026-04-15")
    assert res_b_other["total_receivables"] == "0.00"
    assert res_b_other["total_invoices_count"] == 0


def test_29_multi_company_isolation(ageing_env):
    """29. Multi-company isolation: company A invoices and receipts do not bleed into company B."""
    svc = ageing_env["ar_ageing_service"]
    _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-10", "5000.00")
    _create_sale_inv(ageing_env, ageing_env["cid2"], ageing_env["bid2"], ageing_env["cust_c_id"], "2026-04-10", "7500.00")

    res_c1 = svc.get_ar_summary(company_id=ageing_env["cid1"], as_of_date="2026-04-15")
    assert res_c1["total_receivables"] == "5000.00"

    res_c2 = svc.get_ar_summary(company_id=ageing_env["cid2"], as_of_date="2026-04-15")
    assert res_c2["total_receivables"] == "7500.00"


def test_30_gl_reconciliation_parity_and_anomalies(ageing_env):
    """30. General Ledger Reconciliation: matches sum of Sundry Debtors ledger accounts against net subledger AR."""
    svc = ageing_env["ar_ageing_service"]
    pmt = ageing_env["payment_service"]

    # Create Invoice with GL posting (Debtor Dr 2000, Sales Cr 2000)
    inv_id, _ = _create_sale_inv(ageing_env, ageing_env["cid1"], ageing_env["bid1"], ageing_env["cust_a_id"], "2026-04-10", "2000.00", post_gl=True)

    # Receipt with GL posting (Cash Dr 800, Debtor Cr 800)
    pmt.create_customer_receipt(**{
        "company_id": ageing_env["cid1"],
        "branch_id": ageing_env["bid1"],
        "user_id": ageing_env["uid1"],
        "receipt_date": "2026-04-12",
        "customer_account_id": ageing_env["cust_a_id"],
        "deposit_account_id": ageing_env["cash1_id"],
        "total_amount": Decimal("800.00"),
        "allocations": [{"invoice_id": inv_id, "allocated_amount": Decimal("800.00")}],
    })

    # GL Debtor balance = 2000 Dr - 800 Cr = 1200 Dr
    # Subledger Net AR = 2000 - 800 = 1200
    recon = svc.reconcile_ar_ageing_with_gl(company_id=ageing_env["cid1"], as_of_date="2026-04-15")
    assert recon["status"] in ("MATCHED", "BALANCED")
    assert recon["difference"] == "0.00"
    assert recon["gl_sundry_debtors_balance"] == "1200.00"
    assert recon["subledger_net_receivables"] == "1200.00"
    assert len(recon["anomalies"]) == 0
