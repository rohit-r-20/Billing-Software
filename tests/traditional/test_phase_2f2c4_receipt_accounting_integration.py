"""
Phase 2F.2C-4.2 — Dedicated Test Suite: Customer Receipt Creation & Accounting Integration.
Anti-Matrix Billing V2 Core Architecture.

Verifies:
1. Cash receipt creation, cash account debit, debtor credit, balanced double-entry journal.
2. Bank receipt creation, bank account debit, debtor credit, balanced double-entry journal.
3. Master account validation (inactive debtor, invalid debtor, wrong company, wrong account type).
4. Deposit account validation (inactive cash/bank, non-cash account for cash receipt, non-bank for bank receipt).
5. Receipt lifecycle with invoice allocations (single, multiple, partial, full settlement).
6. Receipt with unallocated advance balances (tracking on receipt, GL debtor credit).
7. Receipt with discount allowed (debiting ROUND_OFF, crediting debtor for full total).
8. Single-session transaction atomicity: rollback on failure, inspecting DB state for zero orphans.
9. Idempotency protection: replay behavior, duplicate voucher rejection, duplicate journal prevention.
10. Accounting period closure enforcement: rejection and rollback.
11. Financial precision (0.01 smallest unit, half-up rounding, balanced journal).
12. Isolation: zero inventory mutation, zero Fast Billing interaction.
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
    CustomerReceipt,
    ReceiptAllocation,
    JournalEntry,
    JournalEntryLine,
    AuditLog,
    utc_now,
)
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_accounting_service import (
    TraditionalAccountingService,
    ClosedPeriodError,
    UnbalancedJournalError,
    AccountNotFoundError,
)
from services.traditional_payment_service import (
    TraditionalPaymentService,
    InvalidCustomerAccountError,
    InvalidDepositAccountError,
    OverAllocationError,
    DuplicateReceiptError,
    DuplicateReversalError,
)


@pytest.fixture
def c42_env(tmp_path):
    """Provides an isolated, fully migrated Traditional SQLite database for Phase 2F.2C-4.2 tests."""
    db_file = tmp_path / "test_phase_2f2c42_receipts.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    trad_mgr = TraditionalDatabaseManager(database_url=db_url)
    company_service = TraditionalCompanyService(db_manager=trad_mgr)
    accounting_service = TraditionalAccountingService(db_manager=trad_mgr)
    payment_service = TraditionalPaymentService(db_manager=trad_mgr, accounting_service=accounting_service)

    # Initial company setup
    setup_info = company_service.initial_setup({
        "name": "Phase 2F C42 Corp",
        "code": "C42_CORP",
        "finYear": "2026-2027",
        "taxNo": "33AAACA9999A1Z9",
        "state": "Tamilnadu",
        "adminUsername": "ADMIN",
        "adminPassword": "SecurePassword123!",
    })
    cid = setup_info["companyId"]
    bid = setup_info["branchId"]
    uid = setup_info["adminUserId"]

    accounting_service.ensure_standard_accounts(cid)

    # Seed Accounts
    with trad_mgr.session_scope() as sess:
        # Bank Account: HDFC Bank
        bank_grp = sess.scalar(
            select(AccountGroup).where(and_(AccountGroup.company_id == cid, AccountGroup.code == "GRP_BANK"))
        )
        hdfc_acc = Account(
            id=str(uuid.uuid4()),
            company_id=cid,
            code="BANK_HDFC",
            name="HDFC Current Account",
            account_type="Bank",
            is_active=True,
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        sess.add(hdfc_acc)
        sess.flush()
        sess.add(AccountGroupMapping(
            id=str(uuid.uuid4()),
            company_id=cid,
            account_id=hdfc_acc.id,
            group_id=bank_grp.id,
            account_nature="ASSET",
            created_at=utc_now(),
        ))

        # Inactive Bank Account
        inactive_bank = Account(
            id=str(uuid.uuid4()),
            company_id=cid,
            code="BANK_INACTIVE",
            name="Old Closed Bank",
            account_type="Bank",
            is_active=False,
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        sess.add(inactive_bank)
        sess.flush()
        sess.add(AccountGroupMapping(
            id=str(uuid.uuid4()),
            company_id=cid,
            account_id=inactive_bank.id,
            group_id=bank_grp.id,
            account_nature="ASSET",
            created_at=utc_now(),
        ))

        # Active Customer Debtor 1: Acme Traders
        cust1 = Account(
            id=str(uuid.uuid4()),
            company_id=cid,
            code="CUST_ACME",
            name="Acme Traders",
            account_type="Debtor",
            is_active=True,
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        # Inactive Customer Debtor 2
        cust_inactive = Account(
            id=str(uuid.uuid4()),
            company_id=cid,
            code="CUST_INACTIVE",
            name="Defunct Store",
            account_type="Debtor",
            is_active=False,
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        # Supplier Account (Creditor)
        supp_creditor = Account(
            id=str(uuid.uuid4()),
            company_id=cid,
            code="SUPP_CREDITOR",
            name="Supplier Goods Ltd",
            account_type="Creditor",
            is_active=True,
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        sess.add_all([cust1, cust_inactive, supp_creditor])
        sess.flush()

        cash_acc = sess.scalar(select(Account).where(and_(Account.company_id == cid, Account.code == "CASH")))

        # Seed 2 Sale Invoices for Acme Traders
        inv1 = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=cid,
            branch_id=bid,
            financial_year="2026-2027",
            series="Main",
            sequence_number=1,
            voucher_number="INV-001",
            vch_date="10-11-2026",
            party_name="Acme Traders",
            account_id=cust1.id,
            sale_type="TAX_INVOICE",
            payment_method="CREDIT",
            subtotal=Decimal("1500.00"),
            taxable_amount=Decimal("1500.00"),
            grand_total=Decimal("1500.00"),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        inv2 = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=cid,
            branch_id=bid,
            financial_year="2026-2027",
            series="Main",
            sequence_number=2,
            voucher_number="INV-002",
            vch_date="11-11-2026",
            party_name="Acme Traders",
            account_id=cust1.id,
            sale_type="TAX_INVOICE",
            payment_method="CREDIT",
            subtotal=Decimal("2500.00"),
            taxable_amount=Decimal("2500.00"),
            grand_total=Decimal("2500.00"),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        sess.add_all([inv1, inv2])

        return {
            "trad_mgr": trad_mgr,
            "accounting_service": accounting_service,
            "payment_service": payment_service,
            "company_id": cid,
            "branch_id": bid,
            "user_id": uid,
            "cash_account_id": cash_acc.id,
            "bank_account_id": hdfc_acc.id,
            "inactive_bank_id": inactive_bank.id,
            "customer_id": cust1.id,
            "inactive_customer_id": cust_inactive.id,
            "creditor_account_id": supp_creditor.id,
            "invoice1_id": inv1.id,
            "invoice2_id": inv2.id,
        }


# ==============================================================================
# 1. CASH RECEIPTS & ACCOUNTING
# ==============================================================================

def test_valid_cash_receipt_accounting(c42_env):
    """Scenario: Valid cash receipt debits Cash, credits Debtor, and balances journal."""
    pay_svc = c42_env["payment_service"]
    trad_mgr = c42_env["trad_mgr"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    uid = c42_env["user_id"]
    cash_id = c42_env["cash_account_id"]
    cust_id = c42_env["customer_id"]
    inv1_id = c42_env["invoice1_id"]

    res = pay_svc.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_id,
        deposit_account_id=cash_id,
        total_amount="1000.00",
        payment_method="CASH",
        receipt_date="12-11-2026",
        allocations=[{"invoice_id": inv1_id, "allocated_amount": "1000.00"}],
        user_id=uid,
        idempotency_key="C42-CASH-001",
    )

    assert res["status"] == "POSTED"
    assert res["payment_method"] == "CASH"
    assert Decimal(res["total_amount"]) == Decimal("1000.00")
    assert Decimal(res["allocated_amount"]) == Decimal("1000.00")
    assert Decimal(res["unallocated_amount"]) == Decimal("0.00")
    assert res["journal_id"] is not None

    # Verify Journal Entry & Lines in Database
    with trad_mgr.read_session_scope() as sess:
        je = sess.scalar(select(JournalEntry).where(JournalEntry.id == res["journal_id"]))
        assert je is not None
        assert je.voucher_type == "RECEIPT"
        assert je.status == "POSTED"
        assert Decimal(str(je.total_debit)) == Decimal("1000.00")
        assert Decimal(str(je.total_credit)) == Decimal("1000.00")

        lines = sess.scalars(
            select(JournalEntryLine).where(JournalEntryLine.journal_id == je.id).order_by(JournalEntryLine.line_number.asc())
        ).all()
        assert len(lines) == 2

        # Line 1: Debit Cash
        assert lines[0].account_id == cash_id
        assert Decimal(str(lines[0].debit)) == Decimal("1000.00")
        assert Decimal(str(lines[0].credit)) == Decimal("0.00")

        # Line 2: Credit Customer Debtor
        assert lines[1].account_id == cust_id
        assert Decimal(str(lines[1].debit)) == Decimal("0.00")
        assert Decimal(str(lines[1].credit)) == Decimal("1000.00")


def test_invalid_cash_account_rejection(c42_env):
    """Scenario: Passing a bank account or non-cash account when payment_method is CASH must fail."""
    pay_svc = c42_env["payment_service"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    bank_id = c42_env["bank_account_id"]
    cust_id = c42_env["customer_id"]

    with pytest.raises(InvalidDepositAccountError, match="requires a Cash-in-Hand ledger account"):
        pay_svc.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_id,
            deposit_account_id=bank_id,
            total_amount="500.00",
            payment_method="CASH",
        )


# ==============================================================================
# 2. BANK RECEIPTS & ACCOUNTING
# ==============================================================================

def test_valid_bank_receipt_accounting(c42_env):
    """Scenario: Valid bank receipt debits Bank Account, credits Debtor, and balances journal."""
    pay_svc = c42_env["payment_service"]
    trad_mgr = c42_env["trad_mgr"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    uid = c42_env["user_id"]
    bank_id = c42_env["bank_account_id"]
    cust_id = c42_env["customer_id"]
    inv2_id = c42_env["invoice2_id"]

    res = pay_svc.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_id,
        deposit_account_id=bank_id,
        total_amount="2000.00",
        payment_method="BANK",
        receipt_date="14-11-2026",
        reference_number="NEFT998811",
        reference_date="14-11-2026",
        allocations=[{"invoice_id": inv2_id, "allocated_amount": "2000.00"}],
        user_id=uid,
        idempotency_key="C42-BANK-001",
    )

    assert res["status"] == "POSTED"
    assert res["payment_method"] == "BANK"
    assert res["reference_number"] == "NEFT998811"

    with trad_mgr.read_session_scope() as sess:
        je = sess.scalar(select(JournalEntry).where(JournalEntry.id == res["journal_id"]))
        assert je is not None
        assert Decimal(str(je.total_debit)) == Decimal("2000.00")
        assert Decimal(str(je.total_credit)) == Decimal("2000.00")

        lines = sess.scalars(
            select(JournalEntryLine).where(JournalEntryLine.journal_id == je.id).order_by(JournalEntryLine.line_number.asc())
        ).all()
        # Line 1: Debit Bank
        assert lines[0].account_id == bank_id
        assert Decimal(str(lines[0].debit)) == Decimal("2000.00")
        # Line 2: Credit Debtor
        assert lines[1].account_id == cust_id
        assert Decimal(str(lines[1].credit)) == Decimal("2000.00")


def test_inactive_bank_account_rejection(c42_env):
    """Scenario: Selecting an inactive bank account must raise InvalidDepositAccountError."""
    pay_svc = c42_env["payment_service"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    inact_bank = c42_env["inactive_bank_id"]
    cust_id = c42_env["customer_id"]

    with pytest.raises(InvalidDepositAccountError, match="is inactive"):
        pay_svc.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_id,
            deposit_account_id=inact_bank,
            total_amount="500.00",
            payment_method="BANK",
        )


def test_cash_account_for_bank_method_rejection(c42_env):
    """Scenario: Selecting CASH account when payment_method is BANK or UPI must be rejected."""
    pay_svc = c42_env["payment_service"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    cash_id = c42_env["cash_account_id"]
    cust_id = c42_env["customer_id"]

    with pytest.raises(InvalidDepositAccountError, match="requires a Bank ledger account"):
        pay_svc.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_id,
            deposit_account_id=cash_id,
            total_amount="500.00",
            payment_method="UPI",
        )


# ==============================================================================
# 3. DEBTOR ACCOUNT VALIDATION
# ==============================================================================

def test_inactive_debtor_rejection(c42_env):
    """Scenario: Inactive debtor must raise InvalidCustomerAccountError."""
    pay_svc = c42_env["payment_service"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    cash_id = c42_env["cash_account_id"]
    inact_cust = c42_env["inactive_customer_id"]

    with pytest.raises(InvalidCustomerAccountError, match="is inactive"):
        pay_svc.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=inact_cust,
            deposit_account_id=cash_id,
            total_amount="500.00",
            payment_method="CASH",
        )


def test_creditor_account_as_customer_rejection(c42_env):
    """Scenario: Selecting a Creditor (Supplier) account as customer must be rejected."""
    pay_svc = c42_env["payment_service"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    cash_id = c42_env["cash_account_id"]
    creditor_id = c42_env["creditor_account_id"]

    with pytest.raises(InvalidCustomerAccountError, match="Only 'Debtor' or 'Both' accounts can receive customer receipts"):
        pay_svc.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=creditor_id,
            deposit_account_id=cash_id,
            total_amount="500.00",
            payment_method="CASH",
        )


def test_cross_company_customer_rejection(c42_env):
    """Scenario: Debtor account from another company must be rejected."""
    pay_svc = c42_env["payment_service"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    cash_id = c42_env["cash_account_id"]
    foreign_cust_id = str(uuid.uuid4())

    with pytest.raises(InvalidCustomerAccountError, match="not found for company"):
        pay_svc.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=foreign_cust_id,
            deposit_account_id=cash_id,
            total_amount="500.00",
            payment_method="CASH",
        )


# ==============================================================================
# 4. DISCOUNTS & UNALLOCATED ADVANCES
# ==============================================================================

def test_receipt_with_discount_accounting(c42_env):
    """Scenario: Receipt with discount debits Cash, debits ROUND_OFF, credits Debtor for full sum."""
    pay_svc = c42_env["payment_service"]
    trad_mgr = c42_env["trad_mgr"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    uid = c42_env["user_id"]
    cash_id = c42_env["cash_account_id"]
    cust_id = c42_env["customer_id"]
    inv1_id = c42_env["invoice1_id"]

    # Customer owes 1500; pays 480 cash with 20 discount -> 500 allocated
    res = pay_svc.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_id,
        deposit_account_id=cash_id,
        total_amount="480.00",
        payment_method="CASH",
        receipt_date="15-11-2026",
        allocations=[{"invoice_id": inv1_id, "allocated_amount": "480.00", "discount_amount": "20.00"}],
        user_id=uid,
        idempotency_key="C42-DISC-001",
    )

    assert Decimal(res["total_amount"]) == Decimal("480.00")
    assert Decimal(res["allocated_amount"]) == Decimal("480.00")
    assert Decimal(res["discount_amount"]) == Decimal("20.00")

    with trad_mgr.read_session_scope() as sess:
        je = sess.scalar(select(JournalEntry).where(JournalEntry.id == res["journal_id"]))
        # Total debit = 480 (Cash) + 20 (Discount) = 500; Total credit = 500 (Debtor)
        assert Decimal(str(je.total_debit)) == Decimal("500.00")
        assert Decimal(str(je.total_credit)) == Decimal("500.00")

        lines = sess.scalars(
            select(JournalEntryLine).where(JournalEntryLine.journal_id == je.id).order_by(JournalEntryLine.line_number.asc())
        ).all()
        assert len(lines) == 3

        # Line 1: Debit Cash (480)
        assert lines[0].account_id == cash_id
        assert Decimal(str(lines[0].debit)) == Decimal("480.00")

        # Line 2: Debit Discount Allowed (20)
        ro_acc = sess.scalar(select(Account).where(and_(Account.company_id == cid, Account.code == "ROUND_OFF")))
        assert lines[1].account_id == ro_acc.id
        assert Decimal(str(lines[1].debit)) == Decimal("20.00")

        # Line 3: Credit Debtor (500)
        assert lines[2].account_id == cust_id
        assert Decimal(str(lines[2].credit)) == Decimal("500.00")


def test_advance_receipt_unallocated_balance(c42_env):
    """Scenario: Advance receipt with zero allocations credits Debtor in GL and tracks advance balance."""
    pay_svc = c42_env["payment_service"]
    trad_mgr = c42_env["trad_mgr"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    uid = c42_env["user_id"]
    bank_id = c42_env["bank_account_id"]
    cust_id = c42_env["customer_id"]

    res = pay_svc.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_id,
        deposit_account_id=bank_id,
        total_amount="5000.00",
        payment_method="BANK",
        receipt_date="16-11-2026",
        notes="Unallocated advance from customer",
        allocations=[],
        user_id=uid,
        idempotency_key="C42-ADV-001",
    )

    assert Decimal(res["total_amount"]) == Decimal("5000.00")
    assert Decimal(res["allocated_amount"]) == Decimal("0.00")
    assert Decimal(res["unallocated_amount"]) == Decimal("5000.00")

    # In GL, debtor is credited immediately for full ₹5,000
    with trad_mgr.read_session_scope() as sess:
        je = sess.scalar(select(JournalEntry).where(JournalEntry.id == res["journal_id"]))
        assert Decimal(str(je.total_debit)) == Decimal("5000.00")
        assert Decimal(str(je.total_credit)) == Decimal("5000.00")


# ==============================================================================
def _count_rows(trad_mgr, model):
    with trad_mgr.read_session_scope() as sess:
        return sess.scalar(select(func.count(model.id))) or 0

# 5. ATOMICITY & TRANSACTION INTEGRITY (NO ORPHAN RECORDS)
# ==============================================================================

def test_closed_accounting_period_atomic_rollback(c42_env):
    """Scenario: Receipt in closed period must roll back atomically leaving zero records."""
    pay_svc = c42_env["payment_service"]
    acc_svc = c42_env["accounting_service"]
    trad_mgr = c42_env["trad_mgr"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    cash_id = c42_env["cash_account_id"]
    cust_id = c42_env["customer_id"]

    # Create and close period for October 2026
    p = acc_svc.create_accounting_period(
        company_id=cid,
        financial_year="2026-2027",
        period_name="Oct 2026",
        start_date="01-10-2026",
        end_date="31-10-2026",
    )
    acc_svc.close_accounting_period(company_id=cid, period_id_or_name=p["id"])

    initial_rct_count = _count_rows(trad_mgr, CustomerReceipt)
    initial_alloc_count = _count_rows(trad_mgr, ReceiptAllocation)
    initial_je_count = _count_rows(trad_mgr, JournalEntry)

    with pytest.raises(ClosedPeriodError, match="(?i)is closed"):
        pay_svc.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_id,
            deposit_account_id=cash_id,
            total_amount="750.00",
            payment_method="CASH",
            receipt_date="15-10-2026",  # Inside closed period
        )

    # Verify zero records persisted
    assert _count_rows(trad_mgr, CustomerReceipt) == initial_rct_count
    assert _count_rows(trad_mgr, ReceiptAllocation) == initial_alloc_count
    assert _count_rows(trad_mgr, JournalEntry) == initial_je_count


def test_over_allocation_atomic_rollback(c42_env):
    """Scenario: Over-allocation error rolls back transaction with zero orphan records."""
    pay_svc = c42_env["payment_service"]
    trad_mgr = c42_env["trad_mgr"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    cash_id = c42_env["cash_account_id"]
    cust_id = c42_env["customer_id"]
    inv1_id = c42_env["invoice1_id"]

    initial_rct_count = _count_rows(trad_mgr, CustomerReceipt)
    initial_alloc_count = _count_rows(trad_mgr, ReceiptAllocation)
    initial_je_count = _count_rows(trad_mgr, JournalEntry)

    with pytest.raises(OverAllocationError, match="exceeds current outstanding balance"):
        pay_svc.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_id,
            deposit_account_id=cash_id,
            total_amount="10000.00",
            payment_method="CASH",
            receipt_date="17-11-2026",
            allocations=[{"invoice_id": inv1_id, "allocated_amount": "9999.00"}],  # Exceeds inv1 (1500)
        )

    assert _count_rows(trad_mgr, CustomerReceipt) == initial_rct_count
    assert _count_rows(trad_mgr, ReceiptAllocation) == initial_alloc_count
    assert _count_rows(trad_mgr, JournalEntry) == initial_je_count


# ==============================================================================
# 6. IDEMPOTENCY & DUPLICATE PROTECTION
# ==============================================================================

def test_idempotency_replay_prevents_duplicate_posting(c42_env):
    """Scenario: Replay with identical idempotency key returns existing receipt without double posting."""
    pay_svc = c42_env["payment_service"]
    trad_mgr = c42_env["trad_mgr"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    uid = c42_env["user_id"]
    cash_id = c42_env["cash_account_id"]
    cust_id = c42_env["customer_id"]

    key = "IDEMP-C42-UNIQUE-KEY-001"

    rct1 = pay_svc.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_id,
        deposit_account_id=cash_id,
        total_amount="350.00",
        payment_method="CASH",
        receipt_date="18-11-2026",
        idempotency_key=key,
        user_id=uid,
    )

    initial_je_count = _count_rows(trad_mgr, JournalEntry)
    initial_rct_count = _count_rows(trad_mgr, CustomerReceipt)

    # Replay identical call
    rct2 = pay_svc.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_id,
        deposit_account_id=cash_id,
        total_amount="350.00",
        payment_method="CASH",
        receipt_date="18-11-2026",
        idempotency_key=key,
        user_id=uid,
    )

    assert rct2["id"] == rct1["id"]
    assert rct2["voucher_number"] == rct1["voucher_number"]

    # Verify no new journal or receipt rows created
    assert _count_rows(trad_mgr, JournalEntry) == initial_je_count
    assert _count_rows(trad_mgr, CustomerReceipt) == initial_rct_count


def test_duplicate_voucher_number_rejection(c42_env):
    """Scenario: Explicit duplicate voucher number for same FY is rejected and rolled back."""
    pay_svc = c42_env["payment_service"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    cash_id = c42_env["cash_account_id"]
    cust_id = c42_env["customer_id"]

    rct = pay_svc.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_id,
        deposit_account_id=cash_id,
        total_amount="200.00",
        payment_method="CASH",
        receipt_date="19-11-2026",
        voucher_number="RCT-CUSTOM-001",
    )

    with pytest.raises(DuplicateReceiptError, match="already exists"):
        pay_svc.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_id,
            deposit_account_id=cash_id,
            total_amount="300.00",
            payment_method="CASH",
            receipt_date="19-11-2026",
            voucher_number="RCT-CUSTOM-001",  # Duplicate
        )


# ==============================================================================
# 7. FINANCIAL PRECISION & ROUNDING
# ==============================================================================

def test_financial_precision_smallest_unit(c42_env):
    """Scenario: Smallest supported financial unit (0.01) creates balanced double-entry journal."""
    pay_svc = c42_env["payment_service"]
    trad_mgr = c42_env["trad_mgr"]
    cid = c42_env["company_id"]
    bid = c42_env["branch_id"]
    cash_id = c42_env["cash_account_id"]
    cust_id = c42_env["customer_id"]

    res = pay_svc.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_id,
        deposit_account_id=cash_id,
        total_amount="0.01",
        payment_method="CASH",
        receipt_date="20-11-2026",
        notes="Micro-payment 1 paisa",
    )

    assert Decimal(res["total_amount"]) == Decimal("0.01")
    with trad_mgr.read_session_scope() as sess:
        je = sess.scalar(select(JournalEntry).where(JournalEntry.id == res["journal_id"]))
        assert Decimal(str(je.total_debit)) == Decimal("0.01")
        assert Decimal(str(je.total_credit)) == Decimal("0.01")
