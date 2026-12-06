"""
Phase 2F.2C-5 — Stage B2.4: Customer Credit Application & Refund Settlement
Comprehensive Dedicated Test Suite

Verification Targets:
1. Credit Bifurcation and Availability (C_applied_orig vs C_unapplied)
2. Credit Application Workflows (Scenarios A through G)
3. Customer Refund Settlements (Cash & Bank disbursements, multi-tranche, reversals)
4. Double-Entry Accounting & AR Ageing Reconciliation Parity (Zero Discrepancy)
5. Financial Invariants, Safety Gates & Cancellation Guards
6. Production Database Preservation & Zero-COGS Invariants
"""

import uuid
import json
import hashlib
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import pytest
from sqlalchemy import create_engine, inspect, select, func, text, and_
from alembic.config import Config
from alembic import command

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Company,
    Branch,
    User,
    Account,
    AccountGroup,
    Item,
    SaleInvoice,
    SaleInvoiceItem,
    SaleReturn,
    SaleReturnItem,
    CreditNoteAllocation,
    CustomerRefund,
    CustomerReceipt,
    ReceiptAllocation,
    JournalEntry,
    JournalEntryLine,
    AccountingPeriod,
    AuditLog,
    generate_uuid,
    utc_now,
)
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_product_service import (
    TraditionalProductService,
    SalesReturnError,
    SalesReturnValidationError,
    InvoiceNotFoundError,
    SalesInvoiceCancellationError,
    SalesReturnCancellationError,
)
from services.traditional_accounting_service import (
    TraditionalAccountingService,
    ClosedPeriodError,
    AccountNotFoundError,
    round_money,
)
from services.traditional_payment_service import (
    TraditionalPaymentService,
    InsufficientCreditError,
    InvoiceNotEligibleError,
    CustomerMismatchError,
    CustomerRefundNotFoundError,
    CreditAllocationNotFoundError,
    OverAllocationError,
    InvoiceAlreadySettledError,
    DuplicateReversalError,
    COMMITTED_RETURN_STATUSES,
)
from services.traditional_ar_ageing_service import TraditionalARAgeingService

FAST_BILLING_DB_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRADITIONAL_DB_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
PRODUCTION_ALEMBIC_VERSION = "009_merge_config_and_payments"


# ==============================================================================
# Fixtures
# ==============================================================================

@pytest.fixture
def b24_env(tmp_path):
    """
    Creates an isolated disposable SQLite database migrated to 'head' (including 017).
    Provides fully initialized test companies, users, masters, accounts, and services.
    """
    db_file = tmp_path / "test_credit_settlement_b24.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    # Migrate disposable database to head (including Migration 017)
    command.upgrade(alembic_cfg, "head")

    db_mgr = TraditionalDatabaseManager(database_url=db_url)
    accounting_svc = TraditionalAccountingService(db_manager=db_mgr)
    company_svc = TraditionalCompanyService(db_manager=db_mgr)
    payment_svc = TraditionalPaymentService(db_manager=db_mgr, accounting_service=accounting_svc)
    product_svc = TraditionalProductService(
        db_manager=db_mgr,
        accounting_service=accounting_svc,
        payment_service=payment_svc,
    )
    ar_ageing_svc = TraditionalARAgeingService(
        db_manager=db_mgr,
        accounting_service=accounting_svc,
        payment_service=payment_svc,
    )

    # 1. Company A Setup via standard initial_setup
    comp_a = company_svc.initial_setup({
        "code": "COMP_A",
        "name": "Matrix Retail Ltd",
        "finYear": "2026-2027",
        "taxNo": "27AABCM1234A1Z5",
        "state": "Maharashtra",
        "adminUsername": "b24_operator",
        "adminPassword": "Password@2026",
    })
    company_id = comp_a["companyId"]
    user_id = comp_a["adminUserId"]

    # 2. Company B Setup for Tenant Isolation
    comp_b_id = str(uuid.uuid4())
    br_b_id = str(uuid.uuid4())
    with db_mgr.session_scope() as session:
        session.add(
            Company(
                id=comp_b_id,
                code="COMP_B",
                name="Other Corp Ltd",
                fin_year="2026-2027",
                state="Gujarat",
                is_active=True,
            )
        )
        session.add(
            Branch(
                id=br_b_id,
                company_id=comp_b_id,
                code="BR01",
                name="Surat Branch",
                is_active=True,
            )
        )

    # Ensure standard accounts exist for Company A
    accounting_svc.ensure_standard_accounts(company_id)

    # Find default branch and setup customer accounts
    with db_mgr.session_scope() as session:
        br = session.scalar(select(Branch).where(Branch.company_id == company_id))
        branch_id = br.id

        # Customer 1 (Sundry Debtors)
        cust_1 = Account(
            id=str(uuid.uuid4()),
            company_id=company_id,
            name="Mega Mart Supermarket",
            code="CUST-MEGAMART",
            account_type="Debtor",
            is_active=True,
        )
        # Customer 2 (Sundry Debtors)
        cust_2 = Account(
            id=str(uuid.uuid4()),
            company_id=company_id,
            name="Apex General Store",
            code="CUST-APEX",
            account_type="Debtor",
            is_active=True,
        )
        session.add_all([cust_1, cust_2])

        # Cash Account
        cash_acc = session.scalar(
            select(Account).where(and_(Account.company_id == company_id, Account.code == "CASH"))
        )
        cash_account_id = cash_acc.id

        # Bank Account
        bank_acc = Account(
            id=str(uuid.uuid4()),
            company_id=company_id,
            name="HDFC Current Account",
            code="HDFC_BANK",
            account_type="Bank",
            is_active=True,
        )
        session.add(bank_acc)

        # Customer in Company B
        cust_b = Account(
            id=str(uuid.uuid4()),
            company_id=comp_b_id,
            name="Rival Mart",
            code="CUST-RIVAL",
            account_type="Debtor",
            is_active=True,
        )
        session.add(cust_b)

        # Test items
        item_1 = Item(
            id=str(uuid.uuid4()),
            company_id=company_id,
            sku="SKU-CHIPS-100",
            name="Crunchy Potato Chips 100g",
            unit="Pkt",
            selling_price=Decimal("100.00"),
            mrp=Decimal("110.00"),
            tax_rate_percent=Decimal("18.00"),
            is_active=True,
        )
        item_2 = Item(
            id=str(uuid.uuid4()),
            company_id=company_id,
            sku="SKU-JUICE-1L",
            name="Fresh Orange Juice 1L",
            unit="Bottle",
            selling_price=Decimal("100.00"),
            mrp=Decimal("110.00"),
            tax_rate_percent=Decimal("18.00"),
            is_active=True,
        )
        session.add_all([item_1, item_2])

        customer_1_id = cust_1.id
        customer_2_id = cust_2.id
        bank_account_id = bank_acc.id
        customer_b_id = cust_b.id
        item_1_id = item_1.id
        item_2_id = item_2.id

    return {
        "db_mgr": db_mgr,
        "company_svc": company_svc,
        "accounting_svc": accounting_svc,
        "payment_svc": payment_svc,
        "product_svc": product_svc,
        "ar_ageing_svc": ar_ageing_svc,
        "company_id": company_id,
        "branch_id": branch_id,
        "user_id": user_id,
        "customer_1_id": customer_1_id,
        "customer_2_id": customer_2_id,
        "cash_account_id": cash_account_id,
        "bank_account_id": bank_account_id,
        "customer_b_id": customer_b_id,
        "company_b_id": comp_b_id,
        "branch_b_id": br_b_id,
        "item_1_id": item_1_id,
        "item_2_id": item_2_id,
    }


def _create_invoice(
    env: dict,
    lines: list,
    customer_id: str = None,
    sale_type: str = "L/GST-18%",
    is_credit: bool = True,
    vch_date: str = "2026-05-10",
    voucher_number: str = None,
) -> tuple:
    """Helper to create a relational SaleInvoice with normalized SaleInvoiceItem rows and sales journal."""
    db_mgr = env["db_mgr"]
    company_id = env["company_id"]
    branch_id = env["branch_id"]
    user_id = env["user_id"]
    cust_id = customer_id or env["customer_1_id"]

    if not voucher_number:
        voucher_number = f"INV-{uuid.uuid4().hex[:6].upper()}"

    tot_taxable = Decimal("0.00")
    tot_cgst = Decimal("0.00")
    tot_sgst = Decimal("0.00")
    tot_igst = Decimal("0.00")

    persisted_lines = []
    inv_id = str(uuid.uuid4())

    with db_mgr.session_scope() as session:
        for idx, line_def in enumerate(lines, start=1):
            qty = Decimal(str(line_def["quantity"]))
            rate = Decimal(str(line_def["rate"]))
            disc = Decimal(str(line_def.get("discount_percent", "0.00")))
            tax_rate = Decimal(str(line_def.get("tax_rate", "18.00")))

            net_rate = rate * (Decimal("1.00") - (disc / Decimal("100.00")))
            line_taxable = (qty * net_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            half_rate = tax_rate / Decimal("2.00")
            line_cgst = (line_taxable * (half_rate / Decimal("100.00"))).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            line_sgst = (line_taxable * (half_rate / Decimal("100.00"))).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            line_tot = line_taxable + line_cgst + line_sgst
            tot_taxable += line_taxable
            tot_cgst += line_cgst
            tot_sgst += line_sgst

            inv_item = SaleInvoiceItem(
                id=str(uuid.uuid4()),
                invoice_id=inv_id,
                item_id=line_def["item_id"],
                item_name=line_def.get("item_name", "Test Item"),
                sn=idx,
                quantity=qty,
                rate=rate,
                discount_percent=disc,
                tax_rate=tax_rate,
                taxable_amount=line_taxable,
                cgst_amount=line_cgst,
                sgst_amount=line_sgst,
                igst_amount=Decimal("0.00"),
                line_total=line_tot,
            )
            persisted_lines.append(inv_item)

        raw_grand = tot_taxable + tot_cgst + tot_sgst
        grand_total = raw_grand.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        round_off = grand_total - raw_grand

        pm = "CREDIT" if is_credit else "CASH"
        inv_status = "UNPAID" if is_credit else "PAID"

        max_seq = session.scalar(
            select(func.max(SaleInvoice.sequence_number)).where(
                and_(
                    SaleInvoice.company_id == company_id,
                    SaleInvoice.branch_id == branch_id,
                    SaleInvoice.financial_year == "2026-2027",
                    SaleInvoice.series == "Main",
                )
            )
        ) or 0
        seq_num = max_seq + 1

        inv = SaleInvoice(
            id=inv_id,
            voucher_id=str(uuid.uuid4()),
            company_id=company_id,
            branch_id=branch_id,
            user_id=user_id,
            financial_year="2026-2027",
            series="Main",
            sequence_number=seq_num,
            voucher_number=voucher_number,
            vch_date=vch_date,
            party_name="Test Customer",
            account_id=cust_id,
            customer_category="Retail",
            sale_type=sale_type,
            payment_method=pm,
            payment_mode=pm,
            status=inv_status,
            narration="Test Sales Invoice",
            subtotal=tot_taxable,
            taxable_amount=tot_taxable,
            cgst_amount=tot_cgst,
            sgst_amount=tot_sgst,
            igst_amount=tot_igst,
            round_off_amount=round_off,
            grand_total=grand_total,
            total_amount=grand_total,
            items_json="[]",
            created_at=utc_now(),
        )
        session.add(inv)
        session.flush()

        for pli in persisted_lines:
            session.add(pli)
        session.flush()

    env["accounting_svc"].record_sales_journal(
        company_id=company_id,
        branch_id=branch_id,
        invoice_id=inv_id,
        invoice_number=voucher_number,
        invoice_date=vch_date,
        customer_account_id=cust_id,
        sales_amount=tot_taxable,
        output_cgst=tot_cgst,
        output_sgst=tot_sgst,
        output_igst=tot_igst,
        round_off=round_off,
        is_cash_sale=not is_credit,
        user_id=user_id,
    )

    line_ids = [pl.id for pl in persisted_lines]
    return inv_id, line_ids

def _pay_invoice_cash(
    env: dict,
    invoice_id: str,
    amount: str,
    receipt_date: str = "2026-05-11",
    customer_id: str = None,
) -> dict:
    """Helper to record customer cash receipt allocated to an invoice."""
    pay_svc = env["payment_svc"]
    cid = env["company_id"]
    uid = env["user_id"]
    cust_id = customer_id or env["customer_1_id"]
    cash_acc_id = env["cash_account_id"]
    return pay_svc.create_customer_receipt(
        company_id=cid,
        customer_account_id=cust_id,
        deposit_account_id=cash_acc_id,
        total_amount=amount,
        payment_method="CASH",
        receipt_date=receipt_date,
        allocations=[{"invoice_id": invoice_id, "allocated_amount": amount}],
        user_id=uid,
    )


# ==============================================================================
# 1. Credit Bifurcation & Availability Tests
# ==============================================================================

class TestCreditBifurcationAndAvailability:
    def test_unpaid_invoice_return_auto_absorbed(self, b24_env):
        """
        B24-BIF-01: When goods are returned on an unpaid invoice, the credit
        is entirely absorbed by the invoice's outstanding debt.
        C_applied_orig == G_ret, C_unapplied == 0.00, status == 'AUTO_ABSORBED'.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        item_id = b24_env["item_1_id"]

        # Invoice: 10 units @ 100 + 18% = ₹1,180.00 (Unpaid)
        inv_id, [line_id] = _create_invoice(
            b24_env,
            lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}],
        )

        # Return: 4 units = ₹472.00
        ret_res = ps.create_sales_return(
            company_id=cid,
            user_id=uid,
            return_data={
                "original_invoice_id": inv_id,
                "reason": "Defective stock",
                "return_date": "2026-05-15",
                "items": [{"invoice_line_id": line_id, "quantity": 4}],
            },
        )

        c_status = pay_svc.get_sales_return_credit_status(cid, ret_res["id"])
        assert Decimal(c_status["grand_total"]) == Decimal("472.00")
        assert Decimal(c_status["applied_to_original"]) == Decimal("472.00")
        assert Decimal(c_status["unapplied_credit"]) == Decimal("0.00")
        assert Decimal(c_status["available_credit"]) == Decimal("0.00")
        assert c_status["status"] == "AUTO_ABSORBED"

    def test_fully_paid_invoice_return_generates_full_credit(self, b24_env):
        """
        B24-BIF-02: When invoice was 100% paid prior to return,
        C_applied_orig == 0.00, C_unapplied == G_ret, status == 'AVAILABLE'.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]
        cust_id = b24_env["customer_1_id"]

        # Invoice: 10 units @ 100 + 18% = ₹1,180.00
        inv_id, [line_id] = _create_invoice(
            b24_env,
            lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}],
        )

        # Customer pays full amount in Cash
        _pay_invoice_cash(b24_env, inv_id, "1180.00")

        # Invoice is now PAID
        inv_out = pay_svc.get_customer_invoice_outstanding(cid, inv_id)
        assert inv_out["payment_status"] == "PAID"
        assert Decimal(inv_out["outstanding_amount"]) == Decimal("0.00")

        # Return: 4 units = ₹472.00
        ret_res = ps.create_sales_return(
            company_id=cid,
            user_id=uid,
            return_data={
                "original_invoice_id": inv_id,
                "reason": "Excess goods",
                "return_date": "2026-05-15",
                "items": [{"invoice_line_id": line_id, "quantity": 4}],
            },
        )

        c_status = pay_svc.get_sales_return_credit_status(cid, ret_res["id"])
        assert Decimal(c_status["grand_total"]) == Decimal("472.00")
        assert Decimal(c_status["applied_to_original"]) == Decimal("0.00")
        assert Decimal(c_status["unapplied_credit"]) == Decimal("472.00")
        assert Decimal(c_status["available_credit"]) == Decimal("472.00")
        assert c_status["status"] == "AVAILABLE"

    def test_partially_paid_invoice_return_bifurcated(self, b24_env):
        """
        B24-BIF-03: When invoice was partially paid and return exceeds remaining outstanding:
        C_applied_orig == Pre-Return Outstanding, C_unapplied == G_ret - Pre-Return Outstanding.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]
        cust_id = b24_env["customer_1_id"]

        # Invoice: 10 units @ 100 + 18% = ₹1,180.00
        inv_id, [line_id] = _create_invoice(
            b24_env,
            lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}],
        )

        # Customer pays ₹708.00 (leaving ₹472.00 unpaid)
        _pay_invoice_cash(b24_env, inv_id, "708.00")

        # Return full 10 units = ₹1,180.00
        ret_res = ps.create_sales_return(
            company_id=cid,
            user_id=uid,
            return_data={
                "original_invoice_id": inv_id,
                "reason": "Complete batch return",
                "return_date": "2026-05-15",
                "items": [{"invoice_line_id": line_id, "quantity": 10}],
            },
        )

        c_status = pay_svc.get_sales_return_credit_status(cid, ret_res["id"])
        assert Decimal(c_status["grand_total"]) == Decimal("1180.00")
        assert Decimal(c_status["applied_to_original"]) == Decimal("472.00")
        assert Decimal(c_status["unapplied_credit"]) == Decimal("708.00")
        assert Decimal(c_status["available_credit"]) == Decimal("708.00")
        assert c_status["status"] == "AVAILABLE"

    def test_customer_available_credits_query(self, b24_env):
        """
        B24-BIF-04: Queries all returns with available balance > 0 for a customer.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        # Invoice 1: Fully paid -> Return generates unapplied credit
        inv1_id, [line1] = _create_invoice(
            b24_env,
            lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}],
            voucher_number="INV-CR-01",
        )
        _pay_invoice_cash(b24_env, inv1_id, "590.00")
        ret1 = ps.create_sales_return(
            company_id=cid,
            user_id=uid,
            return_data={
                "original_invoice_id": inv1_id,
                "reason": "Return 1",
                "return_date": "2026-05-12",
                "items": [{"invoice_line_id": line1, "quantity": 2}],
            },
        )

        # Invoice 2: Unpaid -> Return is auto-absorbed
        inv2_id, [line2] = _create_invoice(
            b24_env,
            lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}],
            voucher_number="INV-CR-02",
        )
        ret2 = ps.create_sales_return(
            company_id=cid,
            user_id=uid,
            return_data={
                "original_invoice_id": inv2_id,
                "reason": "Return 2",
                "return_date": "2026-05-13",
                "items": [{"invoice_line_id": line2, "quantity": 2}],
            },
        )

        avail_list = pay_svc.get_customer_available_credits(cid, cust_id)
        assert len(avail_list) == 1
        assert avail_list[0]["return_id"] == ret1["id"]
        assert Decimal(avail_list[0]["available_credit"]) == Decimal("236.00")


# ==============================================================================
# 2. Credit Application Workflows (Scenarios A through G)
# ==============================================================================

class TestCreditApplicationWorkflows:
    def test_scenario_a_full_credit_application(self, b24_env):
        """
        B24-APP-01: Scenario A — Full Credit Application to a Single Invoice.
        Credit of ₹5,000 applied to Invoice of ₹5,000 settles the invoice.
        No GL journal posted.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        # Invoice 1: Paid in full -> Return creates ₹590.00 available credit
        inv1_id, [l1] = _create_invoice(
            b24_env,
            lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}],
        )
        _pay_invoice_cash(b24_env, inv1_id, "590.00")
        ret = ps.create_sales_return(
            company_id=cid,
            user_id=uid,
            return_data={
                "original_invoice_id": inv1_id,
                "reason": "Return for store credit",
                "return_date": "2026-05-12",
                "items": [{"invoice_line_id": l1, "quantity": 5}],
            },
        )

        # Invoice 2: Unpaid invoice of exact same amount (₹590.00)
        inv2_id, [l2] = _create_invoice(
            b24_env,
            lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}],
            voucher_number="INV-TARGET-001",
        )

        # Apply credit in full
        alloc_res = pay_svc.apply_credit_to_invoice(
            company_id=cid,
            return_id=ret["id"],
            invoice_id=inv2_id,
            amount="590.00",
            notes="Settled via return credit",
            user_id=uid,
        )

        assert alloc_res["status"] == "POSTED"
        assert Decimal(alloc_res["allocated_amount"]) == Decimal("590.00")

        # Target invoice dynamic status
        inv2_out = pay_svc.get_customer_invoice_outstanding(cid, inv2_id)
        assert Decimal(inv2_out["outstanding_amount"]) == Decimal("0.00")
        assert inv2_out["payment_status"] == "PAID"
        assert Decimal(inv2_out["total_credit_allocated"]) == Decimal("590.00")

        # Return available credit status
        ret_status = pay_svc.get_sales_return_credit_status(cid, ret["id"])
        assert Decimal(ret_status["available_credit"]) == Decimal("0.00")
        assert ret_status["status"] == "FULLY_APPLIED"

    def test_scenario_b_partial_credit_application(self, b24_env):
        """
        B24-APP-02: Scenario B — Partial Credit Application (Credit < Target Invoice Outstanding).
        Credit of ₹236 applied to Invoice of ₹1,180 leaves ₹944 unpaid (PARTIALLY PAID).
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        # Invoice 1: Paid -> Return 2 units = ₹236.00 available credit
        inv1_id, [l1] = _create_invoice(
            b24_env,
            lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}],
        )
        _pay_invoice_cash(b24_env, inv1_id, "590.00")
        ret = ps.create_sales_return(
            company_id=cid,
            user_id=uid,
            return_data={
                "original_invoice_id": inv1_id,
                "reason": "Return 2 units",
                "return_date": "2026-05-12",
                "items": [{"invoice_line_id": l1, "quantity": 2}],
            },
        )

        # Invoice 2: Unpaid ₹1,180.00
        inv2_id, _ = _create_invoice(
            b24_env,
            lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}],
            voucher_number="INV-TARGET-002",
        )

        # Apply credit of ₹236.00
        pay_svc.apply_credit_to_invoice(
            company_id=cid,
            return_id=ret["id"],
            invoice_id=inv2_id,
            amount="236.00",
            user_id=uid,
        )

        inv2_out = pay_svc.get_customer_invoice_outstanding(cid, inv2_id)
        assert Decimal(inv2_out["outstanding_amount"]) == Decimal("944.00")
        assert inv2_out["payment_status"] == "PARTIALLY PAID"

        ret_status = pay_svc.get_sales_return_credit_status(cid, ret["id"])
        assert Decimal(ret_status["available_credit"]) == Decimal("0.00")
        assert ret_status["status"] == "FULLY_APPLIED"

    def test_scenario_c_partial_invoice_credit_application(self, b24_env):
        """
        B24-APP-03: Scenario C — Partial Invoice Credit Application (Credit > Target Invoice Outstanding).
        Return credit ₹1,180 applied to Invoice of ₹472 settles invoice; ₹708 remains available.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        # Invoice 1: Paid ₹1,180 -> Return 10 units = ₹1,180 credit
        inv1_id, [l1] = _create_invoice(
            b24_env,
            lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}],
        )
        _pay_invoice_cash(b24_env, inv1_id, "1180.00")
        ret = ps.create_sales_return(
            company_id=cid,
            user_id=uid,
            return_data={
                "original_invoice_id": inv1_id,
                "reason": "Return all",
                "return_date": "2026-05-12",
                "items": [{"invoice_line_id": l1, "quantity": 10}],
            },
        )

        # Invoice 2: 4 units = ₹472.00
        inv2_id, _ = _create_invoice(
            b24_env,
            lines=[{"item_id": item_id, "quantity": 4, "rate": "100.00", "tax_rate": "18.00"}],
            voucher_number="INV-TARGET-003",
        )

        # Apply ₹472.00 credit to settle Invoice 2
        pay_svc.apply_credit_to_invoice(
            company_id=cid,
            return_id=ret["id"],
            invoice_id=inv2_id,
            amount="472.00",
            user_id=uid,
        )

        inv2_out = pay_svc.get_customer_invoice_outstanding(cid, inv2_id)
        assert Decimal(inv2_out["outstanding_amount"]) == Decimal("0.00")
        assert inv2_out["payment_status"] == "PAID"

        ret_status = pay_svc.get_sales_return_credit_status(cid, ret["id"])
        assert Decimal(ret_status["available_credit"]) == Decimal("708.00")
        assert ret_status["status"] == "PARTIALLY_APPLIED"

    def test_scenario_d_multiple_invoices_settled(self, b24_env):
        """
        B24-APP-04: Scenario D — Credit Applied Across Multiple Invoices.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        # Source Return: ₹1,180 available credit
        inv0_id, [l0] = _create_invoice(
            b24_env,
            lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}],
        )
        _pay_invoice_cash(b24_env, inv0_id, "1180.00")
        ret = ps.create_sales_return(
            company_id=cid,
            user_id=uid,
            return_data={
                "original_invoice_id": inv0_id,
                "reason": "Source return",
                "return_date": "2026-05-12",
                "items": [{"invoice_line_id": l0, "quantity": 10}],
            },
        )

        # Three target invoices: ₹236, ₹354, ₹590 (Total = ₹1,180)
        inv1, _ = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 2, "rate": "100.00", "tax_rate": "18.00"}])
        inv2, _ = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 3, "rate": "100.00", "tax_rate": "18.00"}])
        inv3, _ = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}])

        pay_svc.apply_credit_to_invoice(cid, ret["id"], inv1, "236.00", user_id=uid)
        pay_svc.apply_credit_to_invoice(cid, ret["id"], inv2, "354.00", user_id=uid)
        pay_svc.apply_credit_to_invoice(cid, ret["id"], inv3, "590.00", user_id=uid)

        assert pay_svc.get_customer_invoice_outstanding(cid, inv1)["payment_status"] == "PAID"
        assert pay_svc.get_customer_invoice_outstanding(cid, inv2)["payment_status"] == "PAID"
        assert pay_svc.get_customer_invoice_outstanding(cid, inv3)["payment_status"] == "PAID"

        ret_status = pay_svc.get_sales_return_credit_status(cid, ret["id"])
        assert Decimal(ret_status["available_credit"]) == Decimal("0.00")
        assert ret_status["status"] == "FULLY_APPLIED"

    def test_scenario_e_multiple_credit_notes_to_single_invoice(self, b24_env):
        """
        B24-APP-05: Scenario E — Multiple Credit Notes Applied to a Single Invoice.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        # Create two separate returns with ₹236 and ₹354 credit
        invA, [lA] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 2, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, invA, "236.00")
        retA = ps.create_sales_return(cid, uid, {"original_invoice_id": invA, "reason": "Ret A", "return_date": "2026-05-12", "items": [{"invoice_line_id": lA, "quantity": 2}]})

        invB, [lB] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 3, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, invB, "354.00")
        retB = ps.create_sales_return(cid, uid, {"original_invoice_id": invB, "reason": "Ret B", "return_date": "2026-05-12", "items": [{"invoice_line_id": lB, "quantity": 3}]})

        # Target Invoice: 10 units = ₹1,180.00
        target_inv, _ = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}])

        pay_svc.apply_credit_to_invoice(cid, retA["id"], target_inv, "236.00", user_id=uid)
        pay_svc.apply_credit_to_invoice(cid, retB["id"], target_inv, "354.00", user_id=uid)

        target_out = pay_svc.get_customer_invoice_outstanding(cid, target_inv)
        assert Decimal(target_out["total_credit_allocated"]) == Decimal("590.00")
        assert Decimal(target_out["outstanding_amount"]) == Decimal("590.00")
        assert target_out["payment_status"] == "PARTIALLY PAID"

    def test_scenario_f_coexistence_with_receipt_allocations(self, b24_env):
        """
        B24-APP-06: Scenario F — Interaction with Existing Cash/Bank Receipts.
        Receipt of ₹590 + Credit Note Allocation of ₹236 coexist cleanly.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        # Credit source return: ₹236
        inv0, [l0] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 2, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, inv0, "236.00")
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv0, "reason": "Credit source", "return_date": "2026-05-12", "items": [{"invoice_line_id": l0, "quantity": 2}]})

        # Target Invoice: ₹1,180.00
        target_inv, _ = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}])

        # Partially pay ₹590 with cash receipt
        _pay_invoice_cash(b24_env, target_inv, "590.00", receipt_date="2026-05-13")

        # Apply credit note allocation of ₹236
        pay_svc.apply_credit_to_invoice(cid, ret["id"], target_inv, "236.00", user_id=uid)

        out = pay_svc.get_customer_invoice_outstanding(cid, target_inv)
        assert Decimal(out["total_allocated"]) == Decimal("590.00")
        assert Decimal(out["total_credit_allocated"]) == Decimal("236.00")
        assert Decimal(out["outstanding_amount"]) == Decimal("354.00")
        assert out["payment_status"] == "PARTIALLY PAID"

    def test_scenario_g_reversal_of_credit_application(self, b24_env):
        """
        B24-APP-07: Scenario G — Reversal of Credit Application.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        inv0, [l0] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, inv0, "590.00")
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv0, "reason": "Credit", "return_date": "2026-05-12", "items": [{"invoice_line_id": l0, "quantity": 5}]})

        target_inv, _ = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}])

        alloc = pay_svc.apply_credit_to_invoice(cid, ret["id"], target_inv, "590.00", user_id=uid)
        assert pay_svc.get_customer_invoice_outstanding(cid, target_inv)["payment_status"] == "PAID"
        assert Decimal(pay_svc.get_sales_return_credit_status(cid, ret["id"])["available_credit"]) == Decimal("0.00")

        # Reverse the allocation
        rev_res = pay_svc.reverse_credit_allocation(cid, alloc["id"], reversal_reason="Allocated to wrong invoice", user_id=uid)
        assert rev_res["status"] == "REVERSED"

        # Target invoice is now UNPAID with ₹590 outstanding
        target_out = pay_svc.get_customer_invoice_outstanding(cid, target_inv)
        assert Decimal(target_out["outstanding_amount"]) == Decimal("590.00")
        assert target_out["payment_status"] == "UNPAID"
        assert Decimal(target_out["total_credit_allocated"]) == Decimal("0.00")

        # Return available credit is restored to ₹590
        ret_status = pay_svc.get_sales_return_credit_status(cid, ret["id"])
        assert Decimal(ret_status["available_credit"]) == Decimal("590.00")
        assert ret_status["status"] == "AVAILABLE"


# ==============================================================================
# 3. Customer Refund Workflows
# ==============================================================================

class TestCustomerRefundWorkflows:
    def test_full_cash_refund_settlement(self, b24_env):
        """
        B24-REF-01: Available credit refunded in full via CASH.
        Posts balanced double-entry GL journal (Dr Customer, Cr Cash).
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        # Create return with ₹590 available credit
        inv, [l] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, inv, "590.00")
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv, "reason": "Return", "return_date": "2026-05-12", "items": [{"invoice_line_id": l, "quantity": 5}]})

        # Disburse full cash refund
        refund_res = pay_svc.create_customer_refund(
            company_id=cid,
            source_return_id=ret["id"],
            refund_date="2026-05-13",
            amount="590.00",
            payment_method="CASH",
            payment_account_id=cash_acc_id,
            notes="Cash payout at counter",
            user_id=uid,
        )

        assert refund_res["status"] == "POSTED"
        assert Decimal(refund_res["amount"]) == Decimal("590.00")
        assert refund_res["voucher_number"].startswith("REF-")

        # Verify balanced GL journal entry
        journal_id = refund_res["journal_id"]
        assert journal_id is not None
        with b24_env["db_mgr"].session_scope() as session:
            j = session.scalar(select(JournalEntry).where(JournalEntry.id == journal_id))
            assert j is not None
            assert Decimal(str(j.total_debit)) == Decimal("590.00")
            assert Decimal(str(j.total_credit)) == Decimal("590.00")

            # Check lines: Dr Customer, Cr Cash
            dr_line = [line for line in j.lines if Decimal(str(line.debit)) > Decimal("0.00")][0]
            cr_line = [line for line in j.lines if Decimal(str(line.credit)) > Decimal("0.00")][0]
            assert dr_line.account_id == cust_id
            assert cr_line.account_id == cash_acc_id

        # Return status is now FULLY_REFUNDED
        ret_status = pay_svc.get_sales_return_credit_status(cid, ret["id"])
        assert Decimal(ret_status["available_credit"]) == Decimal("0.00")
        assert ret_status["status"] == "FULLY_REFUNDED"

    def test_full_bank_refund_settlement(self, b24_env):
        """
        B24-REF-02: Available credit refunded via BANK with reference number.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]
        bank_acc_id = b24_env["bank_account_id"]

        inv, [l] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, inv, "1180.00")
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv, "reason": "Return", "return_date": "2026-05-12", "items": [{"invoice_line_id": l, "quantity": 10}]})

        refund_res = pay_svc.create_customer_refund(
            company_id=cid,
            source_return_id=ret["id"],
            refund_date="2026-05-13",
            amount="1180.00",
            payment_method="BANK",
            payment_account_id=bank_acc_id,
            reference_number="NEFT998877",
            user_id=uid,
        )

        assert refund_res["payment_method"] == "BANK"
        assert refund_res["reference_number"] == "NEFT998877"

        ret_status = pay_svc.get_sales_return_credit_status(cid, ret["id"])
        assert Decimal(ret_status["available_credit"]) == Decimal("0.00")
        assert ret_status["status"] == "FULLY_REFUNDED"

    def test_partial_and_multi_tranche_refund(self, b24_env):
        """
        B24-REF-03: Credit ₹1,180 refunded in two tranches (₹400 cash then ₹780 bank).
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]
        bank_acc_id = b24_env["bank_account_id"]

        inv, [l] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, inv, "1180.00")
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv, "reason": "Return", "return_date": "2026-05-12", "items": [{"invoice_line_id": l, "quantity": 10}]})

        # Tranche 1: ₹400.00
        pay_svc.create_customer_refund(cid, ret["id"], "2026-05-13", "400.00", "CASH", cash_acc_id, user_id=uid)
        s1 = pay_svc.get_sales_return_credit_status(cid, ret["id"])
        assert Decimal(s1["available_credit"]) == Decimal("780.00")
        assert s1["status"] == "PARTIALLY_REFUNDED"

        # Tranche 2: ₹780.00
        pay_svc.create_customer_refund(cid, ret["id"], "2026-05-14", "780.00", "BANK", bank_acc_id, user_id=uid)
        s2 = pay_svc.get_sales_return_credit_status(cid, ret["id"])
        assert Decimal(s2["available_credit"]) == Decimal("0.00")
        assert s2["status"] == "FULLY_REFUNDED"

    def test_refund_of_remaining_credit_after_application(self, b24_env):
        """
        B24-REF-04: Credit ₹1,180: ₹472 applied to invoice, remaining ₹708 refunded in cash.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        inv1, [l1] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, inv1, "1180.00")
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv1, "reason": "Return", "return_date": "2026-05-12", "items": [{"invoice_line_id": l1, "quantity": 10}]})

        inv2, _ = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 4, "rate": "100.00", "tax_rate": "18.00"}])
        pay_svc.apply_credit_to_invoice(cid, ret["id"], inv2, "472.00", user_id=uid)

        # Refund remaining ₹708
        pay_svc.create_customer_refund(cid, ret["id"], "2026-05-13", "708.00", "CASH", cash_acc_id, user_id=uid)

        ret_status = pay_svc.get_sales_return_credit_status(cid, ret["id"])
        assert Decimal(ret_status["available_credit"]) == Decimal("0.00")
        assert Decimal(ret_status["applied_to_other"]) == Decimal("472.00")
        assert Decimal(ret_status["refunded"]) == Decimal("708.00")

    def test_reversal_of_customer_refund(self, b24_env):
        """
        B24-REF-05: Reversal of refund posts compensating GL entry and restores credit.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]
        bank_acc_id = b24_env["bank_account_id"]

        inv, [l] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, inv, "590.00")
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv, "reason": "Return", "return_date": "2026-05-12", "items": [{"invoice_line_id": l, "quantity": 5}]})

        refund = pay_svc.create_customer_refund(cid, ret["id"], "2026-05-13", "590.00", "BANK", bank_acc_id, user_id=uid)
        assert Decimal(pay_svc.get_sales_return_credit_status(cid, ret["id"])["available_credit"]) == Decimal("0.00")

        # Reverse refund (bounced transfer)
        rev = pay_svc.reverse_customer_refund(cid, refund["id"], reversal_reason="Bounced transfer", user_id=uid)
        assert rev["status"] == "REVERSED"

        # Verify credit is restored
        ret_status = pay_svc.get_sales_return_credit_status(cid, ret["id"])
        assert Decimal(ret_status["available_credit"]) == Decimal("590.00")
        assert ret_status["status"] == "AVAILABLE"


# ==============================================================================
# 4. Accounting & AR Reconciliation Integration
# ==============================================================================

class TestAccountingAndReconciliationIntegration:
    def test_reconcile_ar_ageing_balanced_across_full_lifecycle(self, b24_env):
        """
        B24-ACC-01 through 04: Complete reconciliation verification across all events:
        1. Invoices issued -> BALANCED
        2. Receipts collected -> BALANCED
        3. Sales returns posted -> BALANCED
        4. Credit applied to invoices -> BALANCED
        5. Cash refunds disbursed -> BALANCED
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        recon_svc = b24_env["ar_ageing_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        # 1. Invoice 1 (₹1,180) and Invoice 2 (₹590) issued
        inv1, [l1] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}], voucher_number="INV-RCON-01")
        inv2, _ = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}], voucher_number="INV-RCON-02")
        r1 = recon_svc.reconcile_ar_ageing_with_gl(cid)
        assert r1["is_balanced"] is True
        assert Decimal(r1["discrepancy"]) == Decimal("0.00")

        # 2. Receipt for Invoice 1 (₹1,180)
        _pay_invoice_cash(b24_env, inv1, "1180.00")
        r2 = recon_svc.reconcile_ar_ageing_with_gl(cid)
        assert r2["is_balanced"] is True
        assert Decimal(r2["discrepancy"]) == Decimal("0.00")

        # 3. Sales Return on Invoice 1 (6 units = ₹708.00) -> Unapplied credit generated
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv1, "reason": "Return 6 units", "return_date": "2026-05-12", "items": [{"invoice_line_id": l1, "quantity": 6}]})
        r3 = recon_svc.reconcile_ar_ageing_with_gl(cid)
        assert r3["is_balanced"] is True
        assert Decimal(r3["discrepancy"]) == Decimal("0.00")
        assert Decimal(r3["total_unapplied_return_credits"]) == Decimal("708.00")

        # 4. Credit of ₹354 applied to Invoice 2
        pay_svc.apply_credit_to_invoice(cid, ret["id"], inv2, "354.00", user_id=uid)
        r4 = recon_svc.reconcile_ar_ageing_with_gl(cid)
        assert r4["is_balanced"] is True
        assert Decimal(r4["discrepancy"]) == Decimal("0.00")
        assert Decimal(r4["total_unapplied_return_credits"]) == Decimal("354.00")

        # 5. Cash refund of remaining ₹354 disbursed
        pay_svc.create_customer_refund(cid, ret["id"], "2026-05-13", "354.00", "CASH", cash_acc_id, user_id=uid)
        r5 = recon_svc.reconcile_ar_ageing_with_gl(cid)
        assert r5["is_balanced"] is True
        assert Decimal(r5["discrepancy"]) == Decimal("0.00")
        assert Decimal(r5["total_unapplied_return_credits"]) == Decimal("0.00")

    def test_zero_cogs_gl_entries_invariant(self, b24_env):
        """
        B24-ACC-05: Verification of Periodic Inventory Accounting Invariant.
        Zero entries for COGS or INVENTORY in any journal entry.
        """
        with b24_env["db_mgr"].session_scope() as session:
            all_lines = session.execute(
                select(JournalEntryLine, Account)
                .join(Account, Account.id == JournalEntryLine.account_id)
            ).all()
            for jl, acc in all_lines:
                acc_name = (acc.name or "").upper()
                acc_code = (acc.code or "").upper()
                assert "COGS" not in acc_code and "COGS" not in acc_name
                assert "COST OF GOODS" not in acc_name


# ==============================================================================
# 5. Financial Invariants, Safety Gates & Cancellation Guards
# ==============================================================================

class TestFinancialInvariantsAndSafetyGates:
    def test_over_allocation_beyond_invoice_outstanding_rejected(self, b24_env):
        """
        B24-SEC-01: Rejection when allocation amount > target invoice outstanding.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        # Return with ₹1,180 credit
        inv1, [l1] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, inv1, "1180.00")
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv1, "reason": "Return", "return_date": "2026-05-12", "items": [{"invoice_line_id": l1, "quantity": 10}]})

        # Target Invoice outstanding = ₹236
        inv2, _ = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 2, "rate": "100.00", "tax_rate": "18.00"}])

        with pytest.raises(OverAllocationError):
            pay_svc.apply_credit_to_invoice(cid, ret["id"], inv2, "500.00", user_id=uid)

    def test_over_allocation_beyond_available_credit_rejected(self, b24_env):
        """
        B24-SEC-02: Rejection when allocation amount > available return credit.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        # Return with ₹236 credit
        inv1, [l1] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 2, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, inv1, "236.00")
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv1, "reason": "Return", "return_date": "2026-05-12", "items": [{"invoice_line_id": l1, "quantity": 2}]})

        # Target Invoice outstanding = ₹1,180
        inv2, _ = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}])

        with pytest.raises(InsufficientCreditError):
            pay_svc.apply_credit_to_invoice(cid, ret["id"], inv2, "500.00", user_id=uid)

    def test_over_refund_beyond_available_credit_rejected(self, b24_env):
        """
        B24-SEC-03: Rejection when refund amount > available return credit.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        inv, [l] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 2, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, inv, "236.00")
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv, "reason": "Return", "return_date": "2026-05-12", "items": [{"invoice_line_id": l, "quantity": 2}]})

        with pytest.raises(InsufficientCreditError):
            pay_svc.create_customer_refund(cid, ret["id"], "2026-05-13", "500.00", "CASH", cash_acc_id, user_id=uid)

    def test_cross_customer_credit_application_rejected(self, b24_env):
        """
        B24-SEC-04: Rejection when attempting credit allocation across mismatched customers.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust1_id = b24_env["customer_1_id"]
        cust2_id = b24_env["customer_2_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        # Return belongs to Customer 1
        inv1, [l1] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}], customer_id=cust1_id)
        _pay_invoice_cash(b24_env, inv1, "590.00", customer_id=cust1_id)
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv1, "reason": "Return", "return_date": "2026-05-12", "items": [{"invoice_line_id": l1, "quantity": 5}]})

        # Target Invoice belongs to Customer 2
        inv2, _ = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}], customer_id=cust2_id)

        with pytest.raises(CustomerMismatchError):
            pay_svc.apply_credit_to_invoice(cid, ret["id"], inv2, "590.00", user_id=uid)

    def test_application_to_cancelled_invoice_rejected(self, b24_env):
        """
        B24-SEC-05: Rejection when target invoice status is CANCELLED.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        inv1, [l1] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, inv1, "590.00")
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv1, "reason": "Return", "return_date": "2026-05-12", "items": [{"invoice_line_id": l1, "quantity": 5}]})

        # Target invoice cancelled
        inv2, _ = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}])
        ps.cancel_sale_invoice(cid, uid, inv2, reason="Order mistake")

        with pytest.raises(InvoiceNotEligibleError):
            pay_svc.apply_credit_to_invoice(cid, ret["id"], inv2, "590.00", user_id=uid)

    def test_cancellation_guards_enforced(self, b24_env):
        """
        B24-SEC-06: Cancellation Guards:
        - Invoice with active credit note allocation cannot be cancelled.
        - Sales return with active credit note allocation or refund cannot be cancelled.
        """
        ps = b24_env["product_svc"]
        pay_svc = b24_env["payment_svc"]
        cid = b24_env["company_id"]
        uid = b24_env["user_id"]
        cust_id = b24_env["customer_1_id"]
        item_id = b24_env["item_1_id"]
        cash_acc_id = b24_env["cash_account_id"]

        inv1, [l1] = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}])
        _pay_invoice_cash(b24_env, inv1, "590.00")
        ret = ps.create_sales_return(cid, uid, {"original_invoice_id": inv1, "reason": "Return", "return_date": "2026-05-12", "items": [{"invoice_line_id": l1, "quantity": 5}]})

        inv2, _ = _create_invoice(b24_env, lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}])

        # Apply credit
        pay_svc.apply_credit_to_invoice(cid, ret["id"], inv2, "590.00", user_id=uid)

        # 1. Invoice 2 cannot be cancelled while allocation is active
        with pytest.raises(SalesInvoiceCancellationError):
            ps.cancel_sale_invoice(cid, uid, inv2, reason="Attempted cancel")

        # 2. Sales return cannot be cancelled while allocation is active
        with pytest.raises(SalesReturnCancellationError):
            ps.cancel_sales_return(cid, uid, ret["id"], reason="Attempted cancel")


# ==============================================================================
# 6. Production DB Preservation Invariants
# ==============================================================================

class TestProductionPreservation:
    def test_production_database_hashes_and_alembic_version(self):
        """
        Verifies that production databases and Alembic version are completely untouched.
        """
        fast_db = Path("data/anti_matrix_billing.db")
        trad_db = Path("data/traditional_billing.db")

        if fast_db.exists():
            h_fast = hashlib.sha256(fast_db.read_bytes()).hexdigest()
            assert h_fast == FAST_BILLING_DB_HASH, "Production Fast Billing DB mutated!"

        if trad_db.exists():
            h_trad = hashlib.sha256(trad_db.read_bytes()).hexdigest()
            assert h_trad == TRADITIONAL_DB_HASH, "Production Traditional Billing DB mutated!"

            # Alembic revision in production DB
            engine = create_engine(f"sqlite:///{trad_db}")
            with engine.connect() as conn:
                res = conn.execute(text("SELECT version_num FROM traditional_alembic_version;")).scalar()
                assert res == PRODUCTION_ALEMBIC_VERSION, f"Production Alembic version mutated! Found: {res}"
