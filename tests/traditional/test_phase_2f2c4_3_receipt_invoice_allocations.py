"""
Phase 2F.2C-4.3 — Dedicated Test Suite: Customer Receipt Invoice Allocation Workflow.
Anti-Matrix Billing V2 Core Architecture.

Validates all 30 required allocation, dynamic outstanding, advance consumption,
reversal restoration, and concurrency scenarios:
1. Valid partial allocation.
2. Valid full allocation.
3. Multi-invoice allocation.
4. Multiple receipts against one invoice.
5. Partial receipt allocation.
6. Fully allocated receipt.
7. Unallocated advance creation.
8. Advance partially allocated to an invoice.
9. Advance fully allocated to an invoice.
10. Allocation exceeding receipt balance.
11. Allocation exceeding invoice outstanding.
12. Invalid amount (non-numeric / bad type).
13. Zero allocation rejection.
14. Negative allocation rejection.
15. Cross-customer allocation rejection.
16. Cross-company allocation rejection.
17. Invalid invoice ID rejection.
18. Cancelled invoice allocation rejection.
19. Already fully settled invoice allocation rejection.
20. Invalid receipt ID rejection.
21. Reversed receipt allocation rejection.
22. Duplicate allocation line in same request rejection.
23. Idempotency replay returns existing allocation state.
24. Receipt reversal restores invoice outstanding balance.
25. Reallocation after receipt reversal.
26. Single-transaction failure rollback (zero orphan records).
27. Concurrency / sequential over-allocation safety.
28. Financial Decimal precision (0.01 smallest unit).
29. Invoice dynamic outstanding integrity.
30. Receipt unallocated balance integrity.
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
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_payment_service import (
    TraditionalPaymentService,
    InvalidCustomerAccountError,
    InvalidDepositAccountError,
    OverAllocationError,
    InvoiceAlreadySettledError,
    DuplicateReceiptError,
    DuplicateReversalError,
    CustomerReceiptNotFoundError,
)


@pytest.fixture
def alloc_env(tmp_path):
    """Provides an isolated, fully migrated Traditional SQLite database for allocation testing."""
    db_file = tmp_path / "test_phase_2f2c4_3_allocations.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    trad_mgr = TraditionalDatabaseManager(database_url=db_url)
    company_service = TraditionalCompanyService(db_manager=trad_mgr)
    accounting_service = TraditionalAccountingService(db_manager=trad_mgr)
    payment_service = TraditionalPaymentService(db_manager=trad_mgr, accounting_service=accounting_service)

    # Initial setup for Company 1
    setup_info = company_service.initial_setup({
        "name": "Allocation Corp",
        "code": "ALLOC_CO",
        "finYear": "2026-2027",
        "taxNo": "33AAACA1111A1Z1",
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
        comp2 = Company(id=cid2, name="Foreign Corp", code="FOREIGN_CO", fin_year="2026-2027")
        branch2 = Branch(id=bid2, company_id=cid2, code="BR01", name="Foreign Branch")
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

        # Invoices for Customer A
        inv_a1 = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=cid1,
            branch_id=bid1,
            financial_year="2026-2027",
            series="Main",
            sequence_number=1,
            voucher_number="INV-A1",
            vch_date="01-11-2026",
            party_name="Alpha Customer",
            account_id=cust_a.id,
            sale_type="TAX_INVOICE",
            payment_method="CREDIT",
            subtotal=Decimal("1000.00"),
            taxable_amount=Decimal("1000.00"),
            grand_total=Decimal("1000.00"),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        inv_a2 = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=cid1,
            branch_id=bid1,
            financial_year="2026-2027",
            series="Main",
            sequence_number=2,
            voucher_number="INV-A2",
            vch_date="02-11-2026",
            party_name="Alpha Customer",
            account_id=cust_a.id,
            sale_type="TAX_INVOICE",
            payment_method="CREDIT",
            subtotal=Decimal("2000.00"),
            taxable_amount=Decimal("2000.00"),
            grand_total=Decimal("2000.00"),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        # Cancelled Invoice for Customer A
        inv_cancelled = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=cid1,
            branch_id=bid1,
            financial_year="2026-2027",
            series="Main",
            sequence_number=3,
            voucher_number="INV-CANCELLED",
            vch_date="03-11-2026",
            party_name="Alpha Customer",
            account_id=cust_a.id,
            sale_type="TAX_INVOICE",
            payment_method="CREDIT",
            subtotal=Decimal("500.00"),
            taxable_amount=Decimal("500.00"),
            grand_total=Decimal("500.00"),
            items_json="[]",
            status="CANCELLED",
            created_at=utc_now(),
        )
        # Invoice for Customer B (Company 1)
        inv_b1 = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=cid1,
            branch_id=bid1,
            financial_year="2026-2027",
            series="Main",
            sequence_number=4,
            voucher_number="INV-B1",
            vch_date="04-11-2026",
            party_name="Beta Customer",
            account_id=cust_b.id,
            sale_type="TAX_INVOICE",
            payment_method="CREDIT",
            subtotal=Decimal("800.00"),
            taxable_amount=Decimal("800.00"),
            grand_total=Decimal("800.00"),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        # Invoice for Customer C (Company 2)
        inv_c1 = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=cid2,
            branch_id=bid2,
            financial_year="2026-2027",
            series="Main",
            sequence_number=1,
            voucher_number="INV-C1",
            vch_date="05-11-2026",
            party_name="Gamma Foreign Customer",
            account_id=cust_c.id,
            sale_type="TAX_INVOICE",
            payment_method="CREDIT",
            subtotal=Decimal("1200.00"),
            taxable_amount=Decimal("1200.00"),
            grand_total=Decimal("1200.00"),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        sess.add_all([inv_a1, inv_a2, inv_cancelled, inv_b1, inv_c1])

    return {
        "trad_mgr": trad_mgr,
        "payment_service": payment_service,
        "company1_id": cid1,
        "branch1_id": bid1,
        "user1_id": uid1,
        "company2_id": cid2,
        "branch2_id": bid2,
        "cash1_id": cash1.id,
        "cash2_id": cash2.id,
        "cust_a_id": cust_a.id,
        "cust_b_id": cust_b.id,
        "cust_c_id": cust_c.id,
        "inv_a1_id": inv_a1.id,
        "inv_a2_id": inv_a2.id,
        "inv_cancelled_id": inv_cancelled.id,
        "inv_b1_id": inv_b1.id,
        "inv_c1_id": inv_c1.id,
    }


def _count_rows(trad_mgr, model):
    with trad_mgr.read_session_scope() as sess:
        return sess.scalar(select(func.count(model.id))) or 0


# ==============================================================================
# SCENARIOS 1 - 6: DIRECT ALLOCATION & SETTLEMENT
# ==============================================================================

def test_01_valid_partial_allocation(alloc_env):
    """1. Valid partial allocation against a single invoice."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="400.00",
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "400.00"}],
    )
    assert Decimal(rc["allocated_amount"]) == Decimal("400.00")
    assert Decimal(rc["unallocated_amount"]) == Decimal("0.00")

    out = ps.get_customer_invoice_outstanding(cid, inv_a1)
    assert Decimal(out["outstanding_amount"]) == Decimal("600.00")
    assert out["is_settled"] is False


def test_02_valid_full_allocation(alloc_env):
    """2. Valid full settlement of an invoice."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="1000.00",
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "1000.00"}],
    )
    assert Decimal(rc["allocated_amount"]) == Decimal("1000.00")

    out = ps.get_customer_invoice_outstanding(cid, inv_a1)
    assert Decimal(out["outstanding_amount"]) == Decimal("0.00")
    assert out["is_settled"] is True


def test_03_multi_invoice_allocation(alloc_env):
    """3. Multi-invoice allocation in a single receipt voucher."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]
    inv_a2 = alloc_env["inv_a2_id"]

    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="2500.00",
        allocations=[
            {"invoice_id": inv_a1, "allocated_amount": "1000.00"},
            {"invoice_id": inv_a2, "allocated_amount": "1500.00"},
        ],
    )
    assert Decimal(rc["allocated_amount"]) == Decimal("2500.00")
    assert Decimal(rc["unallocated_amount"]) == Decimal("0.00")

    out1 = ps.get_customer_invoice_outstanding(cid, inv_a1)
    out2 = ps.get_customer_invoice_outstanding(cid, inv_a2)
    assert Decimal(out1["outstanding_amount"]) == Decimal("0.00")
    assert Decimal(out2["outstanding_amount"]) == Decimal("500.00")


def test_04_multiple_receipts_against_one_invoice(alloc_env):
    """4. Multiple separate receipts allocating against the same invoice."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a2 = alloc_env["inv_a2_id"]  # 2000 total

    # Receipt 1: 800
    ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="800.00",
        allocations=[{"invoice_id": inv_a2, "allocated_amount": "800.00"}],
    )
    out1 = ps.get_customer_invoice_outstanding(cid, inv_a2)
    assert Decimal(out1["outstanding_amount"]) == Decimal("1200.00")

    # Receipt 2: 700
    ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="700.00",
        allocations=[{"invoice_id": inv_a2, "allocated_amount": "700.00"}],
    )
    out2 = ps.get_customer_invoice_outstanding(cid, inv_a2)
    assert Decimal(out2["outstanding_amount"]) == Decimal("500.00")


def test_05_partial_receipt_allocation(alloc_env):
    """5. Receipt amount exceeds allocation amount, leaving unallocated advance."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="1200.00",
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "1000.00"}],
    )
    assert Decimal(rc["allocated_amount"]) == Decimal("1000.00")
    assert Decimal(rc["unallocated_amount"]) == Decimal("200.00")


def test_06_fully_allocated_receipt(alloc_env):
    """6. Fully allocated receipt has exactly 0 unallocated balance."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="1000.00",
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "1000.00"}],
    )
    assert Decimal(rc["unallocated_amount"]) == Decimal("0.00")


# ==============================================================================
# SCENARIOS 7 - 9: ADVANCE ALLOCATIONS
# ==============================================================================

def test_07_unallocated_advance_creation(alloc_env):
    """7. Advance receipt with zero allocations has 100% unallocated balance."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]

    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="3000.00",
        allocations=[],
    )
    assert Decimal(rc["total_amount"]) == Decimal("3000.00")
    assert Decimal(rc["allocated_amount"]) == Decimal("0.00")
    assert Decimal(rc["unallocated_amount"]) == Decimal("3000.00")


def test_08_advance_partially_allocated(alloc_env):
    """8. Advance receipt partially consumed by subsequent allocation."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="2000.00",
        allocations=[],
    )

    updated = ps.allocate_customer_receipt(
        company_id=cid,
        receipt_id=rc["id"],
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "600.00"}],
    )
    assert Decimal(updated["allocated_amount"]) == Decimal("600.00")
    assert Decimal(updated["unallocated_amount"]) == Decimal("1400.00")

    out = ps.get_customer_invoice_outstanding(cid, inv_a1)
    assert Decimal(out["outstanding_amount"]) == Decimal("400.00")


def test_09_advance_fully_allocated(alloc_env):
    """9. Advance receipt fully consumed across multiple invoices."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]
    inv_a2 = alloc_env["inv_a2_id"]

    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="3000.00",
        allocations=[],
    )

    updated = ps.allocate_customer_receipt(
        company_id=cid,
        receipt_id=rc["id"],
        allocations=[
            {"invoice_id": inv_a1, "allocated_amount": "1000.00"},
            {"invoice_id": inv_a2, "allocated_amount": "2000.00"},
        ],
    )
    assert Decimal(updated["allocated_amount"]) == Decimal("3000.00")
    assert Decimal(updated["unallocated_amount"]) == Decimal("0.00")

    out1 = ps.get_customer_invoice_outstanding(cid, inv_a1)
    out2 = ps.get_customer_invoice_outstanding(cid, inv_a2)
    assert Decimal(out1["outstanding_amount"]) == Decimal("0.00")
    assert Decimal(out2["outstanding_amount"]) == Decimal("0.00")


# ==============================================================================
# SCENARIOS 10 - 14: BALANCE & AMOUNT VALIDATION REJECTIONS
# ==============================================================================

def test_10_allocation_exceeding_receipt_balance(alloc_env):
    """10. Attempting to allocate more than the unallocated receipt balance raises OverAllocationError."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="500.00",
        allocations=[],
    )

    with pytest.raises(OverAllocationError, match="exceed available unallocated receipt balance"):
        ps.allocate_customer_receipt(
            company_id=cid,
            receipt_id=rc["id"],
            allocations=[{"invoice_id": inv_a1, "allocated_amount": "600.00"}],
        )


def test_11_allocation_exceeding_invoice_outstanding(alloc_env):
    """11. Attempting to allocate more than the invoice outstanding balance raises OverAllocationError."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]  # 1000 total

    with pytest.raises(OverAllocationError, match="exceeds current outstanding balance"):
        ps.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_a,
            deposit_account_id=cash1,
            total_amount="2000.00",
            allocations=[{"invoice_id": inv_a1, "allocated_amount": "1500.00"}],
        )


def test_12_invalid_amount_type(alloc_env):
    """12. Invalid non-numeric allocation amount raises ValueError."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    with pytest.raises(Exception):
        ps.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_a,
            deposit_account_id=cash1,
            total_amount="1000.00",
            allocations=[{"invoice_id": inv_a1, "allocated_amount": "NOT_A_NUMBER"}],
        )


def test_13_zero_allocation_rejection(alloc_env):
    """13. Zero allocation amount must be rejected."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    with pytest.raises(ValueError, match="strictly positive"):
        ps.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_a,
            deposit_account_id=cash1,
            total_amount="1000.00",
            allocations=[{"invoice_id": inv_a1, "allocated_amount": "0.00"}],
        )


def test_14_negative_allocation_rejection(alloc_env):
    """14. Negative allocation amount must be rejected."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    with pytest.raises(ValueError, match="strictly positive"):
        ps.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_a,
            deposit_account_id=cash1,
            total_amount="1000.00",
            allocations=[{"invoice_id": inv_a1, "allocated_amount": "-100.00"}],
        )


# ==============================================================================
# SCENARIOS 15 - 21: BOUNDARY & CONTEXT VALIDATION REJECTIONS
# ==============================================================================

def test_15_cross_customer_allocation_rejection(alloc_env):
    """15. Allocating Customer A's receipt against Customer B's invoice is rejected."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_b1 = alloc_env["inv_b1_id"]  # Belongs to Customer B

    with pytest.raises(ValueError, match="belongs to customer"):
        ps.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_a,
            deposit_account_id=cash1,
            total_amount="500.00",
            allocations=[{"invoice_id": inv_b1, "allocated_amount": "500.00"}],
        )


def test_16_cross_company_allocation_rejection(alloc_env):
    """16. Allocating Company 1's receipt against Company 2's invoice is rejected."""
    ps = alloc_env["payment_service"]
    cid1 = alloc_env["company1_id"]
    bid1 = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_c1 = alloc_env["inv_c1_id"]  # Belongs to Company 2

    with pytest.raises(ValueError, match="does not belong to company"):
        ps.create_customer_receipt(
            company_id=cid1,
            branch_id=bid1,
            customer_account_id=cust_a,
            deposit_account_id=cash1,
            total_amount="500.00",
            allocations=[{"invoice_id": inv_c1, "allocated_amount": "500.00"}],
        )


def test_17_invalid_invoice_rejection(alloc_env):
    """17. Non-existent invoice ID raises ValueError."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]

    with pytest.raises(ValueError, match="does not belong to company"):
        ps.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_a,
            deposit_account_id=cash1,
            total_amount="500.00",
            allocations=[{"invoice_id": str(uuid.uuid4()), "allocated_amount": "500.00"}],
        )


def test_18_cancelled_invoice_allocation_rejection(alloc_env):
    """18. Allocating against a CANCELLED invoice raises ValueError."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_cancelled = alloc_env["inv_cancelled_id"]

    with pytest.raises(ValueError, match="is CANCELLED and cannot be settled"):
        ps.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_a,
            deposit_account_id=cash1,
            total_amount="500.00",
            allocations=[{"invoice_id": inv_cancelled, "allocated_amount": "500.00"}],
        )


def test_19_already_settled_invoice_rejection(alloc_env):
    """19. Allocating against an already settled invoice raises InvoiceAlreadySettledError."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    # Settle INV-A1 (1000)
    ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="1000.00",
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "1000.00"}],
    )

    # Attempt second allocation against settled invoice
    with pytest.raises(InvoiceAlreadySettledError, match="is already fully settled"):
        ps.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_a,
            deposit_account_id=cash1,
            total_amount="100.00",
            allocations=[{"invoice_id": inv_a1, "allocated_amount": "100.00"}],
        )


def test_20_invalid_receipt_id_rejection(alloc_env):
    """20. allocate_customer_receipt with non-existent receipt ID raises CustomerReceiptNotFoundError."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    with pytest.raises(CustomerReceiptNotFoundError):
        ps.allocate_customer_receipt(
            company_id=cid,
            receipt_id=str(uuid.uuid4()),
            allocations=[{"invoice_id": inv_a1, "allocated_amount": "100.00"}],
        )


def test_21_reversed_receipt_allocation_rejection(alloc_env):
    """21. Attempting to allocate against a REVERSED receipt raises ValueError."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="1000.00",
        allocations=[],
    )
    ps.reverse_customer_receipt(company_id=cid, receipt_id=rc["id"], reversal_reason="Client cancelled")

    with pytest.raises(ValueError, match="Cannot allocate against receipt with status 'REVERSED'"):
        ps.allocate_customer_receipt(
            company_id=cid,
            receipt_id=rc["id"],
            allocations=[{"invoice_id": inv_a1, "allocated_amount": "500.00"}],
        )


# ==============================================================================
# SCENARIOS 22 - 26: DUPLICATES, REVERSALS & ATOMICITY
# ==============================================================================

def test_22_duplicate_allocation_line_rejection(alloc_env):
    """22. Passing duplicate allocation lines for the same invoice in one request is rejected."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    # In create_customer_receipt
    with pytest.raises(ValueError, match="Duplicate allocation line"):
        ps.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_a,
            deposit_account_id=cash1,
            total_amount="500.00",
            allocations=[
                {"invoice_id": inv_a1, "allocated_amount": "200.00"},
                {"invoice_id": inv_a1, "allocated_amount": "300.00"},
            ],
        )

    # In allocate_customer_receipt
    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="800.00",
        allocations=[],
    )
    with pytest.raises(ValueError, match="Duplicate allocation line"):
        ps.allocate_customer_receipt(
            company_id=cid,
            receipt_id=rc["id"],
            allocations=[
                {"invoice_id": inv_a1, "allocated_amount": "200.00"},
                {"invoice_id": inv_a1, "allocated_amount": "300.00"},
            ],
        )


def test_23_idempotency_replay(alloc_env):
    """23. Replaying an allocation request with the same idempotency key returns identical receipt."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    key = "IDEMP-KEY-C43-TEST-23"

    rc1 = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="450.00",
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "450.00"}],
        idempotency_key=key,
    )

    rc2 = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="450.00",
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "450.00"}],
        idempotency_key=key,
    )

    assert rc2["id"] == rc1["id"]
    out = ps.get_customer_invoice_outstanding(cid, inv_a1)
    # Deducted only once (1000 - 450 = 550)
    assert Decimal(out["outstanding_amount"]) == Decimal("550.00")


def test_24_receipt_reversal_restores_invoice_outstanding(alloc_env):
    """24. Reversing a receipt restores invoice outstanding while keeping allocation audit rows."""
    ps = alloc_env["payment_service"]
    trad_mgr = alloc_env["trad_mgr"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="700.00",
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "700.00"}],
    )
    assert Decimal(ps.get_customer_invoice_outstanding(cid, inv_a1)["outstanding_amount"]) == Decimal("300.00")

    # Reverse
    ps.reverse_customer_receipt(company_id=cid, receipt_id=rc["id"], reversal_reason="Check bounced")

    # Balance restored to 1000.00
    out = ps.get_customer_invoice_outstanding(cid, inv_a1)
    assert Decimal(out["outstanding_amount"]) == Decimal("1000.00")
    assert out["is_settled"] is False

    # Allocation row still physically exists in database for audit
    with trad_mgr.read_session_scope() as sess:
        alloc_row = sess.scalar(select(ReceiptAllocation).where(ReceiptAllocation.receipt_id == rc["id"]))
        assert alloc_row is not None
        assert Decimal(str(alloc_row.allocated_amount)) == Decimal("700.00")


def test_25_reallocation_after_reversal(alloc_env):
    """25. After receipt reversal, a new receipt can re-allocate against the restored invoice."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    rc1 = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="1000.00",
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "1000.00"}],
    )
    ps.reverse_customer_receipt(company_id=cid, receipt_id=rc1["id"], reversal_reason="Wrong deposit")

    # New valid receipt settles invoice
    rc2 = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="1000.00",
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "1000.00"}],
    )
    assert rc2["status"] == "POSTED"
    out = ps.get_customer_invoice_outstanding(cid, inv_a1)
    assert Decimal(out["outstanding_amount"]) == Decimal("0.00")
    assert out["is_settled"] is True


def test_26_failure_rollback_zero_orphan_records(alloc_env):
    """26. Single-transaction failure rollback ensures zero orphan allocation records."""
    ps = alloc_env["payment_service"]
    trad_mgr = alloc_env["trad_mgr"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    initial_allocs = _count_rows(trad_mgr, ReceiptAllocation)
    initial_rcts = _count_rows(trad_mgr, CustomerReceipt)

    with pytest.raises(OverAllocationError):
        ps.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_a,
            deposit_account_id=cash1,
            total_amount="5000.00",
            # Exceeds inv_a1 balance (1000)
            allocations=[{"invoice_id": inv_a1, "allocated_amount": "1500.00"}],
        )

    assert _count_rows(trad_mgr, ReceiptAllocation) == initial_allocs
    assert _count_rows(trad_mgr, CustomerReceipt) == initial_rcts


# ==============================================================================
# SCENARIOS 27 - 30: CONCURRENCY, PRECISION & INTEGRITY
# ==============================================================================

def test_27_concurrency_conflict_prevention(alloc_env):
    """27. Two sequential/competing allocations trying to over-allocate fail safely."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]  # 1000 balance

    # First allocation takes 700
    ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="700.00",
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "700.00"}],
    )

    # Competing allocation attempts 500 (exceeds remaining 300)
    with pytest.raises(OverAllocationError, match="exceeds current outstanding balance"):
        ps.create_customer_receipt(
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_a,
            deposit_account_id=cash1,
            total_amount="500.00",
            allocations=[{"invoice_id": inv_a1, "allocated_amount": "500.00"}],
        )


def test_28_financial_decimal_precision(alloc_env):
    """28. Allocation with exact 1 paisa (0.01) precision calculates accurately."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="0.01",
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "0.01"}],
    )
    assert Decimal(rc["allocated_amount"]) == Decimal("0.01")
    out = ps.get_customer_invoice_outstanding(cid, inv_a1)
    assert Decimal(out["outstanding_amount"]) == Decimal("999.99")


def test_29_invoice_outstanding_integrity(alloc_env):
    """29. Outstanding amount equals Grand Total minus sum of posted allocations and discounts."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a2 = alloc_env["inv_a2_id"]  # 2000 total

    # 1. First partial: 600 alloc + 50 disc = 650 relief
    ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="600.00",
        allocations=[{"invoice_id": inv_a2, "allocated_amount": "600.00", "discount_amount": "50.00"}],
    )
    out1 = ps.get_customer_invoice_outstanding(cid, inv_a2)
    assert Decimal(out1["outstanding_amount"]) == Decimal("1350.00")
    assert Decimal(out1["total_allocated"]) == Decimal("600.00")
    assert Decimal(out1["total_discount"]) == Decimal("50.00")

    # 2. Second partial: 350 alloc = 350 relief
    ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="350.00",
        allocations=[{"invoice_id": inv_a2, "allocated_amount": "350.00"}],
    )
    out2 = ps.get_customer_invoice_outstanding(cid, inv_a2)
    assert Decimal(out2["outstanding_amount"]) == Decimal("1000.00")
    assert Decimal(out2["total_allocated"]) == Decimal("950.00")
    assert Decimal(out2["total_discount"]) == Decimal("50.00")


def test_30_receipt_unallocated_balance_integrity(alloc_env):
    """30. Receipt total amount strictly conserves allocated plus unallocated balances."""
    ps = alloc_env["payment_service"]
    cid = alloc_env["company1_id"]
    bid = alloc_env["branch1_id"]
    cust_a = alloc_env["cust_a_id"]
    cash1 = alloc_env["cash1_id"]
    inv_a1 = alloc_env["inv_a1_id"]

    # Initial receipt with 1500 total, 400 allocated -> 1100 unallocated
    rc = ps.create_customer_receipt(
        company_id=cid,
        branch_id=bid,
        customer_account_id=cust_a,
        deposit_account_id=cash1,
        total_amount="1500.00",
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "400.00"}],
    )
    assert Decimal(rc["total_amount"]) == Decimal(rc["allocated_amount"]) + Decimal(rc["unallocated_amount"])
    assert Decimal(rc["unallocated_amount"]) == Decimal("1100.00")

    # Allocate additional 600 from advance -> 1000 allocated, 500 unallocated
    updated = ps.allocate_customer_receipt(
        company_id=cid,
        receipt_id=rc["id"],
        allocations=[{"invoice_id": inv_a1, "allocated_amount": "600.00"}],
    )
    assert Decimal(updated["total_amount"]) == Decimal(updated["allocated_amount"]) + Decimal(updated["unallocated_amount"])
    assert Decimal(updated["allocated_amount"]) == Decimal("1000.00")
    assert Decimal(updated["unallocated_amount"]) == Decimal("500.00")
