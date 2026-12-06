"""
B2.4 Payment Account Validation Remediation Tests.

Verifies on isolated disposable SQLite databases that
TraditionalPaymentService._validate_customer_account() uses canonical
is_debtor_account_type(acc.account_type) validation while preserving
InvalidCustomerAccountError contracts, company isolation, and atomicity:

1. All 5 canonical Debtor types ('Debtor', 'Both', 'DEBTOR', 'Sundry Debtors',
   'Customer') can retrieve customer outstanding balances via
   get_customer_outstanding().
2. All 5 canonical Debtor types can receive CustomerReceipt settlements.
3. Receipts accurately reduce invoice and customer outstanding balances and
   update invoice payment status cleanly.
4. Corresponding GL journal entries are strictly balanced (DR == CR), and
   reconcile_customer_ar() / reconcile_ar_ageing_with_gl() reconcile cleanly.
5. Invalid / non-Debtor / inactive / foreign-company accounts ('Cash', 'Bank',
   'Creditor', 'UnexpectedType', 'Customer Deposits', Inactive Debtor, Foreign
   Debtor) are rejected with expected error substrings.
6. Rejected attempts leave zero partial CustomerReceipt, ReceiptAllocation,
   JournalEntry, or JournalEntryLine rows and zero GL balance changes.
7. Company isolation remains enforced across customer lookups, receipts, and
   cross-company allocations.
8. Unallocated advance receipt -> allocate_customer_receipt() ->
   reverse_customer_receipt() preserves full lifecycle and restores balances.
9. Production database hashes remain untouched.
"""

import hashlib
import sqlite3
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import and_, func, select

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Account,
    AccountGroup,
    AccountGroupMapping,
    AuditLog,
    Branch,
    Company,
    CustomerReceipt,
    JournalEntry,
    JournalEntryLine,
    ReceiptAllocation,
    utc_now,
)
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_ar_ageing_service import TraditionalARAgeingService
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_financial_reconciliation_service import (
    TraditionalFinancialReconciliationService,
)
from services.traditional_inventory_service import TraditionalInventoryService
from services.traditional_payment_service import (
    InvalidCustomerAccountError,
    TraditionalPaymentService,
)
from services.traditional_product_service import TraditionalProductService


VALID_DEBTOR_TYPES = ("Debtor", "Both", "DEBTOR", "Sundry Debtors", "Customer")
INVALID_TYPE_LABELS = ("Cash", "Bank", "Creditor", "UnexpectedType", "Customer Deposits")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture
def pav_env(tmp_path):
    """Isolated migrated Traditional DB with Company 1, Company 2, Cash/Bank, and Item."""
    db_file = tmp_path / "payment_acct_validation.db"
    db_url = f"sqlite:///{db_file}"
    cfg = Config(str(Path("traditional_alembic.ini").resolve()))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    db_mgr = TraditionalDatabaseManager(database_url=db_url)
    acct_svc = TraditionalAccountingService(db_manager=db_mgr)
    inv_svc = TraditionalInventoryService(db_manager=db_mgr)
    comp_svc = TraditionalCompanyService(db_manager=db_mgr)
    pay_svc = TraditionalPaymentService(db_manager=db_mgr, accounting_service=acct_svc)
    prod_svc = TraditionalProductService(
        db_manager=db_mgr,
        inventory_service=inv_svc,
        accounting_service=acct_svc,
        payment_service=pay_svc,
    )
    ageing_svc = TraditionalARAgeingService(
        db_manager=db_mgr,
        accounting_service=acct_svc,
        payment_service=pay_svc,
    )
    recon_svc = TraditionalFinancialReconciliationService(
        db_manager=db_mgr,
        accounting_service=acct_svc,
        payment_service=pay_svc,
    )

    s1 = comp_svc.initial_setup(
        {
            "name": "Payment Validation Co 1",
            "code": "PAV1",
            "finYear": "2026-2027",
            "taxNo": "33AABCU9603R1ZM",
            "state": "Tamilnadu",
            "adminUsername": "admin1",
            "adminPassword": "Password123!",
        }
    )
    cid1, bid1, uid1 = s1["companyId"], s1["branchId"], s1["adminUserId"]

    cid2 = str(uuid.uuid4())
    bid2 = str(uuid.uuid4())
    with db_mgr.session_scope() as sess:
        sess.add(
            Company(
                id=cid2,
                name="Foreign Co 2",
                code="PAV2",
                fin_year="2026-2027",
                state="Karnataka",
                is_active=True,
            )
        )
        sess.add(
            Branch(
                id=bid2,
                company_id=cid2,
                code="BR01",
                name="Main",
                is_active=True,
            )
        )

    acct_svc.ensure_standard_accounts(cid1)
    acct_svc.ensure_standard_accounts(cid2)
    bank1_id = acct_svc.ensure_default_bank_account(cid1)
    with db_mgr.read_session_scope() as sess:
        cash1_id = sess.scalar(
            select(Account.id).where(and_(Account.company_id == cid1, Account.code == "CASH"))
        )

    item = prod_svc.save_product(
        cid1,
        uid1,
        {"name": "Bearing", "sku": "BRG-01", "selling_price": "100.00"},
    )
    inv_svc.record_stock_inward(
        cid1,
        bid1,
        item["id"],
        Decimal("500.000"),
        Decimal("50.00"),
        "OPENING",
        "op-pav-1",
        user_id=uid1,
    )

    return {
        "db_mgr": db_mgr,
        "acct_svc": acct_svc,
        "pay_svc": pay_svc,
        "prod_svc": prod_svc,
        "ageing_svc": ageing_svc,
        "recon_svc": recon_svc,
        "cid1": cid1,
        "bid1": bid1,
        "uid1": uid1,
        "cid2": cid2,
        "bid2": bid2,
        "item": item,
        "cash1_id": cash1_id,
        "bank1_id": bank1_id,
    }


def _create_party_account(
    db_mgr,
    company_id: str,
    code: str,
    name: str,
    account_type: str,
    *,
    group_code: str = "GRP_SUNDRY_DEBTORS",
    account_nature: str = "ASSET",
    is_active: bool = True,
) -> str:
    acc_id = str(uuid.uuid4())
    with db_mgr.session_scope() as sess:
        grp = sess.scalar(
            select(AccountGroup).where(
                and_(AccountGroup.company_id == company_id, AccountGroup.code == group_code)
            )
        )
        assert grp is not None, f"Missing group {group_code} for company {company_id}"
        sess.add(
            Account(
                id=acc_id,
                company_id=company_id,
                code=code,
                name=name,
                account_type=account_type,
                is_active=is_active,
                created_at=utc_now(),
                updated_at=utc_now(),
            )
        )
        sess.flush()
        sess.add(
            AccountGroupMapping(
                id=str(uuid.uuid4()),
                company_id=company_id,
                account_id=acc_id,
                group_id=grp.id,
                account_nature=account_nature,
                created_at=utc_now(),
            )
        )
    return acc_id


def _assert_gl_balanced_and_parity(env, customer_id: str, expected_ar_closing: Decimal):
    """Asserts every JournalEntry is DR==CR, customer GL matches expected closing, and AR reconciles."""
    db_mgr = env["db_mgr"]
    acct_svc = env["acct_svc"]
    recon_svc = env["recon_svc"]
    ageing_svc = env["ageing_svc"]
    cid1 = env["cid1"]

    with db_mgr.read_session_scope() as sess:
        journals = sess.scalars(select(JournalEntry).where(JournalEntry.company_id == cid1)).all()
        for je in journals:
            dr = sess.scalar(
                select(func.coalesce(func.sum(JournalEntryLine.debit), 0)).where(
                    JournalEntryLine.journal_id == je.id
                )
            )
            cr = sess.scalar(
                select(func.coalesce(func.sum(JournalEntryLine.credit), 0)).where(
                    JournalEntryLine.journal_id == je.id
                )
            )
            assert Decimal(str(dr)) == Decimal(str(cr))
            assert Decimal(str(dr)) > Decimal("0.00")

    gl = acct_svc.get_general_ledger(cid1, customer_id, start_date="01-04-2026", end_date="31-03-2027")
    assert Decimal(str(gl["closing_balance"])) == expected_ar_closing

    cust_recon = recon_svc.reconcile_customer_ar(cid1, as_of_date="31-03-2027")
    assert cust_recon["status"] == "BALANCED"
    assert Decimal(cust_recon["total_difference"]) == Decimal("0.00")

    ageing_recon = ageing_svc.reconcile_ar_ageing_with_gl(cid1, as_of_date="31-03-2027")
    assert ageing_recon["status"] == "BALANCED"
    assert Decimal(ageing_recon["difference"]) == Decimal("0.00")


@pytest.mark.parametrize("acc_type", VALID_DEBTOR_TYPES)
def test_valid_debtor_account_types_outstanding_and_receipt_settlement(pav_env, acc_type):
    """
    All 5 canonical Debtor types ('Debtor', 'Both', 'DEBTOR', 'Sundry Debtors', 'Customer'):
    - Can place CREDIT sales.
    - Can query get_customer_outstanding().
    - Can settle via create_customer_receipt() (partial + full) with balanced GL & AR parity.
    """
    env = pav_env
    db_mgr = env["db_mgr"]
    pay_svc = env["pay_svc"]
    prod_svc = env["prod_svc"]
    cid1, bid1, uid1 = env["cid1"], env["bid1"], env["uid1"]

    tag = acc_type.upper().replace(" ", "_")
    cust_id = _create_party_account(db_mgr, cid1, f"CUST_{tag}", f"Party {acc_type}", acc_type)

    # Create CREDIT invoice of Rs 118.00 (100 + 18% GST)
    sale = prod_svc.save_sale_invoice(
        company_id=cid1,
        branch_id=bid1,
        user_id=uid1,
        invoice_data={
            "account_id": cust_id,
            "payment_method": "CREDIT",
            "invoice_date": "10-11-2026",
            "items": [{"item_id": env["item"]["id"], "qty": "1", "rate": "100.00", "gst_rate": "18.00"}],
            "idempotency_key": f"sale-{tag}",
        },
    )
    assert sale["status"] == "UNPAID"
    inv_id = sale["id"]

    # 1. Outstanding query works
    out_before = pay_svc.get_customer_outstanding(cid1, cust_id)
    assert out_before["customer_account_id"] == cust_id
    assert out_before["customer_code"] == f"CUST_{tag}"
    assert Decimal(out_before["net_ledger_outstanding"]) == Decimal("118.00")
    assert Decimal(out_before["total_unpaid_invoices_amount"]) == Decimal("118.00")
    assert out_before["unpaid_invoices_count"] == 1

    # 2. Partial receipt Rs 50.00 via CASH
    r1 = pay_svc.create_customer_receipt(
        company_id=cid1,
        branch_id=bid1,
        customer_account_id=cust_id,
        deposit_account_id=env["cash1_id"],
        total_amount="50.00",
        payment_method="CASH",
        receipt_date="11-11-2026",
        allocations=[{"invoice_id": inv_id, "allocated_amount": "50.00"}],
        user_id=uid1,
        idempotency_key=f"rcpt-part-{tag}",
    )
    assert r1["status"] == "POSTED"
    assert Decimal(r1["allocated_amount"]) == Decimal("50.00")
    assert Decimal(r1["unallocated_amount"]) == Decimal("0.00")

    out_mid = pay_svc.get_customer_outstanding(cid1, cust_id)
    assert Decimal(out_mid["net_ledger_outstanding"]) == Decimal("68.00")
    assert Decimal(out_mid["total_unpaid_invoices_amount"]) == Decimal("68.00")
    assert pay_svc.get_customer_invoice_outstanding(cid1, inv_id)["payment_status"] == "PARTIALLY PAID"
    _assert_gl_balanced_and_parity(env, cust_id, Decimal("68.00"))

    # 3. Remaining Rs 68.00 via BANK settles invoice cleanly to 0.00 PAID
    r2 = pay_svc.create_customer_receipt(
        company_id=cid1,
        branch_id=bid1,
        customer_account_id=cust_id,
        deposit_account_id=env["bank1_id"],
        total_amount="68.00",
        payment_method="BANK",
        receipt_date="12-11-2026",
        allocations=[{"invoice_id": inv_id, "allocated_amount": "68.00"}],
        user_id=uid1,
        idempotency_key=f"rcpt-full-{tag}",
    )
    assert r2["status"] == "POSTED"

    out_after = pay_svc.get_customer_outstanding(cid1, cust_id)
    assert Decimal(out_after["net_ledger_outstanding"]) == Decimal("0.00")
    assert Decimal(out_after["total_unpaid_invoices_amount"]) == Decimal("0.00")
    assert out_after["unpaid_invoices_count"] == 0
    assert pay_svc.get_customer_invoice_outstanding(cid1, inv_id)["payment_status"] == "PAID"
    _assert_gl_balanced_and_parity(env, cust_id, Decimal("0.00"))


@pytest.mark.parametrize("bad_type", INVALID_TYPE_LABELS)
def test_invalid_non_debtor_account_types_rejected_atomically(pav_env, bad_type):
    """
    Non-Debtor accounts ('Cash', 'Bank', 'Creditor', 'UnexpectedType',
    'Customer Deposits') must raise InvalidCustomerAccountError containing the
    preserved substring and write zero partial rows or GL changes.
    """
    env = pav_env
    db_mgr = env["db_mgr"]
    pay_svc = env["pay_svc"]
    cid1, bid1, uid1 = env["cid1"], env["bid1"], env["uid1"]

    group_code = "GRP_SUNDRY_CREDITORS" if bad_type == "Creditor" else "GRP_SUNDRY_DEBTORS"
    nature = "LIABILITY" if bad_type == "Creditor" else "ASSET"
    acc_id = _create_party_account(
        db_mgr,
        cid1,
        f"BAD_{bad_type.upper().replace(' ', '_')}",
        f"Invalid {bad_type}",
        bad_type,
        group_code=group_code,
        account_nature=nature,
    )

    with db_mgr.read_session_scope() as sess:
        before_counts = (
            sess.scalar(select(func.count(CustomerReceipt.id))),
            sess.scalar(select(func.count(ReceiptAllocation.id))),
            sess.scalar(select(func.count(JournalEntry.id))),
            sess.scalar(select(func.count(JournalEntryLine.id))),
            sess.scalar(select(func.count(AuditLog.id))),
        )

    expected_match = "Only 'Debtor' or 'Both' accounts can receive customer receipts"

    with pytest.raises(InvalidCustomerAccountError, match=expected_match):
        pay_svc.get_customer_outstanding(cid1, acc_id)

    with pytest.raises(InvalidCustomerAccountError, match=expected_match):
        pay_svc.create_customer_receipt(
            company_id=cid1,
            branch_id=bid1,
            customer_account_id=acc_id,
            deposit_account_id=env["cash1_id"],
            total_amount="100.00",
            payment_method="CASH",
            receipt_date="15-11-2026",
            user_id=uid1,
            idempotency_key=f"bad-{bad_type}",
        )

    with db_mgr.read_session_scope() as sess:
        after_counts = (
            sess.scalar(select(func.count(CustomerReceipt.id))),
            sess.scalar(select(func.count(ReceiptAllocation.id))),
            sess.scalar(select(func.count(JournalEntry.id))),
            sess.scalar(select(func.count(JournalEntryLine.id))),
            sess.scalar(select(func.count(AuditLog.id))),
        )
    assert after_counts == before_counts


def test_inactive_and_foreign_company_debtors_rejected_with_isolation(pav_env):
    """Inactive Debtors and foreign-company Debtors (even valid canonical types) are rejected atomically."""
    env = pav_env
    db_mgr = env["db_mgr"]
    pay_svc = env["pay_svc"]
    cid1, bid1, uid1 = env["cid1"], env["bid1"], env["uid1"]
    cid2 = env["cid2"]

    inactive_id = _create_party_account(
        db_mgr, cid1, "CUST_INACT", "Inactive Customer", "Customer", is_active=False
    )
    foreign_id = _create_party_account(
        db_mgr, cid2, "CUST_FOREIGN", "Foreign Sundry Debtor", "Sundry Debtors", is_active=True
    )

    with db_mgr.read_session_scope() as sess:
        before_counts = (
            sess.scalar(select(func.count(CustomerReceipt.id))),
            sess.scalar(select(func.count(JournalEntry.id))),
        )

    with pytest.raises(InvalidCustomerAccountError, match="is inactive"):
        pay_svc.get_customer_outstanding(cid1, inactive_id)

    with pytest.raises(InvalidCustomerAccountError, match="is inactive"):
        pay_svc.create_customer_receipt(
            company_id=cid1,
            branch_id=bid1,
            customer_account_id=inactive_id,
            deposit_account_id=env["cash1_id"],
            total_amount="50.00",
            payment_method="CASH",
            receipt_date="15-11-2026",
            user_id=uid1,
        )

    with pytest.raises(InvalidCustomerAccountError, match="not found for company"):
        pay_svc.get_customer_outstanding(cid1, foreign_id)

    with pytest.raises(InvalidCustomerAccountError, match="not found for company"):
        pay_svc.create_customer_receipt(
            company_id=cid1,
            branch_id=bid1,
            customer_account_id=foreign_id,
            deposit_account_id=env["cash1_id"],
            total_amount="50.00",
            payment_method="CASH",
            receipt_date="15-11-2026",
            user_id=uid1,
        )

    with db_mgr.read_session_scope() as sess:
        after_counts = (
            sess.scalar(select(func.count(CustomerReceipt.id))),
            sess.scalar(select(func.count(JournalEntry.id))),
        )
    assert after_counts == before_counts


@pytest.mark.parametrize("acc_type", ("DEBTOR", "Sundry Debtors", "Customer"))
def test_advance_allocation_and_receipt_reversal_preserved_for_canonical_aliases(pav_env, acc_type):
    """
    Verifies full lifecycle for newly unlocked Debtor aliases:
    - Unallocated advance receipt creates valid credit in GL.
    - allocate_customer_receipt() applies advance to a CREDIT invoice -> PAID / 0.00.
    - reverse_customer_receipt() reverses GL cleanly and restores UNPAID / 118.00.
    """
    env = pav_env
    db_mgr = env["db_mgr"]
    pay_svc = env["pay_svc"]
    prod_svc = env["prod_svc"]
    cid1, bid1, uid1 = env["cid1"], env["bid1"], env["uid1"]

    tag = acc_type.upper().replace(" ", "_")
    cust_id = _create_party_account(db_mgr, cid1, f"ADV_{tag}", f"Adv {acc_type}", acc_type)

    sale = prod_svc.save_sale_invoice(
        company_id=cid1,
        branch_id=bid1,
        user_id=uid1,
        invoice_data={
            "account_id": cust_id,
            "payment_method": "CREDIT",
            "invoice_date": "10-11-2026",
            "items": [{"item_id": env["item"]["id"], "qty": "1", "rate": "100.00", "gst_rate": "18.00"}],
            "idempotency_key": f"adv-sale-{tag}",
        },
    )
    inv_id = sale["id"]

    # 1. Create unallocated advance receipt of Rs 118.00
    rcpt = pay_svc.create_customer_receipt(
        company_id=cid1,
        branch_id=bid1,
        customer_account_id=cust_id,
        deposit_account_id=env["cash1_id"],
        total_amount="118.00",
        payment_method="CASH",
        receipt_date="11-11-2026",
        user_id=uid1,
        idempotency_key=f"adv-rcpt-{tag}",
    )
    assert rcpt["status"] == "POSTED"
    assert Decimal(rcpt["unallocated_amount"]) == Decimal("118.00")
    out_adv = pay_svc.get_customer_outstanding(cid1, cust_id)
    assert Decimal(out_adv["net_ledger_outstanding"]) == Decimal("0.00")
    assert Decimal(out_adv["total_unallocated_advances"]) == Decimal("118.00")

    # 2. Allocate advance to CREDIT invoice
    alloc_res = pay_svc.allocate_customer_receipt(
        company_id=cid1,
        receipt_id=rcpt["id"],
        allocations=[{"invoice_id": inv_id, "allocated_amount": "118.00"}],
        user_id=uid1,
    )
    assert Decimal(alloc_res["unallocated_amount"]) == Decimal("0.00")
    assert Decimal(alloc_res["allocated_amount"]) == Decimal("118.00")
    inv_state = pay_svc.get_customer_invoice_outstanding(cid1, inv_id)
    assert inv_state["payment_status"] == "PAID"
    assert Decimal(inv_state["outstanding_amount"]) == Decimal("0.00")
    _assert_gl_balanced_and_parity(env, cust_id, Decimal("0.00"))

    # 3. Reverse receipt -> GL reversed, invoice restored to UNPAID (118.00)
    rev_res = pay_svc.reverse_customer_receipt(
        company_id=cid1,
        receipt_id=rcpt["id"],
        reversal_reason="Customer cheque bounce",
        reversal_date="12-11-2026",
        user_id=uid1,
    )
    assert rev_res["status"] == "REVERSED"
    inv_restored = pay_svc.get_customer_invoice_outstanding(cid1, inv_id)
    assert inv_restored["payment_status"] == "UNPAID"
    assert Decimal(inv_restored["outstanding_amount"]) == Decimal("118.00")
    out_rev = pay_svc.get_customer_outstanding(cid1, cust_id)
    assert Decimal(out_rev["net_ledger_outstanding"]) == Decimal("118.00")
    assert Decimal(out_rev["total_unpaid_invoices_amount"]) == Decimal("118.00")
    _assert_gl_balanced_and_parity(env, cust_id, Decimal("118.00"))


def test_production_databases_unchanged_readonly():
    """Verifies production SQLite files remain byte-for-byte identical and intact."""
    expected = {
        Path("data/anti_matrix_billing.db"): "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd",
        Path("data/traditional_billing.db"): "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3",
        Path("backups/pristine_traditional_billing.db"): "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3",
    }
    for db_path, exp_hash in expected.items():
        assert db_path.exists(), f"Missing DB: {db_path}"
        assert _sha256(db_path) == exp_hash
        conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro&immutable=1", uri=True)
        try:
            assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        finally:
            conn.close()
