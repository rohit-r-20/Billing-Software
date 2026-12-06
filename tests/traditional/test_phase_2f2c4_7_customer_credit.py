"""
Phase 2F.2C-4.7 — Dedicated Test Suite: Customer Credit Management & Receivables Risk Controls.
Anti-Matrix Billing V2 Core Architecture.

Validates all 30 customer credit scenarios:
1. Default safe profile returned when customer has no persisted credit record.
2. Valid finite credit profile creation and retrieval.
3. Explicit unlimited credit configuration (is_unlimited=True).
4. Zero credit limit configuration (credit_limit=0.00).
5. Cash-only / credit-ineligible customer configuration.
6. Placing customer on credit hold requires mandatory justification reason.
7. Negative credit limit rejected with ValueError.
8. Unrecognized enforcement mode rejected with ValueError.
9. Credit exposure calculation in clean state (zero exposure, full available).
10. Unpaid credit invoices correctly aggregate into gross and net exposure.
11. Partial payment allocations reduce exposure by exact allocated amount.
12. Full invoice settlement reduces invoice exposure to zero.
13. Unallocated customer advance receipts offset gross outstanding.
14. Customer receipt reversal restores invoice balance and increases exposure.
15. Cancelled / void sales invoices strictly excluded from exposure.
16. Credit utilization triggers CREDIT_NEAR_LIMIT at >= 85% threshold.
17. Credit utilization triggers CREDIT_LIMIT_REACHED at exactly 100%.
18. Over-limit exposure produces negative available credit and CREDIT_EXCEEDED.
19. Severe overdue invoices trigger OVERDUE_RESTRICTED risk status.
20. Cash sales are strictly exempt from credit policy evaluation.
21. Credit sale within available limit is APPROVED.
22. Credit sale exceeding limit in WARNING mode returns WARNED and is_allowed=True.
23. Credit sale exceeding limit in HARD_BLOCK mode returns BLOCKED and is_allowed=False.
24. Credit sale to customer on credit hold is BLOCKED regardless of limit or mode.
25. CONTROLLED_OVERRIDE mode requires supervisor authorization and valid reason.
26. save_sale_invoice() aborts on HARD_BLOCK breach, rolls back, and commits zero rows.
27. save_sale_invoice() with authorized supervisor override commits and logs CREDIT_OVERRIDE_GRANTED.
28. Concurrency safety: ₹10,000 limit with two simultaneous ₹7,000 sales results in exactly ONE success.
29. Multi-company tenant isolation prevents cross-tenant credit leaks.
30. Web Bridge IPC slots (66–70) execute cleanly and return valid JSON structures.
"""

import uuid
import json
import sqlite3
import threading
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
    Role,
    Account,
    AccountGroup,
    AccountGroupMapping,
    SaleInvoice,
    SaleInvoiceItem,
    CustomerReceipt,
    ReceiptAllocation,
    CustomerCreditProfile,
    JournalEntry,
    JournalEntryLine,
    AuditLog,
    Item,
    utc_now,
)
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_product_service import TraditionalProductService
from services.traditional_ar_ageing_service import TraditionalARAgeingService
from services.traditional_customer_credit_service import (
    TraditionalCustomerCreditService,
    CreditPolicyBreachError,
    UnauthorizedOverrideError,
)
from services.traditional_auth_service import session_registry as trad_session_registry
from desktop.web_bridge import BackendBridge


@pytest.fixture
def credit_env(tmp_path):
    """Provides an isolated, fully migrated Traditional SQLite database for Customer Credit tests."""
    db_file = tmp_path / "test_phase_2f2c4_7_customer_credit.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    trad_mgr = TraditionalDatabaseManager(database_url=db_url)
    company_service = TraditionalCompanyService(db_manager=trad_mgr)
    accounting_service = TraditionalAccountingService(db_manager=trad_mgr)
    payment_service = TraditionalPaymentService(db_manager=trad_mgr, accounting_service=accounting_service)
    ar_ageing_service = TraditionalARAgeingService(
        db_manager=trad_mgr,
        accounting_service=accounting_service,
        payment_service=payment_service,
    )
    customer_credit_service = TraditionalCustomerCreditService(
        db_manager=trad_mgr,
        payment_service=payment_service,
        accounting_service=accounting_service,
        ar_ageing_service=ar_ageing_service,
    )
    product_service = TraditionalProductService(
        db_manager=trad_mgr,
        accounting_service=accounting_service,
        customer_credit_service=customer_credit_service,
    )

    # Setup Company 1
    setup_info = company_service.initial_setup({
        "name": "Apex Retail Corp",
        "code": "APEX_CORP",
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
            code="CUS-000101",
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
            code="CUS-000102",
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
            code="CUS-000201",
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

        # Create registered product for sales checkout testing
        prod = Item(
            id=str(uuid.uuid4()),
            company_id=cid1,
            sku="ITM-CRED-01",
            name="Credit Test Item",
            selling_price=Decimal("1.00"),
            cogs_amount=Decimal("0.50"),
            tax_rate_percent=Decimal("0.00"),
            unit="Pcs.",
            is_active=True,
            created_at=utc_now(),
        )
        sess.add(prod)

        cash1_id = cash1.id
        cash2_id = cash2.id
        cust_a_id = cust_a.id
        cust_b_id = cust_b.id
        cust_c_id = cust_c.id
        prod_id = prod.id

    return {
        "db_file": db_file,
        "trad_mgr": trad_mgr,
        "company_service": company_service,
        "accounting_service": accounting_service,
        "payment_service": payment_service,
        "product_service": product_service,
        "ar_ageing_service": ar_ageing_service,
        "customer_credit_service": customer_credit_service,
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
        "prod_id": prod_id,
    }


_inv_counter = 0
def _create_test_sale(env, customer_id, amount_str, payment_method="CREDIT", vch_date=None, override=None):
    """Helper to save a sale invoice through product_service with full accounting & stock integration."""
    global _inv_counter
    _inv_counter += 1
    amt = Decimal(amount_str)
    if not vch_date:
        vch_date = utc_now().strftime("%Y-%m-%d")
    payload = {
        "party_name": "Test Customer",
        "account_id": customer_id,
        "customer_category": "Direct Customer",
        "sale_type": "Exempt",
        "payment_method": payment_method,
        "series": "Main",
        "vch_date": vch_date,
        "narration": f"Test Credit Sale {_inv_counter}",
        "items": [{
            "item_id": env["prod_id"],
            "name": "Credit Test Item",
            "qty": str(amt),
            "unit": "Pcs.",
            "price": "1.00",
            "amount": str(amt),
        }],
    }
    if override:
        payload["credit_override"] = override

    return env["product_service"].save_sale_invoice(
        company_id=env["cid1"],
        user_id=env["uid1"],
        invoice_data=payload,
        branch_id=env["bid1"],
        deduct_stock=False,
        post_gl=True,
    )


# ==============================================================================
# 1. Credit Profile Creation, Validation & Retrieval
# ==============================================================================

def test_01_default_safe_profile_on_missing_record(credit_env):
    """1. Default safe profile returned when customer has no persisted credit record."""
    svc = credit_env["customer_credit_service"]
    prof = svc.get_customer_credit_profile(credit_env["cid1"], credit_env["cust_a_id"])

    assert prof["customer_account_id"] == credit_env["cust_a_id"]
    assert prof["is_credit_eligible"] is True
    assert prof["credit_limit"] == "0.00"
    assert prof["is_unlimited"] is False
    assert prof["credit_days"] == 0
    assert prof["is_credit_hold"] is False
    assert prof["enforcement_mode"] == "WARNING"
    assert prof["is_persisted"] is False


def test_02_set_valid_finite_credit_profile(credit_env):
    """2. Valid finite credit profile creation and retrieval."""
    svc = credit_env["customer_credit_service"]
    saved = svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={
            "credit_limit": "50000.00",
            "credit_days": 30,
            "is_credit_eligible": True,
            "is_unlimited": False,
            "enforcement_mode": "CONTROLLED_OVERRIDE",
        },
        user_id=credit_env["uid1"],
    )

    assert saved["is_persisted"] is True
    assert saved["credit_limit"] == "50000.00"
    assert saved["credit_days"] == 30
    assert saved["enforcement_mode"] == "CONTROLLED_OVERRIDE"

    # Re-fetch independently
    retrieved = svc.get_customer_credit_profile(credit_env["cid1"], credit_env["cust_a_id"])
    assert retrieved["credit_limit"] == "50000.00"
    assert retrieved["credit_days"] == 30
    assert retrieved["enforcement_mode"] == "CONTROLLED_OVERRIDE"


def test_03_set_explicit_unlimited_credit_profile(credit_env):
    """3. Explicit unlimited credit configuration (is_unlimited=True)."""
    svc = credit_env["customer_credit_service"]
    saved = svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={
            "is_unlimited": True,
            "credit_limit": "1000000.00",  # Limit is ignored / normalized to 0.00
            "enforcement_mode": "INFORMATIONAL",
        },
        user_id=credit_env["uid1"],
    )

    assert saved["is_unlimited"] is True
    assert saved["credit_limit"] == "0.00"

    exp = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert exp["is_unlimited"] is True
    assert exp["available_credit"] == "UNLIMITED"
    assert exp["risk_status"] == "UNLIMITED_CREDIT"


def test_04_set_zero_credit_limit_profile(credit_env):
    """4. Zero credit limit configuration (credit_limit=0.00)."""
    svc = credit_env["customer_credit_service"]
    saved = svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={
            "credit_limit": "0.00",
            "is_unlimited": False,
            "is_credit_eligible": True,
        },
    )
    assert saved["credit_limit"] == "0.00"
    assert saved["is_unlimited"] is False


def test_05_set_cash_only_ineligible_profile(credit_env):
    """5. Cash-only / credit-ineligible customer configuration."""
    svc = credit_env["customer_credit_service"]
    saved = svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={
            "is_credit_eligible": False,
            "credit_limit": "10000.00",
        },
    )
    assert saved["is_credit_eligible"] is False

    exp = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert exp["risk_status"] == "CASH_ONLY"


def test_06_set_credit_hold_requires_reason(credit_env):
    """6. Placing customer on credit hold requires mandatory justification reason."""
    svc = credit_env["customer_credit_service"]
    with pytest.raises(ValueError, match="mandatory when placing a customer on credit hold"):
        svc.set_customer_credit_profile(
            company_id=credit_env["cid1"],
            customer_account_id=credit_env["cust_a_id"],
            profile_data={
                "is_credit_hold": True,
                "hold_reason": "",  # Missing reason
            },
        )

    # Valid hold with reason
    saved = svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={
            "is_credit_hold": True,
            "hold_reason": "Multiple cheques dishonoured in April 2026",
        },
    )
    assert saved["is_credit_hold"] is True
    assert saved["hold_reason"] == "Multiple cheques dishonoured in April 2026"


def test_07_invalid_negative_limit_rejected(credit_env):
    """7. Negative credit limit rejected with ValueError."""
    svc = credit_env["customer_credit_service"]
    with pytest.raises(ValueError, match="cannot be negative"):
        svc.set_customer_credit_profile(
            company_id=credit_env["cid1"],
            customer_account_id=credit_env["cust_a_id"],
            profile_data={"credit_limit": "-500.00"},
        )


def test_08_invalid_enforcement_mode_rejected(credit_env):
    """8. Unrecognized enforcement mode rejected with ValueError."""
    svc = credit_env["customer_credit_service"]
    with pytest.raises(ValueError, match="Invalid enforcement_mode"):
        svc.set_customer_credit_profile(
            company_id=credit_env["cid1"],
            customer_account_id=credit_env["cust_a_id"],
            profile_data={"enforcement_mode": "SUPER_STRICT"},
        )


# ==============================================================================
# 2. Credit Exposure Calculations & Lifecycle Integrity
# ==============================================================================

def test_09_credit_exposure_zero_clean_state(credit_env):
    """9. Credit exposure calculation in clean state (zero exposure, full available)."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "25000.00"},
    )
    exp = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])

    assert exp["current_net_exposure"] == "0.00"
    assert exp["gross_invoice_outstanding"] == "0.00"
    assert exp["unallocated_advances"] == "0.00"
    assert exp["available_credit"] == "25000.00"
    assert exp["utilization_percent"] == 0.0
    assert exp["risk_status"] == "CREDIT_AVAILABLE"


def test_10_credit_exposure_unpaid_invoices(credit_env):
    """10. Unpaid credit invoices correctly aggregate into gross and net exposure."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "20000.00"},
    )
    _create_test_sale(credit_env, credit_env["cust_a_id"], "4000.00")
    _create_test_sale(credit_env, credit_env["cust_a_id"], "6000.00")

    exp = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert exp["gross_invoice_outstanding"] == "10000.00"
    assert exp["current_net_exposure"] == "10000.00"
    assert exp["available_credit"] == "10000.00"
    assert exp["utilization_percent"] == 50.0
    assert exp["active_invoices_count"] == 2


def test_11_credit_exposure_partial_allocation_reduction(credit_env):
    """11. Partial payment allocations reduce exposure by exact allocated amount."""
    svc = credit_env["customer_credit_service"]
    pmt = credit_env["payment_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "20000.00"},
    )
    inv = _create_test_sale(credit_env, credit_env["cust_a_id"], "10000.00")

    # Allocate ₹4,000 partial receipt
    pmt.create_customer_receipt(
        company_id=credit_env["cid1"],
        branch_id=credit_env["bid1"],
        user_id=credit_env["uid1"],
        receipt_date="2026-04-12",
        customer_account_id=credit_env["cust_a_id"],
        deposit_account_id=credit_env["cash1_id"],
        total_amount=Decimal("4000.00"),
        allocations=[{"invoice_id": inv["id"], "allocated_amount": Decimal("4000.00")}],
    )

    exp = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert exp["current_net_exposure"] == "6000.00"
    assert exp["available_credit"] == "14000.00"
    assert exp["utilization_percent"] == 30.0


def test_12_credit_exposure_full_settlement_zero_exposure(credit_env):
    """12. Full invoice settlement reduces invoice exposure to zero."""
    svc = credit_env["customer_credit_service"]
    pmt = credit_env["payment_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "15000.00"},
    )
    inv = _create_test_sale(credit_env, credit_env["cust_a_id"], "5000.00")

    pmt.create_customer_receipt(
        company_id=credit_env["cid1"],
        branch_id=credit_env["bid1"],
        user_id=credit_env["uid1"],
        receipt_date="2026-04-12",
        customer_account_id=credit_env["cust_a_id"],
        deposit_account_id=credit_env["cash1_id"],
        total_amount=Decimal("5000.00"),
        allocations=[{"invoice_id": inv["id"], "allocated_amount": Decimal("5000.00")}],
    )

    exp = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert exp["current_net_exposure"] == "0.00"
    assert exp["available_credit"] == "15000.00"
    assert exp["utilization_percent"] == 0.0


def test_13_credit_exposure_unallocated_advances_offset(credit_env):
    """13. Unallocated customer advance receipts offset gross outstanding."""
    svc = credit_env["customer_credit_service"]
    pmt = credit_env["payment_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "20000.00"},
    )
    _create_test_sale(credit_env, credit_env["cust_a_id"], "10000.00")

    # Customer pays an unallocated advance of ₹3,000
    pmt.create_customer_receipt(
        company_id=credit_env["cid1"],
        branch_id=credit_env["bid1"],
        user_id=credit_env["uid1"],
        receipt_date="2026-04-15",
        customer_account_id=credit_env["cust_a_id"],
        deposit_account_id=credit_env["cash1_id"],
        total_amount=Decimal("3000.00"),
        allocations=[],
    )

    exp = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert exp["gross_invoice_outstanding"] == "10000.00"
    assert exp["unallocated_advances"] == "3000.00"
    assert exp["current_net_exposure"] == "7000.00"
    assert exp["available_credit"] == "13000.00"


def test_14_credit_exposure_receipt_reversal_restores_exposure(credit_env):
    """14. Customer receipt reversal restores invoice balance and increases exposure."""
    svc = credit_env["customer_credit_service"]
    pmt = credit_env["payment_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "20000.00"},
    )
    inv = _create_test_sale(credit_env, credit_env["cust_a_id"], "8000.00")

    rcpt = pmt.create_customer_receipt(
        company_id=credit_env["cid1"],
        branch_id=credit_env["bid1"],
        user_id=credit_env["uid1"],
        receipt_date="2026-04-12",
        customer_account_id=credit_env["cust_a_id"],
        deposit_account_id=credit_env["cash1_id"],
        total_amount=Decimal("8000.00"),
        allocations=[{"invoice_id": inv["id"], "allocated_amount": Decimal("8000.00")}],
    )

    # Fully paid -> exposure is 0
    exp1 = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert exp1["current_net_exposure"] == "0.00"

    # Reverse receipt (bounced cheque)
    pmt.reverse_customer_receipt(
        company_id=credit_env["cid1"],
        receipt_id=rcpt["id"],
        reversal_reason="Cheque dishonoured by issuing bank",
        user_id=credit_env["uid1"],
    )

    # Exposure is restored to ₹8,000
    exp2 = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert exp2["current_net_exposure"] == "8000.00"
    assert exp2["available_credit"] == "12000.00"


def test_15_credit_exposure_cancelled_invoices_excluded(credit_env):
    """15. Cancelled / void sales invoices strictly excluded from exposure."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "20000.00"},
    )
    inv = _create_test_sale(credit_env, credit_env["cust_a_id"], "7000.00")

    # Mark invoice as CANCELLED directly
    with credit_env["trad_mgr"].session_scope() as sess:
        inv_row = sess.scalar(select(SaleInvoice).where(SaleInvoice.id == inv["id"]))
        inv_row.status = "CANCELLED"

    exp = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert exp["current_net_exposure"] == "0.00"
    assert exp["gross_invoice_outstanding"] == "0.00"


# ==============================================================================
# 3. Risk Classifications & Boundary Math
# ==============================================================================

def test_16_credit_utilization_near_limit_boundary(credit_env):
    """16. Credit utilization triggers CREDIT_NEAR_LIMIT at >= 85% threshold."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "10000.00"},
    )
    # Bill ₹8,500 (85.0%)
    _create_test_sale(credit_env, credit_env["cust_a_id"], "8500.00")

    exp = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert exp["utilization_percent"] == 85.0
    assert exp["risk_status"] == "CREDIT_NEAR_LIMIT"


def test_17_credit_utilization_limit_reached_boundary(credit_env):
    """17. Credit utilization triggers CREDIT_LIMIT_REACHED at exactly 100%."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "10000.00"},
    )
    _create_test_sale(credit_env, credit_env["cust_a_id"], "10000.00")

    exp = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert exp["utilization_percent"] == 100.0
    assert exp["available_credit"] == "0.00"
    assert exp["risk_status"] == "CREDIT_LIMIT_REACHED"


def test_18_credit_utilization_exceeded_and_negative_available(credit_env):
    """18. Over-limit exposure produces negative available credit and CREDIT_EXCEEDED."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "10000.00"},
    )
    # Bill ₹12,000
    _create_test_sale(credit_env, credit_env["cust_a_id"], "12000.00")

    exp = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert Decimal(exp["available_credit"]) == Decimal("-2000.00")
    assert exp["risk_status"] == "CREDIT_EXCEEDED"


def test_19_overdue_invoices_trigger_overdue_restricted(credit_env):
    """19. Severe overdue invoices trigger OVERDUE_RESTRICTED risk status."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "50000.00", "credit_days": 15},
    )
    # Invoice dated 90 days ago: 2026-01-01
    _create_test_sale(credit_env, credit_env["cust_a_id"], "3000.00", vch_date="2026-01-01")

    # Evaluate as of 2026-04-15 (> 60 days overdue past 15 days terms)
    exp = svc.calculate_customer_credit_exposure(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        as_of_date="2026-04-15",
    )
    assert exp["risk_status"] == "OVERDUE_RESTRICTED"
    assert Decimal(exp["overdue_restricted_amount"]) >= Decimal("3000.00")


# ==============================================================================
# 4. Policy Evaluation & Enforcement Modes
# ==============================================================================

def test_20_sale_policy_cash_sale_exempt(credit_env):
    """20. Cash sales are strictly exempt from credit policy evaluation."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"is_credit_hold": True, "hold_reason": "Administrative Lock"},
    )
    res = svc.evaluate_sale_credit_policy(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        proposed_amount="50000.00",
        is_credit_sale=False,  # Cash Sale!
    )
    assert res["is_allowed"] is True
    assert res["decision"] == "APPROVED"


def test_21_sale_policy_credit_sale_within_limit_approved(credit_env):
    """21. Credit sale within available limit is APPROVED."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "20000.00"},
    )
    res = svc.evaluate_sale_credit_policy(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        proposed_amount="5000.00",
        is_credit_sale=True,
    )
    assert res["is_allowed"] is True
    assert res["decision"] == "APPROVED"


def test_22_sale_policy_warning_mode_returns_warned_allowed(credit_env):
    """22. Credit sale exceeding limit in WARNING mode returns WARNED and is_allowed=True."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "10000.00", "enforcement_mode": "WARNING"},
    )
    res = svc.evaluate_sale_credit_policy(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        proposed_amount="12000.00",
        is_credit_sale=True,
    )
    assert res["is_allowed"] is True
    assert res["decision"] == "WARNED"
    assert "exceeds available credit" in res["reason"]


def test_23_sale_policy_hard_block_blocks_exceeded_sale(credit_env):
    """23. Credit sale exceeding limit in HARD_BLOCK mode returns BLOCKED and is_allowed=False."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "10000.00", "enforcement_mode": "HARD_BLOCK"},
    )
    res = svc.evaluate_sale_credit_policy(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        proposed_amount="15000.00",
        is_credit_sale=True,
    )
    assert res["is_allowed"] is False
    assert res["decision"] == "BLOCKED"
    assert "exceeds available credit" in res["reason"]


def test_24_sale_policy_credit_hold_blocks_regardless_of_mode(credit_env):
    """24. Credit sale to customer on credit hold is BLOCKED regardless of limit or mode."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={
            "credit_limit": "100000.00",
            "is_credit_hold": True,
            "hold_reason": "Court dispute pending",
            "enforcement_mode": "INFORMATIONAL",
        },
    )
    res = svc.evaluate_sale_credit_policy(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        proposed_amount="100.00",
        is_credit_sale=True,
    )
    assert res["is_allowed"] is False
    assert res["decision"] == "BLOCKED"
    assert "Court dispute pending" in res["reason"]


def test_25_sale_policy_controlled_override_requires_and_accepts_override(credit_env):
    """25. CONTROLLED_OVERRIDE mode requires supervisor authorization and valid reason."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "5000.00", "enforcement_mode": "CONTROLLED_OVERRIDE"},
    )
    # Attempt without override
    res1 = svc.evaluate_sale_credit_policy(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        proposed_amount="8000.00",
        is_credit_sale=True,
    )
    assert res1["is_allowed"] is False
    assert res1["decision"] == "REQUIRES_OVERRIDE"

    # Attempt with authorized admin user and reason >= 5 chars
    res2 = svc.evaluate_sale_credit_policy(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        proposed_amount="8000.00",
        is_credit_sale=True,
        override_user_id=credit_env["uid1"],
        override_reason="Director special approval given",
    )
    assert res2["is_allowed"] is True
    assert res2["decision"] == "OVERRIDE_APPROVED"


# ==============================================================================
# 5. Checkout Integration & Rollback Behavior
# ==============================================================================

def test_26_save_sale_invoice_blocks_hard_block_and_rolls_back(credit_env):
    """26. save_sale_invoice() aborts on HARD_BLOCK breach, rolls back, and commits zero rows."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "5000.00", "enforcement_mode": "HARD_BLOCK"},
    )

    with pytest.raises(CreditPolicyBreachError, match="Credit policy violation"):
        _create_test_sale(credit_env, credit_env["cust_a_id"], "8000.00")

    # Verify zero sales invoices were persisted in database
    with credit_env["trad_mgr"].session_scope() as sess:
        count = sess.scalar(
            select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == credit_env["cid1"])
        )
        assert count == 0


def test_27_save_sale_invoice_controlled_override_commits_and_logs(credit_env):
    """27. save_sale_invoice() with authorized supervisor override commits and logs CREDIT_OVERRIDE_GRANTED."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "5000.00", "enforcement_mode": "CONTROLLED_OVERRIDE"},
    )

    inv = _create_test_sale(
        credit_env,
        credit_env["cust_a_id"],
        "8000.00",
        override={"override_user_id": credit_env["uid1"], "override_reason": "Managing partner signed off"},
    )
    assert inv["voucher_number"] is not None

    # Verify audit log entry exists
    with credit_env["trad_mgr"].session_scope() as sess:
        audit = sess.scalar(
            select(AuditLog).where(
                and_(
                    AuditLog.company_id == credit_env["cid1"],
                    AuditLog.event_type == "CREDIT_OVERRIDE_GRANTED",
                )
            )
        )
        assert audit is not None
        assert "Managing partner signed off" in audit.payload_json


# ==============================================================================
# 6. Concurrency & Atomicity
# ==============================================================================

def test_28_concurrency_race_condition_protection_10k_scenario(credit_env):
    """
    28. Concurrency safety: Customer available credit = ₹10,000.
    Two simultaneous ₹7,000 credit sales must not both succeed when doing so breaches limit.
    Exactly ONE sale must succeed and the other must be BLOCKED!
    """
    svc = credit_env["customer_credit_service"]
    prod_svc = credit_env["product_service"]

    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "10000.00", "enforcement_mode": "HARD_BLOCK"},
    )

    success_count = 0
    failure_count = 0
    errors = []

    def _worker(thread_num):
        nonlocal success_count, failure_count
        try:
            prod_svc.save_sale_invoice(
                company_id=credit_env["cid1"],
                user_id=credit_env["uid1"],
                invoice_data={
                    "party_name": "Concurrent Customer",
                    "account_id": credit_env["cust_a_id"],
                    "customer_category": "Direct Customer",
                    "sale_type": "Exempt",
                    "payment_method": "CREDIT",
                    "series": "Main",
                    "vch_date": utc_now().strftime("%Y-%m-%d"),
                    "narration": f"Thread {thread_num} Attempt",
                    "items": [{
                        "item_id": credit_env["prod_id"],
                        "name": "Credit Test Item",
                        "qty": "7000",
                        "unit": "Pcs.",
                        "price": "1.00",
                        "amount": "7000.00",
                    }],
                },
                branch_id=credit_env["bid1"],
                deduct_stock=False,
                post_gl=True,
            )
            success_count += 1
        except CreditPolicyBreachError as ce:
            failure_count += 1
            errors.append(str(ce))
        except Exception as e:
            errors.append(f"Unexpected error: {e}")

    t1 = threading.Thread(target=_worker, args=(1,))
    t2 = threading.Thread(target=_worker, args=(2,))

    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # Invariants: Exactly one succeeded (₹7,000), exactly one was blocked (would become ₹14,000 > ₹10,000)
    assert success_count == 1
    assert failure_count == 1
    assert any("exceeds available credit" in err for err in errors)

    # Verify exposure in database is exactly ₹7,000
    exp = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert exp["current_net_exposure"] == "7000.00"
    assert exp["available_credit"] == "3000.00"


# ==============================================================================
# 7. Multi-Tenant Isolation & Web Bridge Slots
# ==============================================================================

def test_29_multi_company_tenant_isolation(credit_env):
    """29. Multi-company tenant isolation prevents cross-tenant credit leaks."""
    svc = credit_env["customer_credit_service"]
    svc.set_customer_credit_profile(
        company_id=credit_env["cid1"],
        customer_account_id=credit_env["cust_a_id"],
        profile_data={"credit_limit": "20000.00"},
    )
    svc.set_customer_credit_profile(
        company_id=credit_env["cid2"],
        customer_account_id=credit_env["cust_c_id"],
        profile_data={"credit_limit": "40000.00"},
    )

    # Bill Customer C in Company 2
    with credit_env["trad_mgr"].session_scope() as sess:
        inv2 = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=credit_env["cid2"],
            branch_id=credit_env["bid2"],
            financial_year="2026-2027",
            series="Main",
            sequence_number=1,
            voucher_number="INV-CO2-001",
            vch_date="2026-04-10",
            party_name="Foreign Customer",
            account_id=credit_env["cust_c_id"],
            sale_type="Exempt",
            payment_method="CREDIT",
            subtotal=Decimal("30000.00"),
            taxable_amount=Decimal("30000.00"),
            grand_total=Decimal("30000.00"),
            items_json="[]",
            status="UNPAID",
            created_at=utc_now(),
        )
        sess.add(inv2)

    # Company 1 exposure for Customer A remains ₹0.00
    exp1 = svc.calculate_customer_credit_exposure(credit_env["cid1"], credit_env["cust_a_id"])
    assert exp1["current_net_exposure"] == "0.00"

    # Company 2 exposure for Customer C is ₹30,000.00
    exp2 = svc.calculate_customer_credit_exposure(credit_env["cid2"], credit_env["cust_c_id"])
    assert exp2["current_net_exposure"] == "30000.00"


def test_30_web_bridge_ipc_slots_66_to_70(credit_env):
    """30. Web Bridge IPC slots (66–70) execute cleanly and return valid JSON structures."""
    bridge = BackendBridge()

    # Inject isolated test dependencies
    bridge._traditional_company_service = credit_env["company_service"]
    bridge._traditional_accounting_service = credit_env["accounting_service"]
    bridge._traditional_payment_service = credit_env["payment_service"]
    bridge._traditional_ar_ageing_service = credit_env["ar_ageing_service"]
    bridge._traditional_customer_credit_service = credit_env["customer_credit_service"]
    bridge._traditional_product_service = credit_env["product_service"]

    # Register active test session in session registry and bridge
    token = trad_session_registry.create_session(
        user_id=credit_env["uid1"],
        username="ADMIN",
        role_name="Administrator",
        company_id=credit_env["cid1"],
        branch_id=credit_env["bid1"],
    )
    bridge._traditional_session = trad_session_registry.get_session(token)

    try:
        # Slot 66: Get Customer Credit Profile
        res66 = json.loads(bridge.traditional_getCustomerCreditProfile(credit_env["cust_a_id"]))
        assert res66["success"] is True
        assert res66["data"]["customer_account_id"] == credit_env["cust_a_id"]

        # Slot 67: Set Customer Credit Profile
        profile_input = json.dumps({
            "credit_limit": "35000.00",
            "credit_days": 15,
            "enforcement_mode": "WARNING",
        })
        res67 = json.loads(bridge.traditional_setCustomerCreditProfile(credit_env["cust_a_id"], profile_input))
        assert res67["success"] is True
        assert res67["data"]["credit_limit"] == "35000.00"

        # Slot 68: Get Customer Credit Exposure
        res68 = json.loads(bridge.traditional_getCustomerCreditExposure(credit_env["cust_a_id"]))
        assert res68["success"] is True
        assert res68["data"]["credit_limit"] == "35000.00"

        # Slot 69: Evaluate Sale Credit Policy
        res69 = json.loads(bridge.traditional_evaluateSaleCreditPolicy(
            customer_id=credit_env["cust_a_id"],
            proposed_amount="10000.00",
            is_credit_sale=True,
        ))
        assert res69["success"] is True
        assert res69["data"]["is_allowed"] is True

        # Slot 70: Get Credit Risk Summary
        res70 = json.loads(bridge.traditional_getCreditRiskSummary())
        assert res70["success"] is True
        assert "risk_counts" in res70["data"]
        assert res70["data"]["total_debtor_accounts"] > 0
    finally:
        bridge._traditional_session = None
        trad_session_registry.revoke_session(token)
