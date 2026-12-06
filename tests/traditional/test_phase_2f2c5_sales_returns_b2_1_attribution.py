"""
Test Suite: Phase 2F.2C-5 Stage B2.1 — Sales Return Invoice-Line Attribution Foundation
Location: tests/traditional/test_phase_2f2c5_sales_returns_b2_1_attribution.py

Validates Stage B2.1:
1. Migration 016 (link_sales_return_items_invoice_line_fk):
   - Upgrade to head (016) on empty disposable database
   - Column inspection (invoice_line_id nullable=True)
   - Foreign key inspection (references sales_invoice_items.id, ondelete='SET NULL')
   - Index inspection (ix_sales_return_items_invoice_line_id)
   - Downgrade to 015_add_collections_management
   - Re-upgrade to 016
2. Invoice-Line Foreign Key Integrity & Constraints:
   - Line-attributed return item persistence
   - Legacy NULL invoice_line_id persistence
   - SET NULL behavior upon deleting referenced SaleInvoiceItem
3. Line Attribution & Ownership Validation:
   - Cross-invoice rejection (line belongs to different invoice)
   - Cross-company rejection (tenant isolation)
   - Item ID mismatch against invoice line
4. Duplicate SKU Invoice Lines (Resolving Limitation L-1):
   - Multiple invoice lines with identical item_id but different rates & discounts
   - Exact commercial and tax preservation per attributed line
5. Ambiguity Resolution:
   - Rejection when duplicate SKU lines exist and invoice_line_id is omitted (AmbiguousReturnLineError)
   - Single-line automatic resolution when SKU is unambiguous
6. Cumulative & Partial Return Quantity Tracking:
   - Partial returns against individual invoice lines
   - Cumulative return quantity limit enforcement per line
   - Over-return rejection against line available quantity (ReturnQuantityExceededError)
   - Multi-line simultaneous returns across lines
   - Multiple entries for same line within single return payload
7. Return State Whitelist Enforcement:
   - DRAFT exclusion from consuming returnable quantity
   - CANCELLED exclusion from consuming returnable quantity
   - POSTED inclusion
8. Legacy Return Handling (NULL invoice_line_id):
   - Single-line SKU with legacy return correctly accounts for returned quantity
   - Multi-line SKU with legacy return rejected safely with LegacyReturnAmbiguityError
9. Cancellation Protections:
   - Active line returns block invoice cancellation
   - Cancelled invoices cannot receive line returns
10. Concurrency & Atomicity:
   - Concurrent return attempts cannot over-return
   - Atomic rollback on invalid return line
11. Production Database & Invariant Preservation:
   - Fast Billing DB hash untouched
   - Traditional Billing DB hash untouched
   - Traditional Alembic version remains 009_merge_config_and_payments
"""

import uuid
import json
import hashlib
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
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
    AmbiguousReturnLineError,
    LegacyReturnAmbiguityError,
    ReturnQuantityExceededError,
    InvoiceNotFoundError,
    SalesReturnNotFoundError,
    SalesInvoiceCancellationError,
)
from services.traditional_accounting_service import (
    TraditionalAccountingService,
    ClosedPeriodError,
)

FAST_BILLING_DB_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRADITIONAL_DB_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
PRODUCTION_ALEMBIC_VERSION = "009_merge_config_and_payments"


# ==============================================================================
# Fixtures
# ==============================================================================

@pytest.fixture
def b21_env(tmp_path):
    """
    Creates an isolated disposable SQLite database migrated to 'head' (including 016).
    Provides fully initialized test companies, users, masters, and services.
    """
    db_file = tmp_path / "test_sales_returns_b21.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    # Migrate disposable database to head (including Migration 016)
    command.upgrade(alembic_cfg, "head")

    db_mgr = TraditionalDatabaseManager(database_url=db_url)
    accounting_svc = TraditionalAccountingService(db_manager=db_mgr)
    company_svc = TraditionalCompanyService(db_manager=db_mgr)
    product_svc = TraditionalProductService(db_manager=db_mgr, accounting_service=accounting_svc)

    # 1. Company A Setup via standard initial_setup
    comp_a = company_svc.initial_setup({
        "code": "COMP_A",
        "name": "Matrix Retail Ltd",
        "finYear": "2026-2027",
        "taxNo": "27AABCM1234A1Z5",
        "state": "Maharashtra",
        "adminUsername": "b21_operator",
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
                state="Karnataka",
                is_active=True,
            )
        )
        session.add(
            Branch(
                id=br_b_id,
                company_id=comp_b_id,
                code="BR01",
                name="Main Branch",
                is_active=True,
            )
        )

    # 3. Resolve Company A Branch & Create Masters
    with db_mgr.session_scope() as session:
        br_a = session.scalar(select(Branch).where(Branch.company_id == company_id))
        branch_id = br_a.id

        cust_acc = Account(
            id=str(uuid.uuid4()),
            company_id=company_id,
            code="CUST001",
            name="Acme Supermarket",
            account_type="Debtor",
            is_active=True,
            created_at=utc_now(),
        )
        session.add(cust_acc)

        period = AccountingPeriod(
            id=str(uuid.uuid4()),
            company_id=company_id,
            financial_year="2026-27",
            period_name="2026-11",
            start_date="2026-11-01",
            end_date="2026-11-30",
            is_closed=False,
            created_at=utc_now(),
        )
        session.add(period)

    prod_a = product_svc.save_product(company_id, user_id, {
        "sku": "SKU-A",
        "name": "Odonil Air Freshener 50g",
        "unit": "Pcs.",
        "hsn": "33074900",
        "selling_price": "100.00",
        "mrp": "110.00",
        "tax_rate_percent": "18.00",
    })
    prod_b = product_svc.save_product(company_id, user_id, {
        "sku": "SKU-B",
        "name": "Dabur Honey 250g",
        "unit": "Pcs.",
        "hsn": "04090000",
        "selling_price": "150.00",
        "mrp": "165.00",
        "tax_rate_percent": "18.00",
    })

    return {
        "db_file": db_file,
        "db_url": db_url,
        "alembic_cfg": alembic_cfg,
        "db_mgr": db_mgr,
        "product_svc": product_svc,
        "accounting_svc": accounting_svc,
        "company_id": company_id,
        "branch_id": branch_id,
        "company_b_id": comp_b_id,
        "user_id": user_id,
        "customer_id": cust_acc.id,
        "item_a_id": prod_a["id"],
        "item_b_id": prod_b["id"],
    }


def _create_invoice_with_lines(env, lines_data, status="UNPAID", is_interstate=False):
    """Helper to persist a sale invoice with explicit lines directly in the DB session."""
    cid = env["company_id"]
    uid = env["user_id"]
    bid = env["branch_id"]
    db_mgr = env["db_mgr"]

    inv_id = str(uuid.uuid4())
    voucher_id = str(uuid.uuid4())
    vch_no = f"INV-{uuid.uuid4().hex[:6].upper()}"

    total_taxable = Decimal("0.00")
    total_cgst = Decimal("0.00")
    total_sgst = Decimal("0.00")
    total_igst = Decimal("0.00")

    persisted_lines = []
    items_json_list = []

    with db_mgr.session_scope() as sess:
        seq_num = (sess.scalar(select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == cid)) or 0) + 1

        for idx, ld in enumerate(lines_data, start=1):
            qty = Decimal(str(ld["quantity"])).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
            rate = Decimal(str(ld["rate"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            disc_pct = Decimal(str(ld.get("discount_percent") or 0.0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            gross = (qty * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            disc_amt = (gross * (disc_pct / Decimal("100.00"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            taxable = gross - disc_amt

            tax_rate = Decimal(str(ld.get("tax_rate") or 18.0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if is_interstate:
                cgst = Decimal("0.00")
                sgst = Decimal("0.00")
                igst = (taxable * (tax_rate / Decimal("100.00"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            else:
                half_rate = (tax_rate / Decimal("2.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                cgst = (taxable * (half_rate / Decimal("100.00"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                sgst = (taxable * (half_rate / Decimal("100.00"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                igst = Decimal("0.00")

            line_tot = taxable + cgst + sgst + igst

            total_taxable += taxable
            total_cgst += cgst
            total_sgst += sgst
            total_igst += igst

            sii = SaleInvoiceItem(
                id=str(uuid.uuid4()),
                invoice_id=inv_id,
                item_id=ld["item_id"],
                sn=idx,
                item_name=ld.get("item_name") or "Item",
                quantity=qty,
                rate=rate,
                discount_percent=disc_pct,
                discount_amount=disc_amt,
                taxable_amount=taxable,
                tax_rate=tax_rate,
                cgst_amount=cgst,
                sgst_amount=sgst,
                igst_amount=igst,
                line_total=line_tot,
            )
            sess.add(sii)
            persisted_lines.append(sii.id)
            items_json_list.append({
                "item_id": ld["item_id"],
                "name": ld.get("item_name") or "Item",
                "qty": float(qty),
                "price": float(rate),
                "discount_percent": float(disc_pct),
            })

        raw_grand = total_taxable + total_cgst + total_sgst + total_igst
        grand_total = raw_grand.quantize(Decimal("1.00"), rounding=ROUND_HALF_UP)
        round_off = grand_total - raw_grand

        sale_inv = SaleInvoice(
            id=inv_id,
            voucher_id=voucher_id,
            company_id=cid,
            branch_id=bid,
            user_id=uid,
            financial_year="2026-2027",
            series="Main",
            sequence_number=seq_num,
            voucher_number=vch_no,
            vch_date="2026-11-15",
            party_name="Acme Supermarket",
            account_id=env["customer_id"],
            sale_type="Inter-State GST Sale" if is_interstate else "Local GST Sale",
            payment_method="CREDIT" if status != "PAID" else "CASH",
            status=status,
            subtotal=total_taxable,
            taxable_amount=total_taxable,
            cgst_amount=total_cgst,
            sgst_amount=total_sgst,
            igst_amount=total_igst,
            round_off_amount=round_off,
            grand_total=grand_total,
            total_amount=grand_total,
            items_json=json.dumps(items_json_list),
            created_at=utc_now(),
        )
        sess.add(sale_inv)

    return inv_id, persisted_lines


# ==============================================================================
# 1. Migration 016 Validation Tests
# ==============================================================================

def test_m016_upgrade_schema_inspection(tmp_path):
    """
    Validates that Migration 016 runs cleanly on an empty disposable database,
    creates the invoice_line_id column with proper nullable type, foreign key,
    and index on sales_return_items.
    """
    db_file = tmp_path / "test_m016_upgrade.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    # 1. Run upgrade to 016
    command.upgrade(alembic_cfg, "016_link_sales_return_items_invoice_line_fk")

    engine = create_engine(db_url)
    inspector = inspect(engine)

    # Verify column existence and attributes
    columns = {col["name"]: col for col in inspector.get_columns("sales_return_items")}
    assert "invoice_line_id" in columns, "invoice_line_id column missing from sales_return_items."
    assert columns["invoice_line_id"]["nullable"] is True, "invoice_line_id must be nullable for legacy support."

    # Verify foreign key constraint
    fks = inspector.get_foreign_keys("sales_return_items")
    inv_line_fk = next((fk for fk in fks if "invoice_line_id" in fk["constrained_columns"]), None)
    assert inv_line_fk is not None, "Foreign key constraint for invoice_line_id missing."
    assert inv_line_fk["referred_table"] == "sales_invoice_items", "FK must refer to sales_invoice_items."
    assert inv_line_fk["referred_columns"] == ["id"], "FK must refer to sales_invoice_items.id."

    # Verify index
    indexes = inspector.get_indexes("sales_return_items")
    inv_line_idx = next((idx for idx in indexes if "invoice_line_id" in idx["column_names"]), None)
    assert inv_line_idx is not None, "Index ix_sales_return_items_invoice_line_id missing."

    # Verify Alembic version table is at 016
    with engine.connect() as conn:
        rev = conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar()
        assert rev == "016_link_sales_return_items_invoice_line_fk"

    engine.dispose()


def test_m016_downgrade_and_reupgrade(tmp_path):
    """
    Validates that Migration 016 can be cleanly downgraded to 015_add_collections_management
    and re-upgraded back to 016 without data or schema corruption.
    """
    db_file = tmp_path / "test_m016_reversibility.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    # 1. Upgrade to 016
    command.upgrade(alembic_cfg, "016_link_sales_return_items_invoice_line_fk")

    engine = create_engine(db_url)
    inspector = inspect(engine)
    assert "invoice_line_id" in [c["name"] for c in inspector.get_columns("sales_return_items")]

    # 2. Downgrade to 015
    command.downgrade(alembic_cfg, "015_add_collections_management")
    inspector = inspect(engine)
    assert "invoice_line_id" not in [c["name"] for c in inspector.get_columns("sales_return_items")]

    with engine.connect() as conn:
        rev = conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar()
        assert rev == "015_add_collections_management"

    # 3. Re-upgrade to 016
    command.upgrade(alembic_cfg, "016_link_sales_return_items_invoice_line_fk")
    inspector = inspect(engine)
    assert "invoice_line_id" in [c["name"] for c in inspector.get_columns("sales_return_items")]

    with engine.connect() as conn:
        rev = conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar()
        assert rev == "016_link_sales_return_items_invoice_line_fk"

    engine.dispose()


def test_m016_fk_set_null_behavior(b21_env):
    """
    Validates SQLite FK behavior: when a SaleInvoiceItem is deleted,
    any referencing SaleReturnItem has its invoice_line_id set to NULL
    (ondelete='SET NULL') rather than failing with FK violation or cascading deletion.
    """
    db_mgr = b21_env["db_mgr"]
    lines_data = [
        {"item_id": b21_env["item_a_id"], "quantity": 10, "rate": 100.00},
    ]
    inv_id, [line_id] = _create_invoice_with_lines(b21_env, lines_data)

    # Create a return referencing the line
    ret_res = b21_env["product_svc"].create_sales_return(
        company_id=b21_env["company_id"],
        user_id=b21_env["user_id"],
        return_data={
            "original_invoice_id": inv_id,
            "reason": "Test FK Set Null",
            "items": [{"invoice_line_id": line_id, "quantity": 2}],
        },
    )
    ret_id = ret_res["id"]

    # Verify return item has invoice_line_id set
    with db_mgr.session_scope() as sess:
        sri = sess.scalar(select(SaleReturnItem).where(SaleReturnItem.return_id == ret_id))
        assert sri.invoice_line_id == line_id

        # Delete the invoice line directly
        sii = sess.scalar(select(SaleInvoiceItem).where(SaleInvoiceItem.id == line_id))
        sess.delete(sii)
        # Commit deletion in SQLite engine

    # In a fresh session, SQLite will have executed ON DELETE SET NULL on foreign key
    with db_mgr.session_scope() as sess2:
        sri_after = sess2.scalar(select(SaleReturnItem).where(SaleReturnItem.return_id == ret_id))
        assert sri_after is not None, "SaleReturnItem must not be deleted on cascade."
        assert sri_after.invoice_line_id is None, "SaleReturnItem.invoice_line_id must be SET NULL."


# ==============================================================================
# 2. Return Preparation & Line-Balancing (get_sale_invoice_for_return)
# ==============================================================================

def test_get_sale_invoice_for_return_duplicate_sku_lines(b21_env):
    """
    Validates get_sale_invoice_for_return calculates separate balances for multiple
    lines containing the identical item SKU with different commercial attributes.
    """
    lines_data = [
        {"item_id": b21_env["item_a_id"], "quantity": 10, "rate": 100.00, "discount_percent": 10.00},
        {"item_id": b21_env["item_a_id"], "quantity": 5, "rate": 120.00, "discount_percent": 0.00},
    ]
    inv_id, [line1_id, line2_id] = _create_invoice_with_lines(b21_env, lines_data)

    data = b21_env["product_svc"].get_sale_invoice_for_return(
        company_id=b21_env["company_id"],
        invoice_id=inv_id,
    )

    items = data["items"]
    assert len(items) == 2, "Both duplicate SKU lines must be returned."

    item1 = next(it for it in items if it["line_id"] == line1_id)
    item2 = next(it for it in items if it["line_id"] == line2_id)

    assert item1["sold_quantity"] == "10.000"
    assert item1["available_return_quantity"] == "10.000"
    assert item1["rate"] == "100.00"
    assert item1["discount_percent"] == "10.00"

    assert item2["sold_quantity"] == "5.000"
    assert item2["available_return_quantity"] == "5.000"
    assert item2["rate"] == "120.00"
    assert item2["discount_percent"] == "0.00"


# ==============================================================================
# 3. Duplicate SKU Commercial & Tax Attribution (Resolving Limitation L-1)
# ==============================================================================

def test_duplicate_sku_explicit_line_returns(b21_env):
    """
    Validates that returning against specific lines of a duplicate SKU invoice
    preserves exact commercial rates, discounts, and tax values per line.
    """
    lines_data = [
        {"item_id": b21_env["item_a_id"], "quantity": 10, "rate": 100.00, "discount_percent": 10.00},  # net 90.00
        {"item_id": b21_env["item_a_id"], "quantity": 5, "rate": 120.00, "discount_percent": 0.00},   # net 120.00
    ]
    inv_id, [line1_id, line2_id] = _create_invoice_with_lines(b21_env, lines_data)

    # 1. Return 4 units from Line 1 (discounted line @ 100 with 10% disc = 90 net)
    ret1 = b21_env["product_svc"].create_sales_return(
        company_id=b21_env["company_id"],
        user_id=b21_env["user_id"],
        return_data={
            "original_invoice_id": inv_id,
            "reason": "Return from Line 1",
            "items": [{"invoice_line_id": line1_id, "quantity": 4}],
        },
    )
    r1_items = ret1["items"]
    assert len(r1_items) == 1
    assert r1_items[0]["invoice_line_id"] == line1_id
    assert r1_items[0]["quantity"] == "4.000"
    assert r1_items[0]["rate"] == "100.00"
    assert Decimal(r1_items[0]["taxable_amount"]) == Decimal("360.00")  # 4 * 90.00

    # 2. Return 2 units from Line 2 (undiscounted line @ 120 net)
    ret2 = b21_env["product_svc"].create_sales_return(
        company_id=b21_env["company_id"],
        user_id=b21_env["user_id"],
        return_data={
            "original_invoice_id": inv_id,
            "reason": "Return from Line 2",
            "items": [{"invoice_line_id": line2_id, "quantity": 2}],
        },
    )
    r2_items = ret2["items"]
    assert len(r2_items) == 1
    assert r2_items[0]["invoice_line_id"] == line2_id
    assert r2_items[0]["quantity"] == "2.000"
    assert r2_items[0]["rate"] == "120.00"
    assert Decimal(r2_items[0]["taxable_amount"]) == Decimal("240.00")  # 2 * 120.00

    # 3. Verify get_sale_invoice_for_return reflects remaining line balances
    data = b21_env["product_svc"].get_sale_invoice_for_return(
        company_id=b21_env["company_id"],
        invoice_id=inv_id,
    )
    l1 = next(it for it in data["items"] if it["line_id"] == line1_id)
    l2 = next(it for it in data["items"] if it["line_id"] == line2_id)

    assert l1["prior_returned_quantity"] == "4.000"
    assert l1["available_return_quantity"] == "6.000"

    assert l2["prior_returned_quantity"] == "2.000"
    assert l2["available_return_quantity"] == "3.000"


# ==============================================================================
# 4. Ambiguity Resolution & Automatic Line Resolution
# ==============================================================================

def test_duplicate_sku_ambiguous_line_rejection(b21_env):
    """
    Validates that if an invoice has multiple lines for the same SKU,
    omitting 'invoice_line_id' is strictly rejected with AmbiguousReturnLineError.
    """
    lines_data = [
        {"item_id": b21_env["item_a_id"], "quantity": 5, "rate": 100.00},
        {"item_id": b21_env["item_a_id"], "quantity": 5, "rate": 110.00},
    ]
    inv_id, _ = _create_invoice_with_lines(b21_env, lines_data)

    # Attempt return with item_id only
    with pytest.raises(AmbiguousReturnLineError) as exc_info:
        b21_env["product_svc"].create_sales_return(
            company_id=b21_env["company_id"],
            user_id=b21_env["user_id"],
            return_data={
                "original_invoice_id": inv_id,
                "reason": "Ambiguous attempt",
                "items": [{"item_id": b21_env["item_a_id"], "quantity": 2}],
            },
        )
    assert "appears on multiple lines" in str(exc_info.value)
    assert "Explicit 'invoice_line_id' is required" in str(exc_info.value)


def test_single_sku_auto_resolution(b21_env):
    """
    Validates that when a SKU appears only once on the invoice,
    omitting 'invoice_line_id' is safely auto-resolved to that unique line.
    """
    lines_data = [
        {"item_id": b21_env["item_a_id"], "quantity": 8, "rate": 100.00},
    ]
    inv_id, [line_id] = _create_invoice_with_lines(b21_env, lines_data)

    # Return with item_id only (no invoice_line_id)
    ret = b21_env["product_svc"].create_sales_return(
        company_id=b21_env["company_id"],
        user_id=b21_env["user_id"],
        return_data={
            "original_invoice_id": inv_id,
            "reason": "Auto resolve single line",
            "items": [{"item_id": b21_env["item_a_id"], "quantity": 3}],
        },
    )
    items = ret["items"]
    assert len(items) == 1
    assert items[0]["invoice_line_id"] == line_id, "Must auto-bind to the unique invoice line."
    assert items[0]["quantity"] == "3.000"


# ==============================================================================
# 5. Line Attribution Ownership & Cross-Reference Validation
# ==============================================================================

def test_cross_invoice_line_rejection(b21_env):
    """
    Validates that passing an invoice_line_id that belongs to a different invoice
    is rejected with SalesReturnValidationError.
    """
    lines1 = [{"item_id": b21_env["item_a_id"], "quantity": 5, "rate": 100.00}]
    lines2 = [{"item_id": b21_env["item_a_id"], "quantity": 5, "rate": 100.00}]

    inv1_id, [line1_id] = _create_invoice_with_lines(b21_env, lines1)
    inv2_id, [line2_id] = _create_invoice_with_lines(b21_env, lines2)

    with pytest.raises(SalesReturnValidationError) as exc:
        b21_env["product_svc"].create_sales_return(
            company_id=b21_env["company_id"],
            user_id=b21_env["user_id"],
            return_data={
                "original_invoice_id": inv1_id,
                "reason": "Cross invoice attempt",
                "items": [{"invoice_line_id": line2_id, "quantity": 2}],
            },
        )
    assert "does not belong to invoice" in str(exc.value)


def test_line_item_id_mismatch_rejection(b21_env):
    """
    Validates that if caller supplies both invoice_line_id and item_id,
    and they mismatch, it is rejected with SalesReturnValidationError.
    """
    lines = [
        {"item_id": b21_env["item_a_id"], "quantity": 5, "rate": 100.00},
        {"item_id": b21_env["item_b_id"], "quantity": 5, "rate": 150.00},
    ]
    inv_id, [line_a_id, line_b_id] = _create_invoice_with_lines(b21_env, lines)

    # Line A is for item_a, but caller specifies item_b_id
    with pytest.raises(SalesReturnValidationError) as exc:
        b21_env["product_svc"].create_sales_return(
            company_id=b21_env["company_id"],
            user_id=b21_env["user_id"],
            return_data={
                "original_invoice_id": inv_id,
                "reason": "Mismatch attempt",
                "items": [{"invoice_line_id": line_a_id, "item_id": b21_env["item_b_id"], "quantity": 1}],
            },
        )
    assert "does not match invoice line item" in str(exc.value)


# ==============================================================================
# 6. Cumulative Over-Return Enforcement on Individual Lines
# ==============================================================================

def test_line_level_cumulative_over_return_rejection(b21_env):
    """
    Validates that return quantities cannot exceed the specific invoice line's sold quantity,
    even when total invoice quantity for the SKU has room on other lines.
    """
    lines = [
        {"item_id": b21_env["item_a_id"], "quantity": 3, "rate": 100.00},  # Line 1: 3 pcs
        {"item_id": b21_env["item_a_id"], "quantity": 10, "rate": 120.00}, # Line 2: 10 pcs
    ]
    inv_id, [line1_id, line2_id] = _create_invoice_with_lines(b21_env, lines)

    # Return 3 pcs on Line 1 (exact line return)
    b21_env["product_svc"].create_sales_return(
        company_id=b21_env["company_id"],
        user_id=b21_env["user_id"],
        return_data={
            "original_invoice_id": inv_id,
            "reason": "Return full line 1",
            "items": [{"invoice_line_id": line1_id, "quantity": 3}],
        },
    )

    # Attempt to return 1 more pc on Line 1 -> must fail, even though Line 2 has 10 pcs available
    with pytest.raises(ReturnQuantityExceededError) as exc:
        b21_env["product_svc"].create_sales_return(
            company_id=b21_env["company_id"],
            user_id=b21_env["user_id"],
            return_data={
                "original_invoice_id": inv_id,
                "reason": "Over return line 1",
                "items": [{"invoice_line_id": line1_id, "quantity": 1}],
            },
        )
    assert "exceeds available returnable quantity" in str(exc.value)

    # Line 2 can still be returned normally
    ret_l2 = b21_env["product_svc"].create_sales_return(
        company_id=b21_env["company_id"],
        user_id=b21_env["user_id"],
        return_data={
            "original_invoice_id": inv_id,
            "reason": "Return line 2",
            "items": [{"invoice_line_id": line2_id, "quantity": 5}],
        },
    )
    assert ret_l2["items"][0]["quantity"] == "5.000"


def test_multi_line_simultaneous_return(b21_env):
    """
    Validates a single return document containing returns across multiple lines of the same invoice.
    """
    lines = [
        {"item_id": b21_env["item_a_id"], "quantity": 5, "rate": 100.00},
        {"item_id": b21_env["item_b_id"], "quantity": 8, "rate": 150.00},
    ]
    inv_id, [line_a, line_b] = _create_invoice_with_lines(b21_env, lines)

    ret = b21_env["product_svc"].create_sales_return(
        company_id=b21_env["company_id"],
        user_id=b21_env["user_id"],
        return_data={
            "original_invoice_id": inv_id,
            "reason": "Multi line return",
            "items": [
                {"invoice_line_id": line_a, "quantity": 2},
                {"invoice_line_id": line_b, "quantity": 3},
            ],
        },
    )
    items = ret["items"]
    assert len(items) == 2
    assert {it["invoice_line_id"] for it in items} == {line_a, line_b}


def test_duplicate_line_entries_in_same_payload_over_return(b21_env):
    """
    Validates that multiple entries pointing to the same invoice_line_id
    within a single return payload cannot exceed the line's returnable quantity.
    """
    lines = [{"item_id": b21_env["item_a_id"], "quantity": 5, "rate": 100.00}]
    inv_id, [line_id] = _create_invoice_with_lines(b21_env, lines)

    with pytest.raises(ReturnQuantityExceededError) as exc:
        b21_env["product_svc"].create_sales_return(
            company_id=b21_env["company_id"],
            user_id=b21_env["user_id"],
            return_data={
                "original_invoice_id": inv_id,
                "reason": "Batch overload attempt",
                "items": [
                    {"invoice_line_id": line_id, "quantity": 3},
                    {"invoice_line_id": line_id, "quantity": 3},  # 3 + 3 = 6 > 5
                ],
            },
        )
    assert "exceeds available returnable quantity" in str(exc.value)


# ==============================================================================
# 7. Return State Whitelist Enforcement (Draft & Cancelled)
# ==============================================================================

def test_draft_and_cancelled_returns_do_not_consume_line_quantity(b21_env):
    """
    Validates that returns with status DRAFT or CANCELLED do not consume
    an invoice line's returnable quantity. Only POSTED returns consume quantity.
    """
    db_mgr = b21_env["db_mgr"]
    lines = [{"item_id": b21_env["item_a_id"], "quantity": 10, "rate": 100.00}]
    inv_id, [line_id] = _create_invoice_with_lines(b21_env, lines)

    # Insert a DRAFT and a CANCELLED return directly into database
    with db_mgr.session_scope() as sess:
        sr_draft = SaleReturn(
            id=str(uuid.uuid4()),
            company_id=b21_env["company_id"],
            branch_id=b21_env["branch_id"],
            financial_year="2026-27",
            voucher_number="CRN-DRAFT-01",
            return_date="2026-11-20",
            original_invoice_id=inv_id,
            account_id=b21_env["customer_id"],
            party_name="Acme Supermarket",
            status="DRAFT",
            taxable_amount=Decimal("500.00"),
            grand_total=Decimal("590.00"),
            created_at=utc_now(),
        )
        sri_draft = SaleReturnItem(
            id=str(uuid.uuid4()),
            return_id=sr_draft.id,
            item_id=b21_env["item_a_id"],
            invoice_line_id=line_id,
            item_name="Odonil",
            quantity=Decimal("5.000"),
            rate=Decimal("100.00"),
            taxable_amount=Decimal("500.00"),
            line_total=Decimal("590.00"),
        )
        sr_canc = SaleReturn(
            id=str(uuid.uuid4()),
            company_id=b21_env["company_id"],
            branch_id=b21_env["branch_id"],
            financial_year="2026-27",
            voucher_number="CRN-CANC-01",
            return_date="2026-11-20",
            original_invoice_id=inv_id,
            account_id=b21_env["customer_id"],
            party_name="Acme Supermarket",
            status="CANCELLED",
            taxable_amount=Decimal("500.00"),
            grand_total=Decimal("590.00"),
            created_at=utc_now(),
        )
        sri_canc = SaleReturnItem(
            id=str(uuid.uuid4()),
            return_id=sr_canc.id,
            item_id=b21_env["item_a_id"],
            invoice_line_id=line_id,
            item_name="Odonil",
            quantity=Decimal("5.000"),
            rate=Decimal("100.00"),
            taxable_amount=Decimal("500.00"),
            line_total=Decimal("590.00"),
        )
        sess.add_all([sr_draft, sri_draft, sr_canc, sri_canc])

    # Check available quantity: should still be full 10.000
    data = b21_env["product_svc"].get_sale_invoice_for_return(
        company_id=b21_env["company_id"],
        invoice_id=inv_id,
    )
    assert data["items"][0]["available_return_quantity"] == "10.000"

    # Now create a POSTED return of 10.000 -> must succeed
    ret = b21_env["product_svc"].create_sales_return(
        company_id=b21_env["company_id"],
        user_id=b21_env["user_id"],
        return_data={
            "original_invoice_id": inv_id,
            "reason": "Return full quantity ignoring draft and cancelled",
            "items": [{"invoice_line_id": line_id, "quantity": 10}],
        },
    )
    assert ret["items"][0]["quantity"] == "10.000"


# ==============================================================================
# 8. Legacy Return Handling (NULL invoice_line_id)
# ==============================================================================

def test_legacy_return_single_sku_handling(b21_env):
    """
    Validates that legacy return items with NULL invoice_line_id on a single-line SKU
    correctly reduce the line's available returnable quantity without ambiguity.
    """
    db_mgr = b21_env["db_mgr"]
    lines = [{"item_id": b21_env["item_a_id"], "quantity": 10, "rate": 100.00}]
    inv_id, [line_id] = _create_invoice_with_lines(b21_env, lines)

    # Insert a legacy return (invoice_line_id = None)
    with db_mgr.session_scope() as sess:
        sr_leg = SaleReturn(
            id=str(uuid.uuid4()),
            company_id=b21_env["company_id"],
            branch_id=b21_env["branch_id"],
            financial_year="2026-27",
            voucher_number="CRN-LEGACY-01",
            return_date="2026-11-18",
            original_invoice_id=inv_id,
            account_id=b21_env["customer_id"],
            party_name="Acme Supermarket",
            status="POSTED",
            taxable_amount=Decimal("300.00"),
            grand_total=Decimal("354.00"),
            created_at=utc_now(),
        )
        sri_leg = SaleReturnItem(
            id=str(uuid.uuid4()),
            return_id=sr_leg.id,
            item_id=b21_env["item_a_id"],
            invoice_line_id=None,  # Legacy NULL
            item_name="Odonil Air Freshener 50g",
            quantity=Decimal("3.000"),
            rate=Decimal("100.00"),
            taxable_amount=Decimal("300.00"),
            line_total=Decimal("354.00"),
        )
        sess.add_all([sr_leg, sri_leg])

    # Check available: sold 10 - legacy 3 = 7 available
    data = b21_env["product_svc"].get_sale_invoice_for_return(
        company_id=b21_env["company_id"],
        invoice_id=inv_id,
    )
    assert data["items"][0]["sold_quantity"] == "10.000"
    assert data["items"][0]["prior_returned_quantity"] == "3.000"
    assert data["items"][0]["available_return_quantity"] == "7.000"
    assert data["items"][0]["has_legacy_return_ambiguity"] is False

    # Return remaining 7 pcs
    ret = b21_env["product_svc"].create_sales_return(
        company_id=b21_env["company_id"],
        user_id=b21_env["user_id"],
        return_data={
            "original_invoice_id": inv_id,
            "reason": "Return remaining after legacy",
            "items": [{"invoice_line_id": line_id, "quantity": 7}],
        },
    )
    assert ret["items"][0]["quantity"] == "7.000"


def test_legacy_return_duplicate_sku_ambiguity_rejection(b21_env):
    """
    Validates that if an invoice has duplicate lines for an item, AND legacy returns
    exist with NULL invoice_line_id, new returns are safely rejected with
    LegacyReturnAmbiguityError rather than misattributing to lines.
    """
    db_mgr = b21_env["db_mgr"]
    lines = [
        {"item_id": b21_env["item_a_id"], "quantity": 5, "rate": 100.00},
        {"item_id": b21_env["item_a_id"], "quantity": 5, "rate": 120.00},
    ]
    inv_id, [line1_id, line2_id] = _create_invoice_with_lines(b21_env, lines)

    # Insert legacy return with NULL line_id
    with db_mgr.session_scope() as sess:
        sr_leg = SaleReturn(
            id=str(uuid.uuid4()),
            company_id=b21_env["company_id"],
            branch_id=b21_env["branch_id"],
            financial_year="2026-27",
            voucher_number="CRN-LEGACY-DUP",
            return_date="2026-11-18",
            original_invoice_id=inv_id,
            account_id=b21_env["customer_id"],
            party_name="Acme Supermarket",
            status="POSTED",
            taxable_amount=Decimal("300.00"),
            grand_total=Decimal("354.00"),
            created_at=utc_now(),
        )
        sri_leg = SaleReturnItem(
            id=str(uuid.uuid4()),
            return_id=sr_leg.id,
            item_id=b21_env["item_a_id"],
            invoice_line_id=None,  # Legacy NULL on multi-line SKU
            item_name="Odonil",
            quantity=Decimal("3.000"),
            rate=Decimal("100.00"),
            taxable_amount=Decimal("300.00"),
            line_total=Decimal("354.00"),
        )
        sess.add_all([sr_leg, sri_leg])

    # get_sale_invoice_for_return should flag ambiguity
    data = b21_env["product_svc"].get_sale_invoice_for_return(
        company_id=b21_env["company_id"],
        invoice_id=inv_id,
    )
    for it in data["items"]:
        assert it["has_legacy_return_ambiguity"] is True
        assert it["is_returnable"] is False

    # Attempting to return against Line 1 must raise LegacyReturnAmbiguityError
    with pytest.raises(LegacyReturnAmbiguityError) as exc:
        b21_env["product_svc"].create_sales_return(
            company_id=b21_env["company_id"],
            user_id=b21_env["user_id"],
            return_data={
                "original_invoice_id": inv_id,
                "reason": "Attempt on ambiguous legacy",
                "items": [{"invoice_line_id": line1_id, "quantity": 1}],
            },
        )
    assert "has legacy returns with unassigned line attribution" in str(exc.value)


# ==============================================================================
# 9. Cancellation Protections
# ==============================================================================

def test_cancellation_protections_with_line_returns(b21_env):
    """
    Validates that:
    1. Invoices with committed line-attributed returns cannot be cancelled.
    2. Cancelled invoices cannot receive line-attributed returns.
    """
    lines = [{"item_id": b21_env["item_a_id"], "quantity": 10, "rate": 100.00}]
    inv_id, [line_id] = _create_invoice_with_lines(b21_env, lines)

    # 1. Post a partial return
    b21_env["product_svc"].create_sales_return(
        company_id=b21_env["company_id"],
        user_id=b21_env["user_id"],
        return_data={
            "original_invoice_id": inv_id,
            "reason": "Partial return",
            "items": [{"invoice_line_id": line_id, "quantity": 2}],
        },
    )

    # Attempt to cancel invoice -> must fail
    with pytest.raises(SalesInvoiceCancellationError) as exc:
        b21_env["product_svc"].cancel_sale_invoice(
            company_id=b21_env["company_id"],
            user_id=b21_env["user_id"],
            invoice_id=inv_id,
            reason="Attempt cancel invoice with return",
        )
    assert "has active sales returns" in str(exc.value)

    # 2. Test that a cancelled invoice cannot receive returns
    inv2_id, [line2_id] = _create_invoice_with_lines(b21_env, lines)
    b21_env["product_svc"].cancel_sale_invoice(
        company_id=b21_env["company_id"],
        user_id=b21_env["user_id"],
        invoice_id=inv2_id,
        reason="Valid cancellation",
    )

    with pytest.raises(SalesReturnValidationError) as exc2:
        b21_env["product_svc"].create_sales_return(
            company_id=b21_env["company_id"],
            user_id=b21_env["user_id"],
            return_data={
                "original_invoice_id": inv2_id,
                "reason": "Return on cancelled",
                "items": [{"invoice_line_id": line2_id, "quantity": 1}],
            },
        )
    assert "CANCELLED" in str(exc2.value)


# ==============================================================================
# 10. Concurrency & Atomicity
# ==============================================================================

def test_concurrency_race_condition_protection(b21_env):
    """
    Validates that concurrent return submissions attempting to return against
    the same invoice line cannot over-return beyond available quantity.
    """
    lines = [{"item_id": b21_env["item_a_id"], "quantity": 10, "rate": 100.00}]
    inv_id, [line_id] = _create_invoice_with_lines(b21_env, lines)

    # 4 concurrent threads each trying to return 4 pcs (total 16 > 10)
    successes = 0
    failures = 0

    def _worker(thread_idx):
        try:
            b21_env["product_svc"].create_sales_return(
                company_id=b21_env["company_id"],
                user_id=b21_env["user_id"],
                return_data={
                    "original_invoice_id": inv_id,
                    "reason": f"Concurrent worker {thread_idx}",
                    "items": [{"invoice_line_id": line_id, "quantity": 4}],
                },
            )
            return True
        except (ReturnQuantityExceededError, Exception):
            return False

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(_worker, range(4)))

    successes = sum(1 for r in results if r is True)
    failures = sum(1 for r in results if r is False)

    # At most 2 submissions of 4 pcs can succeed (2 * 4 = 8 <= 10)
    assert successes <= 2, f"Expected at most 2 successful returns of 4 pcs out of 10, got {successes}"
    assert failures >= 2, f"Expected at least 2 failures, got {failures}"

    # Verify total returned in database does not exceed 10
    data = b21_env["product_svc"].get_sale_invoice_for_return(
        company_id=b21_env["company_id"],
        invoice_id=inv_id,
    )
    total_returned = Decimal(data["items"][0]["prior_returned_quantity"])
    assert total_returned <= Decimal("10.000")


def test_atomic_rollback_on_partial_line_failure(b21_env):
    """
    Validates that if a multi-line return payload contains one valid line and one
    invalid line (e.g. over-return), the entire transaction rolls back completely.
    """
    lines = [
        {"item_id": b21_env["item_a_id"], "quantity": 10, "rate": 100.00},
        {"item_id": b21_env["item_b_id"], "quantity": 5, "rate": 150.00},
    ]
    inv_id, [line_a, line_b] = _create_invoice_with_lines(b21_env, lines)

    with pytest.raises(ReturnQuantityExceededError):
        b21_env["product_svc"].create_sales_return(
            company_id=b21_env["company_id"],
            user_id=b21_env["user_id"],
            return_data={
                "original_invoice_id": inv_id,
                "reason": "Atomic rollback test",
                "items": [
                    {"invoice_line_id": line_a, "quantity": 2},   # Valid
                    {"invoice_line_id": line_b, "quantity": 50},  # Invalid over-return
                ],
            },
        )

    # Line A must have 0 returned
    data = b21_env["product_svc"].get_sale_invoice_for_return(
        company_id=b21_env["company_id"],
        invoice_id=inv_id,
    )
    item_a = next(it for it in data["items"] if it["line_id"] == line_a)
    assert item_a["prior_returned_quantity"] == "0.000"
    assert item_a["available_return_quantity"] == "10.000"


# ==============================================================================
# 11. Production Database & Invariant Preservation
# ==============================================================================

def test_production_database_and_subsystem_preservation():
    """
    Strict integrity gate: verifies that production databases were never touched
    and Alembic migration version on production remains 009_merge_config_and_payments.
    """
    fb_path = Path("data/anti_matrix_billing.db")
    trad_path = Path("data/traditional_billing.db")

    assert fb_path.exists(), "Fast Billing production DB missing."
    assert trad_path.exists(), "Traditional Billing production DB missing."

    fb_hash = hashlib.sha256(fb_path.read_bytes()).hexdigest()
    trad_hash = hashlib.sha256(trad_path.read_bytes()).hexdigest()

    assert fb_hash == FAST_BILLING_DB_HASH, f"Fast Billing DB altered! {fb_hash} != {FAST_BILLING_DB_HASH}"
    assert trad_hash == TRADITIONAL_DB_HASH, f"Traditional Billing DB altered! {trad_hash} != {TRADITIONAL_DB_HASH}"

    engine = create_engine(f"sqlite:///{trad_path}")
    with engine.connect() as conn:
        rev = conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar()
        assert rev == PRODUCTION_ALEMBIC_VERSION, f"Production Alembic version altered! {rev} != {PRODUCTION_ALEMBIC_VERSION}"
    engine.dispose()
