"""
B2.4 Follow-Up Remediation Tests:
1. Task A: Walk-in CASH sales & returns vs named-customer CASH/BANK/CREDIT sales & returns
   (account_type-based classification in TraditionalARAgeingService.reconcile_ar_ageing_with_gl()
   & parity with TraditionalFinancialReconciliationService.reconcile_customer_ar()).
2. Task B: Strict read-only accounting report generation (0 INSERT/UPDATE/DELETE SQL under
   PRAGMA query_only=ON) across:
   - get_chart_of_accounts()
   - get_trial_balance()
   - get_profit_and_loss()
   - get_balance_sheet()
   - get_cash_book()
   - get_bank_book()
   Tested on: uninitialized company (pristine clone + bare ORM company), initialized company,
   company with posted transactions, and cross-company isolation.
"""

import hashlib
import shutil
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import and_, event, func, select, text

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Account,
    AccountGroup,
    AccountGroupMapping,
    Branch,
    Company,
)
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_ar_ageing_service import TraditionalARAgeingService
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_customer_service import TraditionalCustomerService
from services.traditional_financial_reconciliation_service import TraditionalFinancialReconciliationService
from services.traditional_inventory_service import TraditionalInventoryService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_product_service import TraditionalProductService


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture
def followup_env(tmp_path):
    """Creates an isolated migrated SQLite DB with two companies for Task A & B tests."""
    db_file = tmp_path / "b24_followup.db"
    db_url = f"sqlite:///{db_file}"

    cfg = Config(str(Path("traditional_alembic.ini").resolve()))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    db_mgr = TraditionalDatabaseManager(database_url=db_url)
    acct_svc = TraditionalAccountingService(db_manager=db_mgr)
    inv_svc = TraditionalInventoryService(db_manager=db_mgr)
    comp_svc = TraditionalCompanyService(db_manager=db_mgr)
    cust_svc = TraditionalCustomerService(db_manager=db_mgr)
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

    s1 = comp_svc.initial_setup({
        "name": "Followup Co 1",
        "code": "FU01",
        "finYear": "2026-2027",
        "taxNo": "33AABCU9603R1ZM",
        "state": "Tamilnadu",
        "adminUsername": "admin1",
        "adminPassword": "Password123!",
    })
    cid1, bid1, uid1 = s1["companyId"], s1["branchId"], s1["adminUserId"]

    cid2 = str(uuid.uuid4())
    bid2 = str(uuid.uuid4())
    with db_mgr.session_scope() as sess:
        sess.add(Company(id=cid2, name="Followup Co 2", code="FU02", fin_year="2026-2027", state="Karnataka", is_active=True))
        sess.add(Branch(id=bid2, company_id=cid2, code="BR01", name="Main", is_active=True))

    acct_svc.ensure_standard_accounts(cid1)
    acct_svc.ensure_standard_accounts(cid2)
    bank1_id = acct_svc.ensure_default_bank_account(cid1)
    with db_mgr.read_session_scope() as sess:
        cash1_id = sess.scalar(select(Account.id).where(and_(Account.company_id == cid1, Account.code == "CASH")))

    cust1 = cust_svc.save_customer(cid1, {"name": "Named Debtor One", "account_type": "Debtor", "state": "Tamilnadu"})
    cust2 = cust_svc.save_customer(cid2, {"name": "Co2 Debtor", "account_type": "Debtor", "state": "Karnataka"})
    item1 = prod_svc.save_product(cid1, uid1, {"name": "Valve Kit", "sku": "VK-01", "selling_price": "100.00"})
    inv_svc.record_stock_inward(cid1, bid1, item1["id"], Decimal("100.000"), Decimal("60.00"), "OPENING", "op-1", user_id=uid1)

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
        "cust1": cust1,
        "cust2": cust2,
        "item1": item1,
        "cash1_id": cash1_id,
        "bank1_id": bank1_id,
    }


def _assert_ar_parity(env, cid, expected_gl, expected_unapp, as_of_date=None):
    age = env["ageing_svc"].reconcile_ar_ageing_with_gl(cid, as_of_date=as_of_date)
    rec = env["recon_svc"].reconcile_customer_ar(cid, as_of_date=as_of_date)

    assert age["status"] == "BALANCED" and age["is_balanced"] is True
    assert Decimal(age["discrepancy"]) == Decimal("0.00")
    assert Decimal(age["gl_receivable_total"]) == expected_gl
    assert Decimal(age["subledger_net_receivable"]) == expected_gl
    assert Decimal(age["total_unapplied_return_credits"]) == expected_unapp

    assert rec["status"] == "BALANCED" and rec["mismatched_count"] == 0
    assert Decimal(rec["total_difference"]) == Decimal("0.00")
    assert Decimal(rec["total_gl_control_balance"]) == expected_gl
    assert Decimal(rec["total_subledger_balance"]) == expected_gl
    assert Decimal(rec["total_unapplied_return_credits"]) == expected_unapp
    return age, rec


# ==============================================================================
# Task A — Walk-in CASH Return Classification & Debtor AR Regression
# ==============================================================================

def test_task_a_walkin_cash_named_cash_bank_credit_returns_and_multiple_partial_applications(followup_env):
    """
    Verifies account_type-based Debtor filtering in reconcile_ar_ageing_with_gl() & reconcile_customer_ar():
    1. Walk-in CASH sale & return (account_id == CASH ledger, account_type='Cash') -> excluded from Debtor AR.
    2. Named-customer CASH sale & return (account_type='Debtor') -> included in Debtor unapplied credit.
    3. Named-customer BANK sale & multiple returns -> unapplied credit tracked without double-counting.
    4. CREDIT customer sale & partial credit return + partial application + refund + cutoffs.
    """
    env = followup_env
    prod, pay, acct = env["prod_svc"], env["pay_svc"], env["acct_svc"]
    cid, bid, uid = env["cid1"], env["bid1"], env["uid1"]
    cust_id = env["cust1"]["id"]

    # 1. Walk-in CASH sale: 2 * 100 + 18% = 236.00 (account_id resolved to CASH account_type='Cash')
    walkin_inv = prod.save_sale_invoice(
        cid, uid,
        {
            "party_name": "Walk-in Counter Buyer",
            "payment_method": "CASH",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-10",
            "items": [{"item_id": env["item1"]["id"], "qty": "2", "price": "100.00"}],
        },
        branch_id=bid,
    )
    assert walkin_inv["account_id"] == env["cash1_id"]
    w_line_id = prod.get_sale_invoice(cid, walkin_inv["id"])["items"][0]["id"]

    # Walk-in return of 1 unit = 118.00 -> credits CASH GL, NOT Customer AR GL
    cash_gl_before = Decimal(acct.get_general_ledger(cid, env["cash1_id"])["closing_balance"])
    prod.create_sales_return(
        cid, uid,
        {
            "original_invoice_id": walkin_inv["id"],
            "reason": "Walk-in counter return",
            "return_date": "2026-05-11",
            "items": [{"invoice_line_id": w_line_id, "quantity": "1"}],
        },
        branch_id=bid,
    )
    cash_gl_after = Decimal(acct.get_general_ledger(cid, env["cash1_id"])["closing_balance"])
    assert cash_gl_before - cash_gl_after == Decimal("118.00")

    # Both reconcilers must report 0.00 Debtor AR and 0.00 Debtor unapplied credits
    _assert_ar_parity(env, cid, Decimal("0.00"), Decimal("0.00"))

    # 2. Named-customer CASH sale (2 * 100 + 18% = 236.00) -> return 1 unit (118.00) -> Debtor AR = -118.00
    named_cash_inv = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": env["cust1"]["name"],
            "payment_method": "CASH",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-12",
            "items": [{"item_id": env["item1"]["id"], "qty": "2", "price": "100.00"}],
        },
        branch_id=bid,
    )
    nc_line_id = prod.get_sale_invoice(cid, named_cash_inv["id"])["items"][0]["id"]
    ret_named_cash = prod.create_sales_return(
        cid, uid,
        {
            "original_invoice_id": named_cash_inv["id"],
            "reason": "Named CASH return",
            "return_date": "2026-05-12",
            "items": [{"invoice_line_id": nc_line_id, "quantity": "1"}],
        },
        branch_id=bid,
    )
    _assert_ar_parity(env, cid, Decimal("-118.00"), Decimal("118.00"))

    # 3. Existing BANK sale (4 * 100 + 18% = 472.00) -> two separate returns (118.00 + 118.00)
    bank_inv = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": env["cust1"]["name"],
            "payment_method": "BANK",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-13",
            "items": [{"item_id": env["item1"]["id"], "qty": "4", "price": "100.00"}],
        },
        branch_id=bid,
    )
    b_line_id = prod.get_sale_invoice(cid, bank_inv["id"])["items"][0]["id"]
    ret_bank1 = prod.create_sales_return(
        cid, uid,
        {
            "original_invoice_id": bank_inv["id"],
            "reason": "BANK return #1",
            "return_date": "2026-05-13",
            "items": [{"invoice_line_id": b_line_id, "quantity": "1"}],
        },
        branch_id=bid,
    )
    ret_bank2 = prod.create_sales_return(
        cid, uid,
        {
            "original_invoice_id": bank_inv["id"],
            "reason": "BANK return #2",
            "return_date": "2026-05-14",
            "items": [{"invoice_line_id": b_line_id, "quantity": "1"}],
        },
        branch_id=bid,
    )
    # Debtor credits: 118.00 (named cash) + 118.00 + 118.00 = 354.00; walk-in 118.00 stays excluded!
    _assert_ar_parity(env, cid, Decimal("-354.00"), Decimal("354.00"))

    # 4. CREDIT sale (5 * 100 + 18% = 590.00) -> return 1 unit (118.00 auto-absorbed -> 472.00 unpaid)
    cred_inv = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": env["cust1"]["name"],
            "payment_method": "CREDIT",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-15",
            "items": [{"item_id": env["item1"]["id"], "qty": "5", "price": "100.00"}],
        },
        branch_id=bid,
    )
    c_line_id = prod.get_sale_invoice(cid, cred_inv["id"])["items"][0]["id"]
    ret_cred = prod.create_sales_return(
        cid, uid,
        {
            "original_invoice_id": cred_inv["id"],
            "reason": "Credit sale short supply",
            "return_date": "2026-05-15",
            "items": [{"invoice_line_id": c_line_id, "quantity": "1"}],
        },
        branch_id=bid,
    )
    assert pay.get_sales_return_credit_status(cid, ret_cred["id"])["status"] == "AUTO_ABSORBED"
    # GL = -354 + 590 - 118 = +118.00; unpaid = 472.00; unapp = 354.00
    _assert_ar_parity(env, cid, Decimal("118.00"), Decimal("354.00"))

    # Partial applications across returns + cash refund + historical cutoff + reversals
    pay.apply_credit_to_invoice(cid, ret_named_cash["id"], cred_inv["id"], Decimal("100.00"), "2026-05-16", user_id=uid)
    alloc_b = pay.apply_credit_to_invoice(cid, ret_bank1["id"], cred_inv["id"], Decimal("72.00"), "2026-05-16", user_id=uid)
    rf_b2 = pay.create_customer_refund(cid, ret_bank2["id"], "2026-05-17", Decimal("118.00"), "CASH", env["cash1_id"], user_id=uid)
    # Remaining unapplied: ret_named_cash=18.00, ret_bank1=46.00, ret_bank2=0.00 => 64.00; unpaid cred_inv = 300.00; GL = 236.00
    _assert_ar_parity(env, cid, Decimal("236.00"), Decimal("64.00"))

    # Date cutoff on 2026-05-12 sees only named cash return (-118.00, still excluding walk-in return!)
    _assert_ar_parity(env, cid, Decimal("-118.00"), Decimal("118.00"), as_of_date="2026-05-12")

    # Reverse credit allocation & refund
    pay.reverse_credit_allocation(cid, alloc_b["id"], "Reallocate later", user_id=uid)
    pay.reverse_customer_refund(cid, rf_b2["id"], "Refund returned", "2026-05-18", user_id=uid)
    # Unapplied restores: 18 + 118 + 118 = 254.00; unpaid cred_inv = 372.00; GL = 118.00
    _assert_ar_parity(env, cid, Decimal("118.00"), Decimal("254.00"))

    # Cross-company isolation: Co 2 remains 0.00 / BALANCED
    _assert_ar_parity(env, env["cid2"], Decimal("0.00"), Decimal("0.00"))


# ==============================================================================
# Task B — Strictly Read-Only Accounting Reports (Zero DB Writes + PRAGMA query_only)
# ==============================================================================

def _instrument_write_attempts(db_mgr: TraditionalDatabaseManager):
    writes = []

    @event.listens_for(db_mgr.read_engine, "before_cursor_execute")
    @event.listens_for(db_mgr.write_engine, "before_cursor_execute")
    def _listener(conn, cursor, statement, parameters, context, executemany):
        sql = statement.lstrip().upper()
        if sql.startswith(("INSERT", "UPDATE", "DELETE")):
            writes.append(sql[:100])

    return writes


def test_task_b_six_accounting_reports_readonly_uninitialized_bare_and_pristine_clone(tmp_path):
    """
    Verifies all 6 accounting reports execute under PRAGMA query_only=ON with ZERO INSERT/UPDATE/DELETE
    attempts on:
    1) Upgraded clone of pristine_traditional_billing.db (has CASH, SALES, 1 customer; 0 account_groups)
    2) Fresh bare ORM Company (0 accounts, 0 account_groups, 0 mappings)
    """
    src_db = Path("backups/pristine_traditional_billing.db")
    if not src_db.exists():
        pytest.skip("pristine_traditional_billing.db not available")

    clone_db = tmp_path / "uninit_reports_clone.db"
    shutil.copy2(src_db, clone_db)
    db_url = f"sqlite:///{clone_db}"

    cfg = Config(str(Path("traditional_alembic.ini").resolve()))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    db_mgr = TraditionalDatabaseManager(database_url=db_url)
    acct_svc = TraditionalAccountingService(db_manager=db_mgr)
    write_attempts = _instrument_write_attempts(db_mgr)

    bare_cid = str(uuid.uuid4())
    with db_mgr.session_scope() as sess:
        existing_cid = sess.scalar(select(Company.id))
        sess.add(Company(id=bare_cid, name="Bare Uninit Co", code="BARE", fin_year="2026-2027", state="Tamilnadu", is_active=True))

    write_attempts.clear()

    # Confirm DB read engine enforces query_only=ON and target companies are uninitialized
    with db_mgr.read_session_scope() as sess:
        qo = sess.execute(text("PRAGMA query_only")).scalar()
        assert qo == 1
        assert sess.scalar(select(func.count(AccountGroup.id)).where(AccountGroup.company_id == existing_cid)) == 0
        assert sess.scalar(select(func.count(AccountGroupMapping.id)).where(AccountGroupMapping.company_id == existing_cid)) == 0
        assert sess.scalar(select(func.count(Account.id)).where(Account.company_id == bare_cid)) == 0

    for target_cid, expect_cash_present in ((existing_cid, True), (bare_cid, False)):
        coa = acct_svc.get_chart_of_accounts(target_cid)
        tb = acct_svc.get_trial_balance(target_cid)
        pnl = acct_svc.get_profit_and_loss(target_cid)
        bs = acct_svc.get_balance_sheet(target_cid)
        cb = acct_svc.get_cash_book(target_cid)
        bb = acct_svc.get_bank_book(target_cid)

        assert write_attempts == []
        assert tb["is_balanced"] is True and tb["total_debit"] == "0.00" and tb["total_credit"] == "0.00"
        assert pnl["net_profit"] == "0.00" and pnl["total_income"] == "0.00" and pnl["total_expense"] == "0.00"
        assert bs["is_balanced"] is True and bs["total_assets"] == "0.00" and bs["total_liabilities_and_equity"] == "0.00"
        assert cb["closing_balance"] == "0.00" and cb["entries"] == []
        assert bb["closing_balance"] == "0.00" and bb["entries"] == []

        if expect_cash_present:
            codes = {a["code"]: a["nature"] for a in coa}
            assert codes["CASH"] == "ASSET"
            assert codes["SALES"] == "INCOME"
            assert cb["account_code"] == "CASH"
        else:
            assert coa == []
            assert cb["account_code"] == "CASH" and bb["account_code"] == "BANK"

    # Confirm zero silent AccountGroup / Account rows were created
    with db_mgr.read_session_scope() as sess:
        assert sess.scalar(select(func.count(AccountGroup.id)).where(AccountGroup.company_id.in_([existing_cid, bare_cid]))) == 0
        assert sess.scalar(select(func.count(Account.id)).where(Account.company_id == bare_cid)) == 0
        assert sess.scalar(select(func.count(Account.id)).where(Account.company_id == existing_cid)) == 3


def test_task_b_six_reports_initialized_with_transactions_and_cross_company_isolation(followup_env):
    """
    Verifies all 6 read-only reports execute with ZERO write SQL attempts and preserve exact
    balances & multi-tenant isolation for an initialized company with posted sales, BANK receipts,
    and returns while keeping Company 2 completely isolated.
    """
    env = followup_env
    acct, prod, pay = env["acct_svc"], env["prod_svc"], env["pay_svc"]
    cid1, bid1, uid1, cid2 = env["cid1"], env["bid1"], env["uid1"], env["cid2"]
    cust1_id = env["cust1"]["id"]

    # Post CASH immediate sale (200 + 36 GST = 236.00) and CREDIT sale (300 + 54 GST = 354.00) + BANK receipt (154.00)
    prod.save_sale_invoice(
        cid1, uid1,
        {
            "party_name": "Walk-in Cash",
            "payment_method": "CASH",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-10",
            "items": [{"item_id": env["item1"]["id"], "qty": "2", "price": "100.00"}],
        },
        branch_id=bid1,
    )
    cred_inv = prod.save_sale_invoice(
        cid1, uid1,
        {
            "account_id": cust1_id,
            "party_name": env["cust1"]["name"],
            "payment_method": "CREDIT",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-11",
            "items": [{"item_id": env["item1"]["id"], "qty": "3", "price": "100.00"}],
        },
        branch_id=bid1,
    )
    pay.create_customer_receipt(
        company_id=cid1,
        customer_account_id=cust1_id,
        deposit_account_id=env["bank1_id"],
        total_amount=Decimal("154.00"),
        payment_method="BANK",
        branch_id=bid1,
        receipt_date="2026-05-12",
        allocations=[{"invoice_id": cred_inv["id"], "allocated_amount": Decimal("154.00")}],
        user_id=uid1,
    )

    write_attempts = _instrument_write_attempts(env["db_mgr"])
    write_attempts.clear()

    # Company 1 (with transactions)
    coa1 = acct.get_chart_of_accounts(cid1)
    tb1 = acct.get_trial_balance(cid1)
    pnl1 = acct.get_profit_and_loss(cid1)
    bs1 = acct.get_balance_sheet(cid1)
    cb1 = acct.get_cash_book(cid1)
    bb1 = acct.get_bank_book(cid1, account_id=env["bank1_id"])

    assert write_attempts == []
    assert len(coa1) >= 13
    assert tb1["is_balanced"] is True and Decimal(tb1["total_debit"]) == Decimal("590.00")
    assert Decimal(pnl1["total_income"]) == Decimal("500.00") and Decimal(pnl1["net_profit"]) == Decimal("500.00")
    assert bs1["is_balanced"] is True and Decimal(bs1["total_assets"]) == Decimal("590.00")
    assert Decimal(cb1["closing_balance"]) == Decimal("236.00") and cb1["closing_balance_type"] == "Dr"
    assert Decimal(bb1["closing_balance"]) == Decimal("154.00") and bb1["closing_balance_type"] == "Dr"

    # Company 2 (initialized, zero transactions) stays isolated at 0.00 with zero write SQL
    coa2 = acct.get_chart_of_accounts(cid2)
    tb2 = acct.get_trial_balance(cid2)
    pnl2 = acct.get_profit_and_loss(cid2)
    bs2 = acct.get_balance_sheet(cid2)
    cb2 = acct.get_cash_book(cid2)
    bb2 = acct.get_bank_book(cid2)

    assert write_attempts == []
    assert len(coa2) >= 13
    assert tb2["total_debit"] == "0.00" and tb2["total_credit"] == "0.00" and tb2["is_balanced"] is True
    assert pnl2["net_profit"] == "0.00"
    assert bs2["total_assets"] == "0.00" and bs2["is_balanced"] is True
    assert cb2["closing_balance"] == "0.00"
    assert bb2["closing_balance"] == "0.00"


def test_followup_production_databases_remain_untouched():
    """Verifies production SQLite DBs remain byte-for-byte unchanged."""
    assert _sha256(Path("data/anti_matrix_billing.db")) == "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
    assert _sha256(Path("data/traditional_billing.db")) == "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
