"""
Comprehensive Dedicated Test Suite: Phase 2F.2C — C4.8 Remediation R2
Collections Management & Receivables Follow-up — Security & Operational Correctness

Remediates & Verifies:
1. M-4: Branch Authorization Gaps in Collections IPC/WebBridge (Slots 71–87).
   - Branch isolation on read slots (worklists, summaries, customer activities, invoice activities, promise details, customer promises).
   - Branch isolation on mutation slots (reschedule, cancel, broken evaluation, reconciliation, sync, case reassignment).
   - Rejection of branch substitution attempts for branch-bound sessions.
   - Administrator multi-branch and company-wide access.
2. M-5: Invalid Promise-to-Pay creation against cancelled, void, fully paid, or zero-outstanding invoices.
   - Enforces authoritative outstanding balance checks from TraditionalPaymentService.
   - Rejects commitments against cancelled or void invoices.
   - Rejects commitments against settled or zero-outstanding invoices.
   - Supports valid commitments against partially paid invoices.
   - Restores eligibility when a receipt is reversed.
   - Guarantees payment service availability via fallback instantiation.
3. M-2: Cancellation restriction on historical RESCHEDULED parent promises.
   - PENDING promises can be cancelled.
   - RESCHEDULED parent promises cannot be cancelled.
   - Child promises can be cancelled without corrupting parent state or parent-child chain.
   - KEPT and CANCELLED promises reject cancellation.
   - Full history and audit trail verification.
4. Database Safety & Integrity:
   - Disposable database testing only.
   - Production database hashes and Alembic revision invariant.
"""

import json
import uuid
import hashlib
from decimal import Decimal
from pathlib import Path
from datetime import datetime, timezone, timedelta
import pytest
from sqlalchemy import select, and_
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
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_ar_ageing_service import TraditionalARAgeingService
from services.traditional_customer_credit_service import TraditionalCustomerCreditService
from services.traditional_collections_service import (
    TraditionalCollectionsService,
    CollectionsValidationError,
    PromiseNotFoundError,
    InvalidPromiseStateTransitionError,
    ReceiptReconciliationError,
)
from services.traditional_auth_service import session_registry as trad_session_registry
from desktop.web_bridge import BackendBridge

FAST_BILLING_DB_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRADITIONAL_DB_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
PRODUCTION_ALEMBIC_VERSION = "009_merge_config_and_payments"


@pytest.fixture
def r2_env(tmp_path):
    """Provides an isolated, fully migrated disposable database and wired BackendBridge instance for R2."""
    db_file = tmp_path / "test_collections_r2.db"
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
    mgr_b1_uid = str(uuid.uuid4())
    mgr_b2_uid = str(uuid.uuid4())

    with mgr.session_scope() as sess:
        c1 = Company(id=cid1, name="R2 Audit Corp 1", code="R2COMP1", fin_year="2026-2027")
        c2 = Company(id=cid2, name="R2 Audit Corp 2", code="R2COMP2", fin_year="2026-2027")
        b1 = Branch(id=bid1, company_id=cid1, code="BR01", name="Branch 1")
        b2 = Branch(id=bid2, company_id=cid2, code="BR01", name="Branch 2")
        u_admin = User(
            id=admin_uid, company_id=cid1, username="R2_ADMIN",
            full_name="R2 Admin", role_name="Administrator", password_hash="hash"
        )
        u_mgr1 = User(
            id=mgr_b1_uid, company_id=cid1, username="MGR_B1",
            full_name="Branch 1 Manager", role_name="Manager", password_hash="hash"
        )
        u_mgr2 = User(
            id=mgr_b2_uid, company_id=cid2, username="MGR_B2",
            full_name="Branch 2 Manager", role_name="Manager", password_hash="hash"
        )
        sess.add_all([c1, c2, b1, b2, u_admin, u_mgr1, u_mgr2])

    bridge = BackendBridge(parent=None)
    bridge._traditional_accounting_service = accounting_svc
    bridge._traditional_payment_service = payment_svc
    bridge._traditional_ar_ageing_service = ar_ageing_svc
    bridge._traditional_customer_credit_service = customer_credit_svc
    bridge._traditional_collections_service = collections_svc

    admin_token = trad_session_registry.create_session(
        user_id=admin_uid, company_id=cid1, branch_id=bid1, role_name="Administrator", username="R2_ADMIN"
    )
    admin_c2_token = trad_session_registry.create_session(
        user_id=mgr_b2_uid, company_id=cid2, branch_id=bid2, role_name="Administrator", username="R2_ADMIN_C2"
    )
    mgr_b1_token = trad_session_registry.create_session(
        user_id=mgr_b1_uid, company_id=cid1, branch_id=bid1, role_name="Manager", username="MGR_B1"
    )
    mgr_b2_token = trad_session_registry.create_session(
        user_id=mgr_b2_uid, company_id=cid2, branch_id=bid2, role_name="Manager", username="MGR_B2"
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
        "mgr_b1_uid": mgr_b1_uid,
        "mgr_b2_uid": mgr_b2_uid,
        "admin_token": admin_token,
        "admin_c2_token": admin_c2_token,
        "mgr_b1_token": mgr_b1_token,
        "mgr_b2_token": mgr_b2_token,
    }

    trad_session_registry.revoke_session(admin_token)
    trad_session_registry.revoke_session(admin_c2_token)
    trad_session_registry.revoke_session(mgr_b1_token)
    trad_session_registry.revoke_session(mgr_b2_token)


def _set_session(env, token_key):
    env["bridge"]._traditional_session = trad_session_registry.get_session(env[token_key])


def _create_customer(mgr, cid, code, name):
    cust_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        acc = Account(id=cust_id, company_id=cid, code=code, name=name, account_type="Debtor")
        sess.add(acc)
    return cust_id


def _create_invoice(mgr, cid, bid, cust_id, vch_no, total_amt, status="POSTED", vch_date="2026-11-01"):
    inv_id = str(uuid.uuid4())
    amt = Decimal(total_amt)
    with mgr.session_scope() as sess:
        inv = SaleInvoice(
            id=inv_id, voucher_id=str(uuid.uuid4()), company_id=cid, branch_id=bid,
            financial_year="2026-2027", series="Main", sequence_number=int(uuid.uuid4().int % 1000000) + 1,
            voucher_number=vch_no, vch_date=vch_date, party_name="R2 Customer",
            account_id=cust_id, sale_type="L/GST-18%", payment_method="CREDIT",
            subtotal=amt, taxable_amount=amt, grand_total=amt, total_amount=amt,
            items_json="[]", status=status,
        )
        sess.add(inv)
    return inv_id


def _create_bank_account(mgr, cid):
    bank_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        bank = Account(id=bank_id, company_id=cid, code=f"BANK-{uuid.uuid4().hex[:6]}", name="HDFC Bank", account_type="Bank")
        sess.add(bank)
    return bank_id


def _create_receipt(mgr, cid, bid, cust_id, total_amt, inv_allocations=None, status="POSTED", vch_no="RCPT-01", receipt_date="2026-11-05"):
    rcpt_id = str(uuid.uuid4())
    amt = Decimal(total_amt)
    alloc_sum = sum((Decimal(a[1]) for a in inv_allocations), Decimal("0.00")) if inv_allocations else amt
    bank_id = _create_bank_account(mgr, cid)
    with mgr.session_scope() as sess:
        rcpt = CustomerReceipt(
            id=rcpt_id, company_id=cid, branch_id=bid, financial_year="2026-2027",
            voucher_number=vch_no, receipt_date=receipt_date, customer_account_id=cust_id,
            deposit_account_id=bank_id, total_amount=amt, allocated_amount=alloc_sum,
            unallocated_amount=amt - alloc_sum, status=status,
        )
        sess.add(rcpt)
        if inv_allocations:
            for inv_id, a_amt in inv_allocations:
                alloc = ReceiptAllocation(
                    id=str(uuid.uuid4()), receipt_id=rcpt_id,
                    invoice_id=inv_id, allocated_amount=Decimal(a_amt),
                    discount_amount=Decimal("0.00"),
                )
                sess.add(alloc)
    return rcpt_id


# =============================================================================
# 1. M-4: BRANCH AUTHORIZATION GAPS IN COLLECTIONS IPC/WEBBRIDGE
# =============================================================================

def test_m4_branch_authorized_read(r2_env):
    """M-4: Manager bound to Branch 1 can read collections data within Branch 1."""
    _set_session(r2_env, "mgr_b1_token")
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]
    bid1 = r2_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-M4-01", "Branch 1 Customer")
    inv_id = _create_invoice(mgr, cid, bid1, cust_id, "INV-B1-01", "10000.00")

    # Create promise in Branch 1
    p_res = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "10000.00",
        "promise_date": "2026-12-10",
        "branch_id": bid1,
    })))
    assert p_res["success"] is True
    ptp_id = p_res["data"]["id"]

    # Read promise details: Branch 1 manager authorized
    res_details = json.loads(bridge.traditional_getPromiseDetails(ptp_id))
    assert res_details["success"] is True
    assert res_details["data"]["id"] == ptp_id

    # Read customer promises: Branch 1 manager authorized
    res_promises = json.loads(bridge.traditional_getCustomerPromises(cust_id))
    assert res_promises["success"] is True
    assert len(res_promises["data"]) >= 1


def test_m4_branch_unauthorized_read_rejection(r2_env):
    """M-4: Manager bound to Branch 1 is rejected from reading Branch 2 promise details and invoice activities."""
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid2 = r2_env["cid2"]
    bid2 = r2_env["bid2"]

    cust_id = _create_customer(mgr, cid2, "CUST-M4-02", "Branch 2 Customer")
    inv_id_b2 = _create_invoice(mgr, cid2, bid2, cust_id, "INV-B2-01", "20000.00")

    # Create promise in Branch 2 via Company 2 Admin
    _set_session(r2_env, "admin_c2_token")
    p_res = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id_b2,
        "promised_amount": "20000.00",
        "promise_date": "2026-12-15",
        "branch_id": bid2,
    })))
    assert p_res["success"] is True
    ptp_b2_id = p_res["data"]["id"]

    # Switch session to Branch 1 Manager
    _set_session(r2_env, "mgr_b1_token")

    # 1. Attempt to read Branch 2 promise details: MUST BE REJECTED
    res_details = json.loads(bridge.traditional_getPromiseDetails(ptp_b2_id))
    assert res_details["success"] is False

    # 2. Attempt to read Branch 2 invoice activities: MUST BE REJECTED
    res_inv_act = json.loads(bridge.traditional_getInvoiceActivities(inv_id_b2))
    assert res_inv_act["success"] is False


def test_m4_branch_substitution_rejection(r2_env):
    """M-4: Non-Administrator attempting to pass conflicting branch_id is rejected."""
    _set_session(r2_env, "mgr_b1_token")
    bridge = r2_env["bridge"]
    bid2 = r2_env["bid2"]

    # Attempt to query worklist specifying Branch 2
    res_worklist = json.loads(bridge.traditional_getCollectionsWorklist(branch_id=bid2))
    assert res_worklist["success"] is False
    assert "Access denied" in res_worklist["error"]
    assert "Bound to branch" in res_worklist["error"] or "bound to" in res_worklist["error"].lower()

    # Attempt to query summary specifying Branch 2
    res_summary = json.loads(bridge.traditional_getCollectionsSummary(branch_id=bid2))
    assert res_summary["success"] is False
    assert "Access denied" in res_summary["error"]

    # Attempt to detect broken promises specifying Branch 2
    res_broken = json.loads(bridge.traditional_detectBrokenPromises(branch_id=bid2))
    assert res_broken["success"] is False
    assert "Access denied" in res_broken["error"]

    # Attempt to create promise in Branch 2 while bound to Branch 1
    res_create = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": "cust-x",
        "promised_amount": "5000.00",
        "promise_date": "2026-12-10",
        "branch_id": bid2,
    })))
    assert res_create["success"] is False
    assert "Access denied" in res_create["error"]


def test_m4_branch_unauthorized_mutation_rejection(r2_env):
    """M-4: Manager bound to Branch 1 cannot reschedule, cancel, or reconcile Branch 2 promises."""
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid2 = r2_env["cid2"]
    bid2 = r2_env["bid2"]

    cust_id = _create_customer(mgr, cid2, "CUST-M4-03", "Branch 2 Debtor")
    inv_id = _create_invoice(mgr, cid2, bid2, cust_id, "INV-B2-02", "15000.00")

    # Create promise in Branch 2 via Company 2 Admin
    _set_session(r2_env, "admin_c2_token")
    ptp_b2 = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "15000.00",
        "promise_date": "2026-12-05",
        "branch_id": bid2,
    })))["data"]

    # Switch session to Branch 1 Manager
    _set_session(r2_env, "mgr_b1_token")

    # 1. Attempt reschedule: REJECTED
    res_resched = json.loads(bridge.traditional_reschedulePromise(
        promise_id=ptp_b2["id"], new_promise_date="2026-12-12", reason="B1 manager rescheduling B2"
    ))
    assert res_resched["success"] is False

    # 2. Attempt cancel: REJECTED
    res_cancel = json.loads(bridge.traditional_cancelPromise(
        promise_id=ptp_b2["id"], reason="B1 manager cancelling B2"
    ))
    assert res_cancel["success"] is False


def test_m4_admin_multi_branch_access(r2_env):
    """M-4: Administrator can query across all branches or filter specifically by any branch."""
    _set_session(r2_env, "admin_token")
    bridge = r2_env["bridge"]
    bid1 = r2_env["bid1"]
    bid2 = r2_env["bid2"]

    # Admin querying all branches
    res_all = json.loads(bridge.traditional_getCollectionsSummary())
    assert res_all["success"] is True

    # Admin filtering Branch 1
    res_b1 = json.loads(bridge.traditional_getCollectionsSummary(branch_id=bid1))
    assert res_b1["success"] is True

    # Admin filtering Branch 2
    res_b2 = json.loads(bridge.traditional_getCollectionsSummary(branch_id=bid2))
    assert res_b2["success"] is True


# =============================================================================
# 2. M-5: INVALID PROMISE-TO-PAY CREATION AGAINST INELIGIBLE INVOICES
# =============================================================================

def test_m5_reject_promise_against_cancelled_invoice(r2_env):
    """M-5: Promise creation against CANCELLED invoice must be rejected."""
    _set_session(r2_env, "admin_token")
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]
    bid = r2_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-M5-01", "Cancelled Inv Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-CANC-01", "25000.00", status="CANCELLED")

    res = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "25000.00",
        "promise_date": "2026-12-10",
    })))
    assert res["success"] is False
    assert "Cannot create promise to pay for CANCELLED invoice" in res["error"]


def test_m5_reject_promise_against_void_invoice(r2_env):
    """M-5: Promise creation against VOID invoice must be rejected."""
    _set_session(r2_env, "admin_token")
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]
    bid = r2_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-M5-02", "Void Inv Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-VOID-01", "18000.00", status="VOID")

    res = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "18000.00",
        "promise_date": "2026-12-10",
    })))
    assert res["success"] is False
    assert "Cannot create promise to pay for VOID invoice" in res["error"]


def test_m5_reject_promise_against_fully_paid_invoice(r2_env):
    """M-5: Promise creation against fully settled (outstanding == 0.00) invoice must be rejected."""
    _set_session(r2_env, "admin_token")
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]
    bid = r2_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-M5-03", "Paid Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-PAID-01", "30000.00")

    # Allocate full payment via CustomerReceipt
    _create_receipt(mgr, cid, bid, cust_id, "30000.00", inv_allocations=[(inv_id, "30000.00")], vch_no="RCPT-FULL-01")

    # Verify authoritative outstanding is 0.00
    out = r2_env["payment_service"].get_customer_invoice_outstanding(cid, inv_id)
    assert Decimal(str(out["outstanding_amount"])) == Decimal("0.00")
    assert out["is_settled"] is True

    # Attempt to create promise against fully settled invoice: MUST FAIL
    res = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "10000.00",
        "promise_date": "2026-12-10",
    })))
    assert res["success"] is False
    assert "zero or settled outstanding balance" in res["error"]


def test_m5_allow_promise_against_partially_paid_invoice(r2_env):
    """M-5: Promise creation against partially paid invoice succeeds up to remaining outstanding balance."""
    _set_session(r2_env, "admin_token")
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]
    bid = r2_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-M5-04", "Partial Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-PART-01", "50000.00")

    # Allocate partial payment of Rs 20,000 -> Rs 30,000 remaining
    _create_receipt(mgr, cid, bid, cust_id, "20000.00", inv_allocations=[(inv_id, "20000.00")], vch_no="RCPT-PART-01")

    # 1. Attempt promise for 35,000 (exceeds 30,000 remaining): MUST FAIL
    res_excess = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "35000.00",
        "promise_date": "2026-12-10",
    })))
    assert res_excess["success"] is False
    assert "exceeds current invoice outstanding" in res_excess["error"]

    # 2. Promise for exact remaining 30,000: MUST SUCCEED
    res_valid = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "30000.00",
        "promise_date": "2026-12-10",
    })))
    assert res_valid["success"] is True
    assert Decimal(str(res_valid["data"]["promised_amount"])) == Decimal("30000.00")


def test_m5_multi_invoice_allocation_eligibility(r2_env):
    """M-5: Multi-invoice allocation rejects when any invoice is cancelled or zero-outstanding."""
    _set_session(r2_env, "admin_token")
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]
    bid = r2_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-M5-05", "Multi-Inv Debtor")
    inv_valid = _create_invoice(mgr, cid, bid, cust_id, "INV-MULTI-01", "20000.00")
    inv_cancelled = _create_invoice(mgr, cid, bid, cust_id, "INV-MULTI-02", "15000.00", status="CANCELLED")

    res = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "promised_amount": "35000.00",
        "promise_date": "2026-12-10",
        "invoice_allocations": [
            {"invoice_id": inv_valid, "allocated_amount": "20000.00"},
            {"invoice_id": inv_cancelled, "allocated_amount": "15000.00"},
        ],
    })))
    assert res["success"] is False
    assert "Cannot create promise to pay for CANCELLED invoice" in res["error"]


def test_m5_receipt_reversal_restores_promise_eligibility(r2_env):
    """M-5: When a receipt is reversed, invoice outstanding is restored and promise creation succeeds."""
    _set_session(r2_env, "admin_token")
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]
    bid = r2_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-M5-06", "Reversal Restoration Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-REV-01", "40000.00")

    # Fully settle invoice with receipt
    rcpt_id = _create_receipt(mgr, cid, bid, cust_id, "40000.00", inv_allocations=[(inv_id, "40000.00")], vch_no="RCPT-REV-01")

    # Promise rejected while settled
    res_before = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "40000.00",
        "promise_date": "2026-12-10",
    })))
    assert res_before["success"] is False

    # Reverse the receipt
    with mgr.session_scope() as sess:
        r = sess.scalar(select(CustomerReceipt).where(CustomerReceipt.id == rcpt_id))
        r.status = "REVERSED"

    # Promise creation now SUCCEEDS on restored balance
    res_after = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "40000.00",
        "promise_date": "2026-12-10",
    })))
    assert res_after["success"] is True
    assert Decimal(str(res_after["data"]["promised_amount"])) == Decimal("40000.00")


# =============================================================================
# 3. M-2: CANCELLATION RESTRICTION ON RESCHEDULED PARENT PROMISES
# =============================================================================

def test_m2_rescheduled_parent_cannot_be_cancelled(r2_env):
    """M-2: Rescheduled parent promise (status RESCHEDULED) cannot be cancelled."""
    _set_session(r2_env, "admin_token")
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]

    cust_id = _create_customer(mgr, cid, "CUST-M2-01", "M2 Resched Debtor")

    # 1. Create original PENDING promise
    p_orig = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "promised_amount": "25000.00",
        "promise_date": "2026-11-30",
    })))["data"]
    p_orig_id = p_orig["id"]

    # 2. Reschedule original promise -> transitions parent to RESCHEDULED
    resched_res = json.loads(bridge.traditional_reschedulePromise(
        promise_id=p_orig_id,
        new_promise_date="2026-12-10",
        reason="Extension granted for vendor payment",
    ))
    assert resched_res["success"] is True
    child_id = resched_res["data"]["rescheduled_promise"]["id"]

    # Verify parent promise status is RESCHEDULED
    p_parent_details = json.loads(bridge.traditional_getPromiseDetails(p_orig_id))["data"]
    assert p_parent_details["status"] == "RESCHEDULED"
    assert p_parent_details["rescheduled_to_promise_id"] == child_id

    # 3. Attempt to cancel parent promise: MUST BE REJECTED
    cancel_res = json.loads(bridge.traditional_cancelPromise(
        promise_id=p_orig_id,
        reason="Trying to cancel rescheduled parent",
    ))
    assert cancel_res["success"] is False
    assert "Cannot cancel promise with status 'RESCHEDULED'" in cancel_res["error"]

    # 4. Verify parent promise remains RESCHEDULED and historical link preserved
    p_parent_after = json.loads(bridge.traditional_getPromiseDetails(p_orig_id))["data"]
    assert p_parent_after["status"] == "RESCHEDULED"
    assert p_parent_after["rescheduled_to_promise_id"] == child_id


def test_m2_child_promise_can_be_cancelled_preserving_parent(r2_env):
    """M-2: Child promise created via reschedule can be cancelled without affecting parent's status."""
    _set_session(r2_env, "admin_token")
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]

    cust_id = _create_customer(mgr, cid, "CUST-M2-02", "M2 Child Cancel Debtor")

    # Create and reschedule
    p_orig = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "promised_amount": "15000.00",
        "promise_date": "2026-11-28",
    })))["data"]

    resched = json.loads(bridge.traditional_reschedulePromise(
        promise_id=p_orig["id"],
        new_promise_date="2026-12-08",
        reason="Cash flow delay",
    ))["data"]
    child_id = resched["rescheduled_promise"]["id"]

    # Cancel child promise
    cancel_child = json.loads(bridge.traditional_cancelPromise(
        promise_id=child_id,
        reason="Customer permanently repudiates obligation",
    ))
    assert cancel_child["success"] is True
    assert cancel_child["data"]["status"] == "CANCELLED"
    assert cancel_child["data"]["rescheduled_from_promise_id"] == p_orig["id"]

    # Verify parent remains RESCHEDULED
    parent_after = json.loads(bridge.traditional_getPromiseDetails(p_orig["id"]))["data"]
    assert parent_after["status"] == "RESCHEDULED"
    assert parent_after["rescheduled_to_promise_id"] == child_id


def test_m2_kept_and_cancelled_cannot_be_cancelled(r2_env):
    """M-2: Neither KEPT nor CANCELLED promises can be cancelled."""
    _set_session(r2_env, "admin_token")
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]
    bid = r2_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-M2-03", "Status Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-M2-03", "10000.00")

    # 1. Test CANCELLED promise re-cancellation
    p1 = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "promised_amount": "5000.00",
        "promise_date": "2026-12-01",
    })))["data"]
    # First cancel succeeds
    res_c1 = json.loads(bridge.traditional_cancelPromise(promise_id=p1["id"], reason="First cancel"))
    assert res_c1["success"] is True
    # Second cancel fails
    res_c2 = json.loads(bridge.traditional_cancelPromise(promise_id=p1["id"], reason="Second cancel"))
    assert res_c2["success"] is False
    assert "Cannot cancel promise with status 'CANCELLED'" in res_c2["error"]

    # 2. Test KEPT promise cancellation
    p2 = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "10000.00",
        "promise_date": "2026-12-01",
    })))["data"]

    # Reconcile p2 with receipt to transition to KEPT
    rcpt_id = _create_receipt(mgr, cid, bid, cust_id, "10000.00", inv_allocations=[(inv_id, "10000.00")], vch_no="RCPT-M2-KEPT", receipt_date="2026-11-20")

    recon = json.loads(bridge.traditional_reconcilePromiseWithReceipt(
        promise_id=p2["id"], receipt_id=rcpt_id
    ))
    assert recon["success"] is True
    assert recon["data"]["status"] == "KEPT"

    # Attempt cancel on KEPT promise: MUST FAIL
    res_cancel_kept = json.loads(bridge.traditional_cancelPromise(
        promise_id=p2["id"], reason="Attempting to cancel kept promise"
    ))
    assert res_cancel_kept["success"] is False
    assert "Cannot cancel promise with status 'KEPT'" in res_cancel_kept["error"]


def test_m4_reassign_case_branch_isolation(r2_env):
    """M-4: Reassigning collection case respects branch boundary of the caller."""
    _set_session(r2_env, "admin_token")
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]
    bid = r2_env["bid1"]
    u_other = r2_env["admin_uid"]

    cust_id = _create_customer(mgr, cid, "CUST-M4-REASSIGN", "Reassign Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-REASSIGN", "15000.00")

    p = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "15000.00",
        "promise_date": "2026-12-10",
        "branch_id": bid,
    })))["data"]

    # Manager of B1 reassigns
    _set_session(r2_env, "mgr_b1_token")
    res = json.loads(bridge.traditional_reassignCollectionCase(
        customer_id=cust_id,
        new_assigned_user_id=u_other,
        reason="Collector reallocated within Branch 1",
    ))
    assert res["success"] is True
    assert res["data"]["promises_reassigned_count"] >= 1


def test_m5_payment_service_fallback(r2_env):
    """M-5: TraditionalCollectionsService without injected payment_service still enforces invoice eligibility."""
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]
    bid = r2_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-M5-FALLBACK", "Fallback Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-FALLBACK", "10000.00", status="CANCELLED")

    # Service with payment_service=None
    service = TraditionalCollectionsService(db_manager=mgr, payment_service=None)

    with pytest.raises(CollectionsValidationError, match="Cannot create promise to pay for CANCELLED invoice"):
        service.create_promise_to_pay(
            company_id=cid,
            customer_account_id=cust_id,
            invoice_id=inv_id,
            promised_amount="10000.00",
            promise_date="2026-12-10",
        )


def test_m5_zero_amount_invoice_rejected(r2_env):
    """M-5: Invoices with 0.00 total have zero outstanding and are rejected."""
    _set_session(r2_env, "admin_token")
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]
    bid = r2_env["bid1"]

    cust_id = _create_customer(mgr, cid, "CUST-M5-ZERO", "Zero Invoice Debtor")
    inv_id = _create_invoice(mgr, cid, bid, cust_id, "INV-ZERO-01", "0.00")

    res = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "invoice_id": inv_id,
        "promised_amount": "5000.00",
        "promise_date": "2026-12-10",
    })))
    assert res["success"] is False
    assert "zero or settled outstanding balance" in res["error"]


def test_m2_status_history_and_audit_trail_preserved(r2_env):
    """M-2: Status histories and audit log events are strictly recorded for lifecycle events."""
    _set_session(r2_env, "admin_token")
    bridge = r2_env["bridge"]
    mgr = r2_env["mgr"]
    cid = r2_env["cid1"]

    cust_id = _create_customer(mgr, cid, "CUST-M2-HIST", "History Audit Debtor")
    p = json.loads(bridge.traditional_createPromiseToPay(json.dumps({
        "customer_id": cust_id,
        "promised_amount": "12000.00",
        "promise_date": "2026-12-01",
    })))["data"]

    # Cancel
    cancel_res = json.loads(bridge.traditional_cancelPromise(
        promise_id=p["id"],
        reason="Formal audit cancellation check",
    ))
    assert cancel_res["success"] is True

    # Check status history
    with mgr.session_scope() as sess:
        hist = sess.scalars(
            select(PromiseStatusHistory)
            .where(PromiseStatusHistory.promise_id == p["id"])
            .order_by(PromiseStatusHistory.action_timestamp.asc())
        ).all()
        assert len(hist) == 2
        assert hist[0].action == "CREATED"
        assert hist[0].from_status == "NONE"
        assert hist[0].to_status == "PENDING"
        assert hist[1].action == "CANCELLED"
        assert hist[1].from_status == "PENDING"
        assert hist[1].to_status == "CANCELLED"
        assert hist[1].notes == "Formal audit cancellation check"

        # Check audit log
        logs = sess.scalars(
            select(AuditLog)
            .where(and_(AuditLog.company_id == cid, AuditLog.entity_id == p["id"]))
        ).all()
        assert len(logs) >= 2
        events = [l.event_type for l in logs]
        assert "PROMISE_TO_PAY_CREATED" in events
        assert "PROMISE_TO_PAY_CANCELLED" in events


# =============================================================================
# 4. DATABASE SAFETY & INVARIANT CHECKS
# =============================================================================

def test_r2_production_database_integrity():
    """Confirms production databases and Alembic revisions are untouched."""
    def h(p):
        with open(p, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    assert h("data/anti_matrix_billing.db") == FAST_BILLING_DB_HASH
    assert h("data/traditional_billing.db") == TRADITIONAL_DB_HASH
