"""
B2.4 Follow-Up Verification Suite — Unapplied Sales Return Credit Reconciliation Parity
and Strict Read-Only Execution on Uninitialized Companies.

Verifies on isolated disposable SQLite databases only:
1. Settled BANK sale -> Sales Return (unapplied credit) -> Customer AR Cr GL matches both
   reconcile_ar_ageing_with_gl() and reconcile_customer_ar() with 0.00 discrepancy.
2. Partially applied return credit -> exact parity across both services (no double-counting).
3. Fully applied return credit -> exact parity across both services.
4. Partial and full refunded return credit (+ refund/application reversal) -> exact parity.
5. Multiple returns against one invoice (both settled BANK and partially-paid CREDIT) ->
   exact chronological absorption without double-counting in subledger vs GL.
6. Combined open CREDIT invoice + unallocated advance receipt + unapplied return credit + as_of_date.
7. Strict read-only reconciliation (`reconcile_ar_ageing_with_gl`, `get_receivables_report`,
   `get_payables_report`, `reconcile_customer_ar`) succeeds without write attempts on a freshly
   migrated company before `ensure_standard_account_groups` / `ensure_standard_accounts` has run.
8. Cross-company isolation and read-only DB SHA-256 invariance.
"""

import hashlib
import shutil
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
    Branch,
    Company,
    User,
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
def b24_parity_env(tmp_path):
    """Creates an isolated migrated SQLite database with two companies for B2.4 parity tests."""
    db_file = tmp_path / "b24_parity.db"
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
        "name": "B24 Parity Co 1",
        "code": "B24C1",
        "finYear": "2026-2027",
        "taxNo": "33AABCU9603R1ZM",
        "state": "Tamilnadu",
        "adminUsername": "admin1",
        "adminPassword": "Password123!",
    })
    cid1, bid1, uid1 = s1["companyId"], s1["branchId"], s1["adminUserId"]

    cid2 = str(uuid.uuid4())
    bid2 = str(uuid.uuid4())
    uid2 = None
    with db_mgr.session_scope() as sess:
        sess.add(Company(
            id=cid2,
            name="B24 Parity Co 2",
            code="B24C2",
            fin_year="2026-2027",
            state="Karnataka",
            is_active=True,
        ))
        sess.add(Branch(id=bid2, company_id=cid2, code="BR01", name="Main", is_active=True))

    acct_svc.ensure_standard_accounts(cid1)
    acct_svc.ensure_standard_accounts(cid2)
    bank1_id = acct_svc.ensure_default_bank_account(cid1)
    with db_mgr.read_session_scope() as sess:
        cash1_id = sess.scalar(select(Account.id).where(and_(Account.company_id == cid1, Account.code == "CASH")))

    cust1 = cust_svc.save_customer(cid1, {"name": "Alpha Retail", "account_type": "Debtor", "state": "Tamilnadu"})
    cust2 = cust_svc.save_customer(cid2, {"name": "Beta Retail", "account_type": "Debtor", "state": "Karnataka"})
    item1 = prod_svc.save_product(cid1, uid1, {"name": "Sensor Module", "sku": "SM-01", "selling_price": "150.00"})
    item2 = prod_svc.save_product(cid1, uid1, {"name": "Relay Switch", "sku": "RS-02", "selling_price": "200.00"})
    inv_svc.record_stock_inward(cid1, bid1, item1["id"], Decimal("100.000"), Decimal("90.00"), "OPENING", "op-1", user_id=uid1)
    inv_svc.record_stock_inward(cid1, bid1, item2["id"], Decimal("100.000"), Decimal("120.00"), "OPENING", "op-2", user_id=uid1)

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
        "uid2": uid2,
        "cust1": cust1,
        "cust2": cust2,
        "item1": item1,
        "item2": item2,
        "cash1_id": cash1_id,
        "bank1_id": bank1_id,
    }


def _assert_both_reconcile_exact(env, cid, expected_gl_net, expected_unapplied, customer_id=None, as_of_date=None):
    age = env["ageing_svc"].reconcile_ar_ageing_with_gl(cid, as_of_date=as_of_date)
    rec = env["recon_svc"].reconcile_customer_ar(cid, customer_account_id=customer_id, as_of_date=as_of_date)

    assert age["status"] == "BALANCED"
    assert age["is_balanced"] is True
    assert Decimal(age["discrepancy"]) == Decimal("0.00")
    assert Decimal(age["gl_receivable_total"]) == expected_gl_net
    assert Decimal(age["subledger_net_receivable"]) == expected_gl_net
    assert Decimal(age["total_unapplied_return_credits"]) == expected_unapplied

    assert rec["status"] == "BALANCED"
    assert rec["mismatched_count"] == 0
    assert Decimal(rec["total_difference"]) == Decimal("0.00")
    assert Decimal(rec["total_gl_control_balance"]) == expected_gl_net
    assert Decimal(rec["total_subledger_balance"]) == expected_gl_net
    assert Decimal(rec["total_unapplied_return_credits"]) == expected_unapplied
    return age, rec


def test_unapplied_partial_full_and_refunded_return_credit_lifecycle(b24_parity_env):
    """
    Tests exact parity across reconcile_ar_ageing_with_gl() and reconcile_customer_ar() through:
    1. Settled BANK sale -> Sales Return of Rs.354 (unapplied credit)
    2. Partial credit application of Rs.154 to open CREDIT invoice (Rs.200 unapplied remaining)
    3. Full credit application of Rs.200 to a second CREDIT invoice (Rs.0 unapplied remaining)
    4. Application reversal -> partial refund Rs.120 -> full refund Rs.80 -> refund reversal
    """
    env = b24_parity_env
    prod, pay, acct = env["prod_svc"], env["pay_svc"], env["acct_svc"]
    cid, bid, uid = env["cid1"], env["bid1"], env["uid1"]
    cust_id = env["cust1"]["id"]

    # 1. Immediate BANK sale: 4 * 150 + 18% GST = 708.00 (Bank GL debited, Customer AR GL = 0.00)
    bank_inv = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": env["cust1"]["name"],
            "payment_method": "BANK",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-10",
            "items": [{"item_id": env["item1"]["id"], "qty": "4", "price": "150.00"}],
        },
        branch_id=bid,
    )
    bank_line_id = prod.get_sale_invoice(cid, bank_inv["id"])["items"][0]["id"]
    _assert_both_reconcile_exact(env, cid, Decimal("0.00"), Decimal("0.00"))

    # 2. Sales return of 2 units = Rs.354.00 -> Customer AR GL = -354.00 (354.00 Cr), unapplied credit = 354.00
    ret = prod.create_sales_return(
        cid, uid,
        {
            "original_invoice_id": bank_inv["id"],
            "reason": "Damaged on delivery",
            "return_date": "2026-05-12",
            "items": [{"invoice_line_id": bank_line_id, "quantity": "2"}],
        },
        branch_id=bid,
    )
    assert Decimal(ret["grand_total"]) == Decimal("354.00")
    gl_mid1 = acct.get_general_ledger(cid, cust_id)
    assert gl_mid1["closing_balance_type"] == "Cr" and Decimal(gl_mid1["closing_balance"]) == Decimal("354.00")
    _, rec_unapplied = _assert_both_reconcile_exact(env, cid, Decimal("-354.00"), Decimal("354.00"), cust_id)
    assert rec_unapplied["customers"][0]["unapplied_returns_count"] == 1
    assert Decimal(rec_unapplied["customers"][0]["subledger_unapplied_return_credits"]) == Decimal("354.00")

    # 3. Open CREDIT invoice: 2 * 150 + 18% GST = 354.00 -> GL = 0.00
    cred_inv1 = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": env["cust1"]["name"],
            "payment_method": "CREDIT",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-13",
            "items": [{"item_id": env["item1"]["id"], "qty": "2", "price": "150.00"}],
        },
        branch_id=bid,
    )
    # Apply partial credit Rs.154.00 -> cred_inv1 outstanding = 200.00, unapplied credit = 200.00, net GL = 0.00
    alloc1 = pay.apply_credit_to_invoice(cid, ret["id"], cred_inv1["id"], Decimal("154.00"), "2026-05-13", user_id=uid)
    assert Decimal(pay.get_sales_return_credit_status(cid, ret["id"])["available_credit"]) == Decimal("200.00")
    _assert_both_reconcile_exact(env, cid, Decimal("0.00"), Decimal("200.00"), cust_id)

    # 4. Open second CREDIT invoice: 2 * 200 + 18% GST = 472.00 -> apply remaining Rs.200.00 (FULLY_APPLIED)
    cred_inv2 = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": env["cust1"]["name"],
            "payment_method": "CREDIT",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-14",
            "items": [{"item_id": env["item2"]["id"], "qty": "2", "price": "200.00"}],
        },
        branch_id=bid,
    )
    alloc2 = pay.apply_credit_to_invoice(cid, ret["id"], cred_inv2["id"], Decimal("200.00"), "2026-05-14", user_id=uid)
    c_stat_full = pay.get_sales_return_credit_status(cid, ret["id"])
    assert c_stat_full["status"] == "FULLY_APPLIED"
    assert Decimal(c_stat_full["available_credit"]) == Decimal("0.00")
    # Subledger open invoices = 200.00 + 272.00 = 472.00; GL = -354 + 354 + 472 = 472.00
    _assert_both_reconcile_exact(env, cid, Decimal("472.00"), Decimal("0.00"), cust_id)

    # 5. Reverse second credit allocation -> unapplied credit restores to 200.00; settle via partial + final refund
    pay.reverse_credit_allocation(cid, alloc2["id"], "Customer wants cash refund instead", user_id=uid)
    assert Decimal(pay.get_sales_return_credit_status(cid, ret["id"])["available_credit"]) == Decimal("200.00")
    # GL still 472.00, open invoices = 200.00 + 472.00 = 672.00, unapplied credit = 200.00 -> net 472.00
    _assert_both_reconcile_exact(env, cid, Decimal("472.00"), Decimal("200.00"), cust_id)

    # Historical as_of_date check: on 2026-05-12 only ret exists (GL = -354.00, unapplied = 354.00)
    _assert_both_reconcile_exact(env, cid, Decimal("-354.00"), Decimal("354.00"), cust_id, as_of_date="2026-05-12")

    # Partial refund Rs.120.00 -> GL moves to 592.00, available credit = 80.00, invoices = 672.00 -> net 592.00
    rf1 = pay.create_customer_refund(cid, ret["id"], "2026-05-16", Decimal("120.00"), "CASH", env["cash1_id"], user_id=uid)
    assert Decimal(pay.get_sales_return_credit_status(cid, ret["id"])["available_credit"]) == Decimal("80.00")
    _assert_both_reconcile_exact(env, cid, Decimal("592.00"), Decimal("80.00"), cust_id)

    # Final refund Rs.80.00 via BANK -> available credit = 0.00, GL = 672.00
    pay.create_customer_refund(cid, ret["id"], "2026-05-17", Decimal("80.00"), "BANK", env["bank1_id"], user_id=uid)
    assert Decimal(pay.get_sales_return_credit_status(cid, ret["id"])["available_credit"]) == Decimal("0.00")
    _assert_both_reconcile_exact(env, cid, Decimal("672.00"), Decimal("0.00"), cust_id)

    # Reverse partial cash refund rf1 -> GL drops by 120.00 to 552.00, available credit restores to 120.00
    pay.reverse_customer_refund(cid, rf1["id"], "Incorrect cash tender", "2026-05-18", user_id=uid)
    assert Decimal(pay.get_sales_return_credit_status(cid, ret["id"])["available_credit"]) == Decimal("120.00")
    _assert_both_reconcile_exact(env, cid, Decimal("552.00"), Decimal("120.00"), cust_id)

    # Cross-company isolation: Company 2 stays unaffected (0.00 / BALANCED)
    _assert_both_reconcile_exact(env, env["cid2"], Decimal("0.00"), Decimal("0.00"))


def test_multiple_returns_against_settled_and_partial_credit_invoices_no_double_count(b24_parity_env):
    """
    Verifies multiple returns against the same invoice never double-count auto-absorbed credits
    vs unapplied credits:
    A) Two returns (118 + 236) against one settled BANK invoice (708) -> total 354 unapplied credit.
    B) Partially paid CREDIT invoice (1180 billed, 826 received -> 354 unpaid capacity) with two
       returns (236 + 236 = 472 total) -> 354 auto-absorbed against invoice + 118 excess unapplied credit.
    C) Unallocated customer advance (100) coexisting with unapplied return credits.
    """
    env = b24_parity_env
    prod, pay = env["prod_svc"], env["pay_svc"]
    cid, bid, uid = env["cid1"], env["bid1"], env["uid1"]
    cust_id = env["cust1"]["id"]

    # A) Settled BANK invoice: 4 * 150 + 18% = 708.00
    bank_inv = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": env["cust1"]["name"],
            "payment_method": "BANK",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-10",
            "items": [{"item_id": env["item1"]["id"], "qty": "4", "price": "150.00"}],
        },
        branch_id=bid,
    )
    bank_line_id = prod.get_sale_invoice(cid, bank_inv["id"])["items"][0]["id"]

    # Two returns of 1 unit (177.00) + 1 unit (177.00) = 354.00 unapplied
    prod.create_sales_return(
        cid, uid,
        {
            "original_invoice_id": bank_inv["id"],
            "reason": "Partial return #1",
            "return_date": "2026-05-11",
            "items": [{"invoice_line_id": bank_line_id, "quantity": "1"}],
        },
        branch_id=bid,
    )
    prod.create_sales_return(
        cid, uid,
        {
            "original_invoice_id": bank_inv["id"],
            "reason": "Partial return #2",
            "return_date": "2026-05-12",
            "items": [{"invoice_line_id": bank_line_id, "quantity": "1"}],
        },
        branch_id=bid,
    )
    _assert_both_reconcile_exact(env, cid, Decimal("-354.00"), Decimal("354.00"), cust_id)

    # B) CREDIT invoice: 5 * 200 + 18% = 1180.00, receipt of 826.00 -> 354.00 unpaid capacity
    cred_inv = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": env["cust1"]["name"],
            "payment_method": "CREDIT",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-13",
            "items": [{"item_id": env["item2"]["id"], "qty": "5", "price": "200.00"}],
        },
        branch_id=bid,
    )
    cred_line_id = prod.get_sale_invoice(cid, cred_inv["id"])["items"][0]["id"]
    pay.create_customer_receipt(
        company_id=cid,
        customer_account_id=cust_id,
        deposit_account_id=env["cash1_id"],
        total_amount=Decimal("826.00"),
        payment_method="CASH",
        branch_id=bid,
        receipt_date="2026-05-13",
        allocations=[{"invoice_id": cred_inv["id"], "allocated_amount": Decimal("826.00")}],
        user_id=uid,
    )
    # Two returns of 1 unit (236.00) + 1 unit (236.00) = 472.00 on cred_inv:
    # Return A (236.00) is fully AUTO_ABSORBED into remaining 354.00 unpaid capacity (leaving 118.00).
    # Return B (236.00) absorbs remaining 118.00 and leaves 118.00 unapplied credit.
    ret_c1 = prod.create_sales_return(
        cid, uid,
        {
            "original_invoice_id": cred_inv["id"],
            "reason": "Credit return #1",
            "return_date": "2026-05-14",
            "items": [{"invoice_line_id": cred_line_id, "quantity": "1"}],
        },
        branch_id=bid,
    )
    ret_c2 = prod.create_sales_return(
        cid, uid,
        {
            "original_invoice_id": cred_inv["id"],
            "reason": "Credit return #2",
            "return_date": "2026-05-15",
            "items": [{"invoice_line_id": cred_line_id, "quantity": "1"}],
        },
        branch_id=bid,
    )
    assert pay.get_sales_return_credit_status(cid, ret_c1["id"])["status"] == "AUTO_ABSORBED"
    assert Decimal(pay.get_sales_return_credit_status(cid, ret_c2["id"])["available_credit"]) == Decimal("118.00")

    # Expected totals:
    # GL AR = -354.00 + 1180.00 - 826.00 - 236.00 - 236.00 = -472.00
    # Unapplied return credits = 354.00 (BANK returns) + 0.00 (ret_c1) + 118.00 (ret_c2) = 472.00
    _assert_both_reconcile_exact(env, cid, Decimal("-472.00"), Decimal("472.00"), cust_id)

    # C) Add unallocated customer advance receipt Rs.100.00 -> GL = -572.00, invoices=0, advances=100, credits=472
    pay.create_customer_receipt(
        company_id=cid,
        customer_account_id=cust_id,
        deposit_account_id=env["bank1_id"],
        total_amount=Decimal("100.00"),
        payment_method="BANK",
        branch_id=bid,
        receipt_date="2026-05-16",
        allocations=[],
        user_id=uid,
    )
    age_adv, rec_adv = _assert_both_reconcile_exact(env, cid, Decimal("-572.00"), Decimal("472.00"), cust_id)
    assert Decimal(age_adv["total_unallocated_advances"]) == Decimal("100.00")
    assert Decimal(rec_adv["customers"][0]["subledger_unallocated_advances"]) == Decimal("100.00")


def test_readonly_reconciliation_without_account_groups_initialized(tmp_path):
    """
    Verifies reconcile_ar_ageing_with_gl(), get_receivables_report(), get_payables_report(),
    and reconcile_customer_ar() execute strictly read-only on a freshly migrated company
    (including an upgraded clone of pristine_traditional_billing.db) BEFORE account_groups exist,
    without raising sqlite3.OperationalError: attempt to write a readonly database.
    """
    src_db = Path("backups/pristine_traditional_billing.db")
    if not src_db.exists():
        pytest.skip("pristine_traditional_billing.db not available")

    clone_db = tmp_path / "pristine_uninit.db"
    shutil.copy2(src_db, clone_db)
    db_url = f"sqlite:///{clone_db}"

    cfg = Config(str(Path("traditional_alembic.ini").resolve()))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    db_mgr = TraditionalDatabaseManager(database_url=db_url)
    acct_svc = TraditionalAccountingService(db_manager=db_mgr)
    pay_svc = TraditionalPaymentService(db_manager=db_mgr, accounting_service=acct_svc)
    ageing_svc = TraditionalARAgeingService(db_manager=db_mgr, accounting_service=acct_svc, payment_service=pay_svc)
    recon_svc = TraditionalFinancialReconciliationService(db_manager=db_mgr, accounting_service=acct_svc, payment_service=pay_svc)

    with db_mgr.read_session_scope() as sess:
        comp = sess.scalar(select(Company))
        cid = comp.id
        # Confirm account_groups is empty prior to calling read/reconciliation methods
        assert sess.scalar(select(func.count(AccountGroup.id)).where(AccountGroup.company_id == cid)) == 0

    # All read-only diagnostic & reporting endpoints must succeed without writing account_groups
    rec_rep = acct_svc.get_receivables_report(company_id=cid)
    pay_rep = acct_svc.get_payables_report(company_id=cid)
    age_res = ageing_svc.reconcile_ar_ageing_with_gl(company_id=cid)
    cust_res = recon_svc.reconcile_customer_ar(company_id=cid)

    assert rec_rep["total_receivable"] == "0.00"
    assert pay_rep["total_payable"] == "0.00"
    assert age_res["status"] == "BALANCED" and Decimal(age_res["discrepancy"]) == Decimal("0.00")
    assert cust_res["status"] == "BALANCED" and Decimal(cust_res["total_difference"]) == Decimal("0.00")

    # Confirm zero mutations occurred (account_groups remains 0)
    with db_mgr.read_session_scope() as sess:
        assert sess.scalar(select(func.count(AccountGroup.id)).where(AccountGroup.company_id == cid)) == 0


def test_production_dbs_untouched_b24_followup():
    """Verifies production SQLite databases remain completely untouched."""
    fast_db = Path("data/anti_matrix_billing.db")
    trad_db = Path("data/traditional_billing.db")
    assert _sha256(fast_db) == "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
    assert _sha256(trad_db) == "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
