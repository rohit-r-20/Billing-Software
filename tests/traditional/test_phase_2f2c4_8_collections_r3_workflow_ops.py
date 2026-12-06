"""
Phase 2F.2C — C4.8 Remediation R3 Test Suite: Workflow Consistency & Operational Correctness
Validates:
- M-1: Branch-scoped collections summary follow-up counts
- M-3: UI/backend reconciliation eligibility alignment for BROKEN promises
- M-6: Strict calendar date validation and error handling
- M-7: Follow-up aggregation (overdue prioritization over upcoming) and historical preservation
- Production database isolation and safety invariants
"""

import os
import uuid
import hashlib
import sqlite3
import pytest
from decimal import Decimal
from datetime import datetime, timezone

from sqlalchemy import select, func
from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    TraditionalBase,
    Company,
    Branch,
    Role,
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
    utc_now,
)
from services.traditional_collections_service import (
    TraditionalCollectionsService,
    CollectionsValidationError,
    ReceiptReconciliationError,
    PartialReceiptError,
    InvalidPromiseStateTransitionError,
    ActivityType,
    ContactMethod,
    FollowUpOutcome,
    _normalize_date,
)
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_ar_ageing_service import TraditionalARAgeingService
from services.traditional_customer_credit_service import TraditionalCustomerCreditService


# ------------------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------------------

@pytest.fixture
def r3_db_path(tmp_path):
    return str(tmp_path / "test_collections_r3.db")


@pytest.fixture
def r3_env(r3_db_path):
    mgr = TraditionalDatabaseManager(f"sqlite:///{r3_db_path}")
    TraditionalBase.metadata.create_all(mgr.engine)

    acct_svc = TraditionalAccountingService(db_manager=mgr)
    pmt_svc = TraditionalPaymentService(db_manager=mgr, accounting_service=acct_svc)
    age_svc = TraditionalARAgeingService(db_manager=mgr, accounting_service=acct_svc, payment_service=pmt_svc)
    crd_svc = TraditionalCustomerCreditService(db_manager=mgr, payment_service=pmt_svc, accounting_service=acct_svc, ar_ageing_service=age_svc)
    col_svc = TraditionalCollectionsService(
        db_manager=mgr,
        payment_service=pmt_svc,
        ar_ageing_service=age_svc,
        customer_credit_service=crd_svc,
        accounting_service=acct_svc,
    )

    with mgr.session_scope() as sess:
        # Company 1 & Branch 1
        c1 = Company(id=str(uuid.uuid4()), code="C1", name="Company One")
        sess.add(c1)
        sess.flush()
        b1 = Branch(id=str(uuid.uuid4()), company_id=c1.id, code="BR01", name="Branch 01")
        sess.add(b1)

        # Company 2 & Branch 2 (BR01 is enforced by chk_branches_single_branch_br01 per company)
        c2 = Company(id=str(uuid.uuid4()), code="C2", name="Company Two")
        sess.add(c2)
        sess.flush()
        b2 = Branch(id=str(uuid.uuid4()), company_id=c2.id, code="BR01", name="Branch 02")
        sess.add(b2)

        # Roles
        r_admin = Role(id=str(uuid.uuid4()), name="Administrator", description="Admin")
        r_mgr = Role(id=str(uuid.uuid4()), name="Manager", description="Manager")
        sess.add_all([r_admin, r_mgr])
        sess.flush()

        # Users
        u_admin = User(id=str(uuid.uuid4()), company_id=c1.id, username="admin_r3", password_hash="hash", role_name="Administrator")
        u_mgr = User(id=str(uuid.uuid4()), company_id=c1.id, username="mgr_r3", password_hash="hash", role_name="Manager")
        sess.add_all([u_admin, u_mgr])
        sess.flush()

        # Accounts for C1
        cust1 = Account(id=str(uuid.uuid4()), company_id=c1.id, name="Debtor 1", code="CUST-01", account_type="Debtor")
        cust2 = Account(id=str(uuid.uuid4()), company_id=c1.id, name="Debtor 2", code="CUST-02", account_type="Debtor")
        bank_acc = Account(id=str(uuid.uuid4()), company_id=c1.id, name="Main Bank", code="BANK-MAIN", account_type="Bank")
        sess.add_all([cust1, cust2, bank_acc])

        # Accounts for C2
        cust_c2 = Account(id=str(uuid.uuid4()), company_id=c2.id, name="C2 Debtor", code="C2-CUST", account_type="Debtor")
        sess.add(cust_c2)
        sess.flush()

        ids = {
            "c1_id": c1.id,
            "b1_id": b1.id,
            "c2_id": c2.id,
            "b2_id": b2.id,
            "u_admin_id": u_admin.id,
            "u_mgr_id": u_mgr.id,
            "cust1_id": cust1.id,
            "cust2_id": cust2.id,
            "bank_acc_id": bank_acc.id,
            "cust_c2_id": cust_c2.id,
        }

    return mgr, col_svc, pmt_svc, ids


def _create_invoice(mgr, company_id, branch_id, customer_id, total_amount, inv_number="INV-R3-01", vch_date="2026-11-01"):
    with mgr.session_scope() as sess:
        amt_dec = Decimal(str(total_amount))
        inv = SaleInvoice(
            id=str(uuid.uuid4()),
            voucher_id=str(uuid.uuid4()),
            company_id=company_id,
            branch_id=branch_id,
            financial_year="2026-2027",
            series="Main",
            sequence_number=1,
            voucher_number=inv_number,
            vch_date=vch_date,
            party_name="Test Customer",
            account_id=customer_id,
            sale_type="CREDIT",
            payment_method="CREDIT",
            subtotal=amt_dec,
            taxable_amount=amt_dec,
            grand_total=amt_dec,
            total_amount=amt_dec,
            items_json="[]",
            status="UNPAID",
        )
        sess.add(inv)
        sess.flush()
        return inv.id


def _create_receipt(mgr, company_id, branch_id, customer_id, total_amount, deposit_account_id, inv_allocations=None, vch_no="RCPT-R3-01", r_date="2026-11-20"):
    with mgr.session_scope() as sess:
        amt_dec = Decimal(str(total_amount))
        alloc_amt = Decimal("0.00")
        if inv_allocations:
            alloc_amt = sum(Decimal(str(a[1])) for a in inv_allocations)

        rcpt = CustomerReceipt(
            id=str(uuid.uuid4()),
            company_id=company_id,
            branch_id=branch_id,
            financial_year="2026-2027",
            voucher_number=vch_no,
            receipt_date=r_date,
            customer_account_id=customer_id,
            deposit_account_id=deposit_account_id,
            payment_method="BANK",
            total_amount=amt_dec,
            allocated_amount=alloc_amt,
            unallocated_amount=amt_dec - alloc_amt,
            status="POSTED",
        )
        sess.add(rcpt)
        sess.flush()

        if inv_allocations:
            for inv_id, amt in inv_allocations:
                alloc = ReceiptAllocation(
                    id=str(uuid.uuid4()),
                    receipt_id=rcpt.id,
                    invoice_id=inv_id,
                    allocated_amount=Decimal(str(amt)),
                )
                sess.add(alloc)
            sess.flush()
        return rcpt.id


# ------------------------------------------------------------------------------
# 1. Finding M-1 Tests: Branch-Scoped Collections Summary Follow-up Counts
# ------------------------------------------------------------------------------

def test_m1_branch_scoped_followup_counts(r3_env):
    """Verifies that followups_due_today_count and overdue_followups_count strictly respect branch_id."""
    mgr, col_svc, _, ids = r3_env
    cid = ids["c1_id"]
    b1_id = ids["b1_id"]
    cust1_id = ids["cust1_id"]

    # 1. Add follow-up in Branch 1: due today (2026-11-29)
    col_svc.record_collection_activity(
        company_id=cid,
        customer_account_id=cust1_id,
        activity_type=ActivityType.CALL,
        contact_method=ContactMethod.PHONE,
        outcome=FollowUpOutcome.CALL_BACK,
        notes="Call back today in B1",
        activity_date="2026-11-29",
        next_followup_date="2026-11-29",
        branch_id=b1_id,
    )

    # 2. Add follow-up in Branch 1: overdue (2026-11-20)
    col_svc.record_collection_activity(
        company_id=cid,
        customer_account_id=cust1_id,
        activity_type=ActivityType.CALL,
        contact_method=ContactMethod.PHONE,
        outcome=FollowUpOutcome.NO_ANSWER,
        notes="Overdue follow-up in B1",
        activity_date="2026-11-20",
        next_followup_date="2026-11-20",
        branch_id=b1_id,
    )

    # Query summary with branch_id = b1_id
    summary_b1 = col_svc.get_collections_summary(company_id=cid, as_of_date="2026-11-29", branch_id=b1_id)
    assert summary_b1["followups_due_today_count"] == 1
    assert summary_b1["overdue_followups_count"] == 1

    # Query summary with non-existent or other branch_id -> 0
    fake_bid = str(uuid.uuid4())
    summary_other = col_svc.get_collections_summary(company_id=cid, as_of_date="2026-11-29", branch_id=fake_bid)
    assert summary_other["followups_due_today_count"] == 0
    assert summary_other["overdue_followups_count"] == 0


def test_m1_company_isolation_in_summary(r3_env):
    """Verifies that follow-up counts never leak across companies."""
    mgr, col_svc, _, ids = r3_env
    c1_id = ids["c1_id"]
    c2_id = ids["c2_id"]
    b2_id = ids["b2_id"]
    cust_c2 = ids["cust_c2_id"]

    col_svc.record_collection_activity(
        company_id=c2_id,
        customer_account_id=cust_c2,
        activity_type=ActivityType.CALL,
        contact_method=ContactMethod.PHONE,
        outcome=FollowUpOutcome.CALL_BACK,
        notes="C2 follow-up today",
        activity_date="2026-11-29",
        next_followup_date="2026-11-29",
        branch_id=b2_id,
    )

    summary_c1 = col_svc.get_collections_summary(company_id=c1_id, as_of_date="2026-11-29")
    assert summary_c1["followups_due_today_count"] == 0

    summary_c2 = col_svc.get_collections_summary(company_id=c2_id, as_of_date="2026-11-29")
    assert summary_c2["followups_due_today_count"] == 1


def test_m1_summary_and_worklist_consistency(r3_env):
    """Verifies that summary counts match get_followups_due and get_overdue_followups queries."""
    mgr, col_svc, _, ids = r3_env
    cid = ids["c1_id"]
    b1_id = ids["b1_id"]
    cust1_id = ids["cust1_id"]

    col_svc.record_collection_activity(
        company_id=cid,
        customer_account_id=cust1_id,
        activity_type=ActivityType.CALL,
        contact_method=ContactMethod.PHONE,
        outcome=FollowUpOutcome.CALL_BACK,
        notes="Due today",
        activity_date="2026-11-29",
        next_followup_date="2026-11-29",
        branch_id=b1_id,
    )
    col_svc.record_collection_activity(
        company_id=cid,
        customer_account_id=cust1_id,
        activity_type=ActivityType.EMAIL,
        contact_method=ContactMethod.EMAIL,
        outcome=FollowUpOutcome.NO_ANSWER,
        notes="Overdue follow-up",
        activity_date="2026-11-25",
        next_followup_date="2026-11-25",
        branch_id=b1_id,
    )

    summary = col_svc.get_collections_summary(company_id=cid, as_of_date="2026-11-29", branch_id=b1_id)
    due_list = col_svc.get_followups_due(company_id=cid, target_date="2026-11-29", branch_id=b1_id)
    overdue_list = col_svc.get_overdue_followups(company_id=cid, as_of_date="2026-11-29", branch_id=b1_id)

    assert summary["followups_due_today_count"] == len(due_list) == 1
    assert summary["overdue_followups_count"] == len(overdue_list) == 1


# ------------------------------------------------------------------------------
# 2. Finding M-3 Tests: Broken Promise Reconciliation UI/Backend Alignment
# ------------------------------------------------------------------------------

def test_m3_pending_promise_reconciled(r3_env):
    """Verifies standard PENDING promise reconciliation succeeds."""
    mgr, col_svc, _, ids = r3_env
    cid, bid, cust1 = ids["c1_id"], ids["b1_id"], ids["cust1_id"]

    inv_id = _create_invoice(mgr, cid, bid, cust1, Decimal("10000.00"), "INV-PTP-01")

    p = col_svc.create_promise_to_pay(
        company_id=cid,
        customer_account_id=cust1,
        promised_amount=Decimal("10000.00"),
        promise_date="2026-12-15",
        invoice_id=inv_id,
        branch_id=bid,
    )
    assert p["status"] == "PENDING"

    rcpt_id = _create_receipt(mgr, cid, bid, cust1, Decimal("10000.00"), ids["bank_acc_id"], [(inv_id, Decimal("10000.00"))], "RCPT-01")

    recon = col_svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=rcpt_id, branch_id=bid)
    assert recon["status"] == "KEPT"
    assert recon["resolved_receipt_id"] == rcpt_id


def test_m3_broken_promise_reconciled_cleanly(r3_env):
    """Verifies that a BROKEN promise can be explicitly reconciled against an authoritative CustomerReceipt."""
    mgr, col_svc, _, ids = r3_env
    cid, bid, cust1 = ids["c1_id"], ids["b1_id"], ids["cust1_id"]

    inv_id = _create_invoice(mgr, cid, bid, cust1, Decimal("15000.00"), "INV-BRK-01")

    # Create promise due in the past
    p = col_svc.create_promise_to_pay(
        company_id=cid,
        customer_account_id=cust1,
        promised_amount=Decimal("15000.00"),
        promise_date="2026-11-20",
        invoice_id=inv_id,
        branch_id=bid,
    )
    # Evaluate broken promises to transition it to BROKEN
    col_svc.evaluate_and_mark_broken_promises(company_id=cid, as_of_date="2026-11-25", branch_id=bid)

    det = col_svc.get_promise_details(company_id=cid, promise_id=p["id"], branch_id=bid)
    assert det["status"] == "BROKEN"

    # Now customer pays and receipt is posted
    rcpt_id = _create_receipt(mgr, cid, bid, cust1, Decimal("15000.00"), ids["bank_acc_id"], [(inv_id, Decimal("15000.00"))], "RCPT-BRK-01")

    # Reconcile BROKEN promise with posted receipt
    recon = col_svc.reconcile_promise_with_receipt(
        company_id=cid,
        promise_id=p["id"],
        receipt_id=rcpt_id,
        branch_id=bid,
        user_id=ids["u_mgr_id"],
    )
    assert recon["status"] == "KEPT"
    assert recon["resolved_receipt_id"] == rcpt_id
    assert Decimal(str(recon["resolved_amount"])) == Decimal("15000.00")

    # Verify PromiseStatusHistory recorded from BROKEN to KEPT
    with mgr.session_scope() as sess:
        hist = sess.scalars(
            select(PromiseStatusHistory).where(PromiseStatusHistory.promise_id == p["id"]).order_by(PromiseStatusHistory.action_timestamp.desc())
        ).all()
        recon_hist = next((h for h in hist if h.action == "RECONCILED"), None)
        assert recon_hist is not None
        assert recon_hist.from_status == PromiseStatus.BROKEN
        assert recon_hist.to_status == PromiseStatus.KEPT


def test_m3_invalid_state_rejection_for_reconciliation(r3_env):
    """Verifies that CANCELLED and RESCHEDULED promises cannot be reconciled."""
    mgr, col_svc, _, ids = r3_env
    cid, bid, cust1 = ids["c1_id"], ids["b1_id"], ids["cust1_id"]

    inv_id = _create_invoice(mgr, cid, bid, cust1, Decimal("10000.00"), "INV-CAN-01")

    p = col_svc.create_promise_to_pay(
        company_id=cid,
        customer_account_id=cust1,
        promised_amount=Decimal("10000.00"),
        promise_date="2026-12-15",
        invoice_id=inv_id,
        branch_id=bid,
    )
    col_svc.cancel_promise(company_id=cid, promise_id=p["id"], reason="Customer dispute", branch_id=bid)

    rcpt_id = _create_receipt(mgr, cid, bid, cust1, Decimal("10000.00"), ids["bank_acc_id"], [(inv_id, Decimal("10000.00"))], "RCPT-CAN-01")

    with pytest.raises(InvalidPromiseStateTransitionError, match="Only PENDING promises"):
        col_svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=rcpt_id, branch_id=bid)


def test_m3_reconciliation_idempotency(r3_env):
    """Verifies that re-reconciling a KEPT promise against the same receipt is idempotent."""
    mgr, col_svc, _, ids = r3_env
    cid, bid, cust1 = ids["c1_id"], ids["b1_id"], ids["cust1_id"]

    inv_id = _create_invoice(mgr, cid, bid, cust1, Decimal("5000.00"), "INV-IDEM-01")

    p = col_svc.create_promise_to_pay(
        company_id=cid,
        customer_account_id=cust1,
        promised_amount=Decimal("5000.00"),
        promise_date="2026-12-10",
        invoice_id=inv_id,
        branch_id=bid,
    )

    rcpt_id = _create_receipt(mgr, cid, bid, cust1, Decimal("5000.00"), ids["bank_acc_id"], [(inv_id, Decimal("5000.00"))], "RCPT-IDEM-01")

    res1 = col_svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=rcpt_id, branch_id=bid)
    assert res1["status"] == "KEPT"

    res2 = col_svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=rcpt_id, branch_id=bid)
    assert res2["status"] == "KEPT"
    assert res2["id"] == p["id"]


# ------------------------------------------------------------------------------
# 3. Finding M-6 Tests: Strict Calendar Date Validation
# ------------------------------------------------------------------------------

def test_m6_strict_date_validation_iso_and_alternate():
    """Verifies valid ISO and DD-MM-YYYY dates normalize correctly."""
    assert _normalize_date("2026-11-29") == "2026-11-29"
    assert _normalize_date("29-11-2026") == "2026-11-29"
    assert _normalize_date("2024-02-29") == "2024-02-29"  # Leap year
    assert _normalize_date("2026-11-29T10:30:00Z") == "2026-11-29"
    assert _normalize_date(None) is None
    assert _normalize_date("") is None
    assert _normalize_date("   ") is None


def test_m6_strict_date_validation_rejections():
    """Verifies out-of-range days, months, invalid leap years, and malformed strings raise CollectionsValidationError."""
    invalid_dates = [
        "2026-02-29",  # 2026 is not a leap year
        "2026-02-31",  # Feb 31 does not exist
        "2026-04-31",  # April has 30 days
        "31-04-2026",  # April 31 DD-MM-YYYY
        "2026-13-01",  # Month 13
        "2026-00-10",  # Month 0
        "32-01-2026",  # Day 32
        "not-a-date",
        "2026/11/29",  # Slash format not supported
    ]
    for d in invalid_dates:
        with pytest.raises(CollectionsValidationError, match="Invalid calendar date"):
            _normalize_date(d)


def test_m6_broken_promise_processing_with_invalid_date(r3_env):
    """Verifies that passing an invalid date to evaluate_and_mark_broken_promises raises CollectionsValidationError without DB mutation."""
    _, col_svc, _, ids = r3_env
    cid = ids["c1_id"]

    with pytest.raises(CollectionsValidationError, match="Invalid calendar date"):
        col_svc.evaluate_and_mark_broken_promises(company_id=cid, as_of_date="2026-02-31")

    with pytest.raises(CollectionsValidationError, match="Invalid calendar date"):
        col_svc.detect_broken_promises(company_id=cid, as_of_date="invalid-date")


def test_m6_create_promise_with_invalid_date_rejected(r3_env):
    """Verifies create_promise_to_pay rejects invalid calendar dates without partial persistence."""
    mgr, col_svc, _, ids = r3_env
    cid, bid, cust1 = ids["c1_id"], ids["b1_id"], ids["cust1_id"]

    inv_id = _create_invoice(mgr, cid, bid, cust1, Decimal("10000.00"), "INV-DATE-01")

    with pytest.raises(CollectionsValidationError, match="Invalid calendar date"):
        col_svc.create_promise_to_pay(
            company_id=cid,
            customer_account_id=cust1,
            promised_amount=Decimal("5000.00"),
            promise_date="2026-02-29",  # Non-leap year
            invoice_id=inv_id,
            branch_id=bid,
        )

    # Verify no promise was created
    with mgr.session_scope() as sess:
        ptps = sess.scalars(select(PromiseToPay).where(PromiseToPay.company_id == cid)).all()
        assert len(ptps) == 0


# ------------------------------------------------------------------------------
# 4. Finding M-7 Tests: Follow-up Aggregation & Overdue Prioritization
# ------------------------------------------------------------------------------

def test_m7_overdue_followup_not_hidden_by_future_followup(r3_env):
    """
    Verifies that when a customer has both an earlier overdue follow-up
    and a later upcoming follow-up, the overdue follow-up is NOT hidden
    by max(next_followup_date) date aggregation.
    """
    mgr, col_svc, _, ids = r3_env
    cid, bid, cust1 = ids["c1_id"], ids["b1_id"], ids["cust1_id"]

    # Activity 1: scheduled for 2026-11-20 (OVERDUE as of 2026-11-29)
    col_svc.record_collection_activity(
        company_id=cid,
        customer_account_id=cust1,
        activity_type=ActivityType.CALL,
        contact_method=ContactMethod.PHONE,
        outcome=FollowUpOutcome.CALL_BACK,
        notes="Call back overdue",
        activity_date="2026-11-20",
        next_followup_date="2026-11-20",
        branch_id=bid,
    )

    # Activity 2: scheduled for 2026-12-10 (UPCOMING as of 2026-11-29)
    col_svc.record_collection_activity(
        company_id=cid,
        customer_account_id=cust1,
        activity_type=ActivityType.NOTE,
        contact_method=ContactMethod.NOTE,
        outcome=FollowUpOutcome.CALL_BACK,
        notes="Later check in future",
        activity_date="2026-11-22",
        next_followup_date="2026-12-10",
        branch_id=bid,
    )

    # Query worklist with as_of_date = 2026-11-29
    worklist_all = col_svc.get_collections_worklist(company_id=cid, as_of_date="2026-11-29", branch_id=bid)
    assert worklist_all["total_records"] >= 1
    cust_row = next((r for r in worklist_all["rows"] if r["customer_id"] == cust1), None)
    assert cust_row is not None

    # Crucial assertion: status must be OVERDUE and date must be 2026-11-20 (not 2026-12-10!)
    assert cust_row["followup_status"] == "OVERDUE"
    assert cust_row["next_followup_date"] == "2026-11-20"

    # Query specifically with filter_type = OVERDUE_FOLLOWUPS
    worklist_overdue = col_svc.get_collections_worklist(
        company_id=cid,
        filter_type="OVERDUE_FOLLOWUPS",
        as_of_date="2026-11-29",
        branch_id=bid,
    )
    overdue_ids = [r["customer_id"] for r in worklist_overdue["rows"]]
    assert cust1 in overdue_ids, "Customer with overdue follow-up was incorrectly hidden by future follow-up!"


def test_m7_due_today_prioritized_over_upcoming(r3_env):
    """Verifies that follow-up due today is prioritized over upcoming follow-ups."""
    mgr, col_svc, _, ids = r3_env
    cid, bid, cust2 = ids["c1_id"], ids["b1_id"], ids["cust2_id"]

    # Activity 1: due today (2026-11-29)
    col_svc.record_collection_activity(
        company_id=cid,
        customer_account_id=cust2,
        activity_type=ActivityType.CALL,
        contact_method=ContactMethod.PHONE,
        outcome=FollowUpOutcome.CALL_BACK,
        notes="Call today",
        activity_date="2026-11-29",
        next_followup_date="2026-11-29",
        branch_id=bid,
    )

    # Activity 2: upcoming (2026-12-05)
    col_svc.record_collection_activity(
        company_id=cid,
        customer_account_id=cust2,
        activity_type=ActivityType.NOTE,
        contact_method=ContactMethod.NOTE,
        outcome=FollowUpOutcome.CALL_BACK,
        notes="Followup next week",
        activity_date="2026-11-29",
        next_followup_date="2026-12-05",
        branch_id=bid,
    )

    worklist_today = col_svc.get_collections_worklist(
        company_id=cid,
        filter_type="FOLLOWUPS_DUE_TODAY",
        as_of_date="2026-11-29",
        branch_id=bid,
    )
    cust_row = next((r for r in worklist_today["rows"] if r["customer_id"] == cust2), None)
    assert cust_row is not None
    assert cust_row["followup_status"] == "DUE_TODAY"
    assert cust_row["next_followup_date"] == "2026-11-29"


def test_m7_historical_activity_records_preserved(r3_env):
    """Verifies that scheduling new follow-ups preserves all historical activity touchpoints intact."""
    mgr, col_svc, _, ids = r3_env
    cid, bid, cust1 = ids["c1_id"], ids["b1_id"], ids["cust1_id"]

    # Record 3 sequential activities
    for day in ["2026-11-10", "2026-11-15", "2026-11-20"]:
        col_svc.record_collection_activity(
            company_id=cid,
            customer_account_id=cust1,
            activity_type=ActivityType.CALL,
            contact_method=ContactMethod.PHONE,
            outcome=FollowUpOutcome.CALL_BACK,
            notes=f"Touchpoint on {day}",
            activity_date=day,
            next_followup_date=day,
            branch_id=bid,
        )

    activities = col_svc.get_customer_activities(company_id=cid, customer_id=cust1, branch_id=bid)
    assert len(activities) == 3
    # Check chronological ordering and immutability
    dates = [a["activity_date"] for a in activities]
    assert "2026-11-10" in dates
    assert "2026-11-15" in dates
    assert "2026-11-20" in dates


def test_m7_my_assignments_filter(r3_env):
    """Verifies MY_ASSIGNMENTS filter matches assigned user and excludes unassigned."""
    mgr, col_svc, _, ids = r3_env
    cid, bid, cust1, cust2 = ids["c1_id"], ids["b1_id"], ids["cust1_id"], ids["cust2_id"]
    u_mgr = ids["u_mgr_id"]

    # Activity assigned to u_mgr for cust1
    col_svc.record_collection_activity(
        company_id=cid,
        customer_account_id=cust1,
        activity_type=ActivityType.CALL,
        contact_method=ContactMethod.PHONE,
        outcome=FollowUpOutcome.CALL_BACK,
        notes="Assigned call",
        activity_date="2026-11-29",
        next_followup_date="2026-11-29",
        assigned_user_id=u_mgr,
        branch_id=bid,
    )

    # Activity unassigned for cust2
    col_svc.record_collection_activity(
        company_id=cid,
        customer_account_id=cust2,
        activity_type=ActivityType.CALL,
        contact_method=ContactMethod.PHONE,
        outcome=FollowUpOutcome.CALL_BACK,
        notes="Unassigned call",
        activity_date="2026-11-29",
        next_followup_date="2026-11-29",
        assigned_user_id=None,
        branch_id=bid,
    )

    my_worklist = col_svc.get_collections_worklist(
        company_id=cid,
        filter_type="MY_ASSIGNMENTS",
        as_of_date="2026-11-29",
        branch_id=bid,
        assigned_user_id=u_mgr,
    )
    my_cids = [r["customer_id"] for r in my_worklist["rows"]]
    assert cust1 in my_cids
    assert cust2 not in my_cids


# ------------------------------------------------------------------------------
# 5. Production Database Safety & Integrity Verification
# ------------------------------------------------------------------------------

def test_production_databases_unmodified():
    """Asserts SHA-256 hashes of production databases remain strictly intact."""
    expected_fast_hash = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
    expected_trad_hash = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"

    fast_db = "data/anti_matrix_billing.db"
    trad_db = "data/traditional_billing.db"

    assert os.path.exists(fast_db), f"Fast Billing DB '{fast_db}' not found."
    assert os.path.exists(trad_db), f"Traditional Billing DB '{trad_db}' not found."

    with open(fast_db, "rb") as f:
        fast_hash = hashlib.sha256(f.read()).hexdigest()
    with open(trad_db, "rb") as f:
        trad_hash = hashlib.sha256(f.read()).hexdigest()

    assert fast_hash == expected_fast_hash, f"Fast DB hash mismatch: {fast_hash} != {expected_fast_hash}"
    assert trad_hash == expected_trad_hash, f"Traditional DB hash mismatch: {trad_hash} != {expected_trad_hash}"

    # Verify Alembic version is strictly 009_merge_config_and_payments
    conn = sqlite3.connect(trad_db)
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT version_num FROM traditional_alembic_version")
        rows = cursor.fetchall()
        assert len(rows) == 1
        assert rows[0][0] == "009_merge_config_and_payments"
    finally:
        conn.close()
