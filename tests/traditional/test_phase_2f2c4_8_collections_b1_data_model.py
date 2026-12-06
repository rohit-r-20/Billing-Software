"""
Phase 2F.2C — C4.8 Gate B1: Collections Management Data Model & Migration Verification Suite.
Validates the relational foundation for Collections Management:
- Table creation and schema definitions: collection_activities, promises_to_pay, promise_to_pay_invoices, promise_status_history
- Symmetrical upgrade and downgrade of migration 015_add_collections_management
- ORM entity persistence, foreign keys, relationships, cascade rules, and indexes
- Multi-invoice allocations, rescheduling chains, cancellation history, and receipt reconciliation
- Production database preservation (byte-for-byte SHA256 integrity and revision 009 protection)
"""
import uuid
import hashlib
from decimal import Decimal
from pathlib import Path
import pytest
from sqlalchemy import create_engine, inspect, select, text
from alembic.config import Config
from alembic import command

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    TraditionalBase,
    Company,
    Branch,
    User,
    Account,
    SaleInvoice,
    CustomerReceipt,
    CollectionActivity,
    PromiseToPay,
    PromiseToPayInvoice,
    PromiseStatusHistory,
    PromiseStatus,
    utc_now,
)


FAST_BILLING_DB_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRADITIONAL_DB_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
PRODUCTION_ALEMBIC_VERSION = "009_merge_config_and_payments"


@pytest.fixture
def disposable_b1_db(tmp_path):
    """Provides a fresh, disposable SQLite database fully migrated to 015_add_collections_management."""
    db_file = tmp_path / "test_collections_b1.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    # Run migration up to head (015)
    command.upgrade(alembic_cfg, "head")

    mgr = TraditionalDatabaseManager(database_url=db_url)
    engine = create_engine(db_url)

    return {
        "db_file": db_file,
        "db_url": db_url,
        "alembic_cfg": alembic_cfg,
        "mgr": mgr,
        "engine": engine,
    }


def _make_invoice(cid, bid, account_id, vch_no="INV-2026-001", amt="15000.00", vch_date="2026-11-20", seq_no=1):
    amt_dec = Decimal(amt)
    return SaleInvoice(
        id=str(uuid.uuid4()),
        voucher_id=str(uuid.uuid4()),
        company_id=cid,
        branch_id=bid,
        financial_year="2026-2027",
        series="Main",
        sequence_number=seq_no,
        voucher_number=vch_no,
        vch_date=vch_date,
        party_name="Test Customer",
        account_id=account_id,
        sale_type="CREDIT",
        payment_method="CREDIT",
        subtotal=amt_dec,
        taxable_amount=amt_dec,
        grand_total=amt_dec,
        total_amount=amt_dec,
        status="UNPAID",
        items_json="[]",
    )


def test_01_migration_015_upgrade_head(disposable_b1_db):
    """Verify that migration 015 upgrades cleanly to head on disposable database."""
    engine = disposable_b1_db["engine"]
    with engine.connect() as conn:
        rev = conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar()
        assert rev in (
            "015_add_collections_management",
            "016_link_sales_return_items_invoice_line_fk",
            "017_add_credit_note_allocations_and_refunds",
            "018_add_quotations",
        )


def test_02_tables_created_with_expected_columns(disposable_b1_db):
    """Verify all 4 collections tables exist with required columns."""
    insp = inspect(disposable_b1_db["engine"])
    tables = set(insp.get_table_names())

    expected_tables = {
        "collection_activities",
        "promises_to_pay",
        "promise_to_pay_invoices",
        "promise_status_history",
    }
    assert expected_tables.issubset(tables), f"Missing tables: {expected_tables - tables}"

    # Check collection_activities columns
    coll_cols = {col["name"]: col for col in insp.get_columns("collection_activities")}
    assert "customer_account_id" in coll_cols
    assert "activity_type" in coll_cols
    assert "contact_method" in coll_cols
    assert "outcome" in coll_cols
    assert "activity_date" in coll_cols
    assert "next_followup_date" in coll_cols
    assert "assigned_user_id" in coll_cols
    assert "recorded_by_user_id" in coll_cols

    # Check promises_to_pay columns
    ptp_cols = {col["name"]: col for col in insp.get_columns("promises_to_pay")}
    assert "customer_account_id" in ptp_cols
    assert "promised_amount" in ptp_cols
    assert "promise_date" in ptp_cols
    assert "status" in ptp_cols
    assert "rescheduled_from_promise_id" in ptp_cols
    assert "rescheduled_to_promise_id" in ptp_cols
    assert "rescheduled_reason" in ptp_cols
    assert "reschedule_count" in ptp_cols
    assert "cancelled_reason" in ptp_cols
    assert "cancelled_at" in ptp_cols
    assert "cancelled_by_user_id" in ptp_cols
    assert "resolved_receipt_id" in ptp_cols
    assert "resolved_amount" in ptp_cols
    assert "assigned_user_id" in ptp_cols
    assert "created_by_user_id" in ptp_cols

    # Check promise_to_pay_invoices columns
    ptp_inv_cols = {col["name"]: col for col in insp.get_columns("promise_to_pay_invoices")}
    assert "promise_id" in ptp_inv_cols
    assert "invoice_id" in ptp_inv_cols
    assert "allocated_amount" in ptp_inv_cols

    # Check promise_status_history columns
    hist_cols = {col["name"]: col for col in insp.get_columns("promise_status_history")}
    assert "promise_id" in hist_cols
    assert "from_status" in hist_cols
    assert "to_status" in hist_cols
    assert "action" in hist_cols
    assert "action_by_user_id" in hist_cols
    assert "action_timestamp" in hist_cols


def test_03_indexes_verified(disposable_b1_db):
    """Verify that expected performance and lookup indexes are properly created."""
    insp = inspect(disposable_b1_db["engine"])

    coll_idx_names = {idx["name"] for idx in insp.get_indexes("collection_activities")}
    assert "ix_coll_act_company" in coll_idx_names
    assert "ix_coll_act_customer" in coll_idx_names
    assert "ix_coll_act_next_followup" in coll_idx_names
    assert "ix_coll_act_assigned" in coll_idx_names

    ptp_idx_names = {idx["name"] for idx in insp.get_indexes("promises_to_pay")}
    assert "ix_ptp_company" in ptp_idx_names
    assert "ix_ptp_customer" in ptp_idx_names
    assert "ix_ptp_status_date" in ptp_idx_names
    assert "ix_ptp_assigned" in ptp_idx_names
    assert "ix_ptp_receipt" in ptp_idx_names


def test_04_symmetrical_migration_downgrade_and_reupgrade(disposable_b1_db):
    """Verify symmetrical downgrade of migration 015 back to 014 and re-upgrade."""
    cfg = disposable_b1_db["alembic_cfg"]
    engine = disposable_b1_db["engine"]

    # 1. Downgrade to 014
    command.downgrade(cfg, "014_add_customer_credit_profiles")
    insp = inspect(engine)
    tables_after_downgrade = set(insp.get_table_names())
    assert "collection_activities" not in tables_after_downgrade
    assert "promises_to_pay" not in tables_after_downgrade
    assert "promise_to_pay_invoices" not in tables_after_downgrade
    assert "promise_status_history" not in tables_after_downgrade
    assert "customer_credit_profiles" in tables_after_downgrade

    with engine.connect() as conn:
        rev = conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar()
        assert rev == "014_add_customer_credit_profiles"

    # 2. Re-upgrade back to 015
    command.upgrade(cfg, "015_add_collections_management")
    insp = inspect(engine)
    tables_after_reupgrade = set(insp.get_table_names())
    assert "collection_activities" in tables_after_reupgrade
    assert "promises_to_pay" in tables_after_reupgrade
    assert "promise_to_pay_invoices" in tables_after_reupgrade
    assert "promise_status_history" in tables_after_reupgrade

    with engine.connect() as conn:
        rev = conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar()
        assert rev == "015_add_collections_management"


def test_05_collection_activity_orm_persistence(disposable_b1_db):
    """Verify ORM persistence of CollectionActivity with relationships and assignment."""
    mgr = disposable_b1_db["mgr"]
    cid = str(uuid.uuid4())
    bid = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    cust_id = str(uuid.uuid4())

    with mgr.session_scope() as sess:
        comp = Company(id=cid, code="CMP_C01", name="Collections Corp", fin_year="2026-2027")
        branch = Branch(id=bid, company_id=cid, code="BR01", name="HQ")
        user = User(id=uid, company_id=cid, username="collector1", role_name="Administrator", password_hash="hash")
        cust = Account(id=cust_id, company_id=cid, code="CUST-001", name="Debtor Acme", account_type="Debtor")
        inv = _make_invoice(cid, bid, cust_id, vch_no="INV-2026-001", amt="15000.00")
        inv_id = inv.id
        sess.add_all([comp, branch, user, cust, inv])

    # Persist CollectionActivity
    act_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        act = CollectionActivity(
            id=act_id,
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_id,
            invoice_id=inv_id,
            invoice_reference="INV-2026-001",
            activity_type="CALL",
            contact_method="PHONE",
            contact_person="Mr. Rajesh (Accounts)",
            contact_phone="9876543210",
            outcome="CALL_BACK",
            notes="Customer requested callback on Monday regarding invoice verification.",
            activity_date="2026-11-28",
            activity_timestamp=utc_now(),
            next_followup_date="2026-12-01",
            assigned_user_id=uid,
            recorded_by_user_id=uid,
        )
        sess.add(act)

    # Query back and verify
    with mgr.session_scope() as sess:
        fetched = sess.scalar(select(CollectionActivity).where(CollectionActivity.id == act_id))
        assert fetched is not None
        assert fetched.outcome == "CALL_BACK"
        assert fetched.contact_method == "PHONE"
        assert fetched.next_followup_date == "2026-12-01"
        assert fetched.customer_account.name == "Debtor Acme"
        assert fetched.assigned_user.username == "collector1"
        assert fetched.invoice.voucher_number == "INV-2026-001"


def test_06_promise_to_pay_lifecycle_and_invariants(disposable_b1_db):
    """Verify PromiseToPay persistence, status validation, and financial non-mutation."""
    mgr = disposable_b1_db["mgr"]
    cid = str(uuid.uuid4())
    bid = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    cust_id = str(uuid.uuid4())

    with mgr.session_scope() as sess:
        comp = Company(id=cid, code="CMP_C02", name="PTP Corp", fin_year="2026-2027")
        branch = Branch(id=bid, company_id=cid, code="BR01", name="HQ")
        user = User(id=uid, company_id=cid, username="credit_mgr", role_name="Administrator", password_hash="hash")
        cust = Account(id=cust_id, company_id=cid, code="CUST-002", name="Debtor Beta", account_type="Debtor")
        inv = _make_invoice(cid, bid, cust_id, vch_no="INV-2026-002", amt="50000.00")
        inv_id = inv.id
        sess.add_all([comp, branch, user, cust, inv])

    ptp_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        ptp = PromiseToPay(
            id=ptp_id,
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_id,
            invoice_id=inv_id,
            promised_amount=Decimal("30000.00"),
            promise_date="2026-12-05",
            status=PromiseStatus.PENDING,
            notes="Customer committed to pay ₹30,000 on or before Dec 5.",
            assigned_user_id=uid,
            created_by_user_id=uid,
        )
        sess.add(ptp)

    with mgr.session_scope() as sess:
        fetched = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == ptp_id))
        assert fetched is not None
        assert fetched.status == PromiseStatus.PENDING
        assert fetched.promised_amount == Decimal("30000.00")
        assert fetched.promise_date == "2026-12-05"

        # Financial non-mutation invariant:
        inv_check = sess.scalar(select(SaleInvoice).where(SaleInvoice.id == inv_id))
        assert inv_check.status == "UNPAID"
        assert inv_check.total_amount == Decimal("50000.00")


def test_07_multi_invoice_promise_breakdown(disposable_b1_db):
    """Verify multi-invoice allocation breakdown using PromiseToPayInvoice."""
    mgr = disposable_b1_db["mgr"]
    cid = str(uuid.uuid4())
    bid = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    cust_id = str(uuid.uuid4())

    with mgr.session_scope() as sess:
        comp = Company(id=cid, code="CMP_C03", name="Multi-Invoice Corp", fin_year="2026-2027")
        branch = Branch(id=bid, company_id=cid, code="BR01", name="HQ")
        user = User(id=uid, company_id=cid, username="agent1", role_name="Administrator", password_hash="hash")
        cust = Account(id=cust_id, company_id=cid, code="CUST-003", name="Multi Debtor", account_type="Debtor")
        inv1 = _make_invoice(cid, bid, cust_id, vch_no="INV-001", amt="20000.00", seq_no=1)
        inv2 = _make_invoice(cid, bid, cust_id, vch_no="INV-002", amt="15000.00", seq_no=2)
        inv1_id = inv1.id
        inv2_id = inv2.id
        sess.add_all([comp, branch, user, cust, inv1, inv2])

    ptp_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        ptp = PromiseToPay(
            id=ptp_id,
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_id,
            promised_amount=Decimal("35000.00"),
            promise_date="2026-12-10",
            status=PromiseStatus.PENDING,
            notes="Lump-sum promise covering INV-001 (₹20,000) and INV-002 (₹15,000).",
            assigned_user_id=uid,
            created_by_user_id=uid,
        )
        sess.add(ptp)
        sess.flush()

        item1 = PromiseToPayInvoice(
            id=str(uuid.uuid4()),
            promise_id=ptp_id,
            invoice_id=inv1_id,
            allocated_amount=Decimal("20000.00"),
            notes="Full settlement of INV-001",
        )
        item2 = PromiseToPayInvoice(
            id=str(uuid.uuid4()),
            promise_id=ptp_id,
            invoice_id=inv2_id,
            allocated_amount=Decimal("15000.00"),
            notes="Full settlement of INV-002",
        )
        sess.add_all([item1, item2])

    with mgr.session_scope() as sess:
        fetched = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == ptp_id))
        assert len(fetched.promise_invoices) == 2
        alloc_sum = sum(p_inv.allocated_amount for p_inv in fetched.promise_invoices)
        assert alloc_sum == Decimal("35000.00")
        inv_numbers = {p_inv.invoice.voucher_number for p_inv in fetched.promise_invoices}
        assert inv_numbers == {"INV-001", "INV-002"}


def test_08_rescheduling_chain_history_preservation(disposable_b1_db):
    """Verify that rescheduling a promise preserves original history without overwriting."""
    mgr = disposable_b1_db["mgr"]
    cid = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    cust_id = str(uuid.uuid4())

    with mgr.session_scope() as sess:
        comp = Company(id=cid, code="CMP_C04", name="Reschedule Corp", fin_year="2026-2027")
        user = User(id=uid, company_id=cid, username="agent2", role_name="Administrator", password_hash="hash")
        cust = Account(id=cust_id, company_id=cid, code="CUST-004", name="Debtor Gamma", account_type="Debtor")
        sess.add_all([comp, user, cust])

    ptp1_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        # Original promise
        ptp1 = PromiseToPay(
            id=ptp1_id,
            company_id=cid,
            customer_account_id=cust_id,
            promised_amount=Decimal("10000.00"),
            promise_date="2026-11-25",
            status=PromiseStatus.PENDING,
            notes="Initial commitment",
            assigned_user_id=uid,
            created_by_user_id=uid,
        )
        sess.add(ptp1)

    ptp2_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        # 1. Create and flush new promise first so row exists for FK
        ptp2 = PromiseToPay(
            id=ptp2_id,
            company_id=cid,
            customer_account_id=cust_id,
            promised_amount=Decimal("10000.00"),
            promise_date="2026-12-05",
            status=PromiseStatus.PENDING,
            notes="Rescheduled from 2026-11-25",
            rescheduled_from_promise_id=ptp1_id,
            reschedule_count=1,
            assigned_user_id=uid,
            created_by_user_id=uid,
        )
        sess.add(ptp2)
        sess.flush()

        # 2. Update original promise pointing to ptp2_id
        orig = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == ptp1_id))
        orig.status = PromiseStatus.RESCHEDULED
        orig.rescheduled_to_promise_id = ptp2_id
        orig.rescheduled_reason = "Customer cashflow delay, client cheque expected Dec 2"

        # 3. Log status histories
        h1 = PromiseStatusHistory(
            id=str(uuid.uuid4()),
            promise_id=ptp1_id,
            from_status=PromiseStatus.PENDING,
            to_status=PromiseStatus.RESCHEDULED,
            action="RESCHEDULED",
            action_by_user_id=uid,
            action_timestamp=utc_now(),
            notes="Rescheduled to 2026-12-05",
        )
        h2 = PromiseStatusHistory(
            id=str(uuid.uuid4()),
            promise_id=ptp2_id,
            from_status="NONE",
            to_status=PromiseStatus.PENDING,
            action="CREATED",
            action_by_user_id=uid,
            action_timestamp=utc_now(),
            notes="Created via reschedule from " + ptp1_id,
        )
        sess.add_all([h1, h2])

    with mgr.session_scope() as sess:
        p1 = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == ptp1_id))
        p2 = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == ptp2_id))

        # Both records exist; history is NOT overwritten
        assert p1.status == PromiseStatus.RESCHEDULED
        assert p1.promise_date == "2026-11-25"
        assert p1.rescheduled_to_promise_id == ptp2_id

        assert p2.status == PromiseStatus.PENDING
        assert p2.promise_date == "2026-12-05"
        assert p2.rescheduled_from_promise_id == ptp1_id
        assert p2.reschedule_count == 1

        assert len(p1.status_history) == 1
        assert len(p2.status_history) == 1


def test_09_production_database_integrity_and_revision_lock():
    """Verify that production databases are 100% byte-for-byte invariant and revision pinned at 009."""
    fast_db = Path("data/anti_matrix_billing.db")
    trad_db = Path("data/traditional_billing.db")

    fast_hash = hashlib.sha256(fast_db.read_bytes()).hexdigest()
    trad_hash = hashlib.sha256(trad_db.read_bytes()).hexdigest()

    assert fast_hash == FAST_BILLING_DB_HASH, f"Fast DB hash mismatch: {fast_hash}"
    assert trad_hash == TRADITIONAL_DB_HASH, f"Traditional DB hash mismatch: {trad_hash}"

    # Verify alembic version in production database is pinned at 009
    engine = create_engine(f"sqlite:///{trad_db}")
    with engine.connect() as conn:
        rev = conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar()
        assert rev == PRODUCTION_ALEMBIC_VERSION, f"Production revision altered! Found: {rev}"


def test_10_cancellation_history_preservation(disposable_b1_db):
    """Verify that cancelling a promise records cancellation audit fields and history."""
    mgr = disposable_b1_db["mgr"]
    cid = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    cust_id = str(uuid.uuid4())

    with mgr.session_scope() as sess:
        comp = Company(id=cid, code="CMP_C05", name="Cancel Corp", fin_year="2026-2027")
        user = User(id=uid, company_id=cid, username="credit_auditor", role_name="Administrator", password_hash="hash")
        cust = Account(id=cust_id, company_id=cid, code="CUST-005", name="Debtor Delta", account_type="Debtor")
        sess.add_all([comp, user, cust])

    ptp_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        ptp = PromiseToPay(
            id=ptp_id,
            company_id=cid,
            customer_account_id=cust_id,
            promised_amount=Decimal("12000.00"),
            promise_date="2026-11-30",
            status=PromiseStatus.PENDING,
            assigned_user_id=uid,
            created_by_user_id=uid,
        )
        sess.add(ptp)

    with mgr.session_scope() as sess:
        p = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == ptp_id))
        p.status = PromiseStatus.CANCELLED
        p.cancelled_reason = "Customer disputed invoice due to shipment damage, credit note under review."
        p.cancelled_at = utc_now()
        p.cancelled_by_user_id = uid

        hist = PromiseStatusHistory(
            id=str(uuid.uuid4()),
            promise_id=ptp_id,
            from_status=PromiseStatus.PENDING,
            to_status=PromiseStatus.CANCELLED,
            action="CANCELLED",
            action_by_user_id=uid,
            action_timestamp=utc_now(),
            notes=p.cancelled_reason,
        )
        sess.add(hist)

    with mgr.session_scope() as sess:
        p = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == ptp_id))
        assert p.status == PromiseStatus.CANCELLED
        assert "disputed invoice" in p.cancelled_reason
        assert p.cancelled_by_user_id == uid
        assert len(p.status_history) == 1
        assert p.status_history[0].to_status == PromiseStatus.CANCELLED


def test_11_receipt_reconciliation_association(disposable_b1_db):
    """Verify that a promise can be linked to a verified CustomerReceipt when kept."""
    mgr = disposable_b1_db["mgr"]
    cid = str(uuid.uuid4())
    bid = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    cust_id = str(uuid.uuid4())
    bank_id = str(uuid.uuid4())
    rcpt_id = str(uuid.uuid4())

    with mgr.session_scope() as sess:
        comp = Company(id=cid, code="CMP_C06", name="Receipt Corp", fin_year="2026-2027")
        branch = Branch(id=bid, company_id=cid, code="BR01", name="HQ")
        user = User(id=uid, company_id=cid, username="cashier1", role_name="Administrator", password_hash="hash")
        cust = Account(id=cust_id, company_id=cid, code="CUST-006", name="Debtor Epsilon", account_type="Debtor")
        bank = Account(id=bank_id, company_id=cid, code="BANK-001", name="Main Bank", account_type="Bank")
        rcpt = CustomerReceipt(
            id=rcpt_id,
            company_id=cid,
            branch_id=bid,
            financial_year="2026-2027",
            voucher_number="RCPT-2026-001",
            receipt_date="2026-11-28",
            customer_account_id=cust_id,
            deposit_account_id=bank_id,
            payment_method="BANK",
            total_amount=Decimal("25000.00"),
            allocated_amount=Decimal("25000.00"),
            unallocated_amount=Decimal("0.00"),
            status="POSTED",
            created_by=uid,
        )
        sess.add_all([comp, branch, user, cust, bank, rcpt])

    ptp_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        ptp = PromiseToPay(
            id=ptp_id,
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_id,
            promised_amount=Decimal("25000.00"),
            promise_date="2026-11-30",
            status=PromiseStatus.KEPT,
            resolved_receipt_id=rcpt_id,
            resolved_date="2026-11-28",
            resolved_amount=Decimal("25000.00"),
            resolution_notes="Full receipt received and verified via RTGS.",
            assigned_user_id=uid,
            created_by_user_id=uid,
        )
        sess.add(ptp)

    with mgr.session_scope() as sess:
        p = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == ptp_id))
        assert p.status == PromiseStatus.KEPT
        assert p.resolved_receipt_id == rcpt_id
        assert p.resolved_receipt.voucher_number == "RCPT-2026-001"
        assert p.resolved_amount == Decimal("25000.00")


def test_12_cascade_deletion_rules(disposable_b1_db):
    """Verify that deleting a promise cascades to items and history without deleting invoices or accounts."""
    mgr = disposable_b1_db["mgr"]
    cid = str(uuid.uuid4())
    bid = str(uuid.uuid4())
    cust_id = str(uuid.uuid4())
    inv_id = str(uuid.uuid4())

    with mgr.session_scope() as sess:
        comp = Company(id=cid, code="CMP_C07", name="Cascade Corp", fin_year="2026-2027")
        branch = Branch(id=bid, company_id=cid, code="BR01", name="HQ")
        cust = Account(id=cust_id, company_id=cid, code="CUST-007", name="Debtor Zeta", account_type="Debtor")
        inv = _make_invoice(cid, bid, cust_id, vch_no="INV-CASC-01", amt="8000.00")
        inv_id = inv.id
        sess.add_all([comp, branch, cust, inv])

    ptp_id = str(uuid.uuid4())
    inv_item_id = str(uuid.uuid4())
    hist_id = str(uuid.uuid4())

    with mgr.session_scope() as sess:
        ptp = PromiseToPay(
            id=ptp_id,
            company_id=cid,
            branch_id=bid,
            customer_account_id=cust_id,
            promised_amount=Decimal("8000.00"),
            promise_date="2026-12-01",
            status=PromiseStatus.PENDING,
        )
        sess.add(ptp)
        sess.flush()

        item = PromiseToPayInvoice(
            id=inv_item_id,
            promise_id=ptp_id,
            invoice_id=inv_id,
            allocated_amount=Decimal("8000.00"),
        )
        hist = PromiseStatusHistory(
            id=hist_id,
            promise_id=ptp_id,
            from_status="NONE",
            to_status=PromiseStatus.PENDING,
            action="CREATED",
            action_timestamp=utc_now(),
        )
        sess.add_all([item, hist])

    # Delete promise
    with mgr.session_scope() as sess:
        p = sess.scalar(select(PromiseToPay).where(PromiseToPay.id == ptp_id))
        sess.delete(p)

    # Verify cascades
    with mgr.session_scope() as sess:
        assert sess.scalar(select(PromiseToPay).where(PromiseToPay.id == ptp_id)) is None
        assert sess.scalar(select(PromiseToPayInvoice).where(PromiseToPayInvoice.id == inv_item_id)) is None
        assert sess.scalar(select(PromiseStatusHistory).where(PromiseStatusHistory.id == hist_id)) is None
        # Account and SaleInvoice must remain intact
        assert sess.scalar(select(Account).where(Account.id == cust_id)) is not None
        assert sess.scalar(select(SaleInvoice).where(SaleInvoice.id == inv_id)) is not None


def test_13_promise_status_lifecycle_constants():
    """Verify that PromiseStatus defines expected lifecycle status constants."""
    assert PromiseStatus.PENDING == "PENDING"
    assert PromiseStatus.KEPT == "KEPT"
    assert PromiseStatus.BROKEN == "BROKEN"
    assert PromiseStatus.RESCHEDULED == "RESCHEDULED"
    assert PromiseStatus.CANCELLED == "CANCELLED"

    assert PromiseStatus.ALL_STATUSES == {"PENDING", "KEPT", "BROKEN", "RESCHEDULED", "CANCELLED"}
    assert PromiseStatus.ACTIVE_STATUSES == {"PENDING"}
    assert PromiseStatus.TERMINAL_STATUSES == {"CANCELLED"}


def test_14_activity_type_and_contact_method_support(disposable_b1_db):
    """Verify CollectionActivity supports diverse communication methods and outcomes."""
    mgr = disposable_b1_db["mgr"]
    cid = str(uuid.uuid4())
    cust_id = str(uuid.uuid4())

    with mgr.session_scope() as sess:
        comp = Company(id=cid, code="CMP_C08", name="Method Corp", fin_year="2026-2027")
        cust = Account(id=cust_id, company_id=cid, code="CUST-008", name="Debtor Eta", account_type="Debtor")
        sess.add_all([comp, cust])

    test_combinations = [
        ("CALL", "PHONE", "NO_ANSWER"),
        ("VISIT", "VISIT", "PROMISE_TO_PAY"),
        ("EMAIL", "EMAIL", "DISPUTE"),
        ("SMS", "SMS", "RESOLVED"),
        ("NOTE", "NOTE", "ESCALATED"),
        ("REMINDER_NOTICE", "WHATSAPP", "CALL_BACK"),
    ]

    with mgr.session_scope() as sess:
        for idx, (act_type, method, outcome) in enumerate(test_combinations):
            act = CollectionActivity(
                id=str(uuid.uuid4()),
                company_id=cid,
                customer_account_id=cust_id,
                activity_type=act_type,
                contact_method=method,
                outcome=outcome,
                notes=f"Test entry {idx} for {act_type}/{method}/{outcome}",
                activity_date="2026-11-28",
                activity_timestamp=utc_now(),
            )
            sess.add(act)

    with mgr.session_scope() as sess:
        activities = sess.scalars(
            select(CollectionActivity).where(CollectionActivity.company_id == cid)
        ).all()
        assert len(activities) == 6
        persisted_combos = {(a.activity_type, a.contact_method, a.outcome) for a in activities}
        assert persisted_combos == set(test_combinations)

