"""
B2.4 Account Classification Consistency Remediation Tests.

Verifies one canonical, company-scoped Debtor account classification rule across:
- TraditionalAccountingService.get_receivables_report()
- TraditionalFinancialReconciliationService.reconcile_customer_ar()
- TraditionalARAgeingService.reconcile_ar_ageing_with_gl()

Covers on disposable SQLite databases only:
1. Valid Debtor account types: 'Debtor', 'Both', 'DEBTOR', 'Sundry Debtors', 'Customer'
   (with both BANK sale + unapplied return AND CREDIT sale + partial application).
2. Non-Debtor / invalid / substring-trap accounts: 'Cash', 'Bank', 'UnexpectedType',
   'Customer Deposits' (not blindly matched by substring), and walk-in CASH / BANK returns.
3. Cross-company isolation: Foreign-company Debtor account & return isolation.
4. Zero double-counting across receivables report, customer AR reconciliation, and AR ageing.
5. Production DB hash verification.
"""

import hashlib
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import and_, select

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import Account, Branch, Company, SaleReturn, utc_now
from services.traditional_accounting_service import (
    TraditionalAccountingService,
    is_debtor_account_type,
)
from services.traditional_ar_ageing_service import TraditionalARAgeingService
from services.traditional_company_service import TraditionalCompanyService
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


def _create_env(tmp_path, db_name="acct_cls.db"):
    db_file = tmp_path / db_name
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

    s1 = comp_svc.initial_setup({
        "name": "Classification Audit Co 1",
        "code": "CLS1",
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
        sess.add(Company(id=cid2, name="Foreign Co 2", code="CLS2", fin_year="2026-2027", state="Karnataka", is_active=True))
        sess.add(Branch(id=bid2, company_id=cid2, code="BR01", name="Main", is_active=True))

    acct_svc.ensure_standard_accounts(cid1)
    acct_svc.ensure_standard_accounts(cid2)
    bank1_id = acct_svc.ensure_default_bank_account(cid1)
    with db_mgr.read_session_scope() as sess:
        cash1_id = sess.scalar(select(Account.id).where(and_(Account.company_id == cid1, Account.code == "CASH")))

    item = prod_svc.save_product(cid1, uid1, {"name": "Gauge", "sku": "GG-1", "selling_price": "100.00"})
    inv_svc.record_stock_inward(cid1, bid1, item["id"], Decimal("200.000"), Decimal("50.00"), "OPENING", "op-1", user_id=uid1)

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


def test_is_debtor_account_type_exact_tokens_no_substring_leak():
    """Canonical helper accepts exact customer Debtor aliases and rejects substring/non-Debtor labels."""
    for valid in ("Debtor", "Both", "DEBTOR", "Sundry Debtors", "Customer", "  customer  ", "both"):
        assert is_debtor_account_type(valid) is True

    for invalid in (
        "Cash",
        "Bank",
        "Creditor",
        "Sales",
        "Purchase",
        "Customer Deposits",
        "Customer Advance",
        "Doubtful Debtors Reserve",
        "UnexpectedType",
        "",
        None,
    ):
        assert is_debtor_account_type(invalid) is False


@pytest.mark.parametrize("acct_type", ["Debtor", "Both", "DEBTOR", "Sundry Debtors", "Customer"])
def test_valid_debtor_account_types_consistent_across_all_three_methods(tmp_path, acct_type):
    """
    For each canonical customer Debtor account_type ('Debtor', 'Both', 'DEBTOR', 'Sundry Debtors', 'Customer'):
    - Settled BANK sale (236.00) -> Return 1 unit (118.00 unapplied credit)
    - Open CREDIT sale (354.00) -> Partial credit application (50.00)
    Verifies get_receivables_report(), reconcile_customer_ar(), and reconcile_ar_ageing_with_gl()
    agree on GL (+236.00), unapplied credits (68.00), open invoice (304.00), and 0.00 discrepancy.
    """
    env = _create_env(tmp_path, db_name=f"cls_{acct_type.replace(' ', '_')}.db")
    prod, pay, acct = env["prod_svc"], env["pay_svc"], env["acct_svc"]
    age, recon = env["ageing_svc"], env["recon_svc"]
    cid, bid, uid = env["cid1"], env["bid1"], env["uid1"]

    cust_id = str(uuid.uuid4())
    with env["db_mgr"].session_scope() as sess:
        sess.add(Account(
            id=cust_id,
            company_id=cid,
            code=f"C-{acct_type[:6].upper().replace(' ', '')}",
            name=f"Party ({acct_type})",
            account_type=acct_type,
            is_active=True,
            created_at=utc_now(),
        ))

    # 1. Immediate BANK sale 2 * 100 + 18% = 236.00 -> Return 1 unit = 118.00
    bank_inv = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": f"Party ({acct_type})",
            "payment_method": "BANK",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-10",
            "items": [{"item_id": env["item"]["id"], "qty": "2", "price": "100.00"}],
        },
        branch_id=bid,
    )
    b_line = prod.get_sale_invoice(cid, bank_inv["id"])["items"][0]["id"]
    ret = prod.create_sales_return(
        cid, uid,
        {
            "original_invoice_id": bank_inv["id"],
            "reason": "BANK return",
            "return_date": "2026-05-11",
            "items": [{"invoice_line_id": b_line, "quantity": "1"}],
        },
        branch_id=bid,
    )

    rec_rep1 = acct.get_receivables_report(cid)
    cust_ar1 = recon.reconcile_customer_ar(cid)
    age_ar1 = age.reconcile_ar_ageing_with_gl(cid)

    assert Decimal(rec_rep1["total_receivable"]) == Decimal("-118.00")
    assert cust_ar1["status"] == "BALANCED" and Decimal(cust_ar1["total_difference"]) == Decimal("0.00")
    assert Decimal(cust_ar1["total_unapplied_return_credits"]) == Decimal("118.00")
    assert age_ar1["status"] == "BALANCED" and Decimal(age_ar1["discrepancy"]) == Decimal("0.00")
    assert Decimal(age_ar1["total_unapplied_return_credits"]) == Decimal("118.00")
    assert Decimal(age_ar1["gl_receivable_total"]) == Decimal("-118.00")

    # 2. CREDIT sale 3 * 100 + 18% = 354.00 + Partial credit application 50.00
    cred_inv = prod.save_sale_invoice(
        cid, uid,
        {
            "account_id": cust_id,
            "party_name": f"Party ({acct_type})",
            "payment_method": "CREDIT",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-05-12",
            "items": [{"item_id": env["item"]["id"], "qty": "3", "price": "100.00"}],
        },
        branch_id=bid,
    )
    pay.apply_credit_to_invoice(cid, ret["id"], cred_inv["id"], Decimal("50.00"), "2026-05-13", user_id=uid)

    # GL = -118 + 354 = +236.00; Unpaid invoice = 304.00; Unapplied credit = 68.00; Subledger net = 236.00
    rec_rep2 = acct.get_receivables_report(cid)
    cust_ar2 = recon.reconcile_customer_ar(cid)
    age_ar2 = age.reconcile_ar_ageing_with_gl(cid)

    assert Decimal(rec_rep2["total_receivable"]) == Decimal("236.00")
    assert len(rec_rep2["customers"]) == 1 and rec_rep2["customers"][0]["customer_id"] == cust_id
    assert cust_ar2["status"] == "BALANCED" and Decimal(cust_ar2["total_difference"]) == Decimal("0.00")
    assert Decimal(cust_ar2["total_gl_control_balance"]) == Decimal("236.00")
    assert Decimal(cust_ar2["total_subledger_balance"]) == Decimal("236.00")
    assert Decimal(cust_ar2["total_unapplied_return_credits"]) == Decimal("68.00")
    assert age_ar2["status"] == "BALANCED" and Decimal(age_ar2["discrepancy"]) == Decimal("0.00")
    assert Decimal(age_ar2["gl_receivable_total"]) == Decimal("236.00")
    assert Decimal(age_ar2["subledger_net_receivable"]) == Decimal("236.00")
    assert Decimal(age_ar2["total_unapplied_return_credits"]) == Decimal("68.00")


def test_non_debtor_walkin_invalid_substring_and_foreign_accounts_excluded(tmp_path):
    """
    Ensures walk-in CASH & BANK returns, 'Cash', 'Bank', 'Customer Deposits' substring traps,
    invalid account types, and foreign-company accounts are excluded while named-customer returns stay accurate.
    """
    env = _create_env(tmp_path, db_name="cls_exclusions.db")
    prod, acct, age, recon = env["prod_svc"], env["acct_svc"], env["ageing_svc"], env["recon_svc"]
    cid1, bid1, uid1, cid2 = env["cid1"], env["bid1"], env["uid1"], env["cid2"]

    # Create named Debtor account, foreign Co2 Debtor, substring-trap 'Customer Deposits', and invalid type
    named_deb_id = str(uuid.uuid4())
    foreign_deb_id = str(uuid.uuid4())
    trap_acc_id = str(uuid.uuid4())
    bad_acc_id = str(uuid.uuid4())

    with env["db_mgr"].session_scope() as sess:
        sess.add_all([
            Account(id=named_deb_id, company_id=cid1, code="CUS-NAMED", name="Named Buyer", account_type="Debtor", is_active=True, created_at=utc_now()),
            Account(id=foreign_deb_id, company_id=cid2, code="CUS-FOR", name="Foreign Buyer", account_type="Debtor", is_active=True, created_at=utc_now()),
            Account(id=trap_acc_id, company_id=cid1, code="DEP-CUST", name="Customer Deposits Liability", account_type="Customer Deposits", is_active=True, created_at=utc_now()),
            Account(id=bad_acc_id, company_id=cid1, code="WEIRD-01", name="Unknown Type", account_type="UnexpectedType", is_active=True, created_at=utc_now()),
        ])

    # 1. Walk-in CASH sale + return (account_id == cash1_id, account_type='Cash')
    wc_inv = prod.save_sale_invoice(
        cid1, uid1,
        {"party_name": "Walk-in Cash", "payment_method": "CASH", "sale_type": "L/GST-18%", "vch_date": "2026-05-10", "items": [{"item_id": env["item"]["id"], "qty": "2", "price": "100.00"}]},
        branch_id=bid1,
    )
    wc_line = prod.get_sale_invoice(cid1, wc_inv["id"])["items"][0]["id"]
    prod.create_sales_return(
        cid1, uid1,
        {"original_invoice_id": wc_inv["id"], "reason": "Walk-in Cash Ret", "return_date": "2026-05-10", "items": [{"invoice_line_id": wc_line, "quantity": "1"}]},
        branch_id=bid1,
    )

    # 2. Walk-in BANK sale + return (account_id == bank1_id, account_type='Bank')
    wb_inv = prod.save_sale_invoice(
        cid1, uid1,
        {"party_name": "Walk-in Bank", "payment_method": "BANK", "sale_type": "L/GST-18%", "vch_date": "2026-05-10", "items": [{"item_id": env["item"]["id"], "qty": "2", "price": "100.00"}]},
        branch_id=bid1,
    )
    wb_line = prod.get_sale_invoice(cid1, wb_inv["id"])["items"][0]["id"]
    prod.create_sales_return(
        cid1, uid1,
        {"original_invoice_id": wb_inv["id"], "reason": "Walk-in Bank Ret", "return_date": "2026-05-10", "items": [{"invoice_line_id": wb_line, "quantity": "1"}]},
        branch_id=bid1,
    )

    # 3. Corrupted/injected SaleReturns referencing Cash, Bank, 'Customer Deposits', 'UnexpectedType', foreign company, and None
    with env["db_mgr"].session_scope() as sess:
        for idx, acc_ref in enumerate([env["cash1_id"], env["bank1_id"], trap_acc_id, bad_acc_id, foreign_deb_id, None], start=1):
            sess.add(SaleReturn(
                id=str(uuid.uuid4()),
                company_id=cid1,
                branch_id=bid1,
                financial_year="2026-2027",
                voucher_number=f"INJ-SR-{idx}",
                return_date="2026-05-10",
                account_id=acc_ref,
                party_name=f"Injected {idx}",
                taxable_amount=Decimal("100.00"),
                grand_total=Decimal("100.00"),
                status="POSTED",
                created_at=utc_now(),
            ))

    # Before any named-customer transactions: all 3 methods must report 0.00 and BALANCED
    rec0 = acct.get_receivables_report(cid1)
    car0 = recon.reconcile_customer_ar(cid1)
    aar0 = age.reconcile_ar_ageing_with_gl(cid1)
    assert Decimal(rec0["total_receivable"]) == Decimal("0.00") and rec0["customers"] == []
    assert car0["status"] == "BALANCED" and Decimal(car0["total_unapplied_return_credits"]) == Decimal("0.00")
    assert aar0["status"] == "BALANCED" and Decimal(aar0["total_unapplied_return_credits"]) == Decimal("0.00")

    # 4. Add a genuine named-customer CASH sale + return (118.00) -> only this 118.00 enters Debtor AR
    nc_inv = prod.save_sale_invoice(
        cid1, uid1,
        {"account_id": named_deb_id, "party_name": "Named Buyer", "payment_method": "CASH", "sale_type": "L/GST-18%", "vch_date": "2026-05-11", "items": [{"item_id": env["item"]["id"], "qty": "2", "price": "100.00"}]},
        branch_id=bid1,
    )
    nc_line = prod.get_sale_invoice(cid1, nc_inv["id"])["items"][0]["id"]
    prod.create_sales_return(
        cid1, uid1,
        {"original_invoice_id": nc_inv["id"], "reason": "Named Cash Ret", "return_date": "2026-05-11", "items": [{"invoice_line_id": nc_line, "quantity": "1"}]},
        branch_id=bid1,
    )

    rec1 = acct.get_receivables_report(cid1)
    car1 = recon.reconcile_customer_ar(cid1)
    aar1 = age.reconcile_ar_ageing_with_gl(cid1)
    assert Decimal(rec1["total_receivable"]) == Decimal("-118.00")
    assert car1["status"] == "BALANCED" and Decimal(car1["total_difference"]) == Decimal("0.00")
    assert Decimal(car1["total_unapplied_return_credits"]) == Decimal("118.00")
    assert aar1["status"] == "BALANCED" and Decimal(aar1["discrepancy"]) == Decimal("0.00")
    assert Decimal(aar1["total_unapplied_return_credits"]) == Decimal("118.00")

    # Foreign Company 2 stays isolated at 0.00
    assert Decimal(acct.get_receivables_report(cid2)["total_receivable"]) == Decimal("0.00")
    assert recon.reconcile_customer_ar(cid2)["status"] == "BALANCED"
    assert age.reconcile_ar_ageing_with_gl(cid2)["status"] == "BALANCED"


def test_classification_remediation_production_dbs_untouched():
    """Verifies production databases remain completely unmodified."""
    assert _sha256(Path("data/anti_matrix_billing.db")) == "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
    assert _sha256(Path("data/traditional_billing.db")) == "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
