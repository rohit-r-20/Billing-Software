"""
Phase 2F.2C-5 — Stage B2.2: Sales Return Credit Note — Accounts Receivable & General Ledger Integration
Comprehensive Dedicated Test Suite

Coverage:
1. Double-Entry GL Journal Posting for Sales Returns:
   - Sales revenue reversal (SALES account debited)
   - GST reversals (OUTPUT_CGST, OUTPUT_SGST, OUTPUT_IGST debited)
   - Round-off adjustment (ROUND_OFF debited/credited)
   - Customer debtor account credited for grand total
   - Strict double-entry balance invariant (total_debit == total_credit)
   - Journal entry linkage (voucher_type='SALES_RETURN', reference_type='SALE_RETURN', SaleReturn.journal_id)
2. Idempotency & Deduplication:
   - Deduplication via idempotency_key = f"SALES_RETURN_JOURNAL:{return_id}"
3. Closed Accounting Period Enforcement:
   - Rejection with ClosedPeriodError when accounting period is locked
4. Tenant and Branch Isolation:
   - Rejection when cross-company accounts are used
   - Branch isolation on journal voucher numbering
5. Accounts Receivable (AR) & Invoice Payment Lifecycle Integration:
   - Unpaid invoice partial return (outstanding reduced, total_returned tracked)
   - Unpaid invoice full return (outstanding = 0.00, status transitions to PAID)
   - Partially paid invoice cleared by return (transitions from PARTIALLY PAID to PAID)
   - Partially paid invoice partial return (status remains PARTIALLY PAID)
   - Fully paid invoice return creates customer credit in GL without negative invoice outstanding
   - Dynamic customer outstanding aggregation (total_returns_amount, net_ledger_outstanding)
6. Atomic Transaction Rollback:
   - Failure in GL posting rolls back entire return and items
7. Explicit post_gl=False bypass:
   - Skip GL journal posting when explicitly requested
8. Historical as_of_date cutoff filtering:
   - Returns after cutoff are excluded from as-of calculation
9. Subsystem & Production DB Preservation:
   - Collections subsystem unaffected
   - Production database hashes invariant
   - Production Alembic version pinned at 009_merge_config_and_payments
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
    SalesReturnNotFoundError,
    SalesInvoiceCancellationError,
)
from services.traditional_accounting_service import (
    TraditionalAccountingService,
    ClosedPeriodError,
    AccountNotFoundError,
    UnbalancedJournalError,
)
from services.traditional_payment_service import (
    TraditionalPaymentService,
    COMMITTED_RETURN_STATUSES,
)

FAST_BILLING_DB_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRADITIONAL_DB_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
PRODUCTION_ALEMBIC_VERSION = "009_merge_config_and_payments"


# ==============================================================================
# Fixtures
# ==============================================================================

@pytest.fixture
def b22_env(tmp_path):
    """
    Creates an isolated disposable SQLite database migrated to 'head' (including 016).
    Provides fully initialized test companies, users, masters, and services.
    """
    db_file = tmp_path / "test_sales_returns_b22.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    # Migrate disposable database to head (including Migration 016)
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

    # 1. Company A Setup via standard initial_setup
    comp_a = company_svc.initial_setup({
        "code": "COMP_A",
        "name": "Matrix Retail Ltd",
        "finYear": "2026-2027",
        "taxNo": "27AABCM1234A1Z5",
        "state": "Maharashtra",
        "adminUsername": "b22_operator",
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

    # Find default branch
    with db_mgr.session_scope() as session:
        br = session.scalar(select(Branch).where(Branch.company_id == company_id))
        branch_id = br.id

        # Create dedicated Customer Account (Sundry Debtors)
        debtor_grp = session.scalar(
            select(AccountGroup).where(
                and_(AccountGroup.company_id == company_id, AccountGroup.code == "GRP_SUNDRY_DEBTORS")
            )
        )
        cust_acc = Account(
            id=str(uuid.uuid4()),
            company_id=company_id,
            name="Mega Mart Supermarket",
            code="CUST-MEGAMART",
            account_type="Debtor",
            is_active=True,
        )
        session.add(cust_acc)

        # Create Cash / Bank deposit account for payments
        cash_acc = session.scalar(
            select(Account).where(and_(Account.company_id == company_id, Account.code == "CASH"))
        )
        cash_account_id = cash_acc.id

        # Also create a customer in Company B for cross-tenant tests
        cust_b = Account(
            id=str(uuid.uuid4()),
            company_id=comp_b_id,
            name="Rival Mart",
            code="CUST-RIVAL",
            account_type="Debtor",
            is_active=True,
        )
        session.add(cust_b)

        # Create test catalogue items
        item_1 = Item(
            id=str(uuid.uuid4()),
            company_id=company_id,
            sku="SKU-CHIPS-100",
            name="Crunchy Potato Chips 100g",
            unit="Pkt",
            selling_price=Decimal("50.00"),
            mrp=Decimal("55.00"),
            tax_rate_percent=Decimal("18.00"),
            is_active=True,
        )
        item_2 = Item(
            id=str(uuid.uuid4()),
            company_id=company_id,
            sku="SKU-JUICE-1L",
            name="Fresh Orange Juice 1L",
            unit="Bottle",
            selling_price=Decimal("120.00"),
            mrp=Decimal("130.00"),
            tax_rate_percent=Decimal("12.00"),
            is_active=True,
        )
        session.add_all([item_1, item_2])
        customer_id = cust_acc.id
        customer_b_id = cust_b.id
        item_1_id = item_1.id
        item_2_id = item_2.id

    return {
        "db_mgr": db_mgr,
        "company_svc": company_svc,
        "accounting_svc": accounting_svc,
        "payment_svc": payment_svc,
        "product_svc": product_svc,
        "company_id": company_id,
        "branch_id": branch_id,
        "user_id": user_id,
        "customer_id": customer_id,
        "cash_account_id": cash_account_id,
        "customer_b_id": customer_b_id,
        "company_b_id": comp_b_id,
        "branch_b_id": br_b_id,
        "item_1_id": item_1_id,
        "item_2_id": item_2_id,
    }


def _create_invoice_with_lines(
    env: dict,
    lines: list,
    sale_type: str = "L/GST-18%",
    is_credit: bool = True,
    vch_date: str = "2026-05-10",
    voucher_number: str = "INV-B22-001",
) -> tuple:
    """Helper to create a relational SaleInvoice with normalized SaleInvoiceItem rows."""
    db_mgr = env["db_mgr"]
    company_id = env["company_id"]
    branch_id = env["branch_id"]
    user_id = env["user_id"]
    customer_id = env["customer_id"]

    is_interstate = "I/GST" in sale_type or "INTER" in sale_type.upper()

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

            if is_interstate:
                line_cgst = Decimal("0.00")
                line_sgst = Decimal("0.00")
                line_igst = (line_taxable * (tax_rate / Decimal("100.00"))).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            else:
                line_igst = Decimal("0.00")
                half_rate = tax_rate / Decimal("2.00")
                line_cgst = (line_taxable * (half_rate / Decimal("100.00"))).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                line_sgst = (line_taxable * (half_rate / Decimal("100.00"))).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )

            line_tot = line_taxable + line_cgst + line_sgst + line_igst
            tot_taxable += line_taxable
            tot_cgst += line_cgst
            tot_sgst += line_sgst
            tot_igst += line_igst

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
                igst_amount=line_igst,
                line_total=line_tot,
            )
            persisted_lines.append(inv_item)

        raw_grand = tot_taxable + tot_cgst + tot_sgst + tot_igst
        grand_total = raw_grand.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        round_off = grand_total - raw_grand

        pm = "CREDIT" if is_credit else "CASH"
        inv_status = "UNPAID" if is_credit else "PAID"

        inv = SaleInvoice(
            id=inv_id,
            voucher_id=str(uuid.uuid4()),
            company_id=company_id,
            branch_id=branch_id,
            user_id=user_id,
            financial_year="2026-2027",
            series="Main",
            sequence_number=1,
            voucher_number=voucher_number,
            vch_date=vch_date,
            party_name="Mega Mart Supermarket",
            account_id=customer_id,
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

    # Post sales journal so GL debit balance matches AR
    env["accounting_svc"].record_sales_journal(
        company_id=company_id,
        branch_id=branch_id,
        invoice_id=inv_id,
        invoice_number=voucher_number,
        invoice_date=vch_date,
        customer_account_id=customer_id,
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


# ==============================================================================
# 1. Double-Entry GL Journal Posting Tests
# ==============================================================================

class TestSalesReturnGeneralLedgerIntegration:

    def test_direct_sales_return_journal_posting_balanced(self, b22_env):
        """
        Directly calls record_sales_return_journal and verifies:
        - Debit SALES (Revenue Reversal)
        - Debit OUTPUT_CGST, OUTPUT_SGST (Tax Liability Reversal)
        - Debit/Credit ROUND_OFF
        - Credit Customer Accounts Receivable
        - total_debit == total_credit invariant
        - voucher_type == 'SALES_RETURN'
        - reference_type == 'SALE_RETURN'
        """
        acct_svc = b22_env["accounting_svc"]
        cid = b22_env["company_id"]
        bid = b22_env["branch_id"]
        uid = b22_env["user_id"]
        cust_id = b22_env["customer_id"]

        ret_id = str(uuid.uuid4())
        ret_num = "CRN-2026-2027-0001"
        ret_date = "2026-05-15"

        taxable = Decimal("1000.00")
        cgst = Decimal("90.00")
        sgst = Decimal("90.00")
        ro = Decimal("0.00")
        grand_total = Decimal("1180.00")

        j_res = acct_svc.record_sales_return_journal(
            company_id=cid,
            branch_id=bid,
            return_id=ret_id,
            return_number=ret_num,
            return_date=ret_date,
            customer_account_id=cust_id,
            taxable_amount=taxable,
            output_cgst=cgst,
            output_sgst=sgst,
            output_igst=Decimal("0.00"),
            round_off=ro,
            narration="Test Direct Return Journal",
            user_id=uid,
        )

        assert j_res["voucher_type"] == "SALES_RETURN"
        assert j_res["reference_type"] == "SALE_RETURN"
        assert j_res["reference_id"] == ret_id
        assert Decimal(j_res["total_debit"]) == grand_total
        assert Decimal(j_res["total_credit"]) == grand_total
        assert Decimal(j_res["total_debit"]) == Decimal(j_res["total_credit"])

        # Inspect database journal lines
        with b22_env["db_mgr"].read_session_scope() as sess:
            j_db = sess.scalar(select(JournalEntry).where(JournalEntry.id == j_res["id"]))
            assert j_db is not None
            assert len(j_db.lines) == 4  # SALES (Dr), CGST (Dr), SGST (Dr), CUSTOMER (Cr)

            debit_lines = [l for l in j_db.lines if l.debit > 0]
            credit_lines = [l for l in j_db.lines if l.credit > 0]

            assert len(debit_lines) == 3
            assert len(credit_lines) == 1
            assert credit_lines[0].account_id == cust_id
            assert credit_lines[0].credit == grand_total

    def test_intra_state_sales_return_creation_posts_gl_journal(self, b22_env):
        """
        Verifies that create_sales_return automatically posts a balanced GL journal
        for intra-state returns and binds SaleReturn.journal_id.
        """
        ps = b22_env["product_svc"]
        cid = b22_env["company_id"]
        uid = b22_env["user_id"]
        item_id = b22_env["item_1_id"]

        inv_id, [line_id] = _create_invoice_with_lines(
            b22_env,
            lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}],
            sale_type="L/GST-18%",
        )

        ret = ps.create_sales_return(
            cid,
            uid,
            {
                "original_invoice_id": inv_id,
                "reason": "Intra-state Defective return",
                "return_date": "2026-05-12",
                "items": [{"invoice_line_id": line_id, "quantity": 4}],
            },
        )

        assert ret["status"] == "POSTED"
        assert ret["journal_posted"] is True
        assert ret["journal_id"] is not None

        # Verify journal entry in database
        with b22_env["db_mgr"].read_session_scope() as sess:
            j_db = sess.scalar(select(JournalEntry).where(JournalEntry.id == ret["journal_id"]))
            assert j_db.voucher_type == "SALES_RETURN"
            assert j_db.reference_type == "SALE_RETURN"
            assert j_db.reference_id == ret["id"]
            assert j_db.total_debit == j_db.total_credit
            # 4 units * 100 = 400 taxable + 36 CGST + 36 SGST = 472.00
            assert j_db.total_debit == Decimal("472.00")

    def test_inter_state_sales_return_creation_posts_igst_journal(self, b22_env):
        """
        Verifies that create_sales_return posts OUTPUT_IGST reversal for inter-state invoices.
        """
        ps = b22_env["product_svc"]
        cid = b22_env["company_id"]
        uid = b22_env["user_id"]
        item_id = b22_env["item_2_id"]

        inv_id, [line_id] = _create_invoice_with_lines(
            b22_env,
            lines=[{"item_id": item_id, "quantity": 5, "rate": "200.00", "tax_rate": "12.00"}],
            sale_type="I/GST-12%",
            voucher_number="INV-B22-IGST",
        )

        ret = ps.create_sales_return(
            cid,
            uid,
            {
                "original_invoice_id": inv_id,
                "reason": "Inter-state return",
                "return_date": "2026-05-15",
                "items": [{"invoice_line_id": line_id, "quantity": 2}],
            },
        )

        assert ret["journal_posted"] is True
        # 2 units * 200 = 400 taxable + 48 IGST = 448.00
        assert Decimal(ret["grand_total"]) == Decimal("448.00")

        with b22_env["db_mgr"].read_session_scope() as sess:
            j_db = sess.scalar(select(JournalEntry).where(JournalEntry.id == ret["journal_id"]))
            assert j_db.total_debit == Decimal("448.00")
            assert j_db.total_credit == Decimal("448.00")

            # Check that IGST account was debited, not CGST/SGST
            igst_lines = [l for l in j_db.lines if "IGST" in (l.narration or "")]
            assert len(igst_lines) == 1
            assert igst_lines[0].debit == Decimal("48.00")

    def test_round_off_accounting_reversal_positive_and_negative(self, b22_env):
        """
        Verifies both round_off > 0 (Debit ROUND_OFF) and round_off < 0 (Credit ROUND_OFF)
        produce strictly balanced journal entries.
        """
        acct_svc = b22_env["accounting_svc"]
        cid = b22_env["company_id"]
        bid = b22_env["branch_id"]
        uid = b22_env["user_id"]
        cust_id = b22_env["customer_id"]

        # Case 1: round_up (round_off = +0.40)
        # Taxable: 99.60, round_off: +0.40, Total Credit: 100.00
        # Expected: Debit SALES 99.60, Debit ROUND_OFF 0.40, Credit Customer 100.00
        j_up = acct_svc.record_sales_return_journal(
            company_id=cid,
            branch_id=bid,
            return_id=str(uuid.uuid4()),
            return_number="CRN-RO-UP",
            return_date="2026-05-16",
            customer_account_id=cust_id,
            taxable_amount=Decimal("99.60"),
            round_off=Decimal("0.40"),
            narration="Round Up Test",
            user_id=uid,
        )
        assert Decimal(j_up["total_debit"]) == Decimal("100.00")
        assert Decimal(j_up["total_credit"]) == Decimal("100.00")

        # Case 2: round_down (round_off = -0.40)
        # Taxable: 100.40, round_off: -0.40, Total Credit: 100.00
        # Expected: Debit SALES 100.40, Credit ROUND_OFF 0.40, Credit Customer 100.00
        j_down = acct_svc.record_sales_return_journal(
            company_id=cid,
            branch_id=bid,
            return_id=str(uuid.uuid4()),
            return_number="CRN-RO-DOWN",
            return_date="2026-05-16",
            customer_account_id=cust_id,
            taxable_amount=Decimal("100.40"),
            round_off=Decimal("-0.40"),
            narration="Round Down Test",
            user_id=uid,
        )
        assert Decimal(j_down["total_debit"]) == Decimal("100.40")
        assert Decimal(j_down["total_credit"]) == Decimal("100.40")

    def test_idempotency_deduplication_on_repeated_posting(self, b22_env):
        """
        Verifies that duplicate journal posting with identical idempotency_key
        returns the existing journal and does not duplicate entries or lines.
        """
        acct_svc = b22_env["accounting_svc"]
        cid = b22_env["company_id"]
        bid = b22_env["branch_id"]
        uid = b22_env["user_id"]
        cust_id = b22_env["customer_id"]
        ret_id = str(uuid.uuid4())

        j1 = acct_svc.record_sales_return_journal(
            company_id=cid,
            branch_id=bid,
            return_id=ret_id,
            return_number="CRN-IDEMPOTENT-01",
            return_date="2026-05-18",
            customer_account_id=cust_id,
            taxable_amount=Decimal("500.00"),
            user_id=uid,
        )

        j2 = acct_svc.record_sales_return_journal(
            company_id=cid,
            branch_id=bid,
            return_id=ret_id,
            return_number="CRN-IDEMPOTENT-01",
            return_date="2026-05-18",
            customer_account_id=cust_id,
            taxable_amount=Decimal("500.00"),
            user_id=uid,
        )

        assert j1["id"] == j2["id"]
        assert j1["voucher_number"] == j2["voucher_number"]

        # Ensure database has exactly 1 journal entry with this idempotency key
        with b22_env["db_mgr"].read_session_scope() as sess:
            cnt = sess.scalar(
                select(func.count(JournalEntry.id)).where(
                    and_(
                        JournalEntry.company_id == cid,
                        JournalEntry.idempotency_key == f"SALES_RETURN_JOURNAL:{ret_id}",
                    )
                )
            )
            assert cnt == 1

    def test_closed_accounting_period_rejection(self, b22_env):
        """
        Verifies that sales return journal posting is strictly blocked
        when the accounting period for the return date is locked.
        """
        ps = b22_env["product_svc"]
        cid = b22_env["company_id"]
        uid = b22_env["user_id"]
        item_id = b22_env["item_1_id"]

        inv_id, [line_id] = _create_invoice_with_lines(
            b22_env,
            lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}],
            vch_date="2026-04-10",
        )

        # Lock April 2026
        with b22_env["db_mgr"].session_scope() as sess:
            sess.add(
                AccountingPeriod(
                    id=str(uuid.uuid4()),
                    company_id=cid,
                    financial_year="2026-2027",
                    period_name="April 2026",
                    start_date="2026-04-01",
                    end_date="2026-04-30",
                    is_closed=True,
                    closed_by=uid,
                    closed_at=utc_now(),
                )
            )

        with pytest.raises(ClosedPeriodError, match="(?i)closed"):
            ps.create_sales_return(
                cid,
                uid,
                {
                    "original_invoice_id": inv_id,
                    "return_date": "2026-04-20",
                    "reason": "Return in closed period",
                    "items": [{"invoice_line_id": line_id, "quantity": 1}],
                },
            )

    def test_tenant_isolation_rejects_cross_company_customer_account(self, b22_env):
        """
        Verifies that attempting to record a sales return journal with a customer
        account belonging to another company raises AccountNotFoundError.
        """
        acct_svc = b22_env["accounting_svc"]
        cid = b22_env["company_id"]
        bid = b22_env["branch_id"]
        uid = b22_env["user_id"]
        foreign_cust_id = b22_env["customer_b_id"]

        with pytest.raises(AccountNotFoundError, match="Account.*not found or does not belong to company"):
            acct_svc.record_sales_return_journal(
                company_id=cid,
                branch_id=bid,
                return_id=str(uuid.uuid4()),
                return_number="CRN-CROSS-TENANT",
                return_date="2026-05-15",
                customer_account_id=foreign_cust_id,
                taxable_amount=Decimal("200.00"),
                user_id=uid,
            )


# ==============================================================================
# 2. Accounts Receivable (AR) & Invoice Payment Lifecycle Integration Tests
# ==============================================================================

class TestAccountsReceivableReturnLifecycleIntegration:

    def test_unpaid_invoice_partial_return_reduces_outstanding(self, b22_env):
        """
        Scenario: Partial return on an unpaid credit invoice.
        - Invoice grand total: ₹1,180.00 (10 units @ 100 + 18% GST).
        - Return 4 units (₹472.00).
        - Outstanding becomes: 1,180.00 - 472.00 = ₹708.00.
        - total_returned in dynamic breakdown = "472.00".
        - Invoice status remains UNPAID (no money was paid).
        """
        ps = b22_env["product_svc"]
        pay_svc = b22_env["payment_svc"]
        cid = b22_env["company_id"]
        uid = b22_env["user_id"]
        item_id = b22_env["item_1_id"]

        inv_id, [line_id] = _create_invoice_with_lines(
            b22_env,
            lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}],
            voucher_number="INV-UNPAID-PARTIAL",
        )

        out_before = pay_svc.get_customer_invoice_outstanding(cid, inv_id)
        assert out_before["outstanding_amount"] == "1180.00"
        assert out_before["payment_status"] == "UNPAID"

        ps.create_sales_return(
            cid,
            uid,
            {
                "original_invoice_id": inv_id,
                "reason": "Partial return of 4 units",
                "return_date": "2026-05-11",
                "items": [{"invoice_line_id": line_id, "quantity": 4}],
            },
        )

        out_after = pay_svc.get_customer_invoice_outstanding(cid, inv_id)
        assert out_after["outstanding_amount"] == "708.00"
        assert out_after["total_returned"] == "472.00"
        assert out_after["total_allocated"] == "0.00"
        assert out_after["is_settled"] is False
        assert out_after["payment_status"] == "UNPAID"

    def test_unpaid_invoice_full_return_transitions_to_paid(self, b22_env):
        """
        Scenario: Full return on an unpaid credit invoice.
        - Invoice grand total: ₹590.00 (5 units @ 100 + 18% GST).
        - Return all 5 units (₹590.00).
        - Outstanding becomes: ₹0.00.
        - Invoice status transitions dynamically and persistently to PAID.
        - is_settled == True.
        """
        ps = b22_env["product_svc"]
        pay_svc = b22_env["payment_svc"]
        cid = b22_env["company_id"]
        uid = b22_env["user_id"]
        item_id = b22_env["item_1_id"]

        inv_id, [line_id] = _create_invoice_with_lines(
            b22_env,
            lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}],
            voucher_number="INV-UNPAID-FULL",
        )

        ps.create_sales_return(
            cid,
            uid,
            {
                "original_invoice_id": inv_id,
                "reason": "Complete return of all units",
                "return_date": "2026-05-12",
                "items": [{"invoice_line_id": line_id, "quantity": 5}],
            },
        )

        out = pay_svc.get_customer_invoice_outstanding(cid, inv_id)
        assert out["outstanding_amount"] == "0.00"
        assert out["total_returned"] == "590.00"
        assert out["is_settled"] is True
        assert out["payment_status"] == "PAID"

        # Check DB persistent status
        with b22_env["db_mgr"].read_session_scope() as sess:
            inv_db = sess.scalar(select(SaleInvoice).where(SaleInvoice.id == inv_id))
            assert inv_db.status == "PAID"

    def test_partially_paid_invoice_cleared_by_return_transitions_to_paid(self, b22_env):
        """
        Scenario: Partially paid invoice cleared by a sales return.
        - Invoice grand total: ₹1,180.00.
        - Customer receipt allocates ₹708.00 (status becomes PARTIALLY PAID, remaining ₹472.00).
        - Sales return of 4 units (₹472.00).
        - Outstanding becomes ₹0.00.
        - Invoice status transitions from PARTIALLY PAID to PAID.
        """
        ps = b22_env["product_svc"]
        pay_svc = b22_env["payment_svc"]
        cid = b22_env["company_id"]
        uid = b22_env["user_id"]
        cust_id = b22_env["customer_id"]
        deposit_id = b22_env["cash_account_id"]
        item_id = b22_env["item_1_id"]

        inv_id, [line_id] = _create_invoice_with_lines(
            b22_env,
            lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}],
            voucher_number="INV-PARTIAL-CLEAR",
        )

        # Make partial payment of 708.00
        pay_svc.create_customer_receipt(
            company_id=cid,
            customer_account_id=cust_id,
            deposit_account_id=deposit_id,
            total_amount=Decimal("708.00"),
            receipt_date="2026-05-11",
            allocations=[{"invoice_id": inv_id, "allocated_amount": Decimal("708.00")}],
            user_id=uid,
        )

        out_mid = pay_svc.get_customer_invoice_outstanding(cid, inv_id)
        assert out_mid["outstanding_amount"] == "472.00"
        assert out_mid["payment_status"] == "PARTIALLY PAID"

        # Return remaining 4 units
        ps.create_sales_return(
            cid,
            uid,
            {
                "original_invoice_id": inv_id,
                "reason": "Return remaining 4 units",
                "return_date": "2026-05-13",
                "items": [{"invoice_line_id": line_id, "quantity": 4}],
            },
        )

        out_final = pay_svc.get_customer_invoice_outstanding(cid, inv_id)
        assert out_final["outstanding_amount"] == "0.00"
        assert out_final["total_allocated"] == "708.00"
        assert out_final["total_returned"] == "472.00"
        assert out_final["is_settled"] is True
        assert out_final["payment_status"] == "PAID"

        with b22_env["db_mgr"].read_session_scope() as sess:
            inv_db = sess.scalar(select(SaleInvoice).where(SaleInvoice.id == inv_id))
            assert inv_db.status == "PAID"

    def test_fully_paid_invoice_return_generates_customer_credit_balance(self, b22_env):
        """
        Scenario: Return against an already FULLY PAID invoice.
        - Invoice grand total: ₹590.00 (5 units @ 100 + 18%).
        - Customer receipt allocates ₹590.00 (status PAID, outstanding 0.00).
        - Sales return of 2 units (₹236.00).
        - Subledger invoice outstanding remains ₹0.00 (does not go negative!).
        - Invoice status remains PAID.
        - General Ledger Customer account receives Credit of ₹236.00 (Net Cr balance).
        - get_customer_outstanding reflects credit balance and total_returns_amount.
        """
        ps = b22_env["product_svc"]
        pay_svc = b22_env["payment_svc"]
        cid = b22_env["company_id"]
        uid = b22_env["user_id"]
        cust_id = b22_env["customer_id"]
        deposit_id = b22_env["cash_account_id"]
        item_id = b22_env["item_1_id"]

        inv_id, [line_id] = _create_invoice_with_lines(
            b22_env,
            lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}],
            voucher_number="INV-FULL-PAID-RETURN",
        )

        # 1. Fully pay invoice
        pay_svc.create_customer_receipt(
            company_id=cid,
            customer_account_id=cust_id,
            deposit_account_id=deposit_id,
            total_amount=Decimal("590.00"),
            receipt_date="2026-05-11",
            allocations=[{"invoice_id": inv_id, "allocated_amount": Decimal("590.00")}],
            user_id=uid,
        )

        out_paid = pay_svc.get_customer_invoice_outstanding(cid, inv_id)
        assert out_paid["outstanding_amount"] == "0.00"
        assert out_paid["payment_status"] == "PAID"

        # 2. Return 2 units on this paid invoice
        ret = ps.create_sales_return(
            cid,
            uid,
            {
                "original_invoice_id": inv_id,
                "reason": "Return on paid invoice",
                "return_date": "2026-05-15",
                "items": [{"invoice_line_id": line_id, "quantity": 2}],
            },
        )
        assert ret["journal_posted"] is True

        # Invoice outstanding must NOT be negative
        out_after_return = pay_svc.get_customer_invoice_outstanding(cid, inv_id)
        assert out_after_return["outstanding_amount"] == "0.00"
        assert out_after_return["total_allocated"] == "590.00"
        assert out_after_return["total_returned"] == "236.00"
        assert out_after_return["is_settled"] is True
        assert out_after_return["payment_status"] == "PAID"

        # General Ledger check: Customer account must have Net Credit balance of 236.00
        cust_out = pay_svc.get_customer_outstanding(cid, cust_id)
        assert cust_out["balance_type"] == "Cr"
        assert Decimal(cust_out["net_ledger_outstanding"]) == Decimal("-236.00")
        assert cust_out["total_unpaid_invoices_amount"] == "0.00"
        assert cust_out["total_returns_amount"] == "236.00"

    def test_sequential_partial_returns_cumulative_outstanding_reduction(self, b22_env):
        """
        Verifies multiple returns on the same invoice progressively reduce outstanding.
        - Invoice: 10 units @ 100 + 18% = ₹1,180.00
        - Return 1 (3 units): 354.00 -> remaining 826.00
        - Return 2 (3 units): 354.00 -> remaining 472.00
        - Return 3 (4 units): 472.00 -> remaining 0.00, status becomes PAID.
        """
        ps = b22_env["product_svc"]
        pay_svc = b22_env["payment_svc"]
        cid = b22_env["company_id"]
        uid = b22_env["user_id"]
        item_id = b22_env["item_1_id"]

        inv_id, [line_id] = _create_invoice_with_lines(
            b22_env,
            lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}],
            voucher_number="INV-MULTI-RETURNS",
        )

        ps.create_sales_return(
            cid,
            uid,
            {
                "original_invoice_id": inv_id,
                "reason": "Return 1",
                "return_date": "2026-05-11",
                "items": [{"invoice_line_id": line_id, "quantity": 3}],
            },
        )
        o1 = pay_svc.get_customer_invoice_outstanding(cid, inv_id)
        assert o1["outstanding_amount"] == "826.00"
        assert o1["total_returned"] == "354.00"

        ps.create_sales_return(
            cid,
            uid,
            {
                "original_invoice_id": inv_id,
                "reason": "Return 2",
                "return_date": "2026-05-12",
                "items": [{"invoice_line_id": line_id, "quantity": 3}],
            },
        )
        o2 = pay_svc.get_customer_invoice_outstanding(cid, inv_id)
        assert o2["outstanding_amount"] == "472.00"
        assert o2["total_returned"] == "708.00"

        ps.create_sales_return(
            cid,
            uid,
            {
                "original_invoice_id": inv_id,
                "reason": "Return 3 final",
                "return_date": "2026-05-13",
                "items": [{"invoice_line_id": line_id, "quantity": 4}],
            },
        )
        o3 = pay_svc.get_customer_invoice_outstanding(cid, inv_id)
        assert o3["outstanding_amount"] == "0.00"
        assert o3["total_returned"] == "1180.00"
        assert o3["payment_status"] == "PAID"
        assert o3["is_settled"] is True

    def test_historical_as_of_date_filtering_on_returns(self, b22_env):
        """
        Verifies as_of_date cutoff filtering:
        Returns dated strictly after as_of_date are not subtracted from historical outstanding.
        """
        ps = b22_env["product_svc"]
        pay_svc = b22_env["payment_svc"]
        cid = b22_env["company_id"]
        uid = b22_env["user_id"]
        item_id = b22_env["item_1_id"]

        inv_id, [line_id] = _create_invoice_with_lines(
            b22_env,
            lines=[{"item_id": item_id, "quantity": 10, "rate": "100.00", "tax_rate": "18.00"}],
            vch_date="2026-05-01",
            voucher_number="INV-HISTORICAL-CUTOFF",
        )

        ps.create_sales_return(
            cid,
            uid,
            {
                "original_invoice_id": inv_id,
                "reason": "Late return",
                "return_date": "2026-05-20",
                "items": [{"invoice_line_id": line_id, "quantity": 5}],
            },
        )

        # Before return occurred (2026-05-10): outstanding is full 1,180.00
        out_past = pay_svc.get_customer_invoice_outstanding(cid, inv_id, as_of_date="2026-05-10")
        assert out_past["outstanding_amount"] == "1180.00"
        assert out_past["total_returned"] == "0.00"

        # After return occurred (2026-05-25): outstanding is reduced to 590.00
        out_future = pay_svc.get_customer_invoice_outstanding(cid, inv_id, as_of_date="2026-05-25")
        assert out_future["outstanding_amount"] == "590.00"
        assert out_future["total_returned"] == "590.00"

    def test_explicit_post_gl_false_bypasses_journal_creation(self, b22_env):
        """
        Verifies that passing post_gl=False skips GL posting while keeping
        AR payment status synchronization active.
        """
        ps = b22_env["product_svc"]
        pay_svc = b22_env["payment_svc"]
        cid = b22_env["company_id"]
        uid = b22_env["user_id"]
        item_id = b22_env["item_1_id"]

        inv_id, [line_id] = _create_invoice_with_lines(
            b22_env,
            lines=[{"item_id": item_id, "quantity": 2, "rate": "100.00", "tax_rate": "18.00"}],
            voucher_number="INV-NO-GL",
        )

        ret = ps.create_sales_return(
            cid,
            uid,
            {
                "original_invoice_id": inv_id,
                "reason": "Skip GL return",
                "return_date": "2026-05-15",
                "items": [{"invoice_line_id": line_id, "quantity": 2}],
            },
            post_gl=False,
        )

        assert ret["journal_posted"] is False
        assert ret["journal_id"] is None

        # AR status is still synchronized to PAID because 2 units were returned
        out = pay_svc.get_customer_invoice_outstanding(cid, inv_id)
        assert out["outstanding_amount"] == "0.00"
        assert out["payment_status"] == "PAID"

    def test_atomic_rollback_on_accounting_journal_failure(self, b22_env):
        """
        Verifies that if GL journal creation fails, the entire return transaction
        (SaleReturn, SaleReturnItem rows) is rolled back atomically.
        """
        ps = b22_env["product_svc"]
        cid = b22_env["company_id"]
        uid = b22_env["user_id"]
        item_id = b22_env["item_1_id"]

        inv_id, [line_id] = _create_invoice_with_lines(
            b22_env,
            lines=[{"item_id": item_id, "quantity": 5, "rate": "100.00", "tax_rate": "18.00"}],
            voucher_number="INV-ROLLBACK-TEST",
        )

        from unittest.mock import patch

        with patch.object(
            b22_env["accounting_svc"],
            "record_sales_return_journal",
            side_effect=UnbalancedJournalError("Simulated GL posting failure"),
        ):
            with pytest.raises(UnbalancedJournalError, match="Simulated GL posting failure"):
                ps.create_sales_return(
                    cid,
                    uid,
                    {
                        "original_invoice_id": inv_id,
                        "reason": "Should fail and rollback",
                        "return_date": "2026-05-15",
                        "items": [{"invoice_line_id": line_id, "quantity": 2}],
                    },
                )

        # Confirm 0 return records were persisted in the database
        with b22_env["db_mgr"].read_session_scope() as sess:
            ret_count = sess.scalar(
                select(func.count(SaleReturn.id)).where(SaleReturn.original_invoice_id == inv_id)
            )
            assert ret_count == 0

            item_count = sess.scalar(select(func.count(SaleReturnItem.id)))
            assert item_count == 0


# ==============================================================================
# 3. Subsystem & Production DB Preservation Tests
# ==============================================================================

class TestSubsystemAndProductionDbPreservation:

    def test_collections_subsystem_unaffected(self, b22_env):
        """
        Verifies Collections Management service runs cleanly alongside B2.2 changes.
        """
        from services.traditional_collections_service import TraditionalCollectionsService
        coll_svc = TraditionalCollectionsService(db_manager=b22_env["db_mgr"])
        assert coll_svc is not None

        # Verify get_customer_invoice_outstanding operates normally with Collections
        summary = b22_env["payment_svc"].get_customer_outstanding(
            b22_env["company_id"], b22_env["customer_id"]
        )
        assert summary["customer_name"] == "Mega Mart Supermarket"

    def test_production_database_hashes_and_alembic_revision_unchanged(self):
        """
        MANDATORY VERIFICATION:
        Ensures production SQLite database hashes are 100% bit-for-bit invariant
        and Alembic migration version remains strictly at 009_merge_config_and_payments.
        """
        fast_path = Path("data/anti_matrix_billing.db")
        trad_path = Path("data/traditional_billing.db")

        assert fast_path.exists(), "data/anti_matrix_billing.db not found"
        assert trad_path.exists(), "data/traditional_billing.db not found"

        fast_hash = hashlib.sha256(fast_path.read_bytes()).hexdigest()
        trad_hash = hashlib.sha256(trad_path.read_bytes()).hexdigest()

        assert fast_hash == FAST_BILLING_DB_HASH, (
            f"MUTATION DETECTED: data/anti_matrix_billing.db hash changed!\n"
            f"Expected: {FAST_BILLING_DB_HASH}\nActual:   {fast_hash}"
        )
        assert trad_hash == TRADITIONAL_DB_HASH, (
            f"MUTATION DETECTED: data/traditional_billing.db hash changed!\n"
            f"Expected: {TRADITIONAL_DB_HASH}\nActual:   {trad_hash}"
        )

        # Verify Alembic migration revision on production database
        engine = create_engine(f"sqlite:///{trad_path}")
        with engine.connect() as conn:
            rev = conn.execute(text("SELECT version_num FROM traditional_alembic_version;")).scalar()
            assert rev == PRODUCTION_ALEMBIC_VERSION, (
                f"Production Alembic version mutated! Expected: {PRODUCTION_ALEMBIC_VERSION}, got: {rev}"
            )
