"""
Test Suite: Phase 2F.2C-3 — Traditional Sales General Ledger & Journal Integration
Location: tests/traditional/test_phase_2f2c3_sales_gl_integration.py

Validates:
1. Automated double-entry GL journal posting on Traditional Sales invoice persistence.
2. Intrastate taxable sales (Cash debit, Sales credit, Output CGST credit, Output SGST credit).
3. Interstate taxable sales (Cash debit, Sales credit, Output IGST credit, no CGST/SGST).
4. Exempt and zero-tax sales (Cash debit, Sales credit, no tax lines).
5. Credit sales with customer debtor accounts (Debtor debit, Sales credit, Output GST credit, status='UNPAID').
6. Bank / digital sales with designated bank accounts (Bank debit, Sales credit, Output GST credit, status='PAID').
7. Debtor account validation (rejection and atomic rollback when debtor account is missing, invalid, or inactive).
8. Round-off balancing (credit round-off when positive, debit round-off when negative).
9. Multi-item invoices and line-level discounts correctly reflected in net revenue.
10. Explicit `post_gl=False` bypass mechanism.
11. Accounting period enforcement (rejection with ClosedPeriodError when date falls in closed period).
12. Single-transaction atomicity: complete rollback of invoice header, relational line items,
    stock balances, stock movements, and journal entries upon any failure.
13. Idempotency protection via unique idempotency_key (`SALES_JOURNAL:{invoice_id}`).
14. Database check constraint `chk_journal_entries_total_balanced` enforcement.
15. Multi-tenant company isolation of GL ledgers and journals.
16. Retrieval of journal linkage (`journal_id`, `journal_voucher_number`) via `get_sale_invoice()`.
"""

import uuid
from decimal import Decimal
from pathlib import Path
import pytest
from sqlalchemy import select, func, and_
from alembic.config import Config
from alembic import command

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Company,
    Branch,
    User,
    Item,
    SaleInvoice,
    SaleInvoiceItem,
    StockBalance,
    StockMovement,
    InventoryConfiguration,
    Account,
    AccountGroup,
    JournalEntry,
    JournalEntryLine,
    AccountingPeriod,
    AuditLog,
    utc_now,
)
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_product_service import TraditionalProductService
from services.traditional_inventory_service import TraditionalInventoryService
from services.traditional_accounting_service import (
    TraditionalAccountingService,
    ClosedPeriodError,
    UnbalancedJournalError,
)


@pytest.fixture
def phase_2f2c3_env(tmp_path):
    """
    Creates an isolated disposable SQLite database migrated to 'head'
    with Company A, standard accounts, initial stock, and accounting services.
    """
    db_file = tmp_path / "test_traditional_2f2c3.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    trad_mgr = TraditionalDatabaseManager(database_url=db_url)
    company_service = TraditionalCompanyService(db_manager=trad_mgr)
    accounting_service = TraditionalAccountingService(db_manager=trad_mgr)
    inventory_service = TraditionalInventoryService(db_manager=trad_mgr)
    product_service = TraditionalProductService(
        db_manager=trad_mgr,
        inventory_service=inventory_service,
        accounting_service=accounting_service,
    )

    # 1. Setup Company A (Tamilnadu)
    comp_a = company_service.initial_setup({
        "code": "COMP_2C3",
        "name": "Alpha GL Retail Corp",
        "finYear": "2026-2027",
        "taxNo": "33AAAPL1234F1Z1",
        "state": "Tamilnadu",
        "adminUsername": "ADMIN_2C3",
        "adminPassword": "Password@2026",
    })
    cid_a = comp_a["companyId"]
    uid_a = comp_a["adminUserId"]

    # Ensure standard ledger accounts exist
    accounting_service.ensure_standard_accounts(cid_a)

    # Resolve Branch 1 (Main)
    with trad_mgr.read_session_scope() as session:
        br1 = session.scalar(select(Branch).where(Branch.company_id == cid_a))
        bid_1 = br1.id

    # 2. Setup standard test items
    prod_taxable = product_service.save_product(cid_a, uid_a, {
        "sku": "SKU-TAXABLE-18",
        "name": "Taxable Widget 18%",
        "unit": "Pcs.",
        "selling_price": "100.00",
        "tax_rate_percent": "18.00",
        "cogs_amount": "60.00",
    })
    prod_zero = product_service.save_product(cid_a, uid_a, {
        "sku": "SKU-ZERO-00",
        "name": "Exempt Organic Pulses",
        "unit": "Pcs.",
        "selling_price": "50.00",
        "tax_rate_percent": "0.00",
        "cogs_amount": "35.00",
    })

    # 3. Seed stock balances via record_stock_inward
    inventory_service.record_stock_inward(
        company_id=cid_a,
        branch_id=bid_1,
        item_id=prod_taxable["id"],
        qty="100.000",
        unit_cost="60.00",
        notes="Opening stock for taxable widget",
    )
    inventory_service.record_stock_inward(
        company_id=cid_a,
        branch_id=bid_1,
        item_id=prod_zero["id"],
        qty="100.000",
        unit_cost="35.00",
        notes="Opening stock for exempt pulses",
    )

    with trad_mgr.session_scope() as session:
        # Enable inventory tracking
        inv_cfg = session.scalar(
            select(InventoryConfiguration).where(InventoryConfiguration.company_id == cid_a)
        )
        if not inv_cfg:
            inv_cfg = InventoryConfiguration(
                id=str(uuid.uuid4()),
                company_id=cid_a,
                branch_id=bid_1,
                enable_inventory_tracking=True,
                allow_negative_stock=True,
                created_at=utc_now(),
            )
            session.add(inv_cfg)
        else:
            inv_cfg.enable_inventory_tracking = True
            inv_cfg.allow_negative_stock = True

    return {
        "trad_mgr": trad_mgr,
        "company_service": company_service,
        "accounting_service": accounting_service,
        "inventory_service": inventory_service,
        "product_service": product_service,
        "cid_a": cid_a,
        "uid_a": uid_a,
        "bid_1": bid_1,
        "item_taxable_id": prod_taxable["id"],
        "item_zero_id": prod_zero["id"],
    }


def test_cash_sale_intrastate_journal_posting(phase_2f2c3_env):
    """
    Test 1: Cash sale with intrastate 18% GST.
    Verifies double-entry journal lines:
    - Debit: Cash account (118.00)
    - Credit: Sales account (100.00)
    - Credit: Output CGST (9.00)
    - Credit: Output SGST (9.00)
    - Balanced: Total Debits == Total Credits == 118.00
    - Invoice header and get_sale_invoice link to JournalEntry.
    """
    env = phase_2f2c3_env
    ps = env["product_service"]
    cid = env["cid_a"]
    uid = env["uid_a"]
    bid = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    invoice_data = {
        "party_name": "Walk-in Retail Customer",
        "payment_method": "CASH",
        "vch_date": "2026-05-15",
        "items": [
            {
                "item_id": env["item_taxable_id"],
                "name": "Taxable Widget 18%",
                "qty": 1,
                "price": "100.00",
                "tax_rate": "18.00",
            }
        ],
    }

    res = ps.save_sale_invoice(company_id=cid, user_id=uid, invoice_data=invoice_data, branch_id=bid)

    assert res["journal_posted"] is True
    assert res["journal_id"] is not None
    assert res["journal_voucher_number"].startswith("JV-")
    assert Decimal(str(res["grand_total"])) == Decimal("118.00")
    assert res["status"] == "PAID"

    # Verify Journal Entry and lines in database
    with trad_mgr.read_session_scope() as session:
        journal = session.scalar(
            select(JournalEntry).where(JournalEntry.id == res["journal_id"])
        )
        assert journal is not None
        assert journal.company_id == cid
        assert journal.branch_id == bid
        assert journal.voucher_type == "SALES"
        assert journal.voucher_date == "2026-05-15"
        assert journal.total_debit == Decimal("118.00")
        assert journal.total_credit == Decimal("118.00")
        assert journal.reference_type == "SALES_INVOICE"
        assert journal.reference_id == res["id"]
        assert journal.idempotency_key == f"SALES_JOURNAL:{res['id']}"

        lines = session.scalars(
            select(JournalEntryLine).where(JournalEntryLine.journal_id == journal.id).order_by(JournalEntryLine.line_number)
        ).all()
        assert len(lines) == 4

        # Line 1: Debit Cash
        assert lines[0].debit == Decimal("118.00")
        assert lines[0].credit == Decimal("0.00")

        # Line 2: Credit Sales
        assert lines[1].debit == Decimal("0.00")
        assert lines[1].credit == Decimal("100.00")

        # Line 3: Credit Output CGST
        assert lines[2].debit == Decimal("0.00")
        assert lines[2].credit == Decimal("9.00")

        # Line 4: Credit Output SGST
        assert lines[3].debit == Decimal("0.00")
        assert lines[3].credit == Decimal("9.00")

    # Verify get_sale_invoice returns journal details
    fetched = ps.get_sale_invoice(company_id=cid, invoice_id_or_number=res["id"])
    assert fetched is not None
    assert fetched["journal_id"] == res["journal_id"]
    assert fetched["journal_voucher_number"] == res["journal_voucher_number"]
    assert fetched["journal_status"] == "POSTED"


def test_interstate_sale_journal_posting(phase_2f2c3_env):
    """
    Test 2: Interstate sale with 18% IGST.
    Verifies:
    - Debit: Cash account (118.00)
    - Credit: Sales account (100.00)
    - Credit: Output IGST (18.00)
    - Output CGST / SGST are NOT credited.
    """
    env = phase_2f2c3_env
    ps = env["product_service"]
    cid = env["cid_a"]
    uid = env["uid_a"]
    bid = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    invoice_data = {
        "party_name": "Interstate Customer (Karnataka)",
        "payment_method": "CASH",
        "sale_type": "I/GST-18%",
        "vch_date": "2026-06-10",
        "items": [
            {
                "item_id": env["item_taxable_id"],
                "name": "Taxable Widget 18%",
                "qty": 1,
                "price": "100.00",
                "tax_rate": "18.00",
            }
        ],
    }

    res = ps.save_sale_invoice(company_id=cid, user_id=uid, invoice_data=invoice_data, branch_id=bid)

    assert res["journal_posted"] is True
    assert Decimal(str(res["igst_amount"])) == Decimal("18.00")
    assert Decimal(str(res["cgst_amount"])) == Decimal("0.00")
    assert Decimal(str(res["sgst_amount"])) == Decimal("0.00")

    with trad_mgr.read_session_scope() as session:
        lines = session.scalars(
            select(JournalEntryLine).where(JournalEntryLine.journal_id == res["journal_id"]).order_by(JournalEntryLine.line_number)
        ).all()
        # 3 lines: Debit Cash, Credit Sales, Credit IGST
        assert len(lines) == 3
        assert lines[0].debit == Decimal("118.00")
        assert lines[1].credit == Decimal("100.00")
        assert lines[2].credit == Decimal("18.00")


def test_exempt_zero_tax_sale_journal_posting(phase_2f2c3_env):
    """
    Test 3: Exempt / 0% GST sale.
    Verifies:
    - Debit: Cash account (150.00)
    - Credit: Sales account (150.00)
    - No GST liability lines created.
    """
    env = phase_2f2c3_env
    ps = env["product_service"]
    cid = env["cid_a"]
    uid = env["uid_a"]
    bid = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    invoice_data = {
        "party_name": "Organic Consumer",
        "payment_method": "CASH",
        "sale_type": "Exempt",
        "vch_date": "2026-06-12",
        "items": [
            {
                "item_id": env["item_zero_id"],
                "name": "Exempt Organic Pulses",
                "qty": 3,
                "price": "50.00",
                "tax_rate": "0.00",
            }
        ],
    }

    res = ps.save_sale_invoice(company_id=cid, user_id=uid, invoice_data=invoice_data, branch_id=bid)

    assert res["journal_posted"] is True
    assert Decimal(str(res["grand_total"])) == Decimal("150.00")

    with trad_mgr.read_session_scope() as session:
        lines = session.scalars(
            select(JournalEntryLine).where(JournalEntryLine.journal_id == res["journal_id"]).order_by(JournalEntryLine.line_number)
        ).all()
        # Exactly 2 lines: Debit Cash, Credit Sales
        assert len(lines) == 2
        assert lines[0].debit == Decimal("150.00")
        assert lines[0].credit == Decimal("0.00")
        assert lines[1].debit == Decimal("0.00")
        assert lines[1].credit == Decimal("150.00")


def test_credit_sale_debtor_journal_posting_and_unpaid_status(phase_2f2c3_env):
    """
    Test 4: Credit sale with Customer Debtor Account.
    Verifies:
    - Invoice header status is 'UNPAID'.
    - Line 1 debits Customer Debtor Account (NOT Cash).
    - Line 2 credits Sales account.
    - Lines 3 & 4 credit Output GST.
    """
    env = phase_2f2c3_env
    ps = env["product_service"]
    cid = env["cid_a"]
    uid = env["uid_a"]
    bid = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    # Create Customer Debtor Account
    with trad_mgr.session_scope() as session:
        cust_acc = Account(
            id=str(uuid.uuid4()),
            company_id=cid,
            code="CUST_ACME",
            name="ACME Enterprises Ltd (Debtor)",
            account_type="Sundry Debtors",
            is_active=True,
            created_at=utc_now(),
        )
        session.add(cust_acc)

    invoice_data = {
        "party_name": "ACME Enterprises Ltd",
        "payment_method": "CREDIT",
        "account_id": cust_acc.id,
        "vch_date": "2026-07-01",
        "items": [
            {
                "item_id": env["item_taxable_id"],
                "name": "Taxable Widget 18%",
                "qty": 2,
                "price": "100.00",
                "tax_rate": "18.00",
            }
        ],
    }

    res = ps.save_sale_invoice(company_id=cid, user_id=uid, invoice_data=invoice_data, branch_id=bid)

    assert res["status"] == "UNPAID"
    assert res["account_id"] == cust_acc.id
    assert res["journal_posted"] is True
    assert Decimal(str(res["grand_total"])) == Decimal("236.00")

    with trad_mgr.read_session_scope() as session:
        inv_row = session.scalar(select(SaleInvoice).where(SaleInvoice.id == res["id"]))
        assert inv_row.status == "UNPAID"

        lines = session.scalars(
            select(JournalEntryLine).where(JournalEntryLine.journal_id == res["journal_id"]).order_by(JournalEntryLine.line_number)
        ).all()
        assert len(lines) == 4
        # Debits ACME Enterprises debtor account
        assert lines[0].account_id == cust_acc.id
        assert lines[0].debit == Decimal("236.00")
        assert lines[0].credit == Decimal("0.00")


def test_credit_sale_missing_or_inactive_debtor_raises_error(phase_2f2c3_env):
    """
    Test 5: Credit sale validation safeguards.
    - Missing account_id raises ValueError.
    - Non-existent account_id raises ValueError.
    - Inactive debtor account raises ValueError.
    """
    env = phase_2f2c3_env
    ps = env["product_service"]
    cid = env["cid_a"]
    uid = env["uid_a"]
    bid = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    # 1. Missing account_id
    with pytest.raises(ValueError, match="Credit sale requires a customer debtor account_id"):
        ps.save_sale_invoice(
            company_id=cid,
            user_id=uid,
            invoice_data={
                "party_name": "Credit Customer Without Account",
                "payment_method": "CREDIT",
                "items": [{"item_id": env["item_taxable_id"], "qty": 1, "price": "100.00"}],
            },
            branch_id=bid,
        )

    # 2. Inactive account
    inactive_id = str(uuid.uuid4())
    with trad_mgr.session_scope() as session:
        session.add(
            Account(
                id=inactive_id,
                company_id=cid,
                code="INACTIVE_DEBTOR",
                name="Defunct Store",
                account_type="Sundry Debtors",
                is_active=False,
                created_at=utc_now(),
            )
        )

    with pytest.raises(ValueError, match="inactive and cannot be billed"):
        ps.save_sale_invoice(
            company_id=cid,
            user_id=uid,
            invoice_data={
                "party_name": "Defunct Store",
                "payment_method": "CREDIT",
                "account_id": inactive_id,
                "items": [{"item_id": env["item_taxable_id"], "qty": 1, "price": "100.00"}],
            },
            branch_id=bid,
        )


def test_bank_sale_journal_posting(phase_2f2c3_env):
    """
    Test 6: Sale via bank/UPI debiting designated bank ledger account.
    Verifies:
    - Status is 'PAID'.
    - Line 1 debits the specified Bank Account.
    """
    env = phase_2f2c3_env
    ps = env["product_service"]
    cid = env["cid_a"]
    uid = env["uid_a"]
    bid = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    # Create Bank Account
    bank_acc_id = str(uuid.uuid4())
    with trad_mgr.session_scope() as session:
        session.add(
            Account(
                id=bank_acc_id,
                company_id=cid,
                code="BANK_HDFC",
                name="HDFC Current A/c 50100",
                account_type="Bank",
                is_active=True,
                created_at=utc_now(),
            )
        )

    invoice_data = {
        "party_name": "Online Purchaser",
        "payment_method": "BANK",
        "bank_account_id": bank_acc_id,
        "vch_date": "2026-07-05",
        "items": [
            {
                "item_id": env["item_taxable_id"],
                "name": "Taxable Widget 18%",
                "qty": 1,
                "price": "100.00",
                "tax_rate": "18.00",
            }
        ],
    }

    res = ps.save_sale_invoice(company_id=cid, user_id=uid, invoice_data=invoice_data, branch_id=bid)

    assert res["status"] == "PAID"
    assert res["journal_posted"] is True

    with trad_mgr.read_session_scope() as session:
        lines = session.scalars(
            select(JournalEntryLine).where(JournalEntryLine.journal_id == res["journal_id"]).order_by(JournalEntryLine.line_number)
        ).all()
        # Debits Bank Account
        assert lines[0].account_id == bank_acc_id
        assert lines[0].debit == Decimal("118.00")


def test_round_off_handling_positive_and_negative(phase_2f2c3_env):
    """
    Test 7: Round-off handling for fractional totals.
    - Case A: Positive round-off (Credit ROUND_OFF).
    - Case B: Negative round-off (Debit ROUND_OFF).
    - In both cases, Total Debits == Total Credits strictly.
    """
    env = phase_2f2c3_env
    ps = env["product_service"]
    inv_svc = env["inventory_service"]
    cid = env["cid_a"]
    uid = env["uid_a"]
    bid = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    # Create dedicated items with prices designed to trigger positive and negative round-off
    prod_up = ps.save_product(cid, uid, {
        "sku": "SKU-ROUND-UP",
        "name": "Round Up Item",
        "selling_price": "99.60",
        "tax_rate_percent": "18.00",
    })
    inv_svc.record_stock_inward(cid, bid, prod_up["id"], qty="50.000", unit_cost="60.00")

    prod_down = ps.save_product(cid, uid, {
        "sku": "SKU-ROUND-DOWN",
        "name": "Round Down Item",
        "selling_price": "100.10",
        "tax_rate_percent": "18.00",
    })
    inv_svc.record_stock_inward(cid, bid, prod_down["id"], qty="50.000", unit_cost="60.00")

    # Case A: Positive round-off (price 99.60 + 18% GST (17.93) = 117.53 -> rounds to 118.00, ro = +0.47)
    invoice_data_pos = {
        "party_name": "Round Up Customer",
        "payment_method": "CASH",
        "vch_date": "2026-07-10",
        "items": [
            {
                "item_id": prod_up["id"],
                "name": "Round Up Item",
                "qty": 1,
                "price": "99.60",
                "tax_rate": "18.00",
            }
        ],
    }
    res_pos = ps.save_sale_invoice(company_id=cid, user_id=uid, invoice_data=invoice_data_pos, branch_id=bid)
    assert res_pos["journal_posted"] is True

    with trad_mgr.read_session_scope() as session:
        j_pos = session.scalar(select(JournalEntry).where(JournalEntry.id == res_pos["journal_id"]))
        assert j_pos.total_debit == j_pos.total_credit

        ro_acc = session.scalar(select(Account).where(and_(Account.company_id == cid, Account.code == "ROUND_OFF")))
        ro_lines = session.scalars(
            select(JournalEntryLine).where(
                and_(JournalEntryLine.journal_id == j_pos.id, JournalEntryLine.account_id == ro_acc.id)
            )
        ).all()
        if Decimal(str(res_pos["round_off_amount"])) > Decimal("0.00"):
            assert len(ro_lines) == 1
            assert ro_lines[0].credit == Decimal(str(res_pos["round_off_amount"]))

    # Case B: Negative round-off (price 100.10 + 18% GST (18.02) = 118.12 -> rounds to 118.00, ro = -0.12)
    invoice_data_neg = {
        "party_name": "Round Down Customer",
        "payment_method": "CASH",
        "vch_date": "2026-07-11",
        "items": [
            {
                "item_id": prod_down["id"],
                "name": "Round Down Item",
                "qty": 1,
                "price": "100.10",
                "tax_rate": "18.00",
            }
        ],
    }
    res_neg = ps.save_sale_invoice(company_id=cid, user_id=uid, invoice_data=invoice_data_neg, branch_id=bid)
    assert res_neg["journal_posted"] is True

    with trad_mgr.read_session_scope() as session:
        j_neg = session.scalar(select(JournalEntry).where(JournalEntry.id == res_neg["journal_id"]))
        assert j_neg.total_debit == j_neg.total_credit

        if Decimal(str(res_neg["round_off_amount"])) < Decimal("0.00"):
            ro_lines_neg = session.scalars(
                select(JournalEntryLine).where(
                    and_(JournalEntryLine.journal_id == j_neg.id, JournalEntryLine.account_id == ro_acc.id)
                )
            ).all()
            assert len(ro_lines_neg) == 1
            assert ro_lines_neg[0].debit == abs(Decimal(str(res_neg["round_off_amount"])))


def test_multi_item_and_line_discounts_journal_posting(phase_2f2c3_env):
    """
    Test 8: Multi-item invoice with item-level discounts.
    Verifies:
    - Sales credit reflects net discounted taxable revenue.
    - GST credit reflects tax on net taxable revenue.
    - Total Debits == Total Credits.
    """
    env = phase_2f2c3_env
    ps = env["product_service"]
    cid = env["cid_a"]
    uid = env["uid_a"]
    bid = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    invoice_data = {
        "party_name": "Bulk Discount Shopper",
        "payment_method": "CASH",
        "vch_date": "2026-07-15",
        "items": [
            {
                "item_id": env["item_taxable_id"],
                "name": "Taxable Widget 18%",
                "qty": 10,
                "price": "100.00",
                "discount_percent": "10.00",  # 10% discount = 900 taxable
                "tax_rate": "18.00",
            },
            {
                "item_id": env["item_zero_id"],
                "name": "Exempt Pulses",
                "qty": 5,
                "price": "50.00",
                "discount_amount": "20.00",  # flat 20 discount = 230 taxable
                "tax_rate": "0.00",
            },
        ],
    }

    res = ps.save_sale_invoice(company_id=cid, user_id=uid, invoice_data=invoice_data, branch_id=bid)

    assert res["journal_posted"] is True
    assert Decimal(str(res["taxable_amount"])) == Decimal("1130.00")
    # In invoice-level L/GST-18%: 18% of 1130.00 is 203.40 (CGST 101.70, SGST 101.70)
    assert Decimal(str(res["cgst_amount"])) == Decimal("101.70")
    assert Decimal(str(res["sgst_amount"])) == Decimal("101.70")
    assert Decimal(str(res["grand_total"])) == Decimal("1333.00")

    with trad_mgr.read_session_scope() as session:
        journal = session.scalar(select(JournalEntry).where(JournalEntry.id == res["journal_id"]))
        assert journal.total_debit == Decimal("1333.40")
        assert journal.total_credit == Decimal("1333.40")

        sales_acc = session.scalar(select(Account).where(and_(Account.company_id == cid, Account.code == "SALES")))
        sales_line = session.scalar(
            select(JournalEntryLine).where(
                and_(JournalEntryLine.journal_id == journal.id, JournalEntryLine.account_id == sales_acc.id)
            )
        )
        assert sales_line.credit == Decimal("1130.00")


def test_post_gl_explicit_false_bypasses_journal(phase_2f2c3_env):
    """
    Test 9: Explicit `post_gl=False` bypasses journal posting.
    Verifies:
    - Invoice header created.
    - Relational lines created.
    - Stock deducted.
    - No journal entry posted.
    - Result contains journal_posted=False, journal_id=None.
    """
    env = phase_2f2c3_env
    ps = env["product_service"]
    cid = env["cid_a"]
    uid = env["uid_a"]
    bid = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    invoice_data = {
        "party_name": "No GL Posting Customer",
        "payment_method": "CASH",
        "post_gl": False,
        "vch_date": "2026-07-20",
        "items": [
            {
                "item_id": env["item_taxable_id"],
                "name": "Taxable Widget 18%",
                "qty": 1,
                "price": "100.00",
                "tax_rate": "18.00",
            }
        ],
    }

    res = ps.save_sale_invoice(company_id=cid, user_id=uid, invoice_data=invoice_data, branch_id=bid)

    assert res["journal_posted"] is False
    assert res["journal_id"] is None
    assert res["journal_voucher_number"] is None

    # Verify no JournalEntry created for this invoice
    with trad_mgr.read_session_scope() as session:
        j_count = session.scalar(
            select(func.count(JournalEntry.id)).where(
                and_(JournalEntry.company_id == cid, JournalEntry.reference_id == res["id"])
            )
        )
        assert j_count == 0


def test_closed_period_raises_and_rolls_back_atomically(phase_2f2c3_env):
    """
    Test 10: Closed Accounting Period validation & atomic rollback.
    Verifies:
    - Attempting sale in closed period raises ClosedPeriodError.
    - Full transaction rollback: 0 SaleInvoice, 0 SaleInvoiceItem, 0 StockMovement, 0 JournalEntry.
    """
    env = phase_2f2c3_env
    ps = env["product_service"]
    cid = env["cid_a"]
    uid = env["uid_a"]
    bid = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    # Lock accounting period: 2026-04-01 to 2026-04-30
    with trad_mgr.session_scope() as session:
        session.add(
            AccountingPeriod(
                id=str(uuid.uuid4()),
                company_id=cid,
                financial_year="2026-2027",
                period_name="April 2026 (Closed)",
                start_date="2026-04-01",
                end_date="2026-04-30",
                is_closed=True,
                closed_at=utc_now(),
                created_at=utc_now(),
            )
        )

    invoice_data = {
        "party_name": "Backdated Customer",
        "payment_method": "CASH",
        "vch_date": "2026-04-15",  # Falls inside closed period
        "items": [
            {
                "item_id": env["item_taxable_id"],
                "name": "Taxable Widget 18%",
                "qty": 2,
                "price": "100.00",
                "tax_rate": "18.00",
            }
        ],
    }

    with pytest.raises(ClosedPeriodError, match="is CLOSED"):
        ps.save_sale_invoice(company_id=cid, user_id=uid, invoice_data=invoice_data, branch_id=bid)

    # Verify 100% atomic rollback across all tables
    with trad_mgr.read_session_scope() as session:
        inv_count = session.scalar(select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == cid))
        item_count = session.scalar(select(func.count(SaleInvoiceItem.id)))
        sales_mov_count = session.scalar(
            select(func.count(StockMovement.id)).where(
                and_(StockMovement.company_id == cid, StockMovement.reference_type == "SALES_INVOICE")
            )
        )
        j_count = session.scalar(select(func.count(JournalEntry.id)).where(JournalEntry.company_id == cid))

        assert inv_count == 0
        assert item_count == 0
        assert sales_mov_count == 0
        assert j_count == 0


def test_invalid_debtor_rolls_back_atomically(phase_2f2c3_env):
    """
    Test 11: Invalid debtor account raises error and rolls back invoice & stock completely.
    """
    env = phase_2f2c3_env
    ps = env["product_service"]
    cid = env["cid_a"]
    uid = env["uid_a"]
    bid = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    fake_account_id = str(uuid.uuid4())
    invoice_data = {
        "party_name": "Ghost Debtor Corp",
        "payment_method": "CREDIT",
        "account_id": fake_account_id,
        "vch_date": "2026-08-01",
        "items": [
            {
                "item_id": env["item_taxable_id"],
                "name": "Taxable Widget 18%",
                "qty": 5,
                "price": "100.00",
                "tax_rate": "18.00",
            }
        ],
    }

    with pytest.raises(ValueError, match="not found in company"):
        ps.save_sale_invoice(company_id=cid, user_id=uid, invoice_data=invoice_data, branch_id=bid)

    # Verify zero records committed
    with trad_mgr.read_session_scope() as session:
        inv_count = session.scalar(select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == cid))
        sales_mov_count = session.scalar(
            select(func.count(StockMovement.id)).where(
                and_(StockMovement.company_id == cid, StockMovement.reference_type == "SALES_INVOICE")
            )
        )
        j_count = session.scalar(select(func.count(JournalEntry.id)).where(JournalEntry.company_id == cid))

        assert inv_count == 0
        assert sales_mov_count == 0
        assert j_count == 0


def test_journal_idempotency_protection(phase_2f2c3_env):
    """
    Test 12: Idempotency protection via unique idempotency_key.
    Re-posting with the same key returns the existing journal entry without creating duplicates.
    """
    env = phase_2f2c3_env
    acc_service = env["accounting_service"]
    cid = env["cid_a"]
    bid = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    invoice_id = str(uuid.uuid4())
    key = f"SALES_JOURNAL:{invoice_id}"

    # First posting
    j1 = acc_service.record_sales_journal(
        company_id=cid,
        branch_id=bid,
        invoice_id=invoice_id,
        invoice_number="INV-IDEMP-001",
        invoice_date="2026-08-10",
        customer_account_id="",
        sales_amount=Decimal("500.00"),
        output_cgst=Decimal("45.00"),
        output_sgst=Decimal("45.00"),
        is_cash_sale=True,
    )

    # Second posting with same invoice_id / idempotency_key
    j2 = acc_service.record_sales_journal(
        company_id=cid,
        branch_id=bid,
        invoice_id=invoice_id,
        invoice_number="INV-IDEMP-001",
        invoice_date="2026-08-10",
        customer_account_id="",
        sales_amount=Decimal("500.00"),
        output_cgst=Decimal("45.00"),
        output_sgst=Decimal("45.00"),
        is_cash_sale=True,
    )

    assert j1["id"] == j2["id"]
    assert j1["voucher_number"] == j2["voucher_number"]

    # Verify exactly 1 journal entry exists in DB
    with trad_mgr.read_session_scope() as session:
        entries = session.scalars(
            select(JournalEntry).where(
                and_(JournalEntry.company_id == cid, JournalEntry.idempotency_key == key)
            )
        ).all()
        assert len(entries) == 1


def test_multi_tenant_company_isolation(phase_2f2c3_env):
    """
    Test 13: Multi-tenant company isolation of GL ledgers and journals.
    Ensures journals in Company A are completely invisible to Company B.
    """
    env = phase_2f2c3_env
    ps = env["product_service"]
    acc_service = env["accounting_service"]
    company_service = env["company_service"]
    cid_a = env["cid_a"]
    uid_a = env["uid_a"]
    bid_a = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    # Setup Company B directly in DB (initial_setup is single-tenant locked)
    cid_b = str(uuid.uuid4())
    bid_b = str(uuid.uuid4())
    with trad_mgr.session_scope() as session:
        session.add(
            Company(
                id=cid_b,
                code="COMP_B_GL",
                name="Beta GL Enterprise",
                fin_year="2026-2027",
                state="Karnataka",
                is_active=True,
                created_at=utc_now(),
            )
        )
        session.add(
            Branch(
                id=bid_b,
                company_id=cid_b,
                code="BR01",
                name="Main Branch",
                is_active=True,
                created_at=utc_now(),
            )
        )

    acc_service.ensure_standard_accounts(cid_b)

    # Post sale in Company A
    res_a = ps.save_sale_invoice(
        company_id=cid_a,
        user_id=uid_a,
        invoice_data={
            "party_name": "Company A Customer",
            "payment_method": "CASH",
            "vch_date": "2026-08-20",
            "items": [{"item_id": env["item_taxable_id"], "qty": 1, "price": "100.00"}],
        },
        branch_id=bid_a,
    )

    # Verify Company B has 0 journals
    with trad_mgr.read_session_scope() as session:
        count_b = session.scalar(
            select(func.count(JournalEntry.id)).where(JournalEntry.company_id == cid_b)
        )
        assert count_b == 0

        # Attempting to fetch Company A's invoice under Company B yields None
        fetched_cross = ps.get_sale_invoice(company_id=cid_b, invoice_id_or_number=res_a["id"])
        assert fetched_cross is None


def test_debit_credit_database_check_constraint(phase_2f2c3_env):
    """
    Test 14: Database check constraint chk_journal_entries_total_balanced.
    Verifies that inserting an unbalanced JournalEntry directly at DB level fails
    with IntegrityError.
    """
    env = phase_2f2c3_env
    cid = env["cid_a"]
    bid = env["bid_1"]
    trad_mgr = env["trad_mgr"]

    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        with trad_mgr.session_scope() as session:
            unbalanced_journal = JournalEntry(
                id=str(uuid.uuid4()),
                company_id=cid,
                branch_id=bid,
                financial_year="2026-2027",
                voucher_number="JV-UNBALANCED-01",
                voucher_type="SALES",
                voucher_date="2026-08-25",
                total_debit=Decimal("100.00"),
                total_credit=Decimal("50.00"),  # Unbalanced!
                status="POSTED",
                created_at=utc_now(),
                updated_at=utc_now(),
            )
            session.add(unbalanced_journal)

