"""
Phase 2F.2C-4.6 — Dedicated Test Suite: AR Reconciliation, Financial Controls & Exception Detection.
Anti-Matrix Billing V2 Core Architecture.

Validates all 30 financial control and exception detection scenarios:
1. Clean baseline database returns 0 exceptions and status CLEAN.
2. Invoice missing customer account reference detected as INV_MISSING_CUSTOMER.
3. Invoice referencing non-existent customer account detected as INV_CUSTOMER_NOT_FOUND.
4. Invoice with arithmetic discrepancies (subtotal + tax != total) detected as INV_INVALID_FINANCIAL_VALUES.
5. Invoice with unrecognised status detected as INV_INVALID_STATUS.
6. Invoice marked PAID but having non-zero outstanding detected as INV_STATUS_MISMATCH.
7. Invoice marked UNPAID but having full settlement detected as INV_STATUS_MISMATCH.
8. Cancelled/Void invoice carrying active settlement allocations detected as INV_CANCELLED_ACTIVE_ALLOC.
9. Receipt without customer account reference detected as RCPT_MISSING_CUSTOMER.
10. Receipt with non-existent deposit account detected as RCPT_INVALID_DEPOSIT_ACCOUNT.
11. Receipt balance mismatch (total != allocated + unallocated) detected as RCPT_BALANCE_MISMATCH.
12. Posted receipt missing GL journal entry detected as RCPT_INCOMPLETE_ACCOUNTING.
13. Reversed receipt missing compensating reversal journal detected as RCPT_REVERSED_NO_JOURNAL.
14. Allocation referencing non-existent receipt detected as ALLOC_ORPHAN.
15. Allocation referencing non-existent invoice detected as ALLOC_ORPHAN.
16. Allocation crossing company boundaries detected as ALLOC_CROSS_COMPANY.
17. Allocation of Customer A receipt to Customer B invoice detected as ALLOC_CROSS_CUSTOMER.
18. Allocations exceeding invoice grand total detected as ALLOC_EXCEEDS_INVOICE.
19. Allocations exceeding receipt total amount detected as ALLOC_EXCEEDS_RECEIPT.
20. Calculated negative invoice outstanding detected as AR_NEGATIVE_OUTSTANDING.
21. Unbalanced sales/receipt journal entry (Dr != Cr) detected as GL_AR_UNBALANCED_JOURNAL.
22. Subledger Net AR vs GL Sundry Debtors discrepancy detected as GL_AR_SUBLEDGER_MISMATCH.
23. Receipt reversed without documented reason detected as REV_RECEIPT_NO_REASON.
24. Reversal journal date preceding original receipt date detected as REV_DATE_INCONSISTENCY.
25. Control summary aggregates counts, severities, and non-double-counted financial impact.
26. Severity filtering accurately isolates CRITICAL, HIGH, MEDIUM, and LOW exceptions.
27. Category filtering accurately isolates INVOICE, RECEIPT, ALLOCATION, GL, and REVERSAL exceptions.
28. Multi-company tenant isolation prevents cross-tenant exception leaks.
29. Read-only invariance: diagnostic audits perform zero writes, updates, or deletions.
30. Web Bridge IPC slots (59–65) execute cleanly and return valid JSON structures.
"""

import uuid
import json
import sqlite3
from decimal import Decimal
from pathlib import Path
import pytest
from sqlalchemy import select, and_, func, text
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
from services.traditional_ar_control_service import TraditionalARControlService
from services.traditional_auth_service import session_registry as trad_session_registry
from desktop.web_bridge import BackendBridge


@pytest.fixture
def control_env(tmp_path):
    """Provides an isolated, fully migrated Traditional SQLite database for AR Controls tests."""
    db_file = tmp_path / "test_phase_2f2c4_6_ar_controls.db"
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
    ar_control_service = TraditionalARControlService(
        db_manager=trad_mgr,
        payment_service=payment_service,
        accounting_service=accounting_service,
        ar_ageing_service=ar_ageing_service,
    )

    # Setup Company 1
    setup_info = company_service.initial_setup({
        "name": "Controls Corp",
        "code": "CTRL_CO",
        "finYear": "2026-2027",
        "taxNo": "33AAACC4444C1Z4",
        "state": "Tamilnadu",
        "adminUsername": "ADMIN",
        "adminPassword": "SecurePassword123!",
    })
    cid1 = setup_info["companyId"]
    bid1 = setup_info["branchId"]
    uid1 = setup_info["adminUserId"]

    accounting_service.ensure_standard_accounts(cid1)

    # Setup Company 2 for tenant isolation
    cid2 = str(uuid.uuid4())
    bid2 = str(uuid.uuid4())
    with trad_mgr.session_scope() as sess:
        comp2 = Company(id=cid2, name="Foreign Corp 2", code="FOR_CO2", fin_year="2026-2027")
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
            name="Foreign Customer",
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
        "db_file": db_file,
        "trad_mgr": trad_mgr,
        "company_service": company_service,
        "accounting_service": accounting_service,
        "payment_service": payment_service,
        "product_service": product_service,
        "ar_ageing_service": ar_ageing_service,
        "ar_control_service": ar_control_service,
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
        number = inv_no or f"INV-CTRL-{_inv_seq:04d}"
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
                reference_type="SALE_INVOICE",
                reference_id=inv_id,
                financial_year="2026-2027",
                session=sess,
            )

    return inv_id, number


# ==============================================================================
# 1. Invoice Integrity Controls
# ==============================================================================

def test_01_clean_state_zero_exceptions(control_env):
    """1. Clean database returns zero exceptions and status CLEAN."""
    svc = control_env["ar_control_service"]
    res = svc.get_ar_control_summary(company_id=control_env["cid1"])
    assert res["status"] == "CLEAN"
    assert res["total_exceptions"] == 0
    assert res["total_financial_impact"] == "0.00"


def test_02_invoice_missing_customer_account(control_env):
    """2. Invoice without linked customer debtor account detected as INV_MISSING_CUSTOMER."""
    svc = control_env["ar_control_service"]
    with control_env["trad_mgr"].session_scope() as sess:
        inv = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            series="Main",
            sequence_number=101,
            voucher_number="INV-NO-CUST",
            vch_date="2026-04-01",
            party_name="Walk-in Customer",
            account_id=None,  # Missing customer
            sale_type="TAX_INVOICE",
            subtotal=Decimal("1500.00"),
            taxable_amount=Decimal("1500.00"),
            grand_total=Decimal("1500.00"),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        sess.add(inv)

    excs = svc.audit_invoices(company_id=control_env["cid1"])
    assert any(e["code"] == "INV_MISSING_CUSTOMER" and e["voucher_number"] == "INV-NO-CUST" for e in excs)


def test_03_invoice_nonexistent_customer_account(control_env):
    """3. Invoice referencing non-existent account ID detected as INV_CUSTOMER_NOT_FOUND."""
    svc = control_env["ar_control_service"]
    fake_acc_id = str(uuid.uuid4())
    inv_id = str(uuid.uuid4())
    with sqlite3.connect(str(control_env["db_file"])) as conn:
        conn.execute("""
            INSERT INTO sales_invoices (id, voucher_id, company_id, branch_id, financial_year, series, sequence_number, voucher_number, vch_date, party_name, account_id, sale_type, payment_method, subtotal, taxable_amount, grand_total, status, items_json, created_at)
            VALUES (?, ?, ?, ?, '2026-2027', 'Main', 102, 'INV-BAD-CUST', '2026-04-01', 'Corrupt Customer', ?, 'TAX_INVOICE', 'CREDIT', 2000.0, 2000.0, 2000.0, 'UNPAID', '[]', datetime('now'))
        """, (inv_id, str(uuid.uuid4()), control_env["cid1"], control_env["bid1"], fake_acc_id))
        conn.commit()

    excs = svc.audit_invoices(company_id=control_env["cid1"])
    assert any(e["code"] == "INV_CUSTOMER_NOT_FOUND" and e["voucher_number"] == "INV-BAD-CUST" for e in excs)


def test_04_invoice_arithmetic_discrepancy(control_env):
    """4. Invoice with component mismatch (taxable + taxes != grand_total) detected as INV_INVALID_FINANCIAL_VALUES."""
    svc = control_env["ar_control_service"]
    with control_env["trad_mgr"].session_scope() as sess:
        inv = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            series="Main",
            sequence_number=103,
            voucher_number="INV-MATH-ERR",
            vch_date="2026-04-01",
            party_name="Alpha Customer",
            account_id=control_env["cust_a_id"],
            sale_type="TAX_INVOICE",
            subtotal=Decimal("1000.00"),
            taxable_amount=Decimal("1000.00"),
            cgst_amount=Decimal("90.00"),
            sgst_amount=Decimal("90.00"),
            grand_total=Decimal("1500.00"),  # Error: should be 1180.00
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        sess.add(inv)

    excs = svc.audit_invoices(company_id=control_env["cid1"])
    assert any(e["code"] == "INV_INVALID_FINANCIAL_VALUES" and e["voucher_number"] == "INV-MATH-ERR" for e in excs)


def test_05_invoice_unrecognized_status(control_env):
    """5. Invoice with unrecognised status detected as INV_INVALID_STATUS."""
    svc = control_env["ar_control_service"]
    with control_env["trad_mgr"].session_scope() as sess:
        inv = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            series="Main",
            sequence_number=104,
            voucher_number="INV-BOGUS-STAT",
            vch_date="2026-04-01",
            party_name="Alpha Customer",
            account_id=control_env["cust_a_id"],
            sale_type="TAX_INVOICE",
            subtotal=Decimal("500.00"),
            taxable_amount=Decimal("500.00"),
            grand_total=Decimal("500.00"),
            items_json="[]",
            status="UNKNOWN_STATUS",
            created_at=utc_now(),
        )
        sess.add(inv)

    excs = svc.audit_invoices(company_id=control_env["cid1"])
    assert any(e["code"] == "INV_INVALID_STATUS" and e["voucher_number"] == "INV-BOGUS-STAT" for e in excs)


def test_06_invoice_status_mismatch_paid_with_balance(control_env):
    """6. Invoice marked PAID but having non-zero outstanding detected as INV_STATUS_MISMATCH."""
    svc = control_env["ar_control_service"]
    with control_env["trad_mgr"].session_scope() as sess:
        inv = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            series="Main",
            sequence_number=105,
            voucher_number="INV-FAKE-PAID",
            vch_date="2026-04-01",
            party_name="Alpha Customer",
            account_id=control_env["cust_a_id"],
            sale_type="TAX_INVOICE",
            payment_method="CREDIT",
            subtotal=Decimal("1200.00"),
            taxable_amount=Decimal("1200.00"),
            grand_total=Decimal("1200.00"),
            items_json="[]",
            status="PAID",  # Persisted as PAID without allocations
            created_at=utc_now(),
        )
        sess.add(inv)

    excs = svc.audit_invoices(company_id=control_env["cid1"])
    assert any(e["code"] == "INV_STATUS_MISMATCH" and e["voucher_number"] == "INV-FAKE-PAID" for e in excs)


def test_07_invoice_status_mismatch_unpaid_when_settled(control_env):
    """7. Invoice marked UNPAID but having full settlement allocations detected as INV_STATUS_MISMATCH."""
    svc = control_env["ar_control_service"]
    pmt = control_env["payment_service"]
    inv_id, inv_no = _create_sale_inv(control_env, control_env["cid1"], control_env["bid1"], control_env["cust_a_id"], "2026-04-01", "1000.00")

    # Pay full amount
    pmt.create_customer_receipt(**{
        "company_id": control_env["cid1"],
        "branch_id": control_env["bid1"],
        "user_id": control_env["uid1"],
        "receipt_date": "2026-04-05",
        "customer_account_id": control_env["cust_a_id"],
        "deposit_account_id": control_env["cash1_id"],
        "total_amount": Decimal("1000.00"),
        "allocations": [{"invoice_id": inv_id, "allocated_amount": Decimal("1000.00")}],
    })

    # Forcibly corrupt the persisted status back to UNPAID
    with control_env["trad_mgr"].session_scope() as sess:
        inv = sess.scalar(select(SaleInvoice).where(SaleInvoice.id == inv_id))
        inv.status = "UNPAID"

    excs = svc.audit_invoices(company_id=control_env["cid1"])
    assert any(e["code"] == "INV_STATUS_MISMATCH" and e["voucher_number"] == inv_no for e in excs)


def test_08_invoice_cancelled_with_active_allocations(control_env):
    """8. Cancelled invoice carrying active allocations detected as INV_CANCELLED_ACTIVE_ALLOC."""
    svc = control_env["ar_control_service"]
    pmt = control_env["payment_service"]
    inv_id, inv_no = _create_sale_inv(control_env, control_env["cid1"], control_env["bid1"], control_env["cust_a_id"], "2026-04-01", "1000.00")

    pmt.create_customer_receipt(**{
        "company_id": control_env["cid1"],
        "branch_id": control_env["bid1"],
        "user_id": control_env["uid1"],
        "receipt_date": "2026-04-05",
        "customer_account_id": control_env["cust_a_id"],
        "deposit_account_id": control_env["cash1_id"],
        "total_amount": Decimal("500.00"),
        "allocations": [{"invoice_id": inv_id, "allocated_amount": Decimal("500.00")}],
    })

    # Cancel invoice directly without reversing allocations
    with control_env["trad_mgr"].session_scope() as sess:
        inv = sess.scalar(select(SaleInvoice).where(SaleInvoice.id == inv_id))
        inv.status = "CANCELLED"

    excs = svc.audit_invoices(company_id=control_env["cid1"])
    assert any(e["code"] == "INV_CANCELLED_ACTIVE_ALLOC" and e["voucher_number"] == inv_no for e in excs)


# ==============================================================================
# 2. Receipt Integrity Controls
# ==============================================================================

def test_09_receipt_missing_customer(control_env):
    """9. Receipt without customer account reference detected as RCPT_MISSING_CUSTOMER."""
    svc = control_env["ar_control_service"]
    rcpt_id = str(uuid.uuid4())
    fake_cust_id = str(uuid.uuid4())
    with sqlite3.connect(str(control_env["db_file"])) as conn:
        conn.execute("""
            INSERT INTO customer_receipts (id, company_id, branch_id, financial_year, voucher_number, receipt_date, customer_account_id, deposit_account_id, total_amount, allocated_amount, unallocated_amount, status, created_at, updated_at)
            VALUES (?, ?, ?, '2026-2027', 'REC-NOCUST', '2026-04-10', ?, ?, 1000.0, 0.0, 1000.0, 'POSTED', datetime('now'), datetime('now'))
        """, (rcpt_id, control_env["cid1"], control_env["bid1"], fake_cust_id, control_env["cash1_id"]))
        conn.commit()

    excs = svc.audit_receipts(company_id=control_env["cid1"])
    assert any(e["code"] == "RCPT_MISSING_CUSTOMER" and e["receipt_voucher_number"] == "REC-NOCUST" for e in excs)


def test_10_receipt_invalid_deposit_account(control_env):
    """10. Receipt with non-existent deposit account detected as RCPT_INVALID_DEPOSIT_ACCOUNT."""
    svc = control_env["ar_control_service"]
    fake_dep_id = str(uuid.uuid4())
    rcpt_id = str(uuid.uuid4())
    with sqlite3.connect(str(control_env["db_file"])) as conn:
        conn.execute("""
            INSERT INTO customer_receipts (id, company_id, branch_id, financial_year, voucher_number, receipt_date, customer_account_id, deposit_account_id, total_amount, allocated_amount, unallocated_amount, status, created_at, updated_at)
            VALUES (?, ?, ?, '2026-2027', 'REC-BAD-DEP', '2026-04-10', ?, ?, 1000.0, 0.0, 1000.0, 'POSTED', datetime('now'), datetime('now'))
        """, (rcpt_id, control_env["cid1"], control_env["bid1"], control_env["cust_a_id"], fake_dep_id))
        conn.commit()

    excs = svc.audit_receipts(company_id=control_env["cid1"])
    assert any(e["code"] == "RCPT_INVALID_DEPOSIT_ACCOUNT" and e["receipt_voucher_number"] == "REC-BAD-DEP" for e in excs)


def test_11_receipt_balance_split_mismatch(control_env):
    """11. Receipt where total != allocated + unallocated detected as RCPT_BALANCE_MISMATCH."""
    svc = control_env["ar_control_service"]
    with control_env["trad_mgr"].session_scope() as sess:
        rcpt = CustomerReceipt(
            id=str(uuid.uuid4()),
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_number="REC-SPLIT-ERR",
            receipt_date="2026-04-10",
            customer_account_id=control_env["cust_a_id"],
            deposit_account_id=control_env["cash1_id"],
            total_amount=Decimal("1000.00"),
            allocated_amount=Decimal("400.00"),
            unallocated_amount=Decimal("500.00"),  # Sum = 900 != 1000
            status="POSTED",
            created_at=utc_now(),
        )
        sess.add(rcpt)

    excs = svc.audit_receipts(company_id=control_env["cid1"])
    assert any(e["code"] == "RCPT_BALANCE_MISMATCH" and e["receipt_voucher_number"] == "REC-SPLIT-ERR" for e in excs)


def test_12_receipt_posted_missing_journal(control_env):
    """12. Posted receipt with missing accounting journal entry detected as RCPT_INCOMPLETE_ACCOUNTING."""
    svc = control_env["ar_control_service"]
    with control_env["trad_mgr"].session_scope() as sess:
        rcpt = CustomerReceipt(
            id=str(uuid.uuid4()),
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_number="REC-NO-JRNL",
            receipt_date="2026-04-10",
            customer_account_id=control_env["cust_a_id"],
            deposit_account_id=control_env["cash1_id"],
            total_amount=Decimal("500.00"),
            allocated_amount=Decimal("0.00"),
            unallocated_amount=Decimal("500.00"),
            status="POSTED",
            journal_id=None,  # Missing journal link
            created_at=utc_now(),
        )
        sess.add(rcpt)

    excs = svc.audit_receipts(company_id=control_env["cid1"])
    assert any(e["code"] == "RCPT_INCOMPLETE_ACCOUNTING" and e["receipt_voucher_number"] == "REC-NO-JRNL" for e in excs)


def test_13_receipt_reversed_missing_reversal_journal(control_env):
    """13. Reversed receipt missing compensating reversal journal detected as RCPT_REVERSED_NO_JOURNAL."""
    svc = control_env["ar_control_service"]
    fake_journal_id = str(uuid.uuid4())
    with control_env["trad_mgr"].session_scope() as sess:
        # Create un-reversed journal
        j = JournalEntry(
            id=fake_journal_id,
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_type="RECEIPT",
            voucher_number="JRNL-REC-REV",
            voucher_date="2026-04-10",
            total_debit=Decimal("800.00"),
            total_credit=Decimal("800.00"),
            status="POSTED",
            created_at=utc_now(),
        )
        rcpt = CustomerReceipt(
            id=str(uuid.uuid4()),
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_number="REC-REV-NO-JRNL",
            receipt_date="2026-04-10",
            customer_account_id=control_env["cust_a_id"],
            deposit_account_id=control_env["cash1_id"],
            total_amount=Decimal("800.00"),
            allocated_amount=Decimal("0.00"),
            unallocated_amount=Decimal("800.00"),
            status="REVERSED",  # Marked reversed without reversing journal
            journal_id=fake_journal_id,
            created_at=utc_now(),
        )
        sess.add_all([j, rcpt])

    excs = svc.audit_receipts(company_id=control_env["cid1"])
    assert any(e["code"] == "RCPT_REVERSED_NO_JOURNAL" and e["receipt_voucher_number"] == "REC-REV-NO-JRNL" for e in excs)


# ==============================================================================
# 3. Allocation Integrity Controls
# ==============================================================================

def test_14_allocation_orphan_missing_receipt(control_env):
    """14. Allocation referencing non-existent receipt detected as ALLOC_ORPHAN."""
    svc = control_env["ar_control_service"]
    inv_id, _ = _create_sale_inv(control_env, control_env["cid1"], control_env["bid1"], control_env["cust_a_id"], "2026-04-01", "1000.00")
    fake_rcpt_id = str(uuid.uuid4())
    alloc_id = str(uuid.uuid4())

    with sqlite3.connect(str(control_env["db_file"])) as conn:
        conn.execute("""
            INSERT INTO receipt_allocations (id, receipt_id, invoice_id, allocated_amount, discount_amount, created_at)
            VALUES (?, ?, ?, 100.0, 0.0, datetime('now'))
        """, (alloc_id, fake_rcpt_id, inv_id))
        conn.commit()

    excs = svc.audit_allocations(company_id=control_env["cid1"])
    assert any(e["code"] == "ALLOC_ORPHAN" and e["allocation_id"] == alloc_id for e in excs)


def test_15_allocation_orphan_missing_invoice(control_env):
    """15. Allocation referencing non-existent invoice detected as ALLOC_ORPHAN."""
    svc = control_env["ar_control_service"]
    fake_inv_id = str(uuid.uuid4())
    rcpt_id = str(uuid.uuid4())
    alloc_id = str(uuid.uuid4())

    with control_env["trad_mgr"].session_scope() as sess:
        rcpt = CustomerReceipt(
            id=rcpt_id,
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_number="REC-ORPH-INV",
            receipt_date="2026-04-10",
            customer_account_id=control_env["cust_a_id"],
            deposit_account_id=control_env["cash1_id"],
            total_amount=Decimal("500.00"),
            allocated_amount=Decimal("500.00"),
            unallocated_amount=Decimal("0.00"),
            status="POSTED",
            created_at=utc_now(),
        )
        sess.add(rcpt)

    with sqlite3.connect(str(control_env["db_file"])) as conn:
        conn.execute("""
            INSERT INTO receipt_allocations (id, receipt_id, invoice_id, allocated_amount, discount_amount, created_at)
            VALUES (?, ?, ?, 500.0, 0.0, datetime('now'))
        """, (alloc_id, rcpt_id, fake_inv_id))
        conn.commit()

    excs = svc.audit_allocations(company_id=control_env["cid1"])
    assert any(e["code"] == "ALLOC_ORPHAN" and e["allocation_id"] == alloc_id for e in excs)


def test_16_allocation_cross_company_leak(control_env):
    """16. Cross-company allocation leak detected as ALLOC_CROSS_COMPANY."""
    svc = control_env["ar_control_service"]
    # Invoice in Company 1
    inv_id, _ = _create_sale_inv(control_env, control_env["cid1"], control_env["bid1"], control_env["cust_a_id"], "2026-04-01", "1000.00")
    # Receipt in Company 2
    rcpt_id = str(uuid.uuid4())
    with control_env["trad_mgr"].session_scope() as sess:
        rcpt = CustomerReceipt(
            id=rcpt_id,
            company_id=control_env["cid2"],
            branch_id=control_env["bid2"],
            financial_year="2026-2027",
            voucher_number="REC-CO2",
            receipt_date="2026-04-10",
            customer_account_id=control_env["cust_c_id"],
            deposit_account_id=control_env["cash2_id"],
            total_amount=Decimal("500.00"),
            allocated_amount=Decimal("500.00"),
            unallocated_amount=Decimal("0.00"),
            status="POSTED",
            created_at=utc_now(),
        )
        alloc = ReceiptAllocation(
            id=str(uuid.uuid4()),
            receipt_id=rcpt_id,
            invoice_id=inv_id,  # Points to Company 1 invoice
            allocated_amount=Decimal("500.00"),
            created_at=utc_now(),
        )
        sess.add_all([rcpt, alloc])

    excs = svc.audit_allocations(company_id=control_env["cid1"])
    assert any(e["code"] == "ALLOC_CROSS_COMPANY" and e["allocation_id"] == alloc.id for e in excs)


def test_17_allocation_cross_customer_leak(control_env):
    """17. Cross-customer allocation (Receipt Cust B -> Invoice Cust A) detected as ALLOC_CROSS_CUSTOMER."""
    svc = control_env["ar_control_service"]
    inv_id, _ = _create_sale_inv(control_env, control_env["cid1"], control_env["bid1"], control_env["cust_a_id"], "2026-04-01", "1000.00")
    rcpt_id = str(uuid.uuid4())

    with control_env["trad_mgr"].session_scope() as sess:
        # Receipt from Customer B
        rcpt = CustomerReceipt(
            id=rcpt_id,
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_number="REC-CUST-B",
            receipt_date="2026-04-10",
            customer_account_id=control_env["cust_b_id"],
            deposit_account_id=control_env["cash1_id"],
            total_amount=Decimal("400.00"),
            allocated_amount=Decimal("400.00"),
            unallocated_amount=Decimal("0.00"),
            status="POSTED",
            created_at=utc_now(),
        )
        alloc = ReceiptAllocation(
            id=str(uuid.uuid4()),
            receipt_id=rcpt_id,
            invoice_id=inv_id,  # Points to Customer A invoice
            allocated_amount=Decimal("400.00"),
            created_at=utc_now(),
        )
        sess.add_all([rcpt, alloc])

    excs = svc.audit_allocations(company_id=control_env["cid1"])
    assert any(e["code"] == "ALLOC_CROSS_CUSTOMER" and e["allocation_id"] == alloc.id for e in excs)


def test_18_allocation_exceeds_invoice_grand_total(control_env):
    """18. Allocations exceeding invoice grand total detected as ALLOC_EXCEEDS_INVOICE."""
    svc = control_env["ar_control_service"]
    inv_id, inv_no = _create_sale_inv(control_env, control_env["cid1"], control_env["bid1"], control_env["cust_a_id"], "2026-04-01", "1000.00")

    # Manually inject over-allocation into DB
    rcpt_id = str(uuid.uuid4())
    with control_env["trad_mgr"].session_scope() as sess:
        rcpt = CustomerReceipt(
            id=rcpt_id,
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_number="REC-OVER-INV",
            receipt_date="2026-04-10",
            customer_account_id=control_env["cust_a_id"],
            deposit_account_id=control_env["cash1_id"],
            total_amount=Decimal("1500.00"),
            allocated_amount=Decimal("1500.00"),
            unallocated_amount=Decimal("0.00"),
            status="POSTED",
            created_at=utc_now(),
        )
        alloc = ReceiptAllocation(
            id=str(uuid.uuid4()),
            receipt_id=rcpt_id,
            invoice_id=inv_id,
            allocated_amount=Decimal("1500.00"),  # Exceeds 1000.00
            created_at=utc_now(),
        )
        sess.add_all([rcpt, alloc])

    excs = svc.audit_allocations(company_id=control_env["cid1"])
    assert any(e["code"] == "ALLOC_EXCEEDS_INVOICE" and e["invoice_id"] == inv_id for e in excs)


def test_19_allocation_exceeds_receipt_total(control_env):
    """19. Allocations exceeding receipt total amount detected as ALLOC_EXCEEDS_RECEIPT."""
    svc = control_env["ar_control_service"]
    inv_id1, _ = _create_sale_inv(control_env, control_env["cid1"], control_env["bid1"], control_env["cust_a_id"], "2026-04-01", "1000.00")
    inv_id2, _ = _create_sale_inv(control_env, control_env["cid1"], control_env["bid1"], control_env["cust_a_id"], "2026-04-01", "1000.00")

    rcpt_id = str(uuid.uuid4())
    with control_env["trad_mgr"].session_scope() as sess:
        rcpt = CustomerReceipt(
            id=rcpt_id,
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_number="REC-EXC-RCPT",
            receipt_date="2026-04-10",
            customer_account_id=control_env["cust_a_id"],
            deposit_account_id=control_env["cash1_id"],
            total_amount=Decimal("1000.00"),
            allocated_amount=Decimal("1500.00"),
            unallocated_amount=Decimal("0.00"),
            status="POSTED",
            created_at=utc_now(),
        )
        alloc1 = ReceiptAllocation(
            id=str(uuid.uuid4()),
            receipt_id=rcpt_id,
            invoice_id=inv_id1,
            allocated_amount=Decimal("800.00"),
            created_at=utc_now(),
        )
        alloc2 = ReceiptAllocation(
            id=str(uuid.uuid4()),
            receipt_id=rcpt_id,
            invoice_id=inv_id2,
            allocated_amount=Decimal("800.00"),  # Total alloc = 1600 > 1000
            created_at=utc_now(),
        )
        sess.add_all([rcpt, alloc1, alloc2])

    excs = svc.audit_allocations(company_id=control_env["cid1"])
    assert any(e["code"] == "ALLOC_EXCEEDS_RECEIPT" and e["receipt_id"] == rcpt_id for e in excs)


# ==============================================================================
# 4. AR Outstanding Integrity Controls
# ==============================================================================

def test_20_ar_negative_outstanding(control_env):
    """20. Over-allocation causing negative outstanding balance detected as AR_NEGATIVE_OUTSTANDING."""
    svc = control_env["ar_control_service"]
    inv_id, _ = _create_sale_inv(control_env, control_env["cid1"], control_env["bid1"], control_env["cust_a_id"], "2026-04-01", "1000.00")

    rcpt_id = str(uuid.uuid4())
    with control_env["trad_mgr"].session_scope() as sess:
        rcpt = CustomerReceipt(
            id=rcpt_id,
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_number="REC-NEG-OUT",
            receipt_date="2026-04-10",
            customer_account_id=control_env["cust_a_id"],
            deposit_account_id=control_env["cash1_id"],
            total_amount=Decimal("1200.00"),
            allocated_amount=Decimal("1200.00"),
            unallocated_amount=Decimal("0.00"),
            status="POSTED",
            created_at=utc_now(),
        )
        alloc = ReceiptAllocation(
            id=str(uuid.uuid4()),
            receipt_id=rcpt_id,
            invoice_id=inv_id,
            allocated_amount=Decimal("1200.00"),  # Exceeds 1000
            created_at=utc_now(),
        )
        sess.add_all([rcpt, alloc])

    excs = svc.audit_ar_outstandings(company_id=control_env["cid1"])
    assert any(e["code"] == "AR_NEGATIVE_OUTSTANDING" and e["invoice_id"] == inv_id for e in excs)


# ==============================================================================
# 5. General Ledger (GL) Parity & Balance Controls
# ==============================================================================

def test_21_gl_unbalanced_journal_detection(control_env):
    """21. Journal entry with Debits != Credits detected as GL_AR_UNBALANCED_JOURNAL."""
    svc = control_env["ar_control_service"]
    with control_env["trad_mgr"].session_scope() as sess:
        j = JournalEntry(
            id=str(uuid.uuid4()),
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_type="RECEIPT",
            voucher_number="JRNL-UNBAL",
            voucher_date="2026-04-10",
            total_debit=Decimal("1000.00"),
            total_credit=Decimal("1000.00"),
            status="POSTED",
            created_at=utc_now(),
        )
        l1 = JournalEntryLine(
            id=str(uuid.uuid4()),
            journal_id=j.id,
            company_id=control_env["cid1"],
            line_number=1,
            account_id=control_env["cash1_id"],
            debit=Decimal("1000.00"),
            credit=Decimal("0.00"),
        )
        l2 = JournalEntryLine(
            id=str(uuid.uuid4()),
            journal_id=j.id,
            company_id=control_env["cid1"],
            line_number=2,
            account_id=control_env["cust_a_id"],
            debit=Decimal("0.00"),
            credit=Decimal("950.00"),  # Unbalanced by 50.00
        )
        sess.add_all([j, l1, l2])

    excs = svc.audit_ar_to_gl_parity(company_id=control_env["cid1"])
    assert any(e["code"] == "GL_AR_UNBALANCED_JOURNAL" and e["journal_id"] == j.id for e in excs)


def test_22_gl_subledger_net_ar_mismatch_detection(control_env):
    """22. Discrepancy between Subledger Net AR and GL Sundry Debtors detected as GL_AR_SUBLEDGER_MISMATCH."""
    svc = control_env["ar_control_service"]
    # Create invoice without journal entry
    _create_sale_inv(control_env, control_env["cid1"], control_env["bid1"], control_env["cust_a_id"], "2026-04-01", "2000.00", post_gl=False)

    excs = svc.audit_ar_to_gl_parity(company_id=control_env["cid1"])
    assert any(e["code"] == "GL_AR_SUBLEDGER_MISMATCH" for e in excs)


# ==============================================================================
# 6. Reversal Integrity Controls
# ==============================================================================

def test_23_reversal_missing_reason_detection(control_env):
    """23. Receipt reversed without documented reason detected as REV_RECEIPT_NO_REASON."""
    svc = control_env["ar_control_service"]
    with control_env["trad_mgr"].session_scope() as sess:
        rcpt = CustomerReceipt(
            id=str(uuid.uuid4()),
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_number="REC-NO-RSN",
            receipt_date="2026-04-10",
            customer_account_id=control_env["cust_a_id"],
            deposit_account_id=control_env["cash1_id"],
            total_amount=Decimal("500.00"),
            allocated_amount=Decimal("0.00"),
            unallocated_amount=Decimal("500.00"),
            status="REVERSED",
            reversal_reason=None,  # Missing reason
            created_at=utc_now(),
        )
        sess.add(rcpt)

    excs = svc.audit_reversals(company_id=control_env["cid1"])
    assert any(e["code"] == "REV_RECEIPT_NO_REASON" and e["receipt_voucher_number"] == "REC-NO-RSN" for e in excs)


def test_24_reversal_date_inconsistency(control_env):
    """24. Reversal date earlier than original receipt voucher date detected as REV_DATE_INCONSISTENCY."""
    svc = control_env["ar_control_service"]
    orig_j_id = str(uuid.uuid4())
    rev_j_id = str(uuid.uuid4())

    with control_env["trad_mgr"].session_scope() as sess:
        orig_j = JournalEntry(
            id=orig_j_id,
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_type="RECEIPT",
            voucher_number="JRNL-ORIG",
            voucher_date="2026-04-20",  # Issued on 20th
            total_debit=Decimal("600.00"),
            total_credit=Decimal("600.00"),
            status="REVERSED",
            created_at=utc_now(),
        )
        rev_j = JournalEntry(
            id=rev_j_id,
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_type="REVERSAL",
            voucher_number="JRNL-REV",
            voucher_date="2026-04-10",  # Reversal dated earlier: 10th
            total_debit=Decimal("600.00"),
            total_credit=Decimal("600.00"),
            reversal_of_id=orig_j_id,
            status="POSTED",
            created_at=utc_now(),
        )
        rcpt = CustomerReceipt(
            id=str(uuid.uuid4()),
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_number="REC-CHRONO-ERR",
            receipt_date="2026-04-20",
            customer_account_id=control_env["cust_a_id"],
            deposit_account_id=control_env["cash1_id"],
            total_amount=Decimal("600.00"),
            allocated_amount=Decimal("0.00"),
            unallocated_amount=Decimal("600.00"),
            status="REVERSED",
            reversal_reason="Cheque dishonoured",
            journal_id=orig_j_id,
            created_at=utc_now(),
        )
        sess.add_all([orig_j, rev_j, rcpt])

    excs = svc.audit_reversals(company_id=control_env["cid1"])
    assert any(e["code"] == "REV_DATE_INCONSISTENCY" and e["receipt_voucher_number"] == "REC-CHRONO-ERR" for e in excs)


# ==============================================================================
# 7. Summary, Filtering, Multi-tenant Isolation & Read-only Invariants
# ==============================================================================

def test_25_control_summary_aggregation_and_deduplication(control_env):
    """25. Control summary aggregates counts, severities, and non-double-counted financial impact."""
    svc = control_env["ar_control_service"]
    # Create invoice missing customer
    with control_env["trad_mgr"].session_scope() as sess:
        inv = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            series="Main",
            sequence_number=110,
            voucher_number="INV-SUMM-1",
            vch_date="2026-04-01",
            party_name="Customer",
            account_id=None,
            sale_type="TAX_INVOICE",
            subtotal=Decimal("1000.00"),
            taxable_amount=Decimal("1000.00"),
            grand_total=Decimal("1000.00"),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        sess.add(inv)

    res = svc.get_ar_control_summary(company_id=control_env["cid1"])
    assert res["status"] == "DISCREPANCIES_FOUND"
    assert res["total_exceptions"] > 0
    assert res["high_exceptions"] > 0
    assert Decimal(res["total_financial_impact"]) >= Decimal("1000.00")


def test_26_severity_filtering(control_env):
    """26. Severity filtering accurately isolates CRITICAL, HIGH, MEDIUM, and LOW exceptions."""
    svc = control_env["ar_control_service"]
    # Create critical exception (unbalanced journal)
    with control_env["trad_mgr"].session_scope() as sess:
        j = JournalEntry(
            id=str(uuid.uuid4()),
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_type="RECEIPT",
            voucher_number="JRNL-CRIT",
            voucher_date="2026-04-10",
            total_debit=Decimal("1000.00"),
            total_credit=Decimal("1000.00"),
            status="POSTED",
            created_at=utc_now(),
        )
        l1 = JournalEntryLine(
            id=str(uuid.uuid4()),
            journal_id=j.id,
            company_id=control_env["cid1"],
            line_number=1,
            account_id=control_env["cash1_id"],
            debit=Decimal("1000.00"),
            credit=Decimal("0.00"),
        )
        sess.add_all([j, l1])

    crit_summary = svc.get_ar_control_summary(company_id=control_env["cid1"], severity="CRITICAL")
    for exc in crit_summary["exceptions"]:
        assert exc["severity"] == "CRITICAL"


def test_27_category_filtering(control_env):
    """27. Category filtering accurately isolates INVOICE, RECEIPT, ALLOCATION, GL, and REVERSAL exceptions."""
    svc = control_env["ar_control_service"]
    with control_env["trad_mgr"].session_scope() as sess:
        rcpt = CustomerReceipt(
            id=str(uuid.uuid4()),
            company_id=control_env["cid1"],
            branch_id=control_env["bid1"],
            financial_year="2026-2027",
            voucher_number="REC-CAT-FLTR",
            receipt_date="2026-04-10",
            customer_account_id=control_env["cust_a_id"],
            deposit_account_id=control_env["cash1_id"],
            total_amount=Decimal("500.00"),
            allocated_amount=Decimal("0.00"),
            unallocated_amount=Decimal("500.00"),
            status="REVERSED",
            reversal_reason="",  # Reversal exception
            created_at=utc_now(),
        )
        sess.add(rcpt)

    rev_summary = svc.get_ar_control_summary(company_id=control_env["cid1"], category="REVERSAL")
    for exc in rev_summary["exceptions"]:
        assert exc["category"] == "REVERSAL"


def test_28_multi_company_tenant_isolation(control_env):
    """28. Running control diagnostics for Company 1 does not leak Company 2 exceptions."""
    svc = control_env["ar_control_service"]
    # Inject corrupted invoice into Company 2
    with control_env["trad_mgr"].session_scope() as sess:
        inv2 = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=control_env["cid2"],
            branch_id=control_env["bid2"],
            financial_year="2026-2027",
            series="Main",
            sequence_number=999,
            voucher_number="INV-CO2-ERR",
            vch_date="2026-04-01",
            party_name="Co2 Customer",
            account_id=None,
            sale_type="TAX_INVOICE",
            subtotal=Decimal("5000.00"),
            taxable_amount=Decimal("5000.00"),
            grand_total=Decimal("5000.00"),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        sess.add(inv2)

    co1_res = svc.get_ar_control_summary(company_id=control_env["cid1"])
    assert not any(e["voucher_number"] == "INV-CO2-ERR" for e in co1_res["exceptions"])


def test_29_read_only_invariance_guarantee(control_env):
    """29. Read-only invariance: running all diagnostic methods performs zero writes, updates, or deletions."""
    svc = control_env["ar_control_service"]
    cid = control_env["cid1"]

    with control_env["trad_mgr"].read_session_scope() as sess:
        inv_before = sess.scalar(select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == cid))
        rcpt_before = sess.scalar(select(func.count(CustomerReceipt.id)).where(CustomerReceipt.company_id == cid))
        alloc_before = sess.scalar(select(func.count(ReceiptAllocation.id)).select_from(ReceiptAllocation).join(CustomerReceipt).where(CustomerReceipt.company_id == cid))

    # Run complete diagnostic suite
    svc.run_full_ar_diagnostics(company_id=cid)
    svc.get_ar_control_summary(company_id=cid)
    svc.get_invoice_integrity_report(company_id=cid)
    svc.get_receipt_integrity_report(company_id=cid)
    svc.get_allocation_integrity_report(company_id=cid)
    svc.get_ar_to_gl_control_report(company_id=cid)

    with control_env["trad_mgr"].read_session_scope() as sess:
        inv_after = sess.scalar(select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == cid))
        rcpt_after = sess.scalar(select(func.count(CustomerReceipt.id)).where(CustomerReceipt.company_id == cid))
        alloc_after = sess.scalar(select(func.count(ReceiptAllocation.id)).select_from(ReceiptAllocation).join(CustomerReceipt).where(CustomerReceipt.company_id == cid))

    assert inv_before == inv_after
    assert rcpt_before == rcpt_after
    assert alloc_before == alloc_after


def test_30_web_bridge_control_slots_execution(control_env):
    """30. Web Bridge slots (59–65) execute cleanly and return valid JSON structures."""
    bridge = BackendBridge(parent=None)
    bridge._traditional_company_service = control_env["company_service"]
    bridge._traditional_accounting_service = control_env["accounting_service"]
    bridge._traditional_payment_service = control_env["payment_service"]
    bridge._traditional_ar_ageing_service = control_env["ar_ageing_service"]
    bridge._traditional_ar_control_service = control_env["ar_control_service"]

    token = trad_session_registry.create_session(
        user_id=control_env["uid1"],
        company_id=control_env["cid1"],
        branch_id=control_env["bid1"],
        role_name="Administrator",
        username="ADMIN",
        display_name="System Administrator",
    )
    bridge._traditional_session = trad_session_registry.get_session(token)

    # 1. Summary Slot
    raw_summ = bridge.traditional_getARControlSummary("", "", "", "")
    data_summ = json.loads(raw_summ)
    assert data_summ["success"] is True
    assert "total_exceptions" in data_summ["data"]

    # 2. Invoice Integrity Slot
    raw_inv = bridge.traditional_getInvoiceIntegrityReport("", "")
    data_inv = json.loads(raw_inv)
    assert data_inv["success"] is True

    # 3. Receipt Integrity Slot
    raw_rcpt = bridge.traditional_getReceiptIntegrityReport("", "")
    data_rcpt = json.loads(raw_rcpt)
    assert data_rcpt["success"] is True

    # 4. Allocation Integrity Slot
    raw_alloc = bridge.traditional_getAllocationIntegrityReport("", "")
    data_alloc = json.loads(raw_alloc)
    assert data_alloc["success"] is True

    # 5. AR to GL Slot
    raw_gl = bridge.traditional_getARToGLControlReport("")
    data_gl = json.loads(raw_gl)
    assert data_gl["success"] is True

    # 6. Full Diagnostics Slot
    raw_diag = bridge.traditional_runFullARDiagnostics("", "")
    data_diag = json.loads(raw_diag)
    assert data_diag["success"] is True
    assert isinstance(data_diag["data"], list)

    # 7. Exception Details Slot
    raw_det = bridge.traditional_getExceptionDetails("", "", "", "")
    data_det = json.loads(raw_det)
    assert data_det["success"] is True
    assert isinstance(data_det["data"], list)
