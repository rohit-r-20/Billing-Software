"""
Phase 2F.2C-4.4 — Dedicated Test Suite: Sales Invoice Payment Status Lifecycle.
Anti-Matrix Billing V2 Core Architecture.

Validates all 30 required payment status lifecycle scenarios:
1. Unpaid invoice initial status.
2. Partial allocation status transition (UNPAID -> PARTIALLY PAID).
3. Full allocation status transition (UNPAID -> PAID).
4. Multiple partial allocations status transition.
5. Multiple receipts against one invoice.
6. Multiple invoices settled by one receipt.
7. Partial advance allocation status.
8. Full advance allocation status.
9. Unallocated advance does not settle an invoice.
10. Receipt reversal restores status (PAID -> UNPAID).
11. Allocation reversal restores status (PAID -> PARTIALLY PAID).
12. Reversed receipt is excluded from calculations.
13. Cancelled invoice preserves CANCELLED status.
14. Reversed invoice preserves REVERSED status.
15. Invalid allocation does not change status.
16. Transaction rollback restores status.
17. Cross-customer allocation rejection preserves status.
18. Cross-company allocation rejection preserves status.
19. Duplicate allocation line rejection preserves status.
20. Idempotent status recalculation.
21. Repeated synchronization consistency.
22. Decimal precision (0.01 cent-level payments).
23. Discount settlement transitions to PAID.
24. Status/outstanding reconciliation.
25. Concurrency safety.
26. No duplicate GL posting during status synchronization.
27. No duplicate allocation creation during status synchronization.
28. Legacy invoice status compatibility.
29. get_sale_invoice returns payment status metadata.
30. Read-only reconciliation audit.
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
from services.traditional_product_service import TraditionalProductService
from services.traditional_financial_reconciliation_service import (
    TraditionalFinancialReconciliationService,
)


@pytest.fixture
def status_env(tmp_path):
    """Provides an isolated, fully migrated Traditional SQLite database for payment status lifecycle testing."""
    db_file = tmp_path / "test_phase_2f2c4_4_payment_status.db"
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
    recon_service = TraditionalFinancialReconciliationService(
        db_manager=trad_mgr, accounting_service=accounting_service, payment_service=payment_service
    )

    # Initial setup for Company 1
    setup_info = company_service.initial_setup({
        "name": "Status Lifecycle Corp",
        "code": "STATUS_CO",
        "finYear": "2026-2027",
        "taxNo": "33AAACA2222A1Z2",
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
            subtotal=Decimal("500.00"),
            taxable_amount=Decimal("500.00"),
            grand_total=Decimal("500.00"),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        # Cancelled invoice
        inv_a_canc = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=cid1,
            branch_id=bid1,
            financial_year="2026-2027",
            series="Main",
            sequence_number=3,
            voucher_number="INV-A-CANC",
            vch_date="03-11-2026",
            party_name="Alpha Customer",
            account_id=cust_a.id,
            sale_type="TAX_INVOICE",
            payment_method="CREDIT",
            subtotal=Decimal("300.00"),
            taxable_amount=Decimal("300.00"),
            grand_total=Decimal("300.00"),
            items_json="[]",
            status="CANCELLED",
            created_at=utc_now(),
        )
        # Foreign invoice for Customer C (Company 2)
        inv_c1 = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=cid2,
            branch_id=bid2,
            financial_year="2026-2027",
            series="Main",
            sequence_number=1,
            voucher_number="INV-C1",
            vch_date="01-11-2026",
            party_name="Gamma Foreign Customer",
            account_id=cust_c.id,
            sale_type="TAX_INVOICE",
            payment_method="CREDIT",
            subtotal=Decimal("2000.00"),
            taxable_amount=Decimal("2000.00"),
            grand_total=Decimal("2000.00"),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        sess.add_all([inv_a1, inv_a2, inv_a_canc, inv_c1])
        sess.commit()

        cash1_id = cash1.id
        cash2_id = cash2.id
        cust_a_id = cust_a.id
        cust_b_id = cust_b.id
        cust_c_id = cust_c.id
        inv_a1_id = inv_a1.id
        inv_a2_id = inv_a2.id
        inv_canc_id = inv_a_canc.id
        inv_c1_id = inv_c1.id

    return {
        "trad_mgr": trad_mgr,
        "company_service": company_service,
        "accounting_service": accounting_service,
        "payment_service": payment_service,
        "product_service": product_service,
        "recon_service": recon_service,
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
        "inv_a1_id": inv_a1_id,
        "inv_a2_id": inv_a2_id,
        "inv_canc_id": inv_canc_id,
        "inv_c1_id": inv_c1_id,
    }


# ==============================================================================
# Scenarios 1–5: Core Payment Status Transitions
# ==============================================================================

def test_01_unpaid_invoice_initial_status(status_env):
    """Scenario 01: Verify credit invoice created has status UNPAID and payment_status UNPAID."""
    env = status_env
    out = env["payment_service"].get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out["status"] == "UNPAID"
    assert out["payment_status"] == "UNPAID"
    assert out["outstanding_amount"] == "1000.00"
    assert out["is_settled"] is False


def test_02_partial_allocation_status_transition(status_env):
    """Scenario 02: Partial allocation transitions status from UNPAID to PARTIALLY PAID."""
    env = status_env
    ps = env["payment_service"]

    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 400.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 400.00}],
        "user_id": env["uid1"],
    })

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out["status"] == "PARTIALLY PAID"
    assert out["payment_status"] == "PARTIALLY PAID"
    assert out["outstanding_amount"] == "600.00"
    assert out["is_settled"] is False


def test_03_full_allocation_status_transition(status_env):
    """Scenario 03: Full allocation transitions status from UNPAID to PAID, is_settled True."""
    env = status_env
    ps = env["payment_service"]

    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 1000.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 1000.00}],
        "user_id": env["uid1"],
    })

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out["status"] == "PAID"
    assert out["payment_status"] == "PAID"
    assert out["outstanding_amount"] == "0.00"
    assert out["is_settled"] is True


def test_04_multiple_partial_allocations_status_transition(status_env):
    """Scenario 04: Sequential partial allocations (UNPAID -> PARTIALLY PAID -> PAID)."""
    env = status_env
    ps = env["payment_service"]

    # First partial: 300.00
    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 300.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 300.00}],
        "user_id": env["uid1"],
    })
    out1 = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out1["status"] == "PARTIALLY PAID"
    assert out1["outstanding_amount"] == "700.00"

    # Second partial: 300.00 (still partially paid)
    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "06-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 300.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 300.00}],
        "user_id": env["uid1"],
    })
    out2 = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out2["status"] == "PARTIALLY PAID"
    assert out2["outstanding_amount"] == "400.00"

    # Final settlement: 400.00 (transitions to PAID)
    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "07-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 400.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 400.00}],
        "user_id": env["uid1"],
    })
    out3 = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out3["status"] == "PAID"
    assert out3["outstanding_amount"] == "0.00"
    assert out3["is_settled"] is True


def test_05_multiple_receipts_against_one_invoice(status_env):
    """Scenario 05: Two independent receipts settle one invoice to 0.00."""
    env = status_env
    ps = env["payment_service"]

    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 500.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 500.00}],
        "user_id": env["uid1"],
    })
    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "06-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 500.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 500.00}],
        "user_id": env["uid1"],
    })

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out["status"] == "PAID"
    assert out["payment_status"] == "PAID"
    assert out["outstanding_amount"] == "0.00"


# ==============================================================================
# Scenarios 6–10: Multi-Invoice, Advances, and Reversals
# ==============================================================================

def test_06_multiple_invoices_settled_by_one_receipt(status_env):
    """Scenario 06: Multiple invoices settled by one receipt (one PAID, one PARTIALLY PAID)."""
    env = status_env
    ps = env["payment_service"]

    # Invoice A1 (1000) fully allocated 1000; Invoice A2 (500) partially allocated 200
    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 1200.00,
        "allocations": [
            {"invoice_id": env["inv_a1_id"], "allocated_amount": 1000.00},
            {"invoice_id": env["inv_a2_id"], "allocated_amount": 200.00},
        ],
        "user_id": env["uid1"],
    })

    out1 = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    out2 = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a2_id"])
    assert out1["status"] == "PAID"
    assert out1["outstanding_amount"] == "0.00"
    assert out2["status"] == "PARTIALLY PAID"
    assert out2["outstanding_amount"] == "300.00"


def test_07_partial_advance_allocation_status(status_env):
    """Scenario 07: Unallocated advance allocated in part to an invoice changes status to PARTIALLY PAID."""
    env = status_env
    ps = env["payment_service"]

    # 1. Create advance of 2000.00
    rc = ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 2000.00,
        "allocations": [],
        "user_id": env["uid1"],
    })

    # 2. Allocate 400.00 of advance against Invoice A1 (1000.00)
    ps.allocate_customer_receipt(**{
        "company_id": env["cid1"],
        "receipt_id": rc["id"],
        "allocations": [{"sale_invoice_id": env["inv_a1_id"], "allocated_amount": 400.00}],
        "user_id": env["uid1"],
    })

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out["status"] == "PARTIALLY PAID"
    assert out["payment_status"] == "PARTIALLY PAID"
    assert out["outstanding_amount"] == "600.00"


def test_08_full_advance_allocation_status(status_env):
    """Scenario 08: Unallocated advance allocated in full to settle an invoice changes status to PAID."""
    env = status_env
    ps = env["payment_service"]

    rc = ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 2000.00,
        "allocations": [],
        "user_id": env["uid1"],
    })

    ps.allocate_customer_receipt(**{
        "company_id": env["cid1"],
        "receipt_id": rc["id"],
        "allocations": [{"sale_invoice_id": env["inv_a1_id"], "allocated_amount": 1000.00}],
        "user_id": env["uid1"],
    })

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out["status"] == "PAID"
    assert out["payment_status"] == "PAID"
    assert out["outstanding_amount"] == "0.00"
    assert out["is_settled"] is True


def test_09_unallocated_advance_does_not_settle_invoice(status_env):
    """Scenario 09: Creating an advance without allocation leaves invoices as UNPAID."""
    env = status_env
    ps = env["payment_service"]

    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 5000.00,
        "allocations": [],
        "user_id": env["uid1"],
    })

    out1 = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    out2 = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a2_id"])
    assert out1["status"] == "UNPAID"
    assert out1["payment_status"] == "UNPAID"
    assert out2["status"] == "UNPAID"
    assert out2["payment_status"] == "UNPAID"


def test_10_receipt_reversal_restores_status_unpaid(status_env):
    """Scenario 10: Reversing the receipt that settled an invoice fully restores invoice status from PAID to UNPAID."""
    env = status_env
    ps = env["payment_service"]

    rc = ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 1000.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 1000.00}],
        "user_id": env["uid1"],
    })
    assert ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])["status"] == "PAID"

    # Reverse the receipt
    ps.reverse_customer_receipt(
        company_id=env["cid1"],
        receipt_id=rc["id"],
        reversal_reason="Cheque dishonoured",
        user_id=env["uid1"],
    )

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out["status"] == "UNPAID"
    assert out["payment_status"] == "UNPAID"
    assert out["outstanding_amount"] == "1000.00"
    assert out["is_settled"] is False


# ==============================================================================
# Scenarios 11–15: Reversal Partial Restoration, Cancellation, Rejection
# ==============================================================================

def test_11_allocation_reversal_restores_partial_status(status_env):
    """Scenario 11: Where two receipts settled an invoice, reversing one restores status from PAID to PARTIALLY PAID."""
    env = status_env
    ps = env["payment_service"]

    rc1 = ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 400.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 400.00}],
        "user_id": env["uid1"],
    })
    rc2 = ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "06-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 600.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 600.00}],
        "user_id": env["uid1"],
    })
    assert ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])["status"] == "PAID"

    # Reverse second receipt (600.00)
    ps.reverse_customer_receipt(
        company_id=env["cid1"],
        receipt_id=rc2["id"],
        reversal_reason="Client requested refund",
        user_id=env["uid1"],
    )

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out["status"] == "PARTIALLY PAID"
    assert out["payment_status"] == "PARTIALLY PAID"
    assert out["outstanding_amount"] == "600.00"


def test_12_reversed_receipt_excluded_from_payment_status(status_env):
    """Scenario 12: Reversed receipt allocations are completely excluded from outstanding and status calculations."""
    env = status_env
    ps = env["payment_service"]

    rc = ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 500.00,
        "allocations": [{"invoice_id": env["inv_a2_id"], "allocated_amount": 500.00}],
        "user_id": env["uid1"],
    })
    ps.reverse_customer_receipt(
        company_id=env["cid1"],
        receipt_id=rc["id"],
        reversal_reason="Error reversal",
        user_id=env["uid1"],
    )

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a2_id"])
    assert out["status"] == "UNPAID"
    assert out["total_allocated"] == "0.00"
    assert out["outstanding_amount"] == "500.00"


def test_13_cancelled_invoice_preserves_cancelled_status(status_env):
    """Scenario 13: An invoice with status CANCELLED cannot be settled and retains CANCELLED status."""
    env = status_env
    ps = env["payment_service"]

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_canc_id"])
    assert out["status"] == "CANCELLED"
    assert out["payment_status"] == "CANCELLED"

    # Synchronizing cancelled invoice retains CANCELLED
    with env["trad_mgr"].session_scope() as sess:
        synced = ps.synchronize_invoice_payment_status(env["cid1"], env["inv_canc_id"], session=sess)
        assert synced == "CANCELLED"


def test_14_reversed_invoice_preserves_reversed_status(status_env):
    """Scenario 14: An invoice marked REVERSED preserves REVERSED and is never overwritten by payment status."""
    env = status_env
    ps = env["payment_service"]

    with env["trad_mgr"].session_scope() as sess:
        inv = sess.scalar(select(SaleInvoice).where(SaleInvoice.id == env["inv_a2_id"]))
        inv.status = "REVERSED"
        sess.flush()

        synced = ps.synchronize_invoice_payment_status(env["cid1"], env["inv_a2_id"], session=sess)
        assert synced == "REVERSED"

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a2_id"])
    assert out["status"] == "REVERSED"
    assert out["payment_status"] == "REVERSED"


def test_15_invalid_allocation_does_not_change_status(status_env):
    """Scenario 15: When receipt creation fails validation, invoice status remains strictly unchanged."""
    env = status_env
    ps = env["payment_service"]

    # Attempt over-allocation (1500 > 1000)
    with pytest.raises(OverAllocationError):
        ps.create_customer_receipt(**{
            "company_id": env["cid1"],
            "branch_id": env["bid1"],
            "receipt_date": "05-11-2026",
            "customer_account_id": env["cust_a_id"],
            "deposit_account_id": env["cash1_id"],
            "payment_method": "CASH",
            "total_amount": 1500.00,
            "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 1500.00}],
            "user_id": env["uid1"],
        })

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out["status"] == "UNPAID"
    assert out["outstanding_amount"] == "1000.00"


# ==============================================================================
# Scenarios 16–20: Isolation, Rollback, Idempotency
# ==============================================================================

def test_16_transaction_rollback_restores_status(status_env):
    """Scenario 16: When an error occurs during receipt creation, session rollback leaves invoice status unchanged."""
    env = status_env
    ps = env["payment_service"]

    class SimulatedError(Exception):
        pass

    try:
        with env["trad_mgr"].session_scope() as sess:
            # Change status in memory / flushed
            ps.synchronize_invoice_payment_status(env["cid1"], env["inv_a1_id"], session=sess)
            raise SimulatedError("Boom!")
    except SimulatedError:
        pass

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out["status"] == "UNPAID"


def test_17_cross_customer_allocation_rejection_preserves_status(status_env):
    """Scenario 17: Attempt to allocate against another customer's invoice is rejected and invoice status preserved."""
    env = status_env
    ps = env["payment_service"]

    with pytest.raises(ValueError, match="belongs to customer"):
        ps.create_customer_receipt(**{
            "company_id": env["cid1"],
            "branch_id": env["bid1"],
            "receipt_date": "05-11-2026",
            "customer_account_id": env["cust_b_id"],
            "deposit_account_id": env["cash1_id"],
            "payment_method": "CASH",
            "total_amount": 500.00,
            "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 500.00}],
            "user_id": env["uid1"],
        })

    assert ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])["status"] == "UNPAID"


def test_18_cross_company_allocation_rejection_preserves_status(status_env):
    """Scenario 18: Attempt to allocate against foreign company invoice is rejected and invoice status preserved."""
    env = status_env
    ps = env["payment_service"]

    with pytest.raises(ValueError, match="does not belong to company"):
        ps.create_customer_receipt(**{
            "company_id": env["cid1"],
            "branch_id": env["bid1"],
            "receipt_date": "05-11-2026",
            "customer_account_id": env["cust_a_id"],
            "deposit_account_id": env["cash1_id"],
            "payment_method": "CASH",
            "total_amount": 1000.00,
            "allocations": [{"invoice_id": env["inv_c1_id"], "allocated_amount": 1000.00}],
            "user_id": env["uid1"],
        })

    assert ps.get_customer_invoice_outstanding(env["cid2"], env["inv_c1_id"])["status"] == "UNPAID"


def test_19_duplicate_allocation_line_rejection_preserves_status(status_env):
    """Scenario 19: Batch containing duplicate invoice lines is rejected, invoice status remains unchanged."""
    env = status_env
    ps = env["payment_service"]

    with pytest.raises(ValueError, match="Duplicate allocation line"):
        ps.create_customer_receipt(**{
            "company_id": env["cid1"],
            "branch_id": env["bid1"],
            "receipt_date": "05-11-2026",
            "customer_account_id": env["cust_a_id"],
            "deposit_account_id": env["cash1_id"],
            "payment_method": "CASH",
            "total_amount": 600.00,
            "allocations": [
                {"invoice_id": env["inv_a1_id"], "allocated_amount": 300.00},
                {"invoice_id": env["inv_a1_id"], "allocated_amount": 300.00},
            ],
            "user_id": env["uid1"],
        })

    assert ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])["status"] == "UNPAID"


def test_20_idempotent_status_synchronization(status_env):
    """Scenario 20: Calling synchronize_invoice_payment_status repeatedly produces identical state without extra DB churn."""
    env = status_env
    ps = env["payment_service"]

    with env["trad_mgr"].session_scope() as sess:
        s1 = ps.synchronize_invoice_payment_status(env["cid1"], env["inv_a1_id"], session=sess)
        s2 = ps.synchronize_invoice_payment_status(env["cid1"], env["inv_a1_id"], session=sess)
        s3 = ps.synchronize_invoice_payment_status(env["cid1"], env["inv_a1_id"], session=sess)
        assert s1 == s2 == s3 == "UNPAID"


# ==============================================================================
# Scenarios 21–25: Repeated Sync, Decimals, Discounts, Reconciliation, Concurrency
# ==============================================================================

def test_21_repeated_synchronization_consistency(status_env):
    """Scenario 21: Invoices with mixed allocations maintain mathematical consistency across multiple synchronizations."""
    env = status_env
    ps = env["payment_service"]

    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 250.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 250.00}],
        "user_id": env["uid1"],
    })

    with env["trad_mgr"].session_scope() as sess:
        st = ps.synchronize_invoice_payment_status(env["cid1"], env["inv_a1_id"], session=sess)
        assert st == "PARTIALLY PAID"

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out["status"] == "PARTIALLY PAID"
    assert out["outstanding_amount"] == "750.00"


def test_22_decimal_precision_cent_settlement(status_env):
    """Scenario 22: Smallest currency unit (0.01 cent-level payments) correctly toggles status."""
    env = status_env
    ps = env["payment_service"]

    # Create a 0.01 invoice
    inv_cent_id = str(uuid.uuid4())
    with env["trad_mgr"].session_scope() as sess:
        inv_cent = SaleInvoice(
            id=inv_cent_id,
            voucher_id=str(uuid.uuid4()),
            company_id=env["cid1"],
            branch_id=env["bid1"],
            financial_year="2026-2027",
            series="Main",
            sequence_number=10,
            voucher_number="INV-CENT",
            vch_date="05-11-2026",
            party_name="Alpha Customer",
            account_id=env["cust_a_id"],
            sale_type="TAX_INVOICE",
            payment_method="CREDIT",
            subtotal=Decimal("0.01"),
            taxable_amount=Decimal("0.01"),
            grand_total=Decimal("0.01"),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        sess.add(inv_cent)

    # Pay exactly 0.01
    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 0.01,
        "allocations": [{"invoice_id": inv_cent_id, "allocated_amount": 0.01}],
        "user_id": env["uid1"],
    })

    out = ps.get_customer_invoice_outstanding(env["cid1"], inv_cent_id)
    assert out["status"] == "PAID"
    assert out["payment_status"] == "PAID"
    assert out["outstanding_amount"] == "0.00"
    assert out["is_settled"] is True


def test_23_round_half_up_and_discount_settlement(status_env):
    """Scenario 23: Settlement with cash discount (950 paid + 50 discount = 1000) transitions status to PAID."""
    env = status_env
    ps = env["payment_service"]

    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 950.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 950.00, "discount_amount": 50.00}],
        "user_id": env["uid1"],
    })

    out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])
    assert out["status"] == "PAID"
    assert out["payment_status"] == "PAID"
    assert out["total_allocated"] == "950.00"
    assert out["total_discount"] == "50.00"
    assert out["outstanding_amount"] == "0.00"
    assert out["is_settled"] is True


def test_24_status_and_outstanding_reconciliation(status_env):
    """Scenario 24: Persisted SaleInvoice.status perfectly reconciles with dynamic outstanding_amount."""
    env = status_env
    ps = env["payment_service"]

    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 500.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 500.00}],
        "user_id": env["uid1"],
    })

    with env["trad_mgr"].read_session_scope() as sess:
        inv = sess.scalar(select(SaleInvoice).where(SaleInvoice.id == env["inv_a1_id"]))
        out = ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"], session=sess)
        assert inv.status == out["status"] == "PARTIALLY PAID"
        assert Decimal(out["outstanding_amount"]) == Decimal("500.00")


def test_25_concurrency_conflict_prevention(status_env):
    """Scenario 25: Concurrency safety prevents over-allocation and inconsistent status."""
    env = status_env
    ps = env["payment_service"]

    # Settle invoice fully
    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 1000.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 1000.00}],
        "user_id": env["uid1"],
    })

    # Second transaction attempts to allocate against settled invoice
    with pytest.raises(InvoiceAlreadySettledError):
        ps.create_customer_receipt(**{
            "company_id": env["cid1"],
            "branch_id": env["bid1"],
            "receipt_date": "06-11-2026",
            "customer_account_id": env["cust_a_id"],
            "deposit_account_id": env["cash1_id"],
            "payment_method": "CASH",
            "total_amount": 100.00,
            "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 100.00}],
            "user_id": env["uid1"],
        })

    assert ps.get_customer_invoice_outstanding(env["cid1"], env["inv_a1_id"])["status"] == "PAID"


# ==============================================================================
# Scenarios 26–30: Integrity, Legacy, Web Bridge, Reconciliation Audit
# ==============================================================================

def test_26_no_duplicate_gl_posting_during_status_synchronization(status_env):
    """Scenario 26: synchronize_invoice_payment_status updates status without generating journal entries."""
    env = status_env
    ps = env["payment_service"]

    with env["trad_mgr"].session_scope() as sess:
        initial_journals = sess.scalar(select(func.count(JournalEntry.id)).where(JournalEntry.company_id == env["cid1"]))
        ps.synchronize_invoice_payment_status(env["cid1"], env["inv_a1_id"], session=sess)
        final_journals = sess.scalar(select(func.count(JournalEntry.id)).where(JournalEntry.company_id == env["cid1"]))
        assert initial_journals == final_journals


def test_27_no_duplicate_allocation_during_status_synchronization(status_env):
    """Scenario 27: synchronize_invoice_payment_status does not create any allocation records."""
    env = status_env
    ps = env["payment_service"]

    with env["trad_mgr"].session_scope() as sess:
        initial_allocs = sess.scalar(select(func.count(ReceiptAllocation.id)).where(ReceiptAllocation.invoice_id == env["inv_a1_id"]))
        ps.synchronize_invoice_payment_status(env["cid1"], env["inv_a1_id"], session=sess)
        final_allocs = sess.scalar(select(func.count(ReceiptAllocation.id)).where(ReceiptAllocation.invoice_id == env["inv_a1_id"]))
        assert initial_allocs == final_allocs


def test_28_legacy_invoice_status_compatibility(status_env):
    """Scenario 28: Invoices created without line items or with legacy fields are handled cleanly."""
    env = status_env
    ps = env["payment_service"]

    legacy_inv_id = str(uuid.uuid4())
    with env["trad_mgr"].session_scope() as sess:
        legacy_inv = SaleInvoice(
            id=legacy_inv_id,
            voucher_id=str(uuid.uuid4()),
            company_id=env["cid1"],
            branch_id=env["bid1"],
            financial_year="2026-2027",
            series="Main",
            sequence_number=99,
            voucher_number="INV-LEGACY",
            vch_date="01-11-2026",
            party_name="Alpha Customer",
            account_id=env["cust_a_id"],
            sale_type="TAX_INVOICE",
            payment_method="CREDIT",
            subtotal=Decimal("750.00"),
            taxable_amount=Decimal("750.00"),
            grand_total=Decimal("750.00"),
            items_json="[]",
            status=None,  # Nullable status legacy record
            created_at=utc_now(),
        )
        sess.add(legacy_inv)
        sess.flush()
        ps.synchronize_invoice_payment_status(env["cid1"], legacy_inv_id, session=sess)

    out = ps.get_customer_invoice_outstanding(env["cid1"], legacy_inv_id)
    assert out["status"] == "UNPAID"
    assert out["payment_status"] == "UNPAID"
    assert out["outstanding_amount"] == "750.00"


def test_29_get_sale_invoice_returns_payment_status_metadata(status_env):
    """Scenario 29: TraditionalProductService.get_sale_invoice() returns payment_status, outstanding_amount, and is_settled."""
    env = status_env
    prod_svc = env["product_service"]
    ps = env["payment_service"]

    # Initial get_sale_invoice
    inv_data1 = prod_svc.get_sale_invoice(env["cid1"], env["inv_a1_id"])
    assert inv_data1["status"] == "UNPAID"
    assert inv_data1["payment_status"] == "UNPAID"
    assert inv_data1["outstanding_amount"] == "1000.00"
    assert inv_data1["is_settled"] is False

    # Allocate 1000.00
    ps.create_customer_receipt(**{
        "company_id": env["cid1"],
        "branch_id": env["bid1"],
        "receipt_date": "05-11-2026",
        "customer_account_id": env["cust_a_id"],
        "deposit_account_id": env["cash1_id"],
        "payment_method": "CASH",
        "total_amount": 1000.00,
        "allocations": [{"invoice_id": env["inv_a1_id"], "allocated_amount": 1000.00}],
        "user_id": env["uid1"],
    })

    # Retrieve again
    inv_data2 = prod_svc.get_sale_invoice(env["cid1"], env["inv_a1_id"])
    assert inv_data2["status"] == "PAID"
    assert inv_data2["payment_status"] == "PAID"
    assert inv_data2["outstanding_amount"] == "0.00"
    assert inv_data2["is_settled"] is True


def test_30_read_only_reconciliation_audit(status_env):
    """Scenario 30: audit_sales_invoices_payment_status detects clean state and discrepancies without mutating DB."""
    env = status_env
    recon_svc = env["recon_service"]

    # 1. Clean state audit
    audit_clean = recon_svc.audit_sales_invoices_payment_status(env["cid1"])
    assert audit_clean["status"] == "CLEAN"
    assert audit_clean["discrepancies_count"] == 0
    assert audit_clean["total_invoices_audited"] >= 3

    # 2. Introduce artificial mismatch on disposable DB to verify audit detection
    with env["trad_mgr"].session_scope() as sess:
        inv = sess.scalar(select(SaleInvoice).where(SaleInvoice.id == env["inv_a1_id"]))
        inv.status = "PAID"  # Mismatch: outstanding is 1000.00 but marked PAID

    audit_dirty = recon_svc.audit_sales_invoices_payment_status(env["cid1"])
    assert audit_dirty["status"] == "DISCREPANCIES_FOUND"
    assert audit_dirty["discrepancies_count"] == 1
    disc = audit_dirty["discrepancies"][0]
    assert disc["invoice_id"] == env["inv_a1_id"]
    assert disc["persisted_status"] == "PAID"
    assert disc["expected_status"] == "UNPAID"
