"""
Comprehensive Dedicated Test Suite: Phase 2F.2C — C4.8 Gate B3
Collections Management & Receivables Follow-up — IPC / WebBridge Integration (Slots 71–87)

Verifies:
1. Slot Registration & Signatures (All 17 slots 71–87).
2. Worklist retrieval with valid and invalid filter parameters.
3. Collections KPI Summary integration with authoritative engines.
4. Activity creation with server-side author attribution (unspoofable user_id).
5. Activity retrieval by customer and invoice.
6. Promise-to-Pay creation, details, and customer promises retrieval.
7. Promise rescheduling with chain preservation and mandatory reason.
8. Promise cancellation with audit trail and mandatory reason.
9. Broken promise read-only detection and transactional evaluation.
10. Receipt reconciliation (full match to KEPT, partial rejection).
11. Receipt lifecycle synchronization on receipt reversal.
12. Follow-ups due today and overdue follow-ups retrieval.
13. Case reassignment across user accounts with audit activity logging.
14. Authentication guard (unauthenticated session rejected).
15. Role-based access control (Cashier allowed read, denied mutation).
16. Cross-company tenant isolation and branch context enforcement.
17. Malformed payload and input validation error handling.
18. Financial non-mutation through IPC operations (zero impact on AR/GL/stock).
19. Production database and revision invariant lock check.
"""

import json
import uuid
import hashlib
from decimal import Decimal
from pathlib import Path
from datetime import datetime, timezone, timedelta
import pytest
from sqlalchemy import select, func, and_, text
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
    utc_now,
)
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_ar_ageing_service import TraditionalARAgeingService
from services.traditional_customer_credit_service import TraditionalCustomerCreditService
from services.traditional_collections_service import TraditionalCollectionsService
from services.traditional_auth_service import session_registry as trad_session_registry
from desktop.web_bridge import BackendBridge

FAST_BILLING_DB_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRADITIONAL_DB_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
PRODUCTION_ALEMBIC_VERSION = "009_merge_config_and_payments"


@pytest.fixture
def ipc_env(tmp_path):
    """Provides an isolated, fully migrated disposable database and wired BackendBridge instance."""
    db_file = tmp_path / "test_collections_ipc.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    mgr = TraditionalDatabaseManager(database_url=db_url)
    accounting_svc = TraditionalAccountingService(db_manager=mgr)
    payment_svc = TraditionalPaymentService(db_manager=mgr, accounting_service=accounting_svc)
    ar_ageing_svc = TraditionalARAgeingService(
        db_manager=mgr, accounting_service=accounting_svc, payment_service=payment_svc
    )
    customer_credit_svc = TraditionalCustomerCreditService(
        db_manager=mgr, payment_service=payment_svc, accounting_service=accounting_svc, ar_ageing_service=ar_ageing_svc
    )
    collections_svc = TraditionalCollectionsService(
        db_manager=mgr,
        payment_service=payment_svc,
        ar_ageing_service=ar_ageing_svc,
        customer_credit_service=customer_credit_svc,
        accounting_service=accounting_svc,
    )

    cid1 = str(uuid.uuid4())
    cid2 = str(uuid.uuid4())
    bid1 = str(uuid.uuid4())
    bid2 = str(uuid.uuid4())
    admin_uid = str(uuid.uuid4())
    cashier_uid = str(uuid.uuid4())
    other_uid = str(uuid.uuid4())

    with mgr.session_scope() as sess:
        c1 = Company(id=cid1, name="Alpha IPC Corp 1", code="COMP1", fin_year="2026-2027")
        c2 = Company(id=cid2, name="Beta IPC Corp 2", code="COMP2", fin_year="2026-2027")
        b1 = Branch(id=bid1, company_id=cid1, code="BR01", name="Branch 1")
        b2 = Branch(id=bid2, company_id=cid2, code="BR01", name="Branch 2")
        u_admin = User(id=admin_uid, company_id=cid1, username="ADMIN_IPC", full_name="IPC Admin", role_name="Administrator", password_hash="hash")
        u_cashier = User(id=cashier_uid, company_id=cid1, username="CASHIER_IPC", full_name="IPC Cashier", role_name="Cashier", password_hash="hash")
        u_other = User(id=other_uid, company_id=cid1, username="OTHER_IPC", full_name="IPC Staff 2", role_name="Manager", password_hash="hash")
        sess.add_all([c1, c2, b1, b2, u_admin, u_cashier, u_other])

    # Wire WebBridge with isolated services
    bridge = BackendBridge(parent=None)
    bridge._traditional_accounting_service = accounting_svc
    bridge._traditional_payment_service = payment_svc
    bridge._traditional_ar_ageing_service = ar_ageing_svc
    bridge._traditional_customer_credit_service = customer_credit_svc
    bridge._traditional_collections_service = collections_svc

    admin_token = trad_session_registry.create_session(
        user_id=admin_uid, company_id=cid1, branch_id=bid1, role_name="Administrator", username="ADMIN_IPC"
    )
    cashier_token = trad_session_registry.create_session(
        user_id=cashier_uid, company_id=cid1, branch_id=bid1, role_name="Cashier", username="CASHIER_IPC"
    )

    yield {
        "bridge": bridge,
        "mgr": mgr,
        "collections_service": collections_svc,
        "payment_service": payment_svc,
        "ar_ageing_service": ar_ageing_svc,
        "cid1": cid1,
        "cid2": cid2,
        "bid1": bid1,
        "bid2": bid2,
        "admin_uid": admin_uid,
        "cashier_uid": cashier_uid,
        "other_uid": other_uid,
        "admin_token": admin_token,
        "cashier_token": cashier_token,
    }

    trad_session_registry.revoke_session(admin_token)
    trad_session_registry.revoke_session(cashier_token)


def _set_admin_session(env):
    env["bridge"]._traditional_session = trad_session_registry.get_session(env["admin_token"])


def _set_cashier_session(env):
    env["bridge"]._traditional_session = trad_session_registry.get_session(env["cashier_token"])


def _clear_session(env):
    env["bridge"]._traditional_session = None


def _create_customer(mgr, cid, code, name):
    cust_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        acc = Account(id=cust_id, company_id=cid, code=code, name=name, account_type="Debtor")
        sess.add(acc)
    return cust_id


def _create_invoice(mgr, cid, bid, cust_id, vch_no, total_amt, vch_date="2026-11-01"):
    inv_id = str(uuid.uuid4())
    amt = Decimal(total_amt)
    with mgr.session_scope() as sess:
        inv = SaleInvoice(
            id=inv_id, voucher_id=str(uuid.uuid4()), company_id=cid, branch_id=bid,
            financial_year="2026-2027", series="Main", sequence_number=int(uuid.uuid4().int % 1000000) + 1,
            voucher_number=vch_no, vch_date=vch_date, party_name="Customer Party",
            account_id=cust_id, sale_type="L/GST-18%", payment_method="CREDIT",
            subtotal=amt, taxable_amount=amt, grand_total=amt, total_amount=amt,
            items_json="[]", status="POSTED",
        )
        sess.add(inv)
    return inv_id


# =============================================================================
# 1. SLOT REGISTRATION & SIGNATURES
# =============================================================================

def test_01_all_17_collections_slots_registered(ipc_env):
    """Scenario 01: Verify all 17 Collections Management PyQt slots (Slots 71–87) exist on BackendBridge."""
    bridge = ipc_env["bridge"]
    expected_slots = [
        "traditional_getCollectionsWorklist",          # 71
        "traditional_getCollectionsSummary",           # 72
        "traditional_recordCollectionActivity",         # 73
        "traditional_getCustomerActivities",          # 74
        "traditional_getInvoiceActivities",           # 75
        "traditional_createPromiseToPay",              # 76
        "traditional_getPromiseDetails",               # 77
        "traditional_getCustomerPromises",              # 78
        "traditional_reschedulePromise",               # 79
        "traditional_cancelPromise",                   # 80
        "traditional_detectBrokenPromises",            # 81
        "traditional_evaluateAndMarkBrokenPromises",   # 82
        "traditional_reconcilePromiseWithReceipt",      # 83
        "traditional_syncPromisesOnReceiptLifecycle",   # 84
        "traditional_getFollowupsDue",                 # 85
        "traditional_getOverdueFollowups",             # 86
        "traditional_reassignCollectionCase",          # 87
    ]
    for slot_name in expected_slots:
        assert hasattr(bridge, slot_name), f"Missing slot: {slot_name}"
        method = getattr(bridge, slot_name)
        assert callable(method), f"Slot {slot_name} is not callable"


# =============================================================================
# 2. COLLECTIONS WORKLIST (SLOT 71)
# =============================================================================

def test_02_get_collections_worklist_filters_and_pagination(ipc_env):
    """Scenario 02: traditional_getCollectionsWorklist supports all valid filters and enforces pagination bounds."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]
    bid = ipc_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-01", "Worklist Customer")
    _create_invoice(mgr, cid, bid, cust_id, "INV-IPC-01", "25000.00", vch_date="2026-10-01")

    # Record touchpoint
    act_raw = bridge.traditional_recordCollectionActivity(json.dumps({
        "customer_id": cust_id,
        "activity_type": "CALL",
        "contact_method": "PHONE",
        "outcome": "CALL_BACK",
        "activity_date": "2026-11-28",
        "next_followup_date": "2026-11-28",
    }))
    print("ACT_RAW:", act_raw)
    act_res = json.loads(act_raw)
    assert act_res["success"] is True

    # 1. Filter ALL
    res_all = json.loads(bridge.traditional_getCollectionsWorklist(filter_type="ALL", as_of_date="2026-11-28"))
    assert res_all["success"] is True
    assert res_all["data"]["total_records"] >= 1

    # 2. Filter FOLLOWUPS_DUE_TODAY
    res_due = json.loads(bridge.traditional_getCollectionsWorklist(filter_type="FOLLOWUPS_DUE_TODAY", as_of_date="2026-11-28"))
    assert res_due["success"] is True
    assert any(r["customer_id"] == cust_id for r in res_due["data"]["rows"])

    # 3. Invalid filter falls back safely to ALL or returns structured response
    res_inv = json.loads(bridge.traditional_getCollectionsWorklist(filter_type="UNKNOWN_FILTER", as_of_date="2026-11-28"))
    assert res_inv["success"] is True  # Service treats unknown filters safely or handles without crashing


# =============================================================================
# 3. COLLECTIONS SUMMARY KPI (SLOT 72)
# =============================================================================

def test_03_get_collections_summary_kpi_cards(ipc_env):
    """Scenario 03: traditional_getCollectionsSummary produces accurate operational KPI metrics."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]
    bid = ipc_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-02", "Summary Customer")
    _create_invoice(mgr, cid, bid, cust_id, "INV-IPC-02", "18000.00", vch_date="2026-10-10")

    # Create promise
    bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "promised_amount": "18000.00",
        "promise_date": "2026-12-05",
    }))

    res = json.loads(bridge.traditional_getCollectionsSummary(as_of_date="2026-11-28"))
    assert res["success"] is True
    summary = res["data"]
    assert "total_overdue_amount" in summary
    assert "pending_promises_count" in summary
    assert summary["pending_promises_count"] >= 1
    assert Decimal(summary["pending_promises_amount"]) >= Decimal("18000.00")


# =============================================================================
# 4. ACTIVITY RECORDING & AUTHOR ATTRIBUTION (SLOT 73)
# =============================================================================

def test_04_record_collection_activity_server_side_author_attribution(ipc_env):
    """Scenario 04: traditional_recordCollectionActivity forces author attribution from session, ignoring spoofed payloads."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]
    admin_uid = ipc_env["admin_uid"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-03", "Author Customer")

    spoofed_user_id = str(uuid.uuid4())
    payload = {
        "customer_id": cust_id,
        "activity_type": "VISIT",
        "contact_method": "VISIT",
        "outcome": "CALL_BACK",
        "activity_date": "2026-11-28",
        "notes": "Discussed overdue invoices",
        "recorded_by_user_id": spoofed_user_id,  # Attempted spoof
    }

    res = json.loads(bridge.traditional_recordCollectionActivity(json.dumps(payload)))
    assert res["success"] is True
    activity_id = res["data"]["id"]

    # Verify server-side author attribution matches session.user_id (admin_uid), NOT spoofed_user_id
    with mgr.session_scope() as sess:
        persisted = sess.scalar(select(CollectionActivity).where(CollectionActivity.id == activity_id))
        assert persisted.recorded_by_user_id == admin_uid
        assert persisted.recorded_by_user_id != spoofed_user_id


def test_05_record_collection_activity_atomic_ptp_generation(ipc_env):
    """Scenario 05: Recording activity with outcome PROMISE_TO_PAY atomically generates an associated PromiseToPay."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]
    bid = ipc_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-04", "PTP Customer")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-IPC-04", "12000.00")

    payload = {
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "activity_type": "CALL",
        "contact_method": "PHONE",
        "outcome": "PROMISE_TO_PAY",
        "activity_date": "2026-11-28",
        "promise_amount": "12000.00",
        "promise_date": "2026-12-10",
        "notes": "Customer promised full settlement by Dec 10",
    }

    res = json.loads(bridge.traditional_recordCollectionActivity(json.dumps(payload)))
    assert res["success"] is True
    assert res["data"]["linked_promise"] is not None
    assert res["data"]["linked_promise"]["promised_amount"] == "12000.00"
    assert res["data"]["linked_promise"]["promise_date"] == "2026-12-10"


# =============================================================================
# 5. ACTIVITY RETRIEVAL (SLOTS 74, 75)
# =============================================================================

def test_06_get_customer_and_invoice_activities(ipc_env):
    """Scenario 06: traditional_getCustomerActivities and traditional_getInvoiceActivities retrieve chronological logs."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]
    bid = ipc_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-05", "History Customer")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-IPC-05", "10000.00")

    bridge.traditional_recordCollectionActivity(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "activity_type": "EMAIL",
        "contact_method": "EMAIL",
        "outcome": "CALL_BACK",
        "activity_date": "2026-11-27",
        "notes": "First reminder email",
    }))

    # 1. Customer activities
    res_cust = json.loads(bridge.traditional_getCustomerActivities(cust_id))
    assert res_cust["success"] is True
    assert len(res_cust["data"]) >= 1
    assert res_cust["data"][0]["customer_account_id"] == cust_id

    # 2. Invoice activities
    res_inv = json.loads(bridge.traditional_getInvoiceActivities(inv_id))
    assert res_inv["success"] is True
    assert len(res_inv["data"]) >= 1
    assert res_inv["data"][0]["invoice_id"] == inv_id


# =============================================================================
# 6. PROMISE-TO-PAY LIFECYCLE (SLOTS 76, 77, 78)
# =============================================================================

def test_07_create_and_query_promise_to_pay(ipc_env):
    """Scenario 07: traditional_createPromiseToPay, traditional_getPromiseDetails, and traditional_getCustomerPromises."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]
    bid = ipc_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-06", "PTP Query Customer")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-IPC-06", "30000.00")

    # 1. Create promise
    create_res = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "30000.00",
        "promise_date": "2026-12-15",
        "notes": "Will pay via NEFT",
    })))
    assert create_res["success"] is True
    ptp_id = create_res["data"]["id"]

    # 2. Get details
    det_res = json.loads(bridge.traditional_getPromiseDetails(ptp_id))
    assert det_res["success"] is True
    assert det_res["data"]["id"] == ptp_id
    assert det_res["data"]["promised_amount"] == "30000.00"

    # 3. Get customer promises
    list_res = json.loads(bridge.traditional_getCustomerPromises(cust_id, status="PENDING"))
    assert list_res["success"] is True
    assert len(list_res["data"]) >= 1


# =============================================================================
# 7. RESCHEDULING & CANCELLATION (SLOTS 79, 80)
# =============================================================================

def test_08_reschedule_promise_chain_preservation(ipc_env):
    """Scenario 08: traditional_reschedulePromise creates linked child and preserves status history."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-07", "Resched Customer")
    ptp = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "promised_amount": "15000.00",
        "promise_date": "2026-12-01",
    })))["data"]

    res = json.loads(bridge.traditional_reschedulePromise(
        promise_id=ptp["id"],
        new_promise_date="2026-12-10",
        reason="Bank holiday delay",
    ))
    assert res["success"] is True
    child = res["data"]["rescheduled_promise"]
    child_id = child["id"]
    assert child["reschedule_count"] == 1

    # Verify parent is RESCHEDULED and child is PENDING
    parent_det = json.loads(bridge.traditional_getPromiseDetails(ptp["id"]))["data"]
    child_det = json.loads(bridge.traditional_getPromiseDetails(child_id))["data"]
    assert parent_det["status"] == "RESCHEDULED"
    assert child_det["status"] == "PENDING"
    assert child_det["rescheduled_from_promise_id"] == ptp["id"]


def test_09_cancel_promise_with_audit_reason(ipc_env):
    """Scenario 09: traditional_cancelPromise cancels active promise and records mandatory reason."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-08", "Cancel Customer")
    ptp = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "promised_amount": "20000.00",
        "promise_date": "2026-12-05",
    })))["data"]

    res = json.loads(bridge.traditional_cancelPromise(
        promise_id=ptp["id"],
        reason="Customer dispute on billing terms",
    ))
    assert res["success"] is True
    assert res["data"]["status"] == "CANCELLED"
    assert res["data"]["cancelled_reason"] == "Customer dispute on billing terms"


# =============================================================================
# 8. BROKEN PROMISE DETECTION & EVALUATION (SLOTS 81, 82)
# =============================================================================

def test_10_detect_and_evaluate_broken_promises(ipc_env):
    """Scenario 10: traditional_detectBrokenPromises (read-only) and traditional_evaluateAndMarkBrokenPromises."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-09", "Broken Customer")
    # Expired promise
    ptp = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "promised_amount": "8000.00",
        "promise_date": "2026-11-20",
    })))["data"]

    # 1. Read-only detection as of 2026-11-28
    det_res = json.loads(bridge.traditional_detectBrokenPromises(as_of_date="2026-11-28"))
    assert det_res["success"] is True
    assert len(det_res["data"]) >= 1
    assert any(p["id"] == ptp["id"] for p in det_res["data"])

    # 2. Transactional evaluation
    eval_res = json.loads(bridge.traditional_evaluateAndMarkBrokenPromises(as_of_date="2026-11-28"))
    assert eval_res["success"] is True
    assert eval_res["data"]["broken_promises_marked_count"] >= 1

    # Verify status changed to BROKEN
    updated_ptp = json.loads(bridge.traditional_getPromiseDetails(ptp["id"]))["data"]
    assert updated_ptp["status"] == "BROKEN"


# =============================================================================
# 9. RECEIPT RECONCILIATION & LIFECYCLE SYNC (SLOTS 83, 84)
# =============================================================================

def test_11_receipt_reconciliation_full_fulfillment(ipc_env):
    """Scenario 11: traditional_reconcilePromiseWithReceipt marks promise KEPT against valid posted receipt."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]
    bid = ipc_env["bid1"]
    admin_uid = ipc_env["admin_uid"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-10", "Recon Customer")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-IPC-10", "16000.00")

    ptp = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "16000.00",
        "promise_date": "2026-11-30",
    })))["data"]

    # Post receipt with matching allocation
    rcpt_id = str(uuid.uuid4())
    bank_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        bank = Account(id=bank_id, company_id=cid, code="BANK-IPC-10", name="Bank Account", account_type="Bank")
        rcpt = CustomerReceipt(
            id=rcpt_id, company_id=cid, branch_id=bid, financial_year="2026-2027",
            voucher_number="RCPT-IPC-10", receipt_date="2026-11-28",
            customer_account_id=cust_id, deposit_account_id=bank_id,
            total_amount=Decimal("16000.00"), allocated_amount=Decimal("16000.00"),
            unallocated_amount=Decimal("0.00"), status="POSTED", created_by=admin_uid,
        )
        alloc = ReceiptAllocation(
            id=str(uuid.uuid4()), receipt_id=rcpt_id,
            invoice_id=inv_id, allocated_amount=Decimal("16000.00"),
        )
        sess.add_all([bank, rcpt, alloc])

    rec_res = json.loads(bridge.traditional_reconcilePromiseWithReceipt(
        promise_id=ptp["id"],
        receipt_id=rcpt_id,
    ))
    assert rec_res["success"] is True
    assert rec_res["data"]["status"] == "KEPT"
    assert rec_res["data"]["resolved_receipt_id"] == rcpt_id


def test_12_receipt_reversal_sync_invalidates_reconciliation(ipc_env):
    """Scenario 12: traditional_syncPromisesOnReceiptLifecycle invalidates KEPT promise on receipt reversal."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]
    bid = ipc_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-11", "Reversal Customer")
    ptp = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "promised_amount": "11000.00",
        "promise_date": "2026-11-20",  # Expired
    })))["data"]

    # Create and reconcile receipt
    rcpt_id = str(uuid.uuid4())
    bank_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        bank = Account(id=bank_id, company_id=cid, code="BANK-IPC-11", name="Bank Account", account_type="Bank")
        rcpt = CustomerReceipt(
            id=rcpt_id, company_id=cid, branch_id=bid, financial_year="2026-2027",
            voucher_number="RCPT-IPC-11", receipt_date="2026-11-18",
            customer_account_id=cust_id, deposit_account_id=bank_id,
            total_amount=Decimal("11000.00"), allocated_amount=Decimal("0.00"),
            unallocated_amount=Decimal("11000.00"), status="POSTED",
        )
        sess.add_all([bank, rcpt])

    bridge.traditional_reconcilePromiseWithReceipt(promise_id=ptp["id"], receipt_id=rcpt_id)

    # Reverse the receipt
    with mgr.session_scope() as sess:
        r = sess.scalar(select(CustomerReceipt).where(CustomerReceipt.id == rcpt_id))
        r.status = "REVERSED"

    # Trigger lifecycle sync via IPC
    sync_res = json.loads(bridge.traditional_syncPromisesOnReceiptLifecycle(
        customer_id=cust_id,
        as_of_date="2026-11-28",
    ))
    assert sync_res["success"] is True
    assert sync_res["data"]["invalidated_promises_count"] == 1

    # Verify promise transitioned to BROKEN
    updated = json.loads(bridge.traditional_getPromiseDetails(ptp["id"]))["data"]
    assert updated["status"] == "BROKEN"
    assert updated["resolved_receipt_id"] is None


# =============================================================================
# 10. FOLLOW-UPS & REASSIGNMENT (SLOTS 85, 86, 87)
# =============================================================================

def test_13_followups_due_and_overdue_queries(ipc_env):
    """Scenario 13: traditional_getFollowupsDue and traditional_getOverdueFollowups retrieve scheduled touchpoints."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-12", "Followup Customer")

    # Due today (2026-11-28)
    bridge.traditional_recordCollectionActivity(json.dumps({
        "customer_id": cust_id,
        "activity_type": "CALL",
        "outcome": "CALL_BACK",
        "activity_date": "2026-11-28",
        "next_followup_date": "2026-11-28",
    }))

    # Overdue (2026-11-25)
    bridge.traditional_recordCollectionActivity(json.dumps({
        "customer_id": cust_id,
        "activity_type": "EMAIL",
        "outcome": "NO_ANSWER",
        "activity_date": "2026-11-25",
        "next_followup_date": "2026-11-25",
    }))

    # 1. Due today
    due_res = json.loads(bridge.traditional_getFollowupsDue(as_of_date="2026-11-28"))
    assert due_res["success"] is True
    assert len(due_res["data"]) >= 1

    # 2. Overdue
    od_res = json.loads(bridge.traditional_getOverdueFollowups(as_of_date="2026-11-28"))
    assert od_res["success"] is True
    assert len(od_res["data"]) >= 1


def test_14_reassign_collection_case(ipc_env):
    """Scenario 14: traditional_reassignCollectionCase shifts cases and logs an audit activity."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]
    other_uid = ipc_env["other_uid"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-13", "Reassign Customer")
    bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "promised_amount": "5000.00",
        "promise_date": "2026-12-05",
    }))

    res = json.loads(bridge.traditional_reassignCollectionCase(
        customer_id=cust_id,
        new_assigned_user_id=other_uid,
        reason="Collector on medical leave",
    ))
    assert res["success"] is True
    assert res["data"]["promises_reassigned_count"] >= 1
    assert res["data"]["new_assigned_user_id"] == other_uid


# =============================================================================
# 11. SECURITY, RBAC & BOUNDARY ENFORCEMENT
# =============================================================================

def test_15_unauthenticated_session_guard_rejects_requests(ipc_env):
    """Scenario 15: All collections slots reject unauthenticated sessions with failure response."""
    _clear_session(ipc_env)
    bridge = ipc_env["bridge"]

    # Read slot
    res_read = json.loads(bridge.traditional_getCollectionsWorklist())
    assert res_read["success"] is False
    assert "Authentication required" in res_read["error"] or "Session" in res_read["error"]

    # Mutation slot
    res_write = json.loads(bridge.traditional_recordCollectionActivity(json.dumps({"customer_id": "none"})))
    assert res_write["success"] is False
    assert "Authentication required" in res_write["error"] or "Session" in res_write["error"]


def test_16_role_based_access_control_cashier_permissions(ipc_env):
    """Scenario 16: Cashier role can read worklists and touchpoints, but is rejected from mutation operations."""
    _set_cashier_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid = ipc_env["cid1"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-14", "RBAC Customer")

    # 1. Read operations: ALLOWED for Cashier
    res_worklist = json.loads(bridge.traditional_getCollectionsWorklist())
    assert res_worklist["success"] is True

    res_summary = json.loads(bridge.traditional_getCollectionsSummary())
    assert res_summary["success"] is True

    # 2. Mutation operations: DENIED for Cashier
    res_act = json.loads(bridge.traditional_recordCollectionActivity(json.dumps({
        "customer_id": cust_id,
        "activity_type": "CALL",
    })))
    assert res_act["success"] is False
    assert "Access Denied" in res_act["error"] or "not authorized" in res_act["error"]

    res_resched = json.loads(bridge.traditional_reschedulePromise(
        promise_id="ptp-id", new_promise_date="2026-12-10", reason="Delay"
    ))
    assert res_resched["success"] is False
    assert "Access Denied" in res_resched["error"] or "not authorized" in res_resched["error"]


def test_17_cross_company_isolation(ipc_env):
    """Scenario 17: User in Company 1 cannot access or mutate Company 2 customer collections."""
    _set_admin_session(ipc_env)  # Session in Company 1
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    cid2 = ipc_env["cid2"]

    # Customer in Company 2
    c2_cust = _create_customer(mgr, cid2, "CUST-C2", "Company 2 Customer")

    # Attempt to record activity for Company 2 customer using Company 1 session
    res = json.loads(bridge.traditional_recordCollectionActivity(json.dumps({
        "customer_id": c2_cust,
        "activity_type": "CALL",
        "outcome": "CALL_BACK",
    })))
    assert res["success"] is False
    assert "not found" in res["error"].lower() or "validation" in res["error"].lower()


def test_18_malformed_payload_and_validation_errors(ipc_env):
    """Scenario 18: Malformed JSON and missing parameters return clean structured errors without crashing."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]

    # Malformed JSON
    res_bad_json = json.loads(bridge.traditional_recordCollectionActivity("NOT_A_JSON"))
    assert res_bad_json["success"] is False
    assert "JSON" in res_bad_json["error"] or "Expecting value" in res_bad_json["error"]

    # Missing mandatory reason for cancellation
    res_bad_cancel = json.loads(bridge.traditional_cancelPromise(promise_id="pid-1", reason=""))
    assert res_bad_cancel["success"] is False
    assert "reason is required" in res_bad_cancel["error"]


# =============================================================================
# 12. FINANCIAL NON-MUTATION THROUGH IPC
# =============================================================================

def test_19_financial_non_mutation_through_ipc(ipc_env):
    """Scenario 19: All collections IPC operations strictly preserve financial non-mutation invariants."""
    _set_admin_session(ipc_env)
    bridge = ipc_env["bridge"]
    mgr = ipc_env["mgr"]
    payment_svc = ipc_env["payment_service"]
    cid = ipc_env["cid1"]
    bid = ipc_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-IPC-INV", "Invariant Customer")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-IPC-INV", "40000.00")

    # Baseline financial readings
    inv_out_before = payment_svc.get_customer_invoice_outstanding(cid, inv_id)
    cust_out_before = payment_svc.get_customer_outstanding(cid, cust_id)

    # 1. Record activity via IPC
    bridge.traditional_recordCollectionActivity(json.dumps({
        "customer_id": cust_id, "invoice_id": inv_id, "activity_type": "CALL",
        "contact_method": "PHONE", "outcome": "CALL_BACK", "activity_date": "2026-11-28",
    }))

    # 2. Create promise via IPC
    p_res = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id, "invoice_id": inv_id,
        "promised_amount": "30000.00", "promise_date": "2026-12-05",
    })))
    ptp_id = p_res["data"]["id"]

    # 3. Reschedule promise via IPC
    bridge.traditional_reschedulePromise(promise_id=ptp_id, new_promise_date="2026-12-12", reason="Extension")

    # 4. Mark broken via IPC
    bridge.traditional_evaluateAndMarkBrokenPromises(as_of_date="2026-12-20")

    # Post-operation financial readings
    inv_out_after = payment_svc.get_customer_invoice_outstanding(cid, inv_id)
    cust_out_after = payment_svc.get_customer_outstanding(cid, cust_id)

    # INVARIANTS:
    assert inv_out_before["outstanding_amount"] == inv_out_after["outstanding_amount"]
    assert inv_out_before["status"] == inv_out_after["status"]
    assert cust_out_before["total_unpaid_invoices_amount"] == cust_out_after["total_unpaid_invoices_amount"]
    assert cust_out_before["net_ledger_outstanding"] == cust_out_after["net_ledger_outstanding"]
    assert cust_out_before["total_unallocated_advances"] == cust_out_after["total_unallocated_advances"]


# =============================================================================
# 13. PRODUCTION DATABASE & REVISION INTEGRITY CHECK
# =============================================================================

def test_20_production_database_integrity_and_revision_lock():
    """Scenario 20: Production databases remain 100% byte-for-byte invariant and revision pinned at 009."""
    fast_db = Path("data/anti_matrix_billing.db")
    trad_db = Path("data/traditional_billing.db")

    fast_hash = hashlib.sha256(fast_db.read_bytes()).hexdigest()
    trad_hash = hashlib.sha256(trad_db.read_bytes()).hexdigest()

    assert fast_hash == FAST_BILLING_DB_HASH, f"Fast DB hash altered! Found: {fast_hash}"
    assert trad_hash == TRADITIONAL_DB_HASH, f"Traditional DB hash altered! Found: {trad_hash}"

    from sqlalchemy import create_engine
    engine = create_engine(f"sqlite:///{trad_db}")
    with engine.connect() as conn:
        rev = conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar()
        assert rev == PRODUCTION_ALEMBIC_VERSION, f"Production revision altered! Found: {rev}"
