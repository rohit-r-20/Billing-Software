"""
Comprehensive Dedicated Test Suite: Phase 2F.2C — C4.8 Remediation Gate R1
Receipt Reuse Integrity (H-1) & Atomic Promise Lifecycle Concurrency (H-2)

Executes strictly against isolated disposable WAL-mode SQLite databases via Alembic 'head'.
Validates resulting committed database rows, constraints, history records, and financial isolation.
"""

import uuid
import hashlib
from decimal import Decimal
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import threading
import pytest
from alembic.config import Config
from alembic import command
from sqlalchemy import select, func, text, create_engine

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Company,
    Branch,
    User,
    Account,
    SaleInvoice,
    CustomerReceipt,
    ReceiptAllocation,
    JournalEntry,
    StockMovement,
    AuditLog,
    PromiseToPay,
    PromiseStatusHistory,
    PromiseStatus,
)
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_ar_ageing_service import TraditionalARAgeingService
from services.traditional_customer_credit_service import TraditionalCustomerCreditService
from services.traditional_collections_service import (
    TraditionalCollectionsService,
    InvalidPromiseStateTransitionError,
    ReceiptReconciliationError,
    PartialReceiptError,
)

BASE_DIR = Path(__file__).resolve().parent.parent.parent
FAST_BILLING_DB_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRADITIONAL_DB_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
PRODUCTION_ALEMBIC_VERSION = "009_merge_config_and_payments"


@pytest.fixture
def r1_env(tmp_path):
    """Provides an isolated, disposable WAL SQLite database upgraded to Alembic head."""
    db_file = tmp_path / "r1_integrity_disposable.db"
    db_url = f"sqlite:///{db_file}"

    alembic_cfg = Config(str(BASE_DIR / "traditional_alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    mgr = TraditionalDatabaseManager(database_url=db_url)
    acct_svc = TraditionalAccountingService(db_manager=mgr)
    pay_svc = TraditionalPaymentService(db_manager=mgr, accounting_service=acct_svc)
    ar_svc = TraditionalARAgeingService(db_manager=mgr, accounting_service=acct_svc, payment_service=pay_svc)
    cred_svc = TraditionalCustomerCreditService(
        db_manager=mgr, payment_service=pay_svc, accounting_service=acct_svc, ar_ageing_service=ar_svc
    )
    col_svc = TraditionalCollectionsService(
        db_manager=mgr,
        payment_service=pay_svc,
        ar_ageing_service=ar_svc,
        customer_credit_service=cred_svc,
        accounting_service=acct_svc,
    )

    cid = str(uuid.uuid4())
    bid = str(uuid.uuid4())
    uid1 = str(uuid.uuid4())
    uid2 = str(uuid.uuid4())

    with mgr.session_scope() as sess:
        sess.add_all([
            Company(id=cid, name="R1 Integrity Corp", code="R1CORP", fin_year="2026-2027"),
            Branch(id=bid, company_id=cid, code="BR01", name="Main Branch"),
            User(id=uid1, company_id=cid, username="MGR_R1", full_name="Manager One", role_name="Manager", password_hash="h"),
            User(id=uid2, company_id=cid, username="ADM_R1", full_name="Admin Two", role_name="Administrator", password_hash="h"),
        ])

    return {
        "mgr": mgr,
        "service": col_svc,
        "cid": cid,
        "bid": bid,
        "uid1": uid1,
        "uid2": uid2,
    }


def _seed_customer(mgr, cid, code, name):
    cust_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        sess.add(Account(id=cust_id, company_id=cid, code=code, name=name, account_type="Debtor"))
    return cust_id


def _seed_invoice(mgr, cid, bid, cust_id, vno, total_str):
    inv_id = str(uuid.uuid4())
    amt = Decimal(total_str)
    with mgr.session_scope() as sess:
        sess.add(SaleInvoice(
            id=inv_id, voucher_id=str(uuid.uuid4()), company_id=cid, branch_id=bid,
            financial_year="2026-2027", series="Main",
            sequence_number=int(uuid.uuid4().int % 1000000) + 1,
            voucher_number=vno, vch_date="2026-10-01", party_name="Debtor",
            account_id=cust_id, sale_type="L/GST-18%", payment_method="CREDIT",
            subtotal=amt, taxable_amount=amt, grand_total=amt, total_amount=amt,
            items_json="[]", status="POSTED",
        ))
    return inv_id


def _seed_receipt(mgr, cid, bid, cust_id, vno, total_str, status="POSTED", rdate="2026-11-28", allocs=None):
    rcpt_id = str(uuid.uuid4())
    bank_id = str(uuid.uuid4())
    total_dec = Decimal(total_str)
    alloc_sum = sum((Decimal(str(a[1])) for a in (allocs or [])), Decimal("0.00"))
    unalloc = max(Decimal("0.00"), total_dec - alloc_sum)

    with mgr.session_scope() as sess:
        sess.add(Account(id=bank_id, company_id=cid, code=f"BNK-{uuid.uuid4().hex[:6]}", name="Bank", account_type="Bank"))
        sess.add(CustomerReceipt(
            id=rcpt_id, company_id=cid, branch_id=bid, financial_year="2026-2027",
            voucher_number=vno, receipt_date=rdate, customer_account_id=cust_id,
            deposit_account_id=bank_id, total_amount=total_dec,
            allocated_amount=alloc_sum, unallocated_amount=unalloc, status=status,
        ))
        for inv_id, amt_str in (allocs or []):
            sess.add(ReceiptAllocation(
                id=str(uuid.uuid4()), receipt_id=rcpt_id, invoice_id=inv_id,
                allocated_amount=Decimal(amt_str),
            ))
    return rcpt_id


# =============================================================================
# PART A: H-1 RECEIPT INTEGRITY & REUSE PREVENTION (TESTS 1-11)
# =============================================================================

def test_01_valid_receipt_reconciliation_and_split_allocation_legitimate_reuse(r1_env):
    """Test 01: Single receipt fulfills matching invoice promise(s) strictly up to earmarked allocations."""
    svc, mgr, cid, bid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"], r1_env["uid1"]
    cust = _seed_customer(mgr, cid, "R1-C01", "Valid Customer")
    inv1 = _seed_invoice(mgr, cid, bid, cust, "INV-01A", "10000.00")
    inv2 = _seed_invoice(mgr, cid, bid, cust, "INV-01B", "5000.00")

    p1 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, invoice_id=inv1, promised_amount="10000.00", promise_date="2026-12-05")
    p2 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, invoice_id=inv2, promised_amount="5000.00", promise_date="2026-12-05")
    p3 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, invoice_id=inv1, promised_amount="1000.00", promise_date="2026-12-10")

    # One ₹15,000 receipt explicitly split ₹10,000 -> inv1 and ₹5,000 -> inv2
    rcpt = _seed_receipt(mgr, cid, bid, cust, "RCT-SPLIT", "15000.00", allocs=[(inv1, "10000.00"), (inv2, "5000.00")])

    res1 = svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p1["id"], receipt_id=rcpt, user_id=uid1)
    res2 = svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p2["id"], receipt_id=rcpt, user_id=uid1)

    assert res1["status"] == PromiseStatus.KEPT and res1["resolved_amount"] == "10000.00"
    assert res2["status"] == PromiseStatus.KEPT and res2["resolved_amount"] == "5000.00"

    # Third promise on inv1 attempting to reuse same receipt fails because inv1 allocation & total are exhausted
    with pytest.raises(ReceiptReconciliationError, match="already been consumed"):
        svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p3["id"], receipt_id=rcpt, user_id=uid1)


def test_02_reusing_receipt_for_second_invoice_promise_rejected(r1_env):
    """Test 02: Reusing an already consumed invoice-allocated receipt for a second promise on that invoice fails."""
    svc, mgr, cid, bid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"], r1_env["uid1"]
    cust = _seed_customer(mgr, cid, "R1-C02", "Double Promise Customer")
    inv1 = _seed_invoice(mgr, cid, bid, cust, "INV-02", "12000.00")

    p1 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, invoice_id=inv1, promised_amount="12000.00", promise_date="2026-12-05")
    p2 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, invoice_id=inv1, promised_amount="12000.00", promise_date="2026-12-10")
    rcpt = _seed_receipt(mgr, cid, bid, cust, "RCT-02", "12000.00", allocs=[(inv1, "12000.00")])

    svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p1["id"], receipt_id=rcpt, user_id=uid1)
    with pytest.raises(ReceiptReconciliationError, match="already been consumed"):
        svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p2["id"], receipt_id=rcpt, user_id=uid1)

    with mgr.session_scope() as sess:
        assert sess.scalar(select(PromiseToPay.status).where(PromiseToPay.id == p2["id"])) == PromiseStatus.PENDING


def test_03_account_level_receipt_already_resolved_against_promise_rejected(r1_env):
    """Test 03: Account-level receipt resolved against one promise cannot be reused even if total exceeds P1."""
    svc, mgr, cid, bid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"], r1_env["uid1"]
    cust = _seed_customer(mgr, cid, "R1-C03", "Account Reuse Customer")

    p1 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="10000.00", promise_date="2026-12-05")
    p2 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="8000.00", promise_date="2026-12-06")
    rcpt = _seed_receipt(mgr, cid, bid, cust, "RCT-03", "20000.00")

    svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p1["id"], receipt_id=rcpt, user_id=uid1)
    with pytest.raises(ReceiptReconciliationError, match="already been used"):
        svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p2["id"], receipt_id=rcpt, user_id=uid1)

    with mgr.session_scope() as sess:
        db_p2 = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == p2["id"]))
        assert db_p2.status == PromiseStatus.PENDING
        assert db_p2.resolved_receipt_id is None


def test_04_customer_mismatch_rejected(r1_env):
    """Test 04: Reconciling rejects receipt belonging to a different customer."""
    svc, mgr, cid, bid = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"]
    c1 = _seed_customer(mgr, cid, "R1-CA", "Customer A")
    c2 = _seed_customer(mgr, cid, "R1-CB", "Customer B")
    p = svc.create_promise_to_pay(company_id=cid, customer_account_id=c1, promised_amount="5000.00", promise_date="2026-12-05")
    rcpt = _seed_receipt(mgr, cid, bid, c2, "RCT-C2", "5000.00")

    with pytest.raises(ReceiptReconciliationError, match="belongs to customer"):
        svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=rcpt)


def test_05_invoice_mismatch_rejected(r1_env):
    """Test 05: Receipt allocated to a different invoice is rejected for single-invoice promise."""
    svc, mgr, cid, bid = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"]
    cust = _seed_customer(mgr, cid, "R1-C05", "Inv Mismatch")
    inv1 = _seed_invoice(mgr, cid, bid, cust, "INV-05A", "7000.00")
    inv2 = _seed_invoice(mgr, cid, bid, cust, "INV-05B", "7000.00")
    p = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, invoice_id=inv1, promised_amount="7000.00", promise_date="2026-12-05")
    rcpt = _seed_receipt(mgr, cid, bid, cust, "RCT-05", "7000.00", allocs=[(inv2, "7000.00")])

    with pytest.raises(ReceiptReconciliationError, match="zero allocation"):
        svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=rcpt)


def test_06_multi_invoice_allocation_mismatch_rejected(r1_env):
    """Test 06: Multi-invoice promise (I1:6k, I2:4k) rejects receipt paying I1:10k and I2:0k without cross-subsidy."""
    svc, mgr, cid, bid = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"]
    cust = _seed_customer(mgr, cid, "R1-C06", "Multi Alloc Mismatch")
    inv1 = _seed_invoice(mgr, cid, bid, cust, "INV-06A", "10000.00")
    inv2 = _seed_invoice(mgr, cid, bid, cust, "INV-06B", "4000.00")

    p = svc.create_promise_to_pay(
        company_id=cid, customer_account_id=cust, promised_amount="10000.00", promise_date="2026-12-05",
        invoice_allocations=[{"invoice_id": inv1, "allocated_amount": "6000.00"}, {"invoice_id": inv2, "allocated_amount": "4000.00"}],
    )
    # Receipt puts full ₹10k onto inv1, ₹0 onto inv2! Must NOT pass as fulfilling inv2's ₹4k requirement.
    rcpt = _seed_receipt(mgr, cid, bid, cust, "RCT-06", "10000.00", allocs=[(inv1, "10000.00")])

    with pytest.raises(PartialReceiptError, match="Partial payments do not fulfill"):
        svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=rcpt)

    with mgr.session_scope() as sess:
        assert sess.scalar(select(PromiseToPay.status).where(PromiseToPay.id == p["id"])) == PromiseStatus.PENDING


def test_07_invalid_receipt_status_rejected(r1_env):
    """Test 07: Receipts in REVERSED or CANCELLED status cannot reconcile."""
    svc, mgr, cid, bid = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"]
    cust = _seed_customer(mgr, cid, "R1-C07", "Bad Status Debtor")
    p = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="5000.00", promise_date="2026-12-05")

    for bad_status in ("REVERSED", "CANCELLED"):
        rcpt = _seed_receipt(mgr, cid, bid, cust, f"RCT-{bad_status}", "5000.00", status=bad_status)
        with pytest.raises(ReceiptReconciliationError, match="Only POSTED receipts are eligible"):
            svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=rcpt)


def test_08_receipt_reversal_invalidates_and_frees_replacement(r1_env):
    """Test 08: Reversing a receipt invalidates KEPT promise and allows valid future replacement receipt."""
    svc, mgr, cid, bid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"], r1_env["uid1"]
    cust = _seed_customer(mgr, cid, "R1-C08", "Rev Debtor")
    p = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="9000.00", promise_date="2026-12-10")
    r1 = _seed_receipt(mgr, cid, bid, cust, "RCT-08-BAD", "9000.00")

    svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=r1, user_id=uid1)

    with mgr.session_scope() as sess:
        row = sess.scalar(select(CustomerReceipt).where(CustomerReceipt.id == r1))
        row.status = "REVERSED"

    sync_res = svc.sync_promises_on_receipt_lifecycle(company_id=cid, customer_id=cust, as_of_date="2026-11-28", user_id=uid1)
    assert sync_res["invalidated_promises_count"] == 1

    # Replacement posted receipt now succeeds cleanly
    r2 = _seed_receipt(mgr, cid, bid, cust, "RCT-08-GOOD", "9000.00")
    reconciled = svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=r2, user_id=uid1)
    assert reconciled["status"] == PromiseStatus.KEPT
    assert reconciled["resolved_receipt_id"] == r2


def test_09_receipt_cancellation_invalidates_reconciliation(r1_env):
    """Test 09: Cancelled supporting receipt invalidates KEPT reconciliation cleanly."""
    svc, mgr, cid, bid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"], r1_env["uid1"]
    cust = _seed_customer(mgr, cid, "R1-C09", "Cancel Rcpt Debtor")
    p = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="6500.00", promise_date="2026-11-20")
    rcpt = _seed_receipt(mgr, cid, bid, cust, "RCT-09", "6500.00", rdate="2026-11-18")

    svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=rcpt, user_id=uid1)

    with mgr.session_scope() as sess:
        row = sess.scalar(select(CustomerReceipt).where(CustomerReceipt.id == rcpt))
        row.status = "CANCELLED"

    sync_res = svc.sync_promises_on_receipt_lifecycle(company_id=cid, customer_id=cust, as_of_date="2026-11-28", user_id=uid1)
    assert sync_res["invalidated_promises_count"] == 1

    with mgr.session_scope() as sess:
        db_p = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == p["id"]))
        assert db_p.status == PromiseStatus.BROKEN
        assert db_p.resolved_receipt_id is None


def test_10_reconciliation_idempotency_and_conflicting_second_receipt(r1_env):
    """Test 10: Replaying reconcile with same receipt is idempotent; trying a different receipt fails."""
    svc, mgr, cid, bid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"], r1_env["uid1"]
    cust = _seed_customer(mgr, cid, "R1-C10", "Idemp Debtor")
    p = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="4000.00", promise_date="2026-12-05")
    r1 = _seed_receipt(mgr, cid, bid, cust, "RCT-10A", "4000.00")
    r2 = _seed_receipt(mgr, cid, bid, cust, "RCT-10B", "4000.00")

    first = svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=r1, user_id=uid1)
    replay = svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=r1, user_id=uid1)
    assert first["id"] == replay["id"] and replay["status"] == PromiseStatus.KEPT

    # Verify history was NOT duplicated on replay
    with mgr.session_scope() as sess:
        reconciled_hist_cnt = sess.scalar(
            select(func.count(PromiseStatusHistory.id)).where(
                (PromiseStatusHistory.promise_id == p["id"]) & (PromiseStatusHistory.action == "RECONCILED")
            )
        )
        assert reconciled_hist_cnt == 1

    # Conflicting different receipt must reject
    with pytest.raises(InvalidPromiseStateTransitionError, match="Only PENDING promises"):
        svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=r2, user_id=uid1)


def test_11_concurrent_reconciliation_same_receipt_across_two_promises(r1_env):
    """Test 11: Two threads concurrently reconcile one ₹10k receipt to P1 & P2 -> strictly one wins."""
    svc, mgr, cid, bid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"], r1_env["uid1"]
    cust = _seed_customer(mgr, cid, "R1-C11", "Conc Rec Debtor")
    p1 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="10000.00", promise_date="2026-12-05")
    p2 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="10000.00", promise_date="2026-12-06")
    rcpt = _seed_receipt(mgr, cid, bid, cust, "RCT-11", "10000.00")

    barrier = threading.Barrier(2)

    def _worker(pid):
        barrier.wait()
        try:
            res = svc.reconcile_promise_with_receipt(company_id=cid, promise_id=pid, receipt_id=rcpt, user_id=uid1)
            return ("OK", res["id"])
        except Exception as exc:
            return ("ERR", type(exc).__name__)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(_worker, [p1["id"], p2["id"]]))

    ok_count = sum(1 for o in outcomes if o[0] == "OK")
    err_count = sum(1 for o in outcomes if o[0] == "ERR")
    assert ok_count == 1
    assert err_count == 1

    with mgr.session_scope() as sess:
        kept_rows = sess.scalars(
            select(PromiseToPay).where((PromiseToPay.resolved_receipt_id == rcpt) & (PromiseToPay.status == PromiseStatus.KEPT))
        ).all()
        assert len(kept_rows) == 1


# =============================================================================
# PART B: H-2 PROMISE LIFECYCLE CONCURRENCY & ATOMICITY (TESTS 12-20)
# =============================================================================

def test_12_and_13_concurrent_rescheduling_prevents_duplicate_children(r1_env):
    """Tests 12 & 13: Concurrent reschedules of one parent produce strictly one child promise."""
    svc, mgr, cid, uid1, uid2 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["uid1"], r1_env["uid2"]
    cust = _seed_customer(mgr, cid, "R1-C12", "Conc Resched Debtor")
    p0 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="15000.00", promise_date="2026-11-30")

    barrier = threading.Barrier(3)

    def _resched(idx):
        barrier.wait()
        try:
            res = svc.reschedule_promise(
                company_id=cid, promise_id=p0["id"], new_promise_date=f"2026-12-1{idx + 1}",
                reason=f"Concurrent attempt {idx}", user_id=uid1 if idx % 2 == 0 else uid2,
            )
            return ("OK", res["rescheduled_promise"]["id"])
        except InvalidPromiseStateTransitionError:
            return ("ERR", None)

    with ThreadPoolExecutor(max_workers=3) as pool:
        outcomes = list(pool.map(_resched, [0, 1, 2]))

    winners = [o[1] for o in outcomes if o[0] == "OK"]
    assert len(winners) == 1
    assert sum(1 for o in outcomes if o[0] == "ERR") == 2

    with mgr.session_scope() as sess:
        parent = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == p0["id"]))
        children = sess.scalars(select(PromiseToPay).where(PromiseToPay.rescheduled_from_promise_id == p0["id"])).all()
        assert parent.status == PromiseStatus.RESCHEDULED
        assert len(children) == 1
        assert parent.rescheduled_to_promise_id == children[0].id
        assert children[0].id == winners[0]
        assert children[0].status == PromiseStatus.PENDING


def test_14_concurrent_cancellation_attempts(r1_env):
    """Test 14: Concurrent cancel calls on one promise result in exactly one win and one CANCELLED history."""
    svc, mgr, cid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["uid1"]
    cust = _seed_customer(mgr, cid, "R1-C14", "Conc Cancel Debtor")
    p = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="7000.00", promise_date="2026-12-05")

    barrier = threading.Barrier(3)

    def _cancel(idx):
        barrier.wait()
        try:
            svc.cancel_promise(company_id=cid, promise_id=p["id"], reason=f"Cancel race {idx}", user_id=uid1)
            return "OK"
        except InvalidPromiseStateTransitionError:
            return "ERR"

    with ThreadPoolExecutor(max_workers=3) as pool:
        outcomes = list(pool.map(_cancel, [0, 1, 2]))

    assert outcomes.count("OK") == 1
    assert outcomes.count("ERR") == 2

    with mgr.session_scope() as sess:
        hist_cnt = sess.scalar(
            select(func.count(PromiseStatusHistory.id)).where(
                (PromiseStatusHistory.promise_id == p["id"]) & (PromiseStatusHistory.to_status == PromiseStatus.CANCELLED)
            )
        )
        assert hist_cnt == 1


def test_15_concurrent_cancellation_versus_rescheduling(r1_env):
    """Test 15: Cancel vs Reschedule race leaves strictly coherent lineage (never CANCELLED parent + PENDING child)."""
    svc, mgr, cid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["uid1"]

    for iteration in range(4):
        cust = _seed_customer(mgr, cid, f"R1-C15-{iteration}", f"Race CR {iteration}")
        p = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="5000.00", promise_date="2026-12-01")
        barrier = threading.Barrier(2)

        def _do_cancel():
            barrier.wait()
            try:
                svc.cancel_promise(company_id=cid, promise_id=p["id"], reason="Concurrent cancel", user_id=uid1)
                return "CANCELLED"
            except InvalidPromiseStateTransitionError:
                return "CANCEL_REJECTED"

        def _do_resched():
            barrier.wait()
            try:
                svc.reschedule_promise(company_id=cid, promise_id=p["id"], new_promise_date="2026-12-15", reason="Concurrent resched", user_id=uid1)
                return "RESCHEDULED"
            except InvalidPromiseStateTransitionError:
                return "RESCHED_REJECTED"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_do_cancel)
            f2 = pool.submit(_do_resched)
            r_cancel, r_resched = f1.result(), f2.result()

        # Exactly one winner, one loser
        assert (r_cancel == "CANCELLED" and r_resched == "RESCHED_REJECTED") or (
            r_cancel == "CANCEL_REJECTED" and r_resched == "RESCHEDULED"
        )

        with mgr.session_scope() as sess:
            db_p = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == p["id"]))
            children = sess.scalars(select(PromiseToPay).where(PromiseToPay.rescheduled_from_promise_id == p["id"])).all()
            if db_p.status == PromiseStatus.CANCELLED:
                assert len(children) == 0
            else:
                assert db_p.status == PromiseStatus.RESCHEDULED
                assert len(children) == 1


def test_16_concurrent_cancellation_versus_reconciliation(r1_env):
    """Test 16: Cancel vs Reconcile race allows strictly one winner; state & resolved_receipt_id match."""
    svc, mgr, cid, bid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"], r1_env["uid1"]

    for iteration in range(4):
        cust = _seed_customer(mgr, cid, f"R1-C16-{iteration}", f"Race CK {iteration}")
        p = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="8000.00", promise_date="2026-12-05")
        rcpt = _seed_receipt(mgr, cid, bid, cust, f"RCT-16-{iteration}", "8000.00")
        barrier = threading.Barrier(2)

        def _do_cancel():
            barrier.wait()
            try:
                svc.cancel_promise(company_id=cid, promise_id=p["id"], reason="Race cancel", user_id=uid1)
                return "CANCELLED"
            except InvalidPromiseStateTransitionError:
                return "REJECTED"

        def _do_reconcile():
            barrier.wait()
            try:
                svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=rcpt, user_id=uid1)
                return "KEPT"
            except InvalidPromiseStateTransitionError:
                return "REJECTED"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_do_cancel)
            f2 = pool.submit(_do_reconcile)
            o1, o2 = f1.result(), f2.result()

        assert sorted([o1, o2]) in (["CANCELLED", "REJECTED"], ["KEPT", "REJECTED"])
        with mgr.session_scope() as sess:
            db_p = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == p["id"]))
            if db_p.status == PromiseStatus.CANCELLED:
                assert db_p.resolved_receipt_id is None
            else:
                assert db_p.status == PromiseStatus.KEPT
                assert db_p.resolved_receipt_id == rcpt


def test_17_concurrent_reconciliation_versus_broken_marking(r1_env):
    """Test 17: Reconcile vs evaluate_and_mark_broken_promises race produces coherent final state."""
    svc, mgr, cid, bid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"], r1_env["uid1"]
    cust = _seed_customer(mgr, cid, "R1-C17", "Race Broken vs Reconcile")
    p = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="9500.00", promise_date="2026-11-20")
    # Post receipt dated AFTER promise_date so auto-sync skips it while manual reconcile qualifies if first
    rcpt = _seed_receipt(mgr, cid, bid, cust, "RCT-17", "9500.00", rdate="2026-11-25")

    barrier = threading.Barrier(2)

    def _do_reconcile():
        barrier.wait()
        try:
            svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p["id"], receipt_id=rcpt, user_id=uid1)
            return "KEPT"
        except InvalidPromiseStateTransitionError:
            return "ERR"

    def _do_broken():
        barrier.wait()
        return svc.evaluate_and_mark_broken_promises(company_id=cid, as_of_date="2026-11-28", user_id=uid1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_do_reconcile)
        f2 = pool.submit(_do_broken)
        rec_out, brk_out = f1.result(), f2.result()

    with mgr.session_scope() as sess:
        db_p = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == p["id"]))
        assert db_p.status in (PromiseStatus.KEPT, PromiseStatus.BROKEN)
        if db_p.status == PromiseStatus.KEPT:
            assert db_p.resolved_receipt_id == rcpt
            assert p["id"] not in brk_out["broken_promise_ids"] or rec_out == "KEPT"
        else:
            assert db_p.resolved_receipt_id is None
            assert p["id"] in brk_out["broken_promise_ids"]


def test_18_concurrent_receipt_synchronization_single_receipt_two_promises(r1_env):
    """Test 18: sync_promises_on_receipt_lifecycle never marks two independent promises KEPT with one receipt."""
    svc, mgr, cid, bid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"], r1_env["uid1"]
    cust = _seed_customer(mgr, cid, "R1-C18", "Sync Reuse Debtor")
    p1 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="11000.00", promise_date="2026-12-05")
    p2 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="11000.00", promise_date="2026-12-06")
    rcpt = _seed_receipt(mgr, cid, bid, cust, "RCT-18", "11000.00", rdate="2026-12-01")

    barrier = threading.Barrier(2)

    def _do_sync():
        barrier.wait()
        return svc.sync_promises_on_receipt_lifecycle(company_id=cid, customer_id=cust, as_of_date="2026-12-02", user_id=uid1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        res_a, res_b = list(pool.map(lambda _: _do_sync(), [0, 1]))

    assert (res_a["fulfilled_promises_count"] + res_b["fulfilled_promises_count"]) == 1

    with mgr.session_scope() as sess:
        kept_rows = sess.scalars(select(PromiseToPay).where(PromiseToPay.customer_account_id == cust)).all()
        assert sum(1 for r in kept_rows if r.status == PromiseStatus.KEPT) == 1
        assert sum(1 for r in kept_rows if r.status == PromiseStatus.PENDING) == 1


def test_19_atomic_rollback_after_failed_lifecycle_operation(r1_env, monkeypatch):
    """Test 19: Exception mid-transaction rolls back child promise, history, and parent state completely."""
    svc, mgr, cid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["uid1"]
    cust = _seed_customer(mgr, cid, "R1-C19", "Rollback Debtor")
    p0 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, promised_amount="5000.00", promise_date="2026-12-01")

    # Simulate failure right when recording AuditLog after child row & parent CAS update ran
    def _boom(*_args, **_kwargs):
        raise RuntimeError("Simulated audit write interruption")

    monkeypatch.setattr(svc, "_record_audit_log", _boom)

    with pytest.raises(RuntimeError, match="Simulated audit write interruption"):
        svc.reschedule_promise(
            company_id=cid, promise_id=p0["id"], new_promise_date="2026-12-10",
            reason="Should rollback cleanly", user_id=uid1,
        )

    with mgr.session_scope() as sess:
        parent = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == p0["id"]))
        assert parent.status == PromiseStatus.PENDING
        assert parent.rescheduled_to_promise_id is None
        all_rows = sess.scalars(select(PromiseToPay).where(PromiseToPay.customer_account_id == cust)).all()
        assert len(all_rows) == 1
        hist_rows = sess.scalars(select(PromiseStatusHistory).where(PromiseStatusHistory.promise_id == p0["id"])).all()
        assert len(hist_rows) == 1  # Only initial CREATED entry remains


def test_20_status_history_financial_isolation_and_production_db_lock(r1_env):
    """Test 20: Verify clean status history transitions, financial non-mutation, and production DB lock."""
    svc, mgr, cid, bid, uid1 = r1_env["service"], r1_env["mgr"], r1_env["cid"], r1_env["bid"], r1_env["uid1"]
    cust = _seed_customer(mgr, cid, "R1-C20", "Integrity Audit Debtor")
    inv = _seed_invoice(mgr, cid, bid, cust, "INV-R1-20", "25000.00")

    p0 = svc.create_promise_to_pay(company_id=cid, customer_account_id=cust, invoice_id=inv, promised_amount="25000.00", promise_date="2026-12-01")
    res = svc.reschedule_promise(company_id=cid, promise_id=p0["id"], new_promise_date="2026-12-10", reason="Extension", user_id=uid1)
    p1 = res["rescheduled_promise"]
    rcpt = _seed_receipt(mgr, cid, bid, cust, "RCT-R1-20", "25000.00", allocs=[(inv, "25000.00")])
    svc.reconcile_promise_with_receipt(company_id=cid, promise_id=p1["id"], receipt_id=rcpt, user_id=uid1)

    with mgr.session_scope() as sess:
        p0_hist = sess.scalars(select(PromiseStatusHistory).where(PromiseStatusHistory.promise_id == p0["id"]).order_by(PromiseStatusHistory.action_timestamp.asc())).all()
        p1_hist = sess.scalars(select(PromiseStatusHistory).where(PromiseStatusHistory.promise_id == p1["id"]).order_by(PromiseStatusHistory.action_timestamp.asc())).all()
        assert [(h.from_status, h.to_status) for h in p0_hist] == [("NONE", "PENDING"), ("PENDING", "RESCHEDULED")]
        assert [(h.from_status, h.to_status) for h in p1_hist] == [("NONE", "PENDING"), ("PENDING", "KEPT")]

        # Financial isolation: Collections created zero GL, stock, or invoice mutations
        inv_row = sess.scalar(select(SaleInvoice).where(SaleInvoice.id == inv))
        assert Decimal(str(inv_row.grand_total)) == Decimal("25000.00")
        assert inv_row.status == "POSTED"
        assert sess.scalar(select(func.count(JournalEntry.id)).where(JournalEntry.company_id == cid)) == 0
        assert sess.scalar(select(func.count(StockMovement.id)).where(StockMovement.company_id == cid)) == 0

    fast_db = BASE_DIR / "data" / "anti_matrix_billing.db"
    trad_db = BASE_DIR / "data" / "traditional_billing.db"
    assert hashlib.sha256(fast_db.read_bytes()).hexdigest() == FAST_BILLING_DB_HASH
    assert hashlib.sha256(trad_db.read_bytes()).hexdigest() == TRADITIONAL_DB_HASH

    engine = create_engine(f"sqlite:///{trad_db}")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar() == PRODUCTION_ALEMBIC_VERSION
