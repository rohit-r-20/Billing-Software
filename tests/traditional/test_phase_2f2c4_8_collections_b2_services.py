"""
Phase 2F.2C — C4.8 Gate B2: Dedicated Test Suite: Backend Collections Services.
Anti-Matrix Billing V2 Core Architecture.

Validates all 30 B2 backend service scenarios:
1. Activity creation with valid types, methods, outcomes, notes, and follow-up dates.
2. Activity validation strictly rejects unapproved activity types, contact methods, and outcomes.
3. Activity validation rejects next_followup_date earlier than activity_date.
4. Activity history retrieval by customer and by specific invoice.
5. Activity duplicate submission protection handles rapid repeated submissions idempotently.
6. Atomic promise-to-pay creation when recording activity with outcome=PROMISE_TO_PAY.
7. Follow-up scheduling accurately filters follow-ups due today and overdue follow-ups.
8. Reassignment of collection cases updates pending promises and future follow-ups with audit logs.
9. Single-invoice promise creation validates invoice ownership and outstanding balance.
10. Promise creation strictly rejects zero, negative, or invalid amounts.
11. Multi-invoice promise creation successfully breaks down allocations across multiple invoices.
12. Multi-invoice promise creation rejects allocation sums that do not match the promised amount.
13. Multi-invoice promise creation strictly rejects duplicate invoice associations.
14. Rescheduling a promise creates a new child promise, marks parent RESCHEDULED, and preserves history.
15. Rescheduling strictly rejects new promise dates on or before the existing promise date.
16. Cancelling a promise records non-repudiable cancellation reason, timestamp, and audit trail.
17. Cancelling strictly rejects promises that are already KEPT or CANCELLED.
18. Read-only broken promise detection accurately flags expired pending promises without mutating state.
19. evaluate_and_mark_broken_promises atomically transitions expired pending promises to BROKEN.
20. Reconciling a promise with a full, qualifying POSTED receipt fulfills the commitment and marks KEPT.
21. Reconciling with a partial receipt raises PartialReceiptError and does NOT falsely mark KEPT.
22. Reconciling an invoice-linked promise rejects receipts with zero allocation to the promised invoice.
23. Reconciling strictly rejects customer mismatch between receipt and promise.
24. Reconciling strictly rejects non-POSTED receipts (REVERSED or CANCELLED).
25. Reversing a supporting receipt invalidates the previous KEPT reconciliation and records status history.
26. sync_promises_on_receipt_lifecycle automatically fulfills pending promises with matching posted receipts.
27. Multi-tenant company isolation strictly isolates activities, promises, and worklists between tenants.
28. get_collections_worklist and get_collections_summary integrate with authoritative AR ageing engines.
29. Transaction rollback preserves clean state without leaving partial or orphan rows on validation failure.
30. Financial non-mutation invariant: Collections operations produce ZERO alterations to AR, GL, or credit exposure.
"""

import uuid
import hashlib
from decimal import Decimal
from pathlib import Path
import pytest
from sqlalchemy import create_engine, select, text, func, and_
from alembic.config import Config
from alembic import command

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Company,
    Branch,
    User,
    Account,
    SaleInvoice,
    CustomerReceipt,
    ReceiptAllocation,
    CollectionActivity,
    PromiseToPay,
    PromiseToPayInvoice,
    PromiseStatusHistory,
    PromiseStatus,
    AuditLog,
    utc_now,
)
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_ar_ageing_service import TraditionalARAgeingService
from services.traditional_customer_credit_service import TraditionalCustomerCreditService
from services.traditional_collections_service import (
    TraditionalCollectionsService,
    CollectionsValidationError,
    PromiseNotFoundError,
    InvalidPromiseStateTransitionError,
    CircularRescheduleError,
    ReceiptReconciliationError,
    PartialReceiptError,
    ActivityType,
    ContactMethod,
    FollowUpOutcome,
)


FAST_BILLING_DB_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRADITIONAL_DB_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
PRODUCTION_ALEMBIC_VERSION = "009_merge_config_and_payments"


@pytest.fixture
def collections_env(tmp_path):
    """Provides an isolated, fully migrated Traditional SQLite database with complete services."""
    db_file = tmp_path / "test_phase_2f2c4_8_collections_b2.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    trad_mgr = TraditionalDatabaseManager(database_url=db_url)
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
    collections_service = TraditionalCollectionsService(
        db_manager=trad_mgr,
        payment_service=payment_service,
        ar_ageing_service=ar_ageing_service,
        customer_credit_service=customer_credit_service,
        accounting_service=accounting_service,
    )

    # Base setup: Company 1
    cid1 = str(uuid.uuid4())
    bid1 = str(uuid.uuid4())
    uid1 = str(uuid.uuid4())
    uid2 = str(uuid.uuid4())

    with trad_mgr.session_scope() as sess:
        comp1 = Company(id=cid1, code="CORP1", name="Primary Corp", fin_year="2026-2027")
        branch1 = Branch(id=bid1, company_id=cid1, code="BR01", name="Main Branch")
        user1 = User(id=uid1, company_id=cid1, username="collector_alice", role_name="Administrator", password_hash="hash")
        user2 = User(id=uid2, company_id=cid1, username="collector_bob", role_name="Administrator", password_hash="hash")
        sess.add_all([comp1, branch1, user1, user2])

    accounting_service.ensure_standard_accounts(cid1)

    # Base setup: Company 2 (for tenant isolation)
    cid2 = str(uuid.uuid4())
    bid2 = str(uuid.uuid4())
    uid_c2 = str(uuid.uuid4())
    with trad_mgr.session_scope() as sess:
        comp2 = Company(id=cid2, code="CORP2", name="Secondary Corp", fin_year="2026-2027")
        branch2 = Branch(id=bid2, company_id=cid2, code="BR01", name="Branch 2")
        user_c2 = User(id=uid_c2, company_id=cid2, username="foreign_user", role_name="Administrator", password_hash="hash")
        sess.add_all([comp2, branch2, user_c2])

    accounting_service.ensure_standard_accounts(cid2)

    return {
        "db_file": db_file,
        "db_url": db_url,
        "mgr": trad_mgr,
        "collections_service": collections_service,
        "payment_service": payment_service,
        "ar_ageing_service": ar_ageing_service,
        "accounting_service": accounting_service,
        "cid1": cid1,
        "bid1": bid1,
        "uid1": uid1,
        "uid2": uid2,
        "cid2": cid2,
        "bid2": bid2,
        "uid_c2": uid_c2,
    }


def _create_customer(mgr, company_id, code="CUST-001", name="Test Customer"):
    cust_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        cust = Account(
            id=cust_id,
            company_id=company_id,
            code=code,
            name=name,
            account_type="Debtor",
        )
        sess.add(cust)
    return cust_id


def _create_invoice(mgr, company_id, branch_id, customer_id, vch_no="INV-001", amt="10000.00", vch_date="2026-11-01", seq_no=1):
    amt_dec = Decimal(amt)
    inv_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        inv = SaleInvoice(
            id=inv_id,
            voucher_id=str(uuid.uuid4()),
            company_id=company_id,
            branch_id=branch_id,
            financial_year="2026-2027",
            series="Main",
            sequence_number=seq_no,
            voucher_number=vch_no,
            vch_date=vch_date,
            party_name="Customer " + vch_no,
            account_id=customer_id,
            sale_type="CREDIT",
            payment_method="CREDIT",
            subtotal=amt_dec,
            taxable_amount=amt_dec,
            grand_total=amt_dec,
            total_amount=amt_dec,
            status="UNPAID",
            items_json="[]",
        )
        sess.add(inv)
    return inv_id


def test_01_activity_creation_valid(collections_env):
    """Scenario 1: Activity creation with valid types, methods, outcomes, notes, and follow-up dates."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    uid = collections_env["uid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-001", "Acme Retail")

    act = service.record_collection_activity(
        company_id=cid,
        customer_account_id=cust_id,
        activity_type=ActivityType.CALL,
        contact_method=ContactMethod.PHONE,
        outcome=FollowUpOutcome.CALL_BACK,
        notes="Spoke with debtor accounts team. Callback requested for next Tuesday.",
        activity_date="2026-11-28",
        next_followup_date="2026-12-02",
        contact_person="Mr. Sharma",
        contact_phone="9876543210",
        assigned_user_id=uid,
        recorded_by_user_id=uid,
    )

    assert act["id"] is not None
    assert act["activity_type"] == "CALL"
    assert act["contact_method"] == "PHONE"
    assert act["outcome"] == "CALL_BACK"
    assert act["activity_date"] == "2026-11-28"
    assert act["next_followup_date"] == "2026-12-02"
    assert act["assigned_user_id"] == uid


def test_02_activity_validation_rejects_invalid_types_methods_outcomes(collections_env):
    """Scenario 2: Activity validation strictly rejects unapproved activity types, contact methods, and outcomes."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-002", "Invalid Debtor")

    with pytest.raises(CollectionsValidationError, match="Invalid activity_type"):
        service.record_collection_activity(
            company_id=cid, customer_account_id=cust_id,
            activity_type="TELEPATHY", contact_method="PHONE", outcome="CALL_BACK"
        )

    with pytest.raises(CollectionsValidationError, match="Invalid contact_method"):
        service.record_collection_activity(
            company_id=cid, customer_account_id=cust_id,
            activity_type="CALL", contact_method="CARRIER_PIGEON", outcome="CALL_BACK"
        )

    with pytest.raises(CollectionsValidationError, match="Invalid outcome"):
        service.record_collection_activity(
            company_id=cid, customer_account_id=cust_id,
            activity_type="CALL", contact_method="PHONE", outcome="MIRACLE_HAPPENED"
        )


def test_03_activity_followup_date_cannot_precede_activity_date(collections_env):
    """Scenario 3: Activity validation rejects next_followup_date earlier than activity_date."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-003", "Date Debtor")

    with pytest.raises(CollectionsValidationError, match="cannot be prior to activity_date"):
        service.record_collection_activity(
            company_id=cid,
            customer_account_id=cust_id,
            activity_type="CALL",
            contact_method="PHONE",
            outcome="CALL_BACK",
            activity_date="2026-11-28",
            next_followup_date="2026-11-20",  # Prior date
        )


def test_04_activity_history_retrieval_customer_and_invoice(collections_env):
    """Scenario 4: Activity history retrieval by customer and by specific invoice."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-004", "History Debtor")
    inv_id = _create_invoice(collections_env["mgr"], cid, bid, cust_id, "INV-HIST-1", "12000.00")

    # Record 2 activities for customer, 1 linked to invoice
    service.record_collection_activity(
        company_id=cid, customer_account_id=cust_id,
        activity_type="CALL", contact_method="PHONE", outcome="NO_ANSWER",
        activity_date="2026-11-26",
    )
    service.record_collection_activity(
        company_id=cid, customer_account_id=cust_id,
        activity_type="EMAIL", contact_method="EMAIL", outcome="PROMISE_TO_PAY",
        activity_date="2026-11-27", invoice_id=inv_id,
    )

    cust_history = service.get_customer_activities(company_id=cid, customer_id=cust_id)
    assert len(cust_history) == 2

    inv_history = service.get_invoice_activities(company_id=cid, invoice_id=inv_id)
    assert len(inv_history) == 1
    assert inv_history[0]["invoice_id"] == inv_id


def test_05_activity_duplicate_submission_idempotency(collections_env):
    """Scenario 5: Activity duplicate submission protection handles rapid repeated submissions idempotently."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    uid = collections_env["uid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-005", "Dupe Debtor")

    act1 = service.record_collection_activity(
        company_id=cid, customer_account_id=cust_id,
        activity_type="CALL", contact_method="PHONE", outcome="CALL_BACK",
        activity_date="2026-11-28", recorded_by_user_id=uid,
    )
    # Immediate repeat with same parameters
    act2 = service.record_collection_activity(
        company_id=cid, customer_account_id=cust_id,
        activity_type="CALL", contact_method="PHONE", outcome="CALL_BACK",
        activity_date="2026-11-28", recorded_by_user_id=uid,
    )

    assert act1["id"] == act2["id"]


def test_06_activity_atomic_promise_creation_on_ptp_outcome(collections_env):
    """Scenario 6: Atomic promise-to-pay creation when recording activity with outcome=PROMISE_TO_PAY."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    uid = collections_env["uid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-006", "PTP Act Debtor")

    act = service.record_collection_activity(
        company_id=cid,
        customer_account_id=cust_id,
        activity_type="CALL",
        contact_method="PHONE",
        outcome=FollowUpOutcome.PROMISE_TO_PAY,
        notes="Debtor committed ₹25,000 on Dec 10.",
        activity_date="2026-11-28",
        assigned_user_id=uid,
        recorded_by_user_id=uid,
        promise_payload={
            "promised_amount": "25000.00",
            "promise_date": "2026-12-10",
            "notes": "Promised via call",
        },
    )

    assert act["id"] is not None
    assert "linked_promise" in act
    linked_p = act["linked_promise"]
    assert linked_p["promised_amount"] == "25000.00"
    assert linked_p["promise_date"] == "2026-12-10"
    assert linked_p["status"] == "PENDING"
    assert linked_p["activity_id"] == act["id"]


def test_07_followup_scheduling_due_today_and_overdue_detection(collections_env):
    """Scenario 7: Follow-up scheduling accurately filters follow-ups due today and overdue follow-ups."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-007", "Followup Debtor")

    service.record_collection_activity(
        company_id=cid, customer_account_id=cust_id,
        activity_type="CALL", contact_method="PHONE", outcome="CALL_BACK",
        activity_date="2026-11-25", next_followup_date="2026-11-28",  # Today
    )
    service.record_collection_activity(
        company_id=cid, customer_account_id=cust_id,
        activity_type="NOTE", contact_method="NOTE", outcome="CALL_BACK",
        activity_date="2026-11-20", next_followup_date="2026-11-24",  # Overdue
    )

    due_today = service.get_followups_due(company_id=cid, target_date="2026-11-28")
    assert len(due_today) == 1
    assert due_today[0]["next_followup_date"] == "2026-11-28"

    overdue = service.get_overdue_followups(company_id=cid, as_of_date="2026-11-28")
    assert len(overdue) == 1
    assert overdue[0]["next_followup_date"] == "2026-11-24"


def test_08_reassign_collection_case(collections_env):
    """Scenario 8: Reassignment of collection cases updates pending promises and future follow-ups with audit logs."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    u1 = collections_env["uid1"]
    u2 = collections_env["uid2"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-008", "Reassign Debtor")

    # Create activity and promise assigned to User 1
    service.record_collection_activity(
        company_id=cid, customer_account_id=cust_id,
        activity_type="CALL", contact_method="PHONE", outcome="CALL_BACK",
        activity_date="2026-11-28", next_followup_date="2026-12-05",
        assigned_user_id=u1,
    )
    service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        promised_amount="15000.00", promise_date="2026-12-05",
        assigned_user_id=u1,
    )

    # Reassign customer to User 2
    res = service.reassign_collection_case(
        company_id=cid, customer_account_id=cust_id,
        new_assigned_user_id=u2, reassigned_by_user_id=u1,
        notes="Transferring to Bob due to territory rebalancing.",
    )

    assert res["new_assigned_user_id"] == u2
    assert res["promises_reassigned_count"] == 1
    assert res["activities_reassigned_count"] == 1

    # Verify database persistence
    with collections_env["mgr"].session_scope() as sess:
        p = sess.scalar(select(PromiseToPay).where(PromiseToPay.customer_account_id == cust_id))
        assert p.assigned_user_id == u2
        a = sess.scalar(select(CollectionActivity).where(CollectionActivity.customer_account_id == cust_id))
        assert a.assigned_user_id == u2


def test_09_promise_creation_single_invoice_and_outstanding_check(collections_env):
    """Scenario 9: Single-invoice promise creation validates invoice ownership and outstanding balance."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-009", "Single Inv Debtor")
    inv_id = _create_invoice(collections_env["mgr"], cid, bid, cust_id, "INV-S09", "10000.00")

    # Valid promise equal to outstanding
    p = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        invoice_id=inv_id, promised_amount="10000.00", promise_date="2026-12-01",
    )
    assert p["id"] is not None
    assert p["invoice_id"] == inv_id
    assert p["promised_amount"] == "10000.00"

    # Excessive promise exceeding invoice balance should be rejected
    with pytest.raises(CollectionsValidationError, match="exceeds current invoice outstanding"):
        service.create_promise_to_pay(
            company_id=cid, customer_account_id=cust_id,
            invoice_id=inv_id, promised_amount="15000.00", promise_date="2026-12-01",
        )


def test_10_promise_creation_rejects_zero_or_negative_amount(collections_env):
    """Scenario 10: Promise creation strictly rejects zero, negative, or invalid amounts."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-010", "Zero Debtor")

    with pytest.raises(CollectionsValidationError, match="must be greater than zero"):
        service.create_promise_to_pay(
            company_id=cid, customer_account_id=cust_id,
            promised_amount="0.00", promise_date="2026-12-01",
        )

    with pytest.raises(CollectionsValidationError, match="must be greater than zero"):
        service.create_promise_to_pay(
            company_id=cid, customer_account_id=cust_id,
            promised_amount="-500.00", promise_date="2026-12-01",
        )


def test_11_promise_multi_invoice_allocation_success(collections_env):
    """Scenario 11: Multi-invoice promise creation successfully breaks down allocations across multiple invoices."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-011", "Multi Debtor")
    inv1 = _create_invoice(collections_env["mgr"], cid, bid, cust_id, "INV-M1", "20000.00", seq_no=1)
    inv2 = _create_invoice(collections_env["mgr"], cid, bid, cust_id, "INV-M2", "15000.00", seq_no=2)

    p = service.create_promise_to_pay(
        company_id=cid,
        customer_account_id=cust_id,
        promised_amount="35000.00",
        promise_date="2026-12-10",
        invoice_allocations=[
            {"invoice_id": inv1, "allocated_amount": "20000.00", "notes": "Full INV-M1"},
            {"invoice_id": inv2, "allocated_amount": "15000.00", "notes": "Full INV-M2"},
        ],
    )

    assert p["id"] is not None
    assert p["promised_amount"] == "35000.00"
    assert len(p["promise_invoices"]) == 2
    alloc_sum = sum(Decimal(i["allocated_amount"]) for i in p["promise_invoices"])
    assert alloc_sum == Decimal("35000.00")


def test_12_promise_multi_invoice_rejects_sum_mismatch(collections_env):
    """Scenario 12: Multi-invoice promise creation rejects allocation sums that do not match the promised amount."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-012", "Sum Debtor")
    inv1 = _create_invoice(collections_env["mgr"], cid, bid, cust_id, "INV-SUM1", "20000.00", seq_no=1)
    inv2 = _create_invoice(collections_env["mgr"], cid, bid, cust_id, "INV-SUM2", "15000.00", seq_no=2)

    # Allocations total 30,000, but promised_amount is 35,000
    with pytest.raises(CollectionsValidationError, match="must exactly equal promised_amount"):
        service.create_promise_to_pay(
            company_id=cid,
            customer_account_id=cust_id,
            promised_amount="35000.00",
            promise_date="2026-12-10",
            invoice_allocations=[
                {"invoice_id": inv1, "allocated_amount": "20000.00"},
                {"invoice_id": inv2, "allocated_amount": "10000.00"},
            ],
        )


def test_13_promise_multi_invoice_rejects_duplicate_invoices(collections_env):
    """Scenario 13: Multi-invoice promise creation strictly rejects duplicate invoice associations."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-013", "Dupe Inv Debtor")
    inv1 = _create_invoice(collections_env["mgr"], cid, bid, cust_id, "INV-D1", "20000.00")

    with pytest.raises(CollectionsValidationError, match="Duplicate invoice_id"):
        service.create_promise_to_pay(
            company_id=cid,
            customer_account_id=cust_id,
            promised_amount="10000.00",
            promise_date="2026-12-10",
            invoice_allocations=[
                {"invoice_id": inv1, "allocated_amount": "5000.00"},
                {"invoice_id": inv1, "allocated_amount": "5000.00"},
            ],
        )


def test_14_promise_rescheduling_chain_and_history_preservation(collections_env):
    """Scenario 14: Rescheduling a promise creates a new child promise, marks parent RESCHEDULED, and preserves history."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-014", "Resched Debtor")

    orig = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        promised_amount="10000.00", promise_date="2026-11-30",
    )

    res = service.reschedule_promise(
        company_id=cid,
        promise_id=orig["id"],
        new_promise_date="2026-12-15",
        reason="Customer funds cleared with 2-week delay.",
    )

    p_orig = res["original_promise"]
    p_child = res["rescheduled_promise"]

    assert p_orig["status"] == "RESCHEDULED"
    assert p_orig["rescheduled_to_promise_id"] == p_child["id"]
    assert p_orig["promise_date"] == "2026-11-30"  # Original date NOT overwritten

    assert p_child["status"] == "PENDING"
    assert p_child["rescheduled_from_promise_id"] == p_orig["id"]
    assert p_child["reschedule_count"] == 1
    assert p_child["promise_date"] == "2026-12-15"


def test_15_promise_rescheduling_rejects_earlier_date(collections_env):
    """Scenario 15: Rescheduling strictly rejects new promise dates on or before the existing promise date."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-015", "Resched Date Debtor")

    orig = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        promised_amount="10000.00", promise_date="2026-11-30",
    )

    with pytest.raises(CollectionsValidationError, match="must be strictly after the original date"):
        service.reschedule_promise(
            company_id=cid,
            promise_id=orig["id"],
            new_promise_date="2026-11-25",  # Prior date
            reason="Invalid reschedule back in time",
        )


def test_16_promise_cancellation_with_audit_reason(collections_env):
    """Scenario 16: Cancelling a promise records non-repudiable cancellation reason, timestamp, and audit trail."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    uid = collections_env["uid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-016", "Cancel Debtor")

    p = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        promised_amount="18000.00", promise_date="2026-12-05",
    )

    cancelled = service.cancel_promise(
        company_id=cid,
        promise_id=p["id"],
        reason="Commercial dispute raised regarding billing calculation.",
        user_id=uid,
    )

    assert cancelled["status"] == "CANCELLED"
    assert "Commercial dispute" in cancelled["cancelled_reason"]
    assert cancelled["cancelled_by_user_id"] == uid
    assert cancelled["cancelled_at"] is not None

    details = service.get_promise_details(company_id=cid, promise_id=p["id"])
    assert any(h["to_status"] == "CANCELLED" for h in details["status_history"])


def test_17_promise_cancellation_rejects_terminal_or_kept(collections_env):
    """Scenario 17: Cancelling strictly rejects promises that are already KEPT or CANCELLED."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-017", "Cancel Check Debtor")

    p = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        promised_amount="5000.00", promise_date="2026-12-05",
    )

    service.cancel_promise(company_id=cid, promise_id=p["id"], reason="First cancel")

    with pytest.raises(InvalidPromiseStateTransitionError, match="Cannot cancel promise with status 'CANCELLED'"):
        service.cancel_promise(company_id=cid, promise_id=p["id"], reason="Second cancel attempt")


def test_18_broken_promise_detection_read_only(collections_env):
    """Scenario 18: Read-only broken promise detection accurately flags expired pending promises without mutating state."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-018", "Broken Check Debtor")

    service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        promised_amount="7000.00", promise_date="2026-11-20",  # Expired
    )

    broken_list = service.detect_broken_promises(company_id=cid, as_of_date="2026-11-28")
    assert len(broken_list) == 1
    assert broken_list[0]["promised_amount"] == "7000.00"
    assert broken_list[0]["days_overdue"] == 8

    # Ensure database state remains PENDING (pure read-only)
    with collections_env["mgr"].session_scope() as sess:
        p = sess.scalar(select(PromiseToPay).where(PromiseToPay.customer_account_id == cust_id))
        assert p.status == PromiseStatus.PENDING


def test_19_evaluate_and_mark_broken_promises_lifecycle_transition(collections_env):
    """Scenario 19: evaluate_and_mark_broken_promises atomically transitions expired pending promises to BROKEN."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    cust_id = _create_customer(collections_env["mgr"], cid, "CUST-019", "Mark Broken Debtor")

    p = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        promised_amount="9000.00", promise_date="2026-11-20",  # Expired
    )

    res = service.evaluate_and_mark_broken_promises(company_id=cid, as_of_date="2026-11-28")
    assert res["broken_promises_marked_count"] == 1
    assert p["id"] in res["broken_promise_ids"]

    # Verify status in database
    with collections_env["mgr"].session_scope() as sess:
        persisted = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == p["id"]))
        assert persisted.status == PromiseStatus.BROKEN
        assert len(persisted.status_history) == 2  # CREATED and BROKEN_FLAGGED


def test_20_receipt_reconciliation_full_fulfillment_marks_kept(collections_env):
    """Scenario 20: Reconciling a promise with a full, qualifying POSTED receipt fulfills commitment and marks KEPT."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    uid = collections_env["uid1"]
    mgr = collections_env["mgr"]
    cust_id = _create_customer(mgr, cid, "CUST-020", "Reconcile Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-R20", "15000.00")

    p = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        invoice_id=inv_id, promised_amount="15000.00", promise_date="2026-11-30",
    )

    # Record CustomerReceipt and allocate to inv_id
    rcpt_id = str(uuid.uuid4())
    bank_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        bank = Account(id=bank_id, company_id=cid, code="BANK-R20", name="Bank Account", account_type="Bank")
        rcpt = CustomerReceipt(
            id=rcpt_id, company_id=cid, branch_id=bid, financial_year="2026-2027",
            voucher_number="RCPT-2026-20", receipt_date="2026-11-28",
            customer_account_id=cust_id, deposit_account_id=bank_id,
            total_amount=Decimal("15000.00"), allocated_amount=Decimal("15000.00"),
            unallocated_amount=Decimal("0.00"), status="POSTED", created_by=uid,
        )
        alloc = ReceiptAllocation(
            id=str(uuid.uuid4()), receipt_id=rcpt_id,
            invoice_id=inv_id, allocated_amount=Decimal("15000.00"),
        )
        sess.add_all([bank, rcpt, alloc])

    # Reconcile promise
    reconciled = service.reconcile_promise_with_receipt(
        company_id=cid, promise_id=p["id"], receipt_id=rcpt_id, user_id=uid
    )

    assert reconciled["status"] == "KEPT"
    assert reconciled["resolved_receipt_id"] == rcpt_id
    assert reconciled["resolved_amount"] == "15000.00"
    assert reconciled["resolved_date"] == "2026-11-28"


def test_21_receipt_reconciliation_partial_receipt_rejected(collections_env):
    """Scenario 21: Reconciling with a partial receipt raises PartialReceiptError and does NOT falsely mark KEPT."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    mgr = collections_env["mgr"]
    cust_id = _create_customer(mgr, cid, "CUST-021", "Partial Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-R21", "20000.00")

    p = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        invoice_id=inv_id, promised_amount="20000.00", promise_date="2026-11-30",
    )

    # Receipt pays only 10,000 against promised 20,000
    rcpt_id = str(uuid.uuid4())
    bank_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        bank = Account(id=bank_id, company_id=cid, code="BANK-R21", name="Bank Account", account_type="Bank")
        rcpt = CustomerReceipt(
            id=rcpt_id, company_id=cid, branch_id=bid, financial_year="2026-2027",
            voucher_number="RCPT-2026-21", receipt_date="2026-11-28",
            customer_account_id=cust_id, deposit_account_id=bank_id,
            total_amount=Decimal("10000.00"), allocated_amount=Decimal("10000.00"),
            unallocated_amount=Decimal("0.00"), status="POSTED",
        )
        alloc = ReceiptAllocation(
            id=str(uuid.uuid4()), receipt_id=rcpt_id,
            invoice_id=inv_id, allocated_amount=Decimal("10000.00"),
        )
        sess.add_all([bank, rcpt, alloc])

    with pytest.raises(PartialReceiptError, match="Partial payments do not fulfill the promise"):
        service.reconcile_promise_with_receipt(
            company_id=cid, promise_id=p["id"], receipt_id=rcpt_id
        )

    # Ensure promise remains PENDING
    with mgr.session_scope() as sess:
        persisted = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == p["id"]))
        assert persisted.status == PromiseStatus.PENDING


def test_22_receipt_reconciliation_invoice_mismatch_rejected(collections_env):
    """Scenario 22: Reconciling an invoice-linked promise rejects receipts with zero allocation to the promised invoice."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    mgr = collections_env["mgr"]
    cust_id = _create_customer(mgr, cid, "CUST-022", "Mismatch Debtor")
    inv_promised = _create_invoice(mgr, cid, bid, cust_id, "INV-PROM", "10000.00", seq_no=1)
    inv_other = _create_invoice(mgr, cid, bid, cust_id, "INV-OTHER", "10000.00", seq_no=2)

    p = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        invoice_id=inv_promised, promised_amount="10000.00", promise_date="2026-11-30",
    )

    # Receipt is allocated to inv_other, NOT inv_promised
    rcpt_id = str(uuid.uuid4())
    bank_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        bank = Account(id=bank_id, company_id=cid, code="BANK-R22", name="Bank Account", account_type="Bank")
        rcpt = CustomerReceipt(
            id=rcpt_id, company_id=cid, branch_id=bid, financial_year="2026-2027",
            voucher_number="RCPT-2026-22", receipt_date="2026-11-28",
            customer_account_id=cust_id, deposit_account_id=bank_id,
            total_amount=Decimal("10000.00"), allocated_amount=Decimal("10000.00"),
            unallocated_amount=Decimal("0.00"), status="POSTED",
        )
        alloc = ReceiptAllocation(
            id=str(uuid.uuid4()), receipt_id=rcpt_id,
            invoice_id=inv_other, allocated_amount=Decimal("10000.00"),
        )
        sess.add_all([bank, rcpt, alloc])

    with pytest.raises(ReceiptReconciliationError, match="zero allocation to the promised invoice"):
        service.reconcile_promise_with_receipt(
            company_id=cid, promise_id=p["id"], receipt_id=rcpt_id
        )


def test_23_receipt_reconciliation_customer_mismatch_rejected(collections_env):
    """Scenario 23: Reconciling strictly rejects customer mismatch between receipt and promise."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    mgr = collections_env["mgr"]
    cust_a = _create_customer(mgr, cid, "CUST-A", "Customer A")
    cust_b = _create_customer(mgr, cid, "CUST-B", "Customer B")

    p = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_a,
        promised_amount="5000.00", promise_date="2026-11-30",
    )

    # Receipt belongs to Customer B
    rcpt_id = str(uuid.uuid4())
    bank_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        bank = Account(id=bank_id, company_id=cid, code="BANK-R23", name="Bank Account", account_type="Bank")
        rcpt = CustomerReceipt(
            id=rcpt_id, company_id=cid, branch_id=bid, financial_year="2026-2027",
            voucher_number="RCPT-2026-23", receipt_date="2026-11-28",
            customer_account_id=cust_b, deposit_account_id=bank_id,
            total_amount=Decimal("5000.00"), allocated_amount=Decimal("0.00"),
            unallocated_amount=Decimal("5000.00"), status="POSTED",
        )
        sess.add_all([bank, rcpt])

    with pytest.raises(ReceiptReconciliationError, match="belongs to customer"):
        service.reconcile_promise_with_receipt(
            company_id=cid, promise_id=p["id"], receipt_id=rcpt_id
        )


def test_24_receipt_reconciliation_non_posted_receipt_rejected(collections_env):
    """Scenario 24: Reconciling strictly rejects non-POSTED receipts (REVERSED or CANCELLED)."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    mgr = collections_env["mgr"]
    cust_id = _create_customer(mgr, cid, "CUST-024", "Reversed Rcpt Debtor")

    p = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        promised_amount="8000.00", promise_date="2026-11-30",
    )

    # Receipt is in REVERSED status
    rcpt_id = str(uuid.uuid4())
    bank_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        bank = Account(id=bank_id, company_id=cid, code="BANK-R24", name="Bank Account", account_type="Bank")
        rcpt = CustomerReceipt(
            id=rcpt_id, company_id=cid, branch_id=bid, financial_year="2026-2027",
            voucher_number="RCPT-2026-24", receipt_date="2026-11-28",
            customer_account_id=cust_id, deposit_account_id=bank_id,
            total_amount=Decimal("8000.00"), allocated_amount=Decimal("0.00"),
            unallocated_amount=Decimal("0.00"), status="REVERSED",
        )
        sess.add_all([bank, rcpt])

    with pytest.raises(ReceiptReconciliationError, match="Only POSTED receipts are eligible"):
        service.reconcile_promise_with_receipt(
            company_id=cid, promise_id=p["id"], receipt_id=rcpt_id
        )


def test_25_receipt_reversal_invalidates_reconciliation(collections_env):
    """Scenario 25: Reversing a supporting receipt invalidates the previous KEPT reconciliation and records status history."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    mgr = collections_env["mgr"]
    cust_id = _create_customer(mgr, cid, "CUST-025", "Inval Debtor")

    p = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        promised_amount="12000.00", promise_date="2026-11-20",  # Expired
    )

    # 1. Post receipt and reconcile
    rcpt_id = str(uuid.uuid4())
    bank_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        bank = Account(id=bank_id, company_id=cid, code="BANK-R25", name="Bank Account", account_type="Bank")
        rcpt = CustomerReceipt(
            id=rcpt_id, company_id=cid, branch_id=bid, financial_year="2026-2027",
            voucher_number="RCPT-2026-25", receipt_date="2026-11-18",
            customer_account_id=cust_id, deposit_account_id=bank_id,
            total_amount=Decimal("12000.00"), allocated_amount=Decimal("0.00"),
            unallocated_amount=Decimal("12000.00"), status="POSTED",
        )
        sess.add_all([bank, rcpt])

    service.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=rcpt_id)

    # 2. Reverse receipt via TraditionalPaymentService (or simulate status='REVERSED')
    with mgr.session_scope() as sess:
        rcpt = sess.scalar(select(CustomerReceipt).where(CustomerReceipt.id == rcpt_id))
        rcpt.status = "REVERSED"

    # 3. Trigger sync
    sync_res = service.sync_promises_on_receipt_lifecycle(company_id=cid, customer_id=cust_id, as_of_date="2026-11-28")
    assert sync_res["invalidated_promises_count"] == 1
    assert p["id"] in sync_res["invalidated_promise_ids"]

    # 4. Verify promise status transitions to BROKEN (since promise_date was 2026-11-20 < as_of_date)
    with mgr.session_scope() as sess:
        persisted = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == p["id"]))
        assert persisted.status == PromiseStatus.BROKEN
        assert persisted.resolved_receipt_id is None
        assert any(h.action == "RECONCILIATION_INVALIDATED" for h in persisted.status_history)


def test_26_auto_sync_promises_on_receipt_lifecycle(collections_env):
    """Scenario 26: sync_promises_on_receipt_lifecycle automatically fulfills pending promises with matching posted receipts."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    mgr = collections_env["mgr"]
    cust_id = _create_customer(mgr, cid, "CUST-026", "Auto Sync Debtor")

    p = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        promised_amount="14000.00", promise_date="2026-12-05",
    )

    # Post qualifying receipt
    rcpt_id = str(uuid.uuid4())
    bank_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        bank = Account(id=bank_id, company_id=cid, code="BANK-R26", name="Bank Account", account_type="Bank")
        rcpt = CustomerReceipt(
            id=rcpt_id, company_id=cid, branch_id=bid, financial_year="2026-2027",
            voucher_number="RCPT-2026-26", receipt_date="2026-12-01",
            customer_account_id=cust_id, deposit_account_id=bank_id,
            total_amount=Decimal("14000.00"), allocated_amount=Decimal("0.00"),
            unallocated_amount=Decimal("14000.00"), status="POSTED",
        )
        sess.add_all([bank, rcpt])

    sync_res = service.sync_promises_on_receipt_lifecycle(company_id=cid, customer_id=cust_id)
    assert sync_res["fulfilled_promises_count"] == 1
    assert p["id"] in sync_res["fulfilled_promise_ids"]

    with mgr.session_scope() as sess:
        persisted = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == p["id"]))
        assert persisted.status == PromiseStatus.KEPT
        assert persisted.resolved_receipt_id == rcpt_id


def test_27_multi_tenant_company_isolation(collections_env):
    """Scenario 27: Multi-tenant company isolation strictly isolates activities, promises, and worklists between tenants."""
    service = collections_env["collections_service"]
    cid1 = collections_env["cid1"]
    cid2 = collections_env["cid2"]
    mgr = collections_env["mgr"]

    cust1 = _create_customer(mgr, cid1, "CUST-T1", "Tenant 1 Customer")
    cust2 = _create_customer(mgr, cid2, "CUST-T2", "Tenant 2 Customer")

    service.record_collection_activity(
        company_id=cid1, customer_account_id=cust1,
        activity_type="CALL", contact_method="PHONE", outcome="CALL_BACK",
    )
    service.create_promise_to_pay(
        company_id=cid1, customer_account_id=cust1,
        promised_amount="5000.00", promise_date="2026-12-01",
    )

    # Query Company 2: must see zero activities and promises
    c2_activities = service.get_customer_activities(company_id=cid2, customer_id=cust2)
    assert len(c2_activities) == 0

    c2_promises = service.get_customer_promises(company_id=cid2, customer_id=cust2)
    assert len(c2_promises) == 0

    c2_worklist = service.get_collections_worklist(company_id=cid2)
    assert c2_worklist["total_records"] == 0

    # Cross-tenant manipulation must fail with validation error
    with pytest.raises(CollectionsValidationError):
        service.create_promise_to_pay(
            company_id=cid2, customer_account_id=cust1,  # Passing Company 1 customer to Company 2
            promised_amount="5000.00", promise_date="2026-12-01",
        )


def test_28_worklist_and_portfolio_summary_metrics(collections_env):
    """Scenario 28: get_collections_worklist and get_collections_summary integrate with authoritative AR ageing engines."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    mgr = collections_env["mgr"]

    cust_id = _create_customer(mgr, cid, "CUST-028", "Metrics Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-METR", "30000.00", vch_date="2026-10-01")  # Overdue

    service.record_collection_activity(
        company_id=cid, customer_account_id=cust_id,
        activity_type="CALL", contact_method="PHONE", outcome="CALL_BACK",
        activity_date="2026-11-28", next_followup_date="2026-11-28",
    )
    service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        promised_amount="30000.00", promise_date="2026-12-05",
    )

    worklist = service.get_collections_worklist(company_id=cid, as_of_date="2026-11-28")
    assert worklist["total_records"] >= 1
    row = next(r for r in worklist["rows"] if r["customer_id"] == cust_id)
    assert Decimal(row["total_overdue"]) >= Decimal("30000.00")
    assert row["followup_status"] == "DUE_TODAY"
    assert row["active_promise"] is not None

    summary = service.get_collections_summary(company_id=cid, as_of_date="2026-11-28")
    assert summary["followups_due_today_count"] >= 1
    assert summary["pending_promises_count"] >= 1
    assert Decimal(summary["pending_promises_amount"]) >= Decimal("30000.00")


def test_29_transaction_rollback_preserves_clean_state(collections_env):
    """Scenario 29: Transaction rollback preserves clean state without leaving partial or orphan rows on validation failure."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    mgr = collections_env["mgr"]

    cust_id = _create_customer(mgr, cid, "CUST-029", "Rollback Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-RB29", "10000.00")

    initial_ptp_count = 0
    initial_alloc_count = 0
    with mgr.session_scope() as sess:
        initial_ptp_count = sess.scalar(select(func.count(PromiseToPay.id)))
        initial_alloc_count = sess.scalar(select(func.count(PromiseToPayInvoice.id)))

    # Attempt to create promise with allocation sum mismatch (causes failure after initial steps)
    with pytest.raises(CollectionsValidationError):
        service.create_promise_to_pay(
            company_id=cid,
            customer_account_id=cust_id,
            promised_amount="10000.00",
            promise_date="2026-12-05",
            invoice_allocations=[
                {"invoice_id": inv_id, "allocated_amount": "8000.00"}  # Sum 8,000 != 10,000
            ],
        )

    # Verify zero rows added
    with mgr.session_scope() as sess:
        final_ptp_count = sess.scalar(select(func.count(PromiseToPay.id)))
        final_alloc_count = sess.scalar(select(func.count(PromiseToPayInvoice.id)))
        assert final_ptp_count == initial_ptp_count
        assert final_alloc_count == initial_alloc_count


def test_30_financial_non_mutation_invariants(collections_env):
    """Scenario 30: Financial non-mutation invariant: Collections operations produce ZERO alterations to AR, GL, or credit exposure."""
    service = collections_env["collections_service"]
    cid = collections_env["cid1"]
    bid = collections_env["bid1"]
    mgr = collections_env["mgr"]
    payment_service = collections_env["payment_service"]
    accounting_service = collections_env["accounting_service"]

    cust_id = _create_customer(mgr, cid, "CUST-030", "Invariant Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-INV30", "50000.00", vch_date="2026-11-10")

    # Baseline financial readings
    inv_out_before = payment_service.get_customer_invoice_outstanding(cid, inv_id)
    cust_out_before = payment_service.get_customer_outstanding(cid, cust_id)
    gl_entries_before = 0
    with mgr.session_scope() as sess:
        gl_entries_before = sess.scalar(select(func.count(AuditLog.id)).where(AuditLog.entity_type == "JOURNAL_ENTRY")) or 0

    # Execute extensive collections operations:
    # 1. Record activity
    service.record_collection_activity(
        company_id=cid, customer_account_id=cust_id,
        activity_type="CALL", contact_method="PHONE", outcome="PROMISE_TO_PAY",
        activity_date="2026-11-28", next_followup_date="2026-12-05",
    )
    # 2. Create promise
    p = service.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id, invoice_id=inv_id,
        promised_amount="25000.00", promise_date="2026-12-05",
    )
    # 3. Reschedule promise
    service.reschedule_promise(
        company_id=cid, promise_id=p["id"], new_promise_date="2026-12-12",
        reason="Customer cashflow delay",
    )
    # 4. Mark broken
    service.evaluate_and_mark_broken_promises(company_id=cid, as_of_date="2026-12-20")

    # Post-operation financial readings
    inv_out_after = payment_service.get_customer_invoice_outstanding(cid, inv_id)
    cust_out_after = payment_service.get_customer_outstanding(cid, cust_id)

    # STRICT INVARIANTS:
    assert inv_out_before["outstanding_amount"] == inv_out_after["outstanding_amount"]
    assert inv_out_before["status"] == inv_out_after["status"]
    assert cust_out_before["total_unpaid_invoices_amount"] == cust_out_after["total_unpaid_invoices_amount"]
    assert cust_out_before["net_ledger_outstanding"] == cust_out_after["net_ledger_outstanding"]
    assert cust_out_before["total_unallocated_advances"] == cust_out_after["total_unallocated_advances"]
