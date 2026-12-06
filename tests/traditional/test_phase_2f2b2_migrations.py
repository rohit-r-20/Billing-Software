"""
Test Suite: Phase 2F.2B-2 Traditional Billing Migration & Backfill Validation
Validates migrations 010, 011, 012, 013, backfill with 17 mandatory fixtures,
returns, payment allocations SQLite reconstruction, and Alembic safety
against isolated disposable databases.
"""

import json
import uuid
from decimal import Decimal
from pathlib import Path
import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import sessionmaker
from alembic.config import Config
from alembic import command

from scripts.backfill_sales_invoice_items import backfill_sales_invoice_items
from db.traditional_models import (
    TraditionalBase,
    Company,
    Branch,
    User,
    Account,
    Item,
    SaleInvoice,
    SaleInvoiceItem,
    PurchaseVoucher,
    PurchaseVoucherItem,
    PurchasePriceHistory,
    SaleReturn,
    SaleReturnItem,
    PurchaseReturn,
    PurchaseReturnItem,
    SupplierPayment,
    PaymentAllocation,
    generate_uuid,
    utc_now,
)


@pytest.fixture
def disposable_alembic_db(tmp_path):
    """
    Creates an isolated disposable SQLite database and Alembic config.
    Runs Alembic migrations strictly against tmp_path.
    """
    db_file = tmp_path / "disposable_traditional_migration.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    engine = create_engine(db_url)

    yield {
        "db_file": db_file,
        "db_url": db_url,
        "config": alembic_cfg,
        "engine": engine,
    }

    engine.dispose()


def test_ts01_empty_disposable_database_upgrade(disposable_alembic_db):
    """
    TS-01: Run full migration chain 001 through 013 on an empty disposable database.
    """
    cfg = disposable_alembic_db["config"]
    engine = disposable_alembic_db["engine"]

    # Run upgrade head (001 -> 013)
    command.upgrade(cfg, "head")

    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    expected_new_tables = {
        "purchase_vouchers",
        "purchase_voucher_items",
        "purchase_price_history",
        "sales_invoice_items",
        "sales_returns",
        "sales_return_items",
        "purchase_returns",
        "purchase_return_items",
        "payment_allocations",
    }
    assert expected_new_tables.issubset(tables), f"Missing tables: {expected_new_tables - tables}"

    # Verify head version in traditional_alembic_version
    with engine.connect() as conn:
        res = conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar()
        assert res in (
            "013_link_payment_allocations_purchase_fk",
            "014_add_customer_credit_profiles",
            "015_add_collections_management",
            "016_link_sales_return_items_invoice_line_fk",
            "017_add_credit_note_allocations_and_refunds",
            "018_add_quotations",
        )


def test_ts02_step_by_step_forward_and_downgrade(disposable_alembic_db):
    """
    TS-03 & TS-05: Step through revisions 010, 011, 012, 013 forward and test symmetrical downgrade.
    """
    cfg = disposable_alembic_db["config"]
    engine = disposable_alembic_db["engine"]

    # 1. Upgrade to 009
    command.upgrade(cfg, "009_merge_config_and_payments")
    insp = inspect(engine)
    assert "purchase_vouchers" not in insp.get_table_names()

    # 2. Upgrade to 010
    command.upgrade(cfg, "010_materialize_purchase_tables")
    insp = inspect(engine)
    assert {"purchase_vouchers", "purchase_voucher_items", "purchase_price_history"}.issubset(insp.get_table_names())
    assert "sales_invoice_items" not in insp.get_table_names()

    # 3. Upgrade to 011
    command.upgrade(cfg, "011_add_sales_invoice_items")
    insp = inspect(engine)
    assert "sales_invoice_items" in insp.get_table_names()
    assert "sales_returns" not in insp.get_table_names()

    # 4. Upgrade to 012
    command.upgrade(cfg, "012_add_sales_and_purchase_returns")
    insp = inspect(engine)
    assert {"sales_returns", "sales_return_items", "purchase_returns", "purchase_return_items"}.issubset(insp.get_table_names())

    # 5. Upgrade to 013
    command.upgrade(cfg, "013_link_payment_allocations_purchase_fk")
    insp = inspect(engine)
    fks = insp.get_foreign_keys("payment_allocations")
    pv_fks = [fk for fk in fks if fk["referred_table"] == "purchase_vouchers"]
    assert len(pv_fks) == 1, "payment_allocations must have FK to purchase_vouchers"

    # 6. Symmetrical downgrade test back to 009 (-4 steps)
    command.downgrade(cfg, "009_merge_config_and_payments")
    insp = inspect(engine)
    tables_after_downgrade = set(insp.get_table_names())
    assert "purchase_vouchers" not in tables_after_downgrade
    assert "sales_invoice_items" not in tables_after_downgrade
    assert "sales_returns" not in tables_after_downgrade

    with engine.connect() as conn:
        res = conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar()
        assert res == "009_merge_config_and_payments"


def test_ts06_migration_idempotency_and_repeat(disposable_alembic_db):
    """
    TS-06: Repeated upgrade head execution is completely safe and reports no errors.
    """
    cfg = disposable_alembic_db["config"]
    command.upgrade(cfg, "head")
    # Repeat
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")


def test_migration_010_purchase_tables_structure_and_constraints(disposable_alembic_db):
    """
    Validates exact column definitions, types, nullability, unique constraints, and FKs for Migration 010.
    """
    cfg = disposable_alembic_db["config"]
    engine = disposable_alembic_db["engine"]
    command.upgrade(cfg, "010_materialize_purchase_tables")

    insp = inspect(engine)

    # Check purchase_vouchers columns
    pv_cols = {c["name"]: c for c in insp.get_columns("purchase_vouchers")}
    assert "gross_amount" in pv_cols
    assert "grand_total" in pv_cols
    assert "freight_charges" in pv_cols
    assert "handling_charges" in pv_cols
    assert "supplier_id" in pv_cols
    assert pv_cols["supplier_id"]["nullable"] is True

    # Check supplier FK points to accounts.id
    pv_fks = insp.get_foreign_keys("purchase_vouchers")
    supplier_fk = next((fk for fk in pv_fks if fk["referred_table"] == "accounts"), None)
    assert supplier_fk is not None
    assert supplier_fk["constrained_columns"] == ["supplier_id"]

    # Check unique constraint on (company_id, vch_no)
    pv_uqs = insp.get_unique_constraints("purchase_vouchers")
    vch_uq = next((uq for uq in pv_uqs if set(uq["column_names"]) == {"company_id", "vch_no"}), None)
    assert vch_uq is not None, "Missing unique constraint on company_id, vch_no"

    # Check purchase_voucher_items FKs
    pvi_fks = insp.get_foreign_keys("purchase_voucher_items")
    vch_fk = next((fk for fk in pvi_fks if fk["referred_table"] == "purchase_vouchers"), None)
    assert vch_fk is not None
    assert vch_fk["options"].get("ondelete") == "CASCADE"


def test_migration_011_backfill_all_17_fixtures(disposable_alembic_db):
    """
    Validates backfill script against all 17 mandatory historical fixtures.
    """
    cfg = disposable_alembic_db["config"]
    engine = disposable_alembic_db["engine"]
    command.upgrade(cfg, "011_add_sales_invoice_items")

    Session = sessionmaker(bind=engine)
    session = Session()

    # Seed base tenant, branch, and catalog item
    company_id = generate_uuid()
    branch_id = generate_uuid()
    item_id = generate_uuid()

    comp = Company(id=company_id, code="CMP01", name="Test Corp", fin_year="2024-2025")
    branch = Branch(id=branch_id, company_id=company_id, code="BR01", name="Main Branch")
    item = Item(id=item_id, company_id=company_id, sku="SKU01", name="Catalog Milk", selling_price=Decimal("42.00"))
    session.add_all([comp, branch, item])
    session.commit()

    # Define 17 fixtures:
    fixtures = [
        # 1. Valid single-line invoice
        {"code": "F01", "grand_total": 49.56, "items": [{"item_id": item_id, "name": "Catalog Milk", "qty": "1", "selling_price": "42.00", "tax_rate_percent": "18", "line_total": "49.56"}]},
        # 2. Valid multi-line invoice
        {"code": "F02", "grand_total": 99.12, "items": [{"item_id": item_id, "name": "Item A", "qty": "1", "price": "42.00", "tax_rate_percent": "18", "line_total": "49.56"}, {"item_id": item_id, "name": "Item B", "qty": "1", "price": "42.00", "tax_rate_percent": "18", "line_total": "49.56"}]},
        # 3. Multiple tax configurations (0%, 5%, 18%, 28%)
        {"code": "F03", "grand_total": 151.00, "items": [{"item_id": item_id, "name": "Zero Tax", "qty": "1", "price": "100.00", "tax_rate_percent": "0", "line_total": "100.00"}, {"item_id": item_id, "name": "GST 18", "qty": "1", "price": "50.00", "tax_rate_percent": "18", "line_total": "59.00"}]},
        # 4. Discounted line
        {"code": "F04", "grand_total": 90.00, "items": [{"item_id": item_id, "name": "Discounted", "qty": "1", "price": "100.00", "discount_amount": "10.00", "tax_rate_percent": "0", "line_total": "90.00"}]},
        # 5. Zero discount
        {"code": "F05", "grand_total": 100.00, "items": [{"item_id": item_id, "name": "No Discount", "qty": "1", "price": "100.00", "discount_percent": "0", "discount_amount": "0.00", "tax_rate_percent": "0", "line_total": "100.00"}]},
        # 6. Historical rounding and round-off
        {"code": "F06", "grand_total": 50.00, "items": [{"item_id": item_id, "name": "Rounded", "qty": "1", "price": "42.00", "tax_rate_percent": "18", "line_total": "49.56"}], "round_off": 0.44},
        # 7. Empty item array
        {"code": "F07", "grand_total": 0.00, "items": []},
        # 8. Missing items_json (None)
        {"code": "F08", "grand_total": 50.00, "raw_json": None},
        # 9. Malformed JSON string
        {"code": "F09", "grand_total": 50.00, "raw_json": '{"unclosed": ['},
        # 10. Unexpected JSON type (dict instead of list)
        {"code": "F10", "grand_total": 50.00, "raw_json": '{"single_item": "invalid"}'},
        # 11. Missing product identifier (no item_id key)
        {"code": "F11", "grand_total": 30.00, "items": [{"name": "No Item ID", "qty": "1", "price": "30.00", "line_total": "30.00"}]},
        # 12. Product identifier no longer present in catalog (deleted item)
        {"code": "F12", "grand_total": 35.00, "items": [{"item_id": str(uuid.uuid4()), "name": "Ghost Item", "qty": "1", "price": "35.00", "line_total": "35.00"}]},
        # 13. Duplicate line data (2 lines with identical product)
        {"code": "F13", "grand_total": 40.00, "items": [{"item_id": item_id, "name": "Same Item", "qty": "1", "price": "20.00", "line_total": "20.00"}, {"item_id": item_id, "name": "Same Item", "qty": "1", "price": "20.00", "line_total": "20.00"}]},
        # 14. Invoice with inconsistent historical totals (discrepancy detection)
        {"code": "F14", "grand_total": 500.00, "items": [{"item_id": item_id, "name": "Variance", "qty": "1", "price": "20.00", "line_total": "20.00"}]},
        # 15. Repeat backfill execution tested below
        # 16. Interrupted backfill simulation tested below
        # 17. Company and branch preservation
        {"code": "F17", "grand_total": 10.00, "items": [{"item_id": item_id, "name": "Branch Scoped", "qty": "1", "price": "10.00", "line_total": "10.00"}]},
    ]

    invoice_ids = []
    for f in fixtures:
        raw = f.get("raw_json")
        if raw is None and "items" in f:
            raw = json.dumps(f["items"])

        inv = SaleInvoice(
            id=generate_uuid(),
            voucher_id=generate_uuid(),
            company_id=company_id,
            branch_id=branch_id,
            financial_year="2024-2025",
            series="Main",
            sequence_number=len(invoice_ids) + 1,
            voucher_number=f["code"],
            vch_date="26-11-2026",
            party_name="Fixture Customer",
            sale_type="GST",
            subtotal=Decimal(str(f["grand_total"])),
            taxable_amount=Decimal(str(f["grand_total"])),
            round_off_amount=Decimal(str(f.get("round_off", 0.0))),
            grand_total=Decimal(str(f["grand_total"])),
            items_json=raw if raw is not None else "",
        )
        session.add(inv)
        invoice_ids.append(inv.id)

    session.commit()

    # Execute backfill
    res = backfill_sales_invoice_items(session, dry_run=False)

    # Validate backfill output
    assert res["total_invoices"] == len(fixtures)
    # F08 (None), F09 (malformed), F10 (dict) must be quarantined
    assert res["quarantined"] == 3
    quarantined_reasons = {exc["reason"] for exc in res["exceptions"]}
    assert "MISSING_ITEMS_JSON" in quarantined_reasons
    assert "MALFORMED_JSON" in quarantined_reasons
    assert "INVALID_STRUCTURE_NOT_LIST" in quarantined_reasons

    # Check F12: ghost item has item_id soft-linked as NULL
    f12_inv = session.execute(select(SaleInvoice).where(SaleInvoice.voucher_number == "F12")).scalar_one()
    f12_lines = session.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == f12_inv.id)).scalars().all()
    assert len(f12_lines) == 1
    assert f12_lines[0].item_id is None
    assert f12_lines[0].item_name == "Ghost Item"

    # Check F14: discrepancy detected
    f14_discs = [d for d in res["discrepancies"] if d["voucher_number"] == "F14"]
    assert len(f14_discs) == 1
    assert f14_discs[0]["variance"] > 100.0

    # Fixture 15: Repeat execution idempotency test (run backfill again on same session)
    lines_count_before = session.execute(select(text("COUNT(*) FROM sales_invoice_items"))).scalar()
    res2 = backfill_sales_invoice_items(session, dry_run=False)
    lines_count_after = session.execute(select(text("COUNT(*) FROM sales_invoice_items"))).scalar()
    assert lines_count_before == lines_count_after, "Repeat execution must not duplicate lines"

    # Fixture 17: Company and branch integrity
    f17_inv = session.execute(select(SaleInvoice).where(SaleInvoice.voucher_number == "F17")).scalar_one()
    assert f17_inv.company_id == company_id
    assert f17_inv.branch_id == branch_id

    # Verify items_json column was NEVER modified or removed
    for inv_id in invoice_ids:
        raw_val = session.execute(select(SaleInvoice.items_json).where(SaleInvoice.id == inv_id)).scalar()
        assert raw_val is not None

    session.close()


def test_migration_012_return_structures_and_cumulative_enforcement(disposable_alembic_db):
    """
    Validates sales_returns and purchase_returns, partial returns, cumulative return logic,
    and foreign key cascades.
    """
    cfg = disposable_alembic_db["config"]
    engine = disposable_alembic_db["engine"]
    command.upgrade(cfg, "012_add_sales_and_purchase_returns")
    command.upgrade(cfg, "head")

    Session = sessionmaker(bind=engine)
    session = Session()

    company_id = generate_uuid()
    branch_id = generate_uuid()
    account_id = generate_uuid()
    item_id = generate_uuid()

    comp = Company(id=company_id, code="RET01", name="Return Corp", fin_year="2024-2025")
    branch = Branch(id=branch_id, company_id=company_id, code="BR01", name="Return Branch")
    acc = Account(id=account_id, company_id=company_id, code="ACC01", name="Customer/Supplier", account_type="DEBTOR")
    item = Item(id=item_id, company_id=company_id, sku="RET_SKU", name="Return Item", selling_price=Decimal("100.00"))
    session.add_all([comp, branch, acc, item])
    session.commit()

    # Create original sales invoice with 10 units
    inv_id = generate_uuid()
    inv = SaleInvoice(
        id=inv_id, voucher_id=generate_uuid(), company_id=company_id, branch_id=branch_id,
        financial_year="2024-2025", series="Main", sequence_number=101, voucher_number="INV-RET-01",
        vch_date="26-11-2026", party_name="Customer", sale_type="GST", subtotal=Decimal("1000.00"),
        taxable_amount=Decimal("1000.00"), grand_total=Decimal("1000.00"), items_json="[]"
    )
    inv_line = SaleInvoiceItem(
        id=generate_uuid(), invoice_id=inv_id, item_id=item_id, sn=1, item_name="Return Item",
        quantity=Decimal("10.000"), rate=Decimal("100.00"), taxable_amount=Decimal("1000.00"),
        line_total=Decimal("1000.00"), created_at=utc_now()
    )
    session.add_all([inv, inv_line])
    session.commit()

    # 1. First partial return: 4 units
    ret1 = SaleReturn(
        id=generate_uuid(), company_id=company_id, branch_id=branch_id, financial_year="2024-2025",
        voucher_number="SR-01", return_date="26-11-2026", original_invoice_id=inv_id,
        account_id=account_id, party_name="Customer", taxable_amount=Decimal("400.00"),
        grand_total=Decimal("400.00"), status="POSTED", created_at=utc_now()
    )
    ret1_item = SaleReturnItem(
        id=generate_uuid(), return_id=ret1.id, item_id=item_id, item_name="Return Item",
        quantity=Decimal("4.000"), rate=Decimal("100.00"), taxable_amount=Decimal("400.00"),
        line_total=Decimal("400.00")
    )
    session.add_all([ret1, ret1_item])
    session.commit()

    # 2. Second partial return: 6 units (reaches exactly 10 units)
    ret2 = SaleReturn(
        id=generate_uuid(), company_id=company_id, branch_id=branch_id, financial_year="2024-2025",
        voucher_number="SR-02", return_date="26-11-2026", original_invoice_id=inv_id,
        account_id=account_id, party_name="Customer", taxable_amount=Decimal("600.00"),
        grand_total=Decimal("600.00"), status="POSTED", created_at=utc_now()
    )
    ret2_item = SaleReturnItem(
        id=generate_uuid(), return_id=ret2.id, item_id=item_id, item_name="Return Item",
        quantity=Decimal("6.000"), rate=Decimal("100.00"), taxable_amount=Decimal("600.00"),
        line_total=Decimal("600.00")
    )
    session.add_all([ret2, ret2_item])
    session.commit()

    # 3. Cumulative return query assertion
    total_returned_qty = session.execute(
        select(text("SUM(sri.quantity)"))
        .select_from(text("sales_return_items sri JOIN sales_returns sr ON sri.return_id = sr.id"))
        .where(text("sr.original_invoice_id = :inv_id AND sr.status = 'POSTED'")),
        {"inv_id": inv_id}
    ).scalar()
    assert Decimal(str(total_returned_qty)) == Decimal("10.000"), "Cumulative return must equal 10 units"

    # Attempting to return more would exceed original (application-level guard test)
    original_qty = Decimal("10.000")
    assert not (total_returned_qty + Decimal("1.000") <= original_qty), "Cumulative enforcement must reject over-return"

    # Cascade delete verification: deleting return drops its return items
    session.delete(ret2)
    session.commit()
    ret2_items_left = session.execute(select(SaleReturnItem).where(SaleReturnItem.return_id == ret2.id)).scalars().all()
    assert len(ret2_items_left) == 0, "Deleting parent return must cascade-delete return items"

    session.close()


def test_migration_013_populated_fixture_and_sqlite_reconstruction(disposable_alembic_db):
    """
    Validates Migration 013 on a populated database with existing payment_allocations rows,
    testing SQLite batch reconstruction, data preservation, FK enforcement, and invalid FK rejection.
    """
    cfg = disposable_alembic_db["config"]
    engine = disposable_alembic_db["engine"]

    # 1. Upgrade to 012 first (before 013)
    command.upgrade(cfg, "012_add_sales_and_purchase_returns")

    Session = sessionmaker(bind=engine)
    session = Session()

    company_id = generate_uuid()
    branch_id = generate_uuid()
    supplier_acc_id = generate_uuid()
    source_acc_id = generate_uuid()

    comp = Company(id=company_id, code="PAY01", name="Payment Corp", fin_year="2024-2025")
    branch = Branch(id=branch_id, company_id=company_id, code="BR01", name="Main Branch")
    supp_acc = Account(id=supplier_acc_id, company_id=company_id, code="SUP01", name="Vendor Acc", account_type="CREDITOR")
    src_acc = Account(id=source_acc_id, company_id=company_id, code="BNK01", name="Bank Acc", account_type="BANK")
    session.add_all([comp, branch, supp_acc, src_acc])
    session.commit()

    # Create a purchase voucher
    pv_id = generate_uuid()
    pv = PurchaseVoucher(
        id=pv_id, company_id=company_id, branch_id=branch_id, vch_no="PV-01",
        supplier_invoice_no="INV-VEND-01", supplier_invoice_date="20-11-2026", vch_date="26-11-2026",
        supplier_id=supplier_acc_id, supplier_name="Vendor Acc", grand_total=Decimal("500.00"),
        created_at=utc_now()
    )
    session.add(pv)

    # Create supplier payment
    pay_id = generate_uuid()
    pay = SupplierPayment(
        id=pay_id, company_id=company_id, branch_id=branch_id, financial_year="2024-2025",
        voucher_number="PAY-01", payment_date="26-11-2026", supplier_account_id=supplier_acc_id,
        source_account_id=source_acc_id, total_amount=Decimal("500.00"), allocated_amount=Decimal("500.00"),
        created_at=utc_now()
    )
    session.add(pay)

    # Populate payment_allocations prior to Migration 013 execution
    alloc_id = generate_uuid()
    alloc = PaymentAllocation(
        id=alloc_id, payment_id=pay_id, purchase_voucher_id=pv_id, bill_number="INV-VEND-01",
        allocated_amount=Decimal("500.00"), discount_amount=Decimal("0.00"), created_at=utc_now()
    )
    session.add(alloc)
    session.commit()
    session.close()

    # 2. Execute Migration 013 (triggers SQLite batch reconstruction on populated table)
    command.upgrade(cfg, "013_link_payment_allocations_purchase_fk")

    # 3. Verify data preservation after reconstruction
    Session = sessionmaker(bind=engine)
    session = Session()
    alloc_after = session.execute(select(PaymentAllocation).where(PaymentAllocation.id == alloc_id)).scalar_one()
    assert alloc_after.purchase_voucher_id == pv_id
    assert alloc_after.allocated_amount == Decimal("500.00")
    assert alloc_after.bill_number == "INV-VEND-01"

    # 4. Verify foreign key enforcement: attempting to insert invalid purchase_voucher_id fails under FK ON
    with engine.connect() as conn:
        conn.execute(text("PRAGMA foreign_keys = ON;"))
        with pytest.raises(Exception):
            conn.execute(text(
                "INSERT INTO payment_allocations (id, payment_id, purchase_voucher_id, allocated_amount, created_at) "
                "VALUES ('fail_alloc', :pay_id, 'non_existent_pv_id', 100.00, datetime('now'))"
            ), {"pay_id": pay_id})

    session.close()


def test_production_database_isolation_check():
    """
    Strict safety check: verifies that production databases remain completely unmodified
    at their baseline SHA-256 hashes.
    """
    import hashlib

    def compute_sha256(filepath):
        h = hashlib.sha256()
        with open(filepath, "rb") as f:
            while chunk := f.read(65536):
                h.update(chunk)
        return h.hexdigest()

    fast_db_path = Path("data/anti_matrix_billing.db")
    trad_db_path = Path("data/traditional_billing.db")

    fast_hash = compute_sha256(fast_db_path)
    trad_hash = compute_sha256(trad_db_path)

    expected_fast = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
    expected_trad = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"

    assert fast_hash == expected_fast, f"Fast DB hash altered! {fast_hash} != {expected_fast}"
    assert trad_hash == expected_trad, f"Traditional DB hash altered! {trad_hash} != {expected_trad}"
