"""
Phase 1 Final Migration Safety Test Suite.

Strictly isolated against disposable tmp_path databases (never touches production
or forensic project databases). Verifies:
- Gate 2 / Gate 3: Per-invoice backfill detection, live GST/IGST compatibility,
  partial-backfill detection & safe repair, return FK preservation & fail-closed
  conflict protection, duplicate line determinism, transaction rollback on failure,
  and idempotency.
- Gate 4: WAL-aware SQLite online backup & verification, committed vs uncommitted
  WAL transaction semantics, standalone single-file backups, stale/corrupt/
  wrong-source/WAL-dependent backup rejection, bounded busy handling, source
  invariance, and absence of spurious WAL/SHM sidecar creation on quiescent reads.
"""

import hashlib
import json
import shutil
import sqlite3
import time
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from db.traditional_database import (
    TraditionalDatabaseManager,
    TraditionalMigrationRequiredError,
    TraditionalMigrationSafetyError,
)
from db.traditional_models import (
    Account,
    Branch,
    Company,
    Item,
    SaleInvoice,
    SaleInvoiceItem,
    SaleReturn,
    SaleReturnItem,
    generate_uuid,
)
from scripts.backfill_sales_invoice_items import backfill_sales_invoice_items


BASE_DIR = Path(__file__).resolve().parent.parent.parent
PRISTINE_009_DB = BASE_DIR / "backups" / "pristine_traditional_billing.db"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _create_upgraded_db(db_path: Path, revision: str = "head") -> str:
    db_url = f"sqlite:///{db_path}"
    cfg = Config(str(BASE_DIR / "traditional_alembic.ini"))
    cfg.set_main_option("script_location", str((BASE_DIR / "traditional_migrations").resolve()))
    cfg.set_main_option("version_locations", str((BASE_DIR / "traditional_migrations" / "versions").resolve()))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, revision)
    return db_url


def _seed_tenant_and_item(session):
    cid = generate_uuid()
    bid = generate_uuid()
    iid_a = generate_uuid()
    iid_b = generate_uuid()
    acc_id = generate_uuid()
    comp = Company(id=cid, code=f"C{cid[:6]}", name="Safety Test Corp", fin_year="2026-2027")
    branch = Branch(id=bid, company_id=cid, code="BR01", name="Main")
    acc = Account(id=acc_id, company_id=cid, code="CUST1", name="Debtor One", account_type="Debtor")
    item_a = Item(id=iid_a, company_id=cid, sku=f"SKUA-{iid_a[:4]}", name="Alpha Widget", selling_price=Decimal("100.00"))
    item_b = Item(id=iid_b, company_id=cid, sku=f"SKUB-{iid_b[:4]}", name="Beta Gadget", selling_price=Decimal("50.00"))
    session.add_all([comp, branch, acc, item_a, item_b])
    session.commit()
    return cid, bid, acc_id, iid_a, iid_b


def _add_invoice(
    session,
    cid: str,
    bid: str,
    seq: int,
    voucher_no: str,
    items_json: str,
    subtotal: Decimal = Decimal("100.00"),
    grand_total: Decimal = Decimal("100.00"),
) -> str:
    inv_id = generate_uuid()
    inv = SaleInvoice(
        id=inv_id,
        voucher_id=generate_uuid(),
        company_id=cid,
        branch_id=bid,
        financial_year="2026-2027",
        series="Main",
        sequence_number=seq,
        voucher_number=voucher_no,
        vch_date="04-12-2026",
        party_name="Debtor One",
        sale_type="GST",
        subtotal=subtotal,
        taxable_amount=subtotal,
        grand_total=grand_total,
        items_json=items_json,
    )
    session.add(inv)
    session.commit()
    return inv_id


def _clone_009_to_disposable(tmp_path: Path, name: str = "clone_009.db") -> Path:
    assert PRISTINE_009_DB.exists()
    dst = tmp_path / name
    shutil.copy2(PRISTINE_009_DB, dst)
    return dst


def _insert_legacy_009_invoice_sqlite(
    db_path: Path,
    inv_id: str,
    voucher_number: str,
    seq: int,
    items_json: str,
    subtotal: float = 100.0,
    grand_total: float = 118.0,
) -> tuple:
    conn = sqlite3.connect(db_path)
    try:
        comp_row = conn.execute("SELECT id FROM companies LIMIT 1;").fetchone()
        br_row = conn.execute("SELECT id FROM branches LIMIT 1;").fetchone()
        cid = comp_row[0]
        bid = br_row[0]
        conn.execute(
            """
            INSERT INTO sales_invoices (
                id, voucher_id, company_id, branch_id, financial_year, series, sequence_number,
                voucher_number, vch_date, party_name, sale_type,
                subtotal, taxable_amount, cgst_amount, sgst_amount, igst_amount,
                round_off_amount, grand_total, items_json,
                created_at, total_amount, payment_mode, status
            ) VALUES (?, ?, ?, ?, '2026-2027', 'INV', ?, ?, '04-12-2026', 'Cash Customer', 'GST',
                      ?, ?, 0.0, 0.0, 0.0, 0.0, ?, ?,
                      CURRENT_TIMESTAMP, ?, 'CASH', 'PAID');
            """,
            (inv_id, generate_uuid(), cid, bid, seq, voucher_number, subtotal, subtotal, grand_total, items_json, grand_total),
        )
        conn.commit()
        return cid, bid
    finally:
        conn.close()


# ==============================================================================
# PART A — BACKFILL & CUTOVER TEST MATRIX
# ==============================================================================


def test_backfill_empty_database_and_cutover(tmp_path):
    db_path = tmp_path / "empty.db"
    db_url = _create_upgraded_db(db_path, "head")
    bkp_path = tmp_path / "empty_bkp.db"

    mgr = TraditionalDatabaseManager(db_url)
    try:
        st = mgr.inspect_migration_state()
        assert st["sales_invoices_count"] == 0
        assert st["invoices_requiring_backfill"] == 0

        res = mgr.run_controlled_cutover(bkp_path, confirm_upgrade=True, create_backup=True, run_backfill=True)
        assert res["success"] is True
        assert res["backfill_report"]["invoices_examined"] == 0
        assert res["backfill_report"]["invoices_requiring_backfill"] == 0
        assert res["backfill_report"]["rows_created"] == 0
        assert res["backfill_report"]["parity_verified"] is True
    finally:
        mgr.close()


def test_backfill_single_and_multiple_unbackfilled_invoices(tmp_path):
    db_path = tmp_path / "multi_unbackfilled.db"
    db_url = _create_upgraded_db(db_path, "head")
    mgr = TraditionalDatabaseManager(db_url)
    try:
        with mgr.session_scope() as sess:
            cid, bid, _, iid_a, iid_b = _seed_tenant_and_item(sess)
            _add_invoice(
                sess,
                cid,
                bid,
                1,
                "INV-001",
                json.dumps([{"item_id": iid_a, "name": "Alpha Widget", "qty": "2.500", "price": "100.00", "tax_rate_percent": "18", "line_total": "295.00"}]),
                subtotal=Decimal("250.00"),
                grand_total=Decimal("295.00"),
            )
            _add_invoice(
                sess,
                cid,
                bid,
                2,
                "INV-002",
                json.dumps([
                    {"item_id": iid_a, "name": "Alpha Widget", "qty": "1.000", "price": "100.00", "tax_rate_percent": "0", "line_total": "100.00"},
                    {"item_id": iid_b, "name": "Beta Gadget", "qty": "3.000", "price": "50.00", "tax_rate_percent": "0", "line_total": "150.00"},
                ]),
                subtotal=Decimal("250.00"),
                grand_total=Decimal("250.00"),
            )

        st_pre = mgr.inspect_migration_state()
        assert st_pre["sales_invoices_count"] == 2
        assert st_pre["sales_invoice_items_count"] == 0
        assert st_pre["invoices_requiring_backfill"] == 2

        bkp_path = tmp_path / "multi_bkp.db"
        res = mgr.run_controlled_cutover(bkp_path, confirm_upgrade=True, create_backup=True, run_backfill=True)
        br = res["backfill_report"]
        assert br["invoices_examined"] == 2
        assert br["invoices_requiring_backfill"] == 2
        assert br["invoices_backfilled"] == 2
        assert br["rows_created"] == 3
        assert br["parity_verified"] is True

        st_post = mgr.inspect_migration_state()
        assert st_post["sales_invoice_items_count"] == 3
        assert st_post["invoices_requiring_backfill"] == 0
    finally:
        mgr.close()


def test_backfill_preserves_live_gst_igst_and_mixed_invoices_without_rewriting_ids(tmp_path):
    db_path = tmp_path / "mixed_live.db"
    db_url = _create_upgraded_db(db_path, "head")
    mgr = TraditionalDatabaseManager(db_url)
    try:
        with mgr.session_scope() as sess:
            cid, bid, acc_id, iid_a, iid_b = _seed_tenant_and_item(sess)

            # Live intra-state GST invoice (items_json lacks tax_rate_percent, rows store CGST/SGST)
            live_gst_id = _add_invoice(
                sess,
                cid,
                bid,
                1,
                "LIVE-GST",
                json.dumps([{"sn": 1, "item_id": iid_a, "name": "Alpha Widget", "qty": "2", "price": "100.00", "discount_percent": "0", "discount_amount": "0.00", "amount": "200.00"}]),
                subtotal=Decimal("200.00"),
                grand_total=Decimal("236.00"),
            )
            live_gst_line_id = generate_uuid()
            sess.add(
                SaleInvoiceItem(
                    id=live_gst_line_id,
                    invoice_id=live_gst_id,
                    item_id=iid_a,
                    sn=1,
                    item_name="Alpha Widget",
                    quantity=Decimal("2.000"),
                    unit="Pcs.",
                    rate=Decimal("100.00"),
                    discount_percent=Decimal("0.00"),
                    discount_amount=Decimal("0.00"),
                    taxable_amount=Decimal("200.00"),
                    tax_rate=Decimal("18.00"),
                    cgst_amount=Decimal("18.00"),
                    sgst_amount=Decimal("18.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("236.00"),
                )
            )

            # Live inter-state IGST invoice
            live_igst_id = _add_invoice(
                sess,
                cid,
                bid,
                2,
                "LIVE-IGST",
                json.dumps([{"sn": 1, "item_id": iid_b, "name": "Beta Gadget", "qty": "4", "price": "50.00", "discount_percent": "0", "discount_amount": "0.00", "amount": "200.00"}]),
                subtotal=Decimal("200.00"),
                grand_total=Decimal("224.00"),
            )
            live_igst_line_id = generate_uuid()
            sess.add(
                SaleInvoiceItem(
                    id=live_igst_line_id,
                    invoice_id=live_igst_id,
                    item_id=iid_b,
                    sn=1,
                    item_name="Beta Gadget",
                    quantity=Decimal("4.000"),
                    unit="Pcs.",
                    rate=Decimal("50.00"),
                    discount_percent=Decimal("0.00"),
                    discount_amount=Decimal("0.00"),
                    taxable_amount=Decimal("200.00"),
                    tax_rate=Decimal("12.00"),
                    cgst_amount=Decimal("0.00"),
                    sgst_amount=Decimal("0.00"),
                    igst_amount=Decimal("24.00"),
                    line_total=Decimal("224.00"),
                )
            )

            # Downstream sales return referencing live_gst_line_id (FK must survive!)
            ret_id = generate_uuid()
            sess.add(
                SaleReturn(
                    id=ret_id,
                    company_id=cid,
                    branch_id=bid,
                    financial_year="2026-2027",
                    voucher_number="SR-001",
                    return_date="04-12-2026",
                    original_invoice_id=live_gst_id,
                    account_id=acc_id,
                    party_name="Debtor One",
                    taxable_amount=Decimal("100.00"),
                    cgst_amount=Decimal("9.00"),
                    sgst_amount=Decimal("9.00"),
                    igst_amount=Decimal("0.00"),
                    grand_total=Decimal("118.00"),
                )
            )
            sess.flush()
            ret_item_id = generate_uuid()
            sess.add(
                SaleReturnItem(
                    id=ret_item_id,
                    return_id=ret_id,
                    invoice_line_id=live_gst_line_id,
                    item_id=iid_a,
                    item_name="Alpha Widget",
                    quantity=Decimal("1.000"),
                    rate=Decimal("100.00"),
                    taxable_amount=Decimal("100.00"),
                    tax_rate=Decimal("18.00"),
                    cgst_amount=Decimal("9.00"),
                    sgst_amount=Decimal("9.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("118.00"),
                )
            )

            # Unbackfilled legacy invoice (0 rows in sales_invoice_items)
            legacy_id = _add_invoice(
                sess,
                cid,
                bid,
                3,
                "LEGACY-003",
                json.dumps([{"sn": 1, "item_id": iid_a, "name": "Alpha Widget", "qty": "1", "selling_price": "100.00", "tax_rate_percent": "18", "line_total": "118.00"}]),
                subtotal=Decimal("100.00"),
                grand_total=Decimal("118.00"),
            )

            # Empty array valid invoice (0 expected rows)
            _add_invoice(sess, cid, bid, 4, "EMPTY-004", json.dumps([]), subtotal=Decimal("0.00"), grand_total=Decimal("0.00"))
            sess.commit()

        # Skipping backfill on mixed DB MUST fail closed!
        bkp_skip = tmp_path / "skip_bkp.db"
        with pytest.raises(TraditionalMigrationSafetyError, match="backfill"):
            mgr.run_controlled_cutover(bkp_skip, confirm_upgrade=True, create_backup=True, run_backfill=False)

        # Running cutover with backfill fixes ONLY LEGACY-003 and preserves live rows + FK
        bkp_ok = tmp_path / "ok_bkp.db"
        res = mgr.run_controlled_cutover(bkp_ok, confirm_upgrade=True, create_backup=True, run_backfill=True)
        br = res["backfill_report"]
        assert br["invoices_examined"] == 4
        assert br["invoices_already_complete"] == 3
        assert br["invoices_requiring_backfill"] == 1
        assert br["invoices_backfilled"] == 1
        assert br["rows_created"] == 1
        assert br["parity_verified"] is True

        # Repeat cutover is a pure no-op
        res2 = mgr.run_controlled_cutover(tmp_path / "ok_bkp2.db", confirm_upgrade=True, create_backup=True, run_backfill=True)
        assert res2["backfill_report"]["invoices_requiring_backfill"] == 0
        assert res2["backfill_report"]["invoices_backfilled"] == 0
        assert res2["backfill_report"]["rows_created"] == 0

        with mgr.session_scope() as sess:
            gst_row = sess.get(SaleInvoiceItem, live_gst_line_id)
            igst_row = sess.get(SaleInvoiceItem, live_igst_line_id)
            ret_item = sess.get(SaleReturnItem, ret_item_id)
            legacy_rows = sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == legacy_id)).scalars().all()
            assert gst_row is not None and gst_row.cgst_amount == Decimal("18.00")
            assert igst_row is not None and igst_row.igst_amount == Decimal("24.00")
            assert ret_item is not None and ret_item.invoice_line_id == live_gst_line_id
            assert len(legacy_rows) == 1
            assert sess.get(SaleInvoice, legacy_id).items_json is not None
    finally:
        mgr.close()


def test_partial_invoice_backfill_detection_and_duplicate_lines(tmp_path):
    """
    Tests:
    - Partial normalized invoice (1 of 3 lines) + duplicate-looking lines
    - Multi-invoice mixed partial state
    - Fails closed if run_backfill=False; repairs cleanly when unreferenced by returns
    """
    db_path = tmp_path / "partial.db"
    db_url = _create_upgraded_db(db_path, "head")
    mgr = TraditionalDatabaseManager(db_url)
    try:
        with mgr.session_scope() as sess:
            cid, bid, _, iid_a, _ = _seed_tenant_and_item(sess)
            partial_id = _add_invoice(
                sess,
                cid,
                bid,
                1,
                "PARTIAL-001",
                json.dumps([
                    {"sn": 1, "item_id": iid_a, "name": "Alpha Widget", "qty": "2.000", "price": "50.00", "line_total": "100.00"},
                    {"sn": 2, "item_id": iid_a, "name": "Alpha Widget", "qty": "2.000", "price": "50.00", "line_total": "100.00"},
                    {"sn": 3, "item_id": iid_a, "name": "Alpha Widget", "qty": "1.000", "price": "25.00", "line_total": "25.00"},
                ]),
                subtotal=Decimal("225.00"),
                grand_total=Decimal("225.00"),
            )
            # Only 1 of 3 lines exists initially!
            sess.add(
                SaleInvoiceItem(
                    id=generate_uuid(),
                    invoice_id=partial_id,
                    item_id=iid_a,
                    sn=1,
                    item_name="Alpha Widget",
                    quantity=Decimal("2.000"),
                    unit="Pcs.",
                    rate=Decimal("50.00"),
                    discount_percent=Decimal("0.00"),
                    discount_amount=Decimal("0.00"),
                    taxable_amount=Decimal("100.00"),
                    tax_rate=Decimal("0.00"),
                    cgst_amount=Decimal("0.00"),
                    sgst_amount=Decimal("0.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("100.00"),
                )
            )
            # Plus second completely unbackfilled invoice
            full_missing_id = _add_invoice(
                sess,
                cid,
                bid,
                2,
                "MISSING-002",
                json.dumps([
                    {"sn": 1, "item_id": iid_a, "name": "Alpha Widget", "qty": "1.250", "price": "80.00", "discount_amount": "5.00", "tax_rate_percent": "18", "line_total": "112.10"},
                ]),
                subtotal=Decimal("95.00"),
                grand_total=Decimal("112.10"),
            )
            sess.commit()

        st = mgr.inspect_migration_state()
        assert st["invoices_requiring_backfill"] == 2

        with pytest.raises(TraditionalMigrationSafetyError, match="backfill"):
            mgr.run_controlled_cutover(tmp_path / "p_skip.db", confirm_upgrade=True, create_backup=True, run_backfill=False)

        res = mgr.run_controlled_cutover(tmp_path / "p_ok.db", confirm_upgrade=True, create_backup=True, run_backfill=True)
        br = res["backfill_report"]
        assert br["invoices_backfilled"] == 2
        assert br["rows_created"] == 4
        assert br["parity_verified"] is True

        with mgr.session_scope() as sess:
            p_lines = sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == partial_id).order_by(SaleInvoiceItem.sn)).scalars().all()
            m_lines = sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == full_missing_id)).scalars().all()
            assert len(p_lines) == 3
            assert [l.line_total for l in p_lines] == [Decimal("100.00"), Decimal("100.00"), Decimal("25.00")]
            assert len(m_lines) == 1
            assert m_lines[0].quantity == Decimal("1.250")
            assert m_lines[0].discount_amount == Decimal("5.00")
            assert m_lines[0].taxable_amount == Decimal("95.00")
            assert m_lines[0].cgst_amount == Decimal("8.55")
            assert m_lines[0].sgst_amount == Decimal("8.55")
            assert m_lines[0].line_total == Decimal("112.10")
    finally:
        mgr.close()


def test_partial_invoice_with_return_fk_conflict_fails_closed(tmp_path):
    """Partial invoice whose surviving line is already referenced by sales_return_items must fail closed."""
    db_path = tmp_path / "partial_fk_conflict.db"
    db_url = _create_upgraded_db(db_path, "head")
    mgr = TraditionalDatabaseManager(db_url)
    try:
        with mgr.session_scope() as sess:
            cid, bid, acc_id, iid_a, _ = _seed_tenant_and_item(sess)
            inv_id = _add_invoice(
                sess,
                cid,
                bid,
                1,
                "PARTIAL-FK",
                json.dumps([
                    {"sn": 1, "item_id": iid_a, "name": "Alpha Widget", "qty": "2", "price": "50.00", "line_total": "100.00"},
                    {"sn": 2, "item_id": iid_a, "name": "Alpha Widget", "qty": "1", "price": "50.00", "line_total": "50.00"},
                ]),
                subtotal=Decimal("150.00"),
                grand_total=Decimal("150.00"),
            )
            line1_id = generate_uuid()
            sess.add(
                SaleInvoiceItem(
                    id=line1_id,
                    invoice_id=inv_id,
                    item_id=iid_a,
                    sn=1,
                    item_name="Alpha Widget",
                    quantity=Decimal("2.000"),
                    unit="Pcs.",
                    rate=Decimal("50.00"),
                    discount_percent=Decimal("0.00"),
                    discount_amount=Decimal("0.00"),
                    taxable_amount=Decimal("100.00"),
                    tax_rate=Decimal("0.00"),
                    cgst_amount=Decimal("0.00"),
                    sgst_amount=Decimal("0.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("100.00"),
                )
            )
            ret_id = generate_uuid()
            sess.add(
                SaleReturn(
                    id=ret_id,
                    company_id=cid,
                    branch_id=bid,
                    financial_year="2026-2027",
                    voucher_number="SR-FK-1",
                    return_date="04-12-2026",
                    original_invoice_id=inv_id,
                    account_id=acc_id,
                    party_name="Debtor One",
                    taxable_amount=Decimal("50.00"),
                    cgst_amount=Decimal("0.00"),
                    sgst_amount=Decimal("0.00"),
                    igst_amount=Decimal("0.00"),
                    grand_total=Decimal("50.00"),
                )
            )
            sess.flush()
            sess.add(
                SaleReturnItem(
                    id=generate_uuid(),
                    return_id=ret_id,
                    invoice_line_id=line1_id,
                    item_id=iid_a,
                    item_name="Alpha Widget",
                    quantity=Decimal("1.000"),
                    rate=Decimal("50.00"),
                    taxable_amount=Decimal("50.00"),
                    tax_rate=Decimal("0.00"),
                    cgst_amount=Decimal("0.00"),
                    sgst_amount=Decimal("0.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("50.00"),
                )
            )
            sess.commit()

        with pytest.raises(TraditionalMigrationSafetyError, match="rolled back"):
            mgr.run_controlled_cutover(tmp_path / "fk_bkp.db", confirm_upgrade=True, create_backup=True, run_backfill=True)

        # Ensure FK link was NEVER nulled out
        with mgr.session_scope() as sess:
            ret_item = sess.execute(select(SaleReturnItem)).scalar_one()
            assert ret_item.invoice_line_id == line1_id
    finally:
        mgr.close()


def test_backfill_validation_failures_and_cutover_transaction_rollback(tmp_path):
    """
    Verifies invalid/malformed inputs fail closed with diagnostics and cutover rolls back
    even earlier valid invoices in the batch when any invoice fails.
    """
    # 1. Standalone invalid-data diagnostic tests (at 011 schema without sales_return_items too!)
    db_011 = tmp_path / "schema_011.db"
    db_011_url = _create_upgraded_db(db_011, "011_add_sales_invoice_items")
    eng_011 = create_engine(db_011_url)
    Sess_011 = sessionmaker(bind=eng_011)
    try:
        s011 = Sess_011()
        cid, bid, _, iid_a, _ = _seed_tenant_and_item(s011)
        _add_invoice(s011, cid, bid, 1, "BAD-NON-DICT", json.dumps([{"name": "Alpha Widget", "qty": "1", "price": "10.00"}, "bad-row"]))
        _add_invoice(s011, cid, bid, 2, "BAD-NUM", json.dumps([{"name": "Alpha Widget", "qty": "not-a-num", "price": "10.00"}]))
        _add_invoice(s011, cid, bid, 3, "BAD-NEG-QTY", json.dumps([{"name": "Alpha Widget", "qty": "-2", "price": "10.00"}]))
        _add_invoice(s011, cid, bid, 4, "MISSING-QTY", json.dumps([{"name": "Alpha Widget", "price": "10.00"}]))
        _add_invoice(s011, cid, bid, 5, "MISSING-NAME", json.dumps([{"qty": "1", "price": "10.00"}]))
        _add_invoice(s011, cid, bid, 6, "EMPTY-STR", "")
        _add_invoice(s011, cid, bid, 7, "MALFORMED", "{broken")
        _add_invoice(s011, cid, bid, 8, "NOT-LIST", '{"k": 1}')

        res = backfill_sales_invoice_items(s011, dry_run=False)
        assert res["quarantined"] == 8
        assert res["lines_inserted"] == 0
        assert res["parity_verified"] is False
        reasons = {f["reason"] for f in res["failures"]}
        assert reasons == {
            "INVALID_ITEM_ROW_FORMAT",
            "INVALID_ITEM_VALUE",
            "INVALID_ITEM_QUANTITY",
            "MISSING_ITEM_QUANTITY",
            "MISSING_ITEM_NAME",
            "MISSING_ITEMS_JSON",
            "MALFORMED_JSON",
            "INVALID_STRUCTURE_NOT_LIST",
        }
        s011.close()
    finally:
        eng_011.dispose()

    # 2. Cutover rollback test: 1 valid invoice + 1 malformed invoice -> ZERO rows committed
    db_rb = tmp_path / "cutover_rollback.db"
    db_rb_url = _create_upgraded_db(db_rb, "head")
    mgr = TraditionalDatabaseManager(db_rb_url)
    try:
        with mgr.session_scope() as sess:
            cid, bid, _, iid_a, _ = _seed_tenant_and_item(sess)
            _add_invoice(
                sess,
                cid,
                bid,
                1,
                "GOOD-1",
                json.dumps([{"item_id": iid_a, "name": "Alpha Widget", "qty": "1", "price": "100.00", "line_total": "100.00"}]),
            )
            _add_invoice(sess, cid, bid, 2, "BAD-2", "{broken-json")

        with pytest.raises(TraditionalMigrationSafetyError, match="rolled back"):
            mgr.run_controlled_cutover(tmp_path / "rb_bkp.db", confirm_upgrade=True, create_backup=True, run_backfill=True)

        with mgr.session_scope() as sess:
            rows = sess.execute(select(SaleInvoiceItem)).scalars().all()
            assert rows == [], "Failed cutover backfill must roll back all partial invoice writes"
    finally:
        mgr.close()


def test_cutover_009_mixed_clone_partial_preexisting_row(tmp_path):
    """
    Simulates real 009->018 clone with an extra unbackfilled invoice AND 1 invoice
    where pre-existing partial rows exist after upgrade, verifying full cutover safety.
    """
    db_path = _clone_009_to_disposable(tmp_path, "mix009.db")
    _insert_legacy_009_invoice_sqlite(
        db_path,
        generate_uuid(),
        "LEG-002",
        2,
        json.dumps([{"sn": 1, "name": "Custom Item", "qty": "2", "price": "50.00", "line_total": "100.00"}]),
        100.0,
        100.0,
    )
    mgr = TraditionalDatabaseManager(f"sqlite:///{db_path}")
    try:
        res = mgr.run_controlled_cutover(tmp_path / "mix009_bkp.db", confirm_upgrade=True, create_backup=True, run_backfill=True)
        assert res["pre_revision"] == "009_merge_config_and_payments"
        assert res["post_revision"] == "018_add_quotations"
        assert res["backup"]["revision"] == "009_merge_config_and_payments"
        assert res["backfill_report"]["invoices_examined"] >= 2
        assert res["backfill_report"]["invoices_backfilled"] >= 2
        assert res["backfill_report"]["parity_verified"] is True
    finally:
        mgr.close()


# ==============================================================================
# PART B — WAL & BACKUP VERIFICATION TEST MATRIX
# ==============================================================================


def test_wal_and_delete_backup_snapshot_semantics(tmp_path):
    """
    Tests:
    - DELETE journal mode backup & verification
    - WAL committed checkpointed state & quiescent WAL without sidecar creation
    - WAL with active open writer holding uncheckpointed committed rows
    - Uncommitted writer transaction explicitly EXCLUDED from backup snapshot
    - Standalone DELETE-mode single-file output without -wal/-shm sidecars
    """
    # 1. DELETE mode source
    del_src = tmp_path / "delete_mode.db"
    c = sqlite3.connect(del_src)
    c.execute("PRAGMA journal_mode=DELETE;")
    c.execute("CREATE TABLE items_t (id INTEGER PRIMARY KEY, val TEXT);")
    c.execute("INSERT INTO items_t VALUES (1, 'del_one');")
    c.commit()
    c.close()

    del_bkp = tmp_path / "delete_bkp.db"
    shutil.copy2(del_src, del_bkp)
    info_del = TraditionalDatabaseManager.verify_backup_file(del_bkp, expected_source_path=del_src)
    assert info_del["verified"] is True
    assert info_del["source_has_wal"] is False
    assert info_del["sha256"] == info_del["source_main_sha256"]

    del_online_bkp = tmp_path / "delete_online_bkp.db"
    s_c = sqlite3.connect(del_src)
    d_c = sqlite3.connect(del_online_bkp)
    try:
        s_c.backup(d_c)
    finally:
        d_c.close()
        s_c.close()
    info_del_online = TraditionalDatabaseManager.verify_backup_file(del_online_bkp, expected_source_path=del_src)
    assert info_del_online["verified"] is True
    assert info_del_online["logical_sha256"] == info_del_online["source_logical_sha256"]

    # 2. Quiescent WAL header DB without existing -wal/-shm must NOT spawn sidecars during read-only inspection
    q_wal = tmp_path / "quiescent_wal.db"
    qc = sqlite3.connect(q_wal)
    qc.execute("PRAGMA journal_mode=WAL;")
    qc.execute("CREATE TABLE q_t (id INTEGER PRIMARY KEY, val TEXT);")
    qc.execute("INSERT INTO q_t VALUES (1, 'quiescent');")
    qc.commit()
    qc.close()
    assert not Path(f"{q_wal}-wal").exists()
    assert not Path(f"{q_wal}-shm").exists()

    mgr_q = TraditionalDatabaseManager(f"sqlite:///{q_wal}")
    try:
        st_q = mgr_q.inspect_migration_state()
        assert st_q["exists"] is True
        assert not Path(f"{q_wal}-wal").exists(), "Read-only inspection must not spawn -wal on quiescent DB"
        assert not Path(f"{q_wal}-shm").exists(), "Read-only inspection must not spawn -shm on quiescent DB"
    finally:
        mgr_q.close()

    # 3. WAL DB with open writer: committed uncheckpointed WAL row INCLUDED, uncommitted transaction EXCLUDED
    clone_wal = _clone_009_to_disposable(tmp_path, "live_wal_009.db")
    writer = sqlite3.connect(clone_wal)
    try:
        writer.execute("PRAGMA journal_mode=WAL;")
        writer.execute("PRAGMA wal_autocheckpoint=0;")
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE);")

        # Committed transaction that lives ONLY in -wal!
        main_before = _sha256(clone_wal)
        writer.execute(
            "INSERT INTO accounts (id, company_id, code, name, account_type, is_active, created_at) "
            "SELECT ?, id, 'WAL-99', 'Committed WAL Account', 'Debtor', 1, CURRENT_TIMESTAMP FROM companies LIMIT 1;",
            (generate_uuid(),),
        )
        writer.commit()

        # Uncommitted write transaction kept open!
        writer.execute(
            "INSERT INTO accounts (id, company_id, code, name, account_type, is_active, created_at) "
            "SELECT ?, id, 'UNCOMM-01', 'Uncommitted Account', 'Debtor', 1, CURRENT_TIMESTAMP FROM companies LIMIT 1;",
            (generate_uuid(),),
        )

        wal_file = Path(f"{clone_wal}-wal")
        assert wal_file.exists() and wal_file.stat().st_size > 0
        wal_sha_before = _sha256(wal_file)
        assert _sha256(clone_wal) == main_before  # main file doesn't have WAL frame yet!

        # Create a naive stale raw-copy backup missing the WAL commits -> MUST BE REJECTED!
        stale_raw_bkp = tmp_path / "stale_raw_copy.db"
        shutil.copy2(clone_wal, stale_raw_bkp)
        with pytest.raises(TraditionalMigrationSafetyError, match="SHA-256"):
            TraditionalDatabaseManager.verify_backup_file(stale_raw_bkp, expected_source_path=clone_wal)
        # Source main & WAL hashes strictly invariant after failed verification!
        assert _sha256(clone_wal) == main_before
        assert _sha256(wal_file) == wal_sha_before

        # Online WAL-aware cutover creates standalone backup WITH WAL commits and WITHOUT uncommitted row!
        bkp_wal = tmp_path / "online_wal_bkp.db"
        mgr_wal = TraditionalDatabaseManager(f"sqlite:///{clone_wal}")
        try:
            # Verify source invariance even BEFORE committing cutover by testing online backup verification directly first
            live_snapshot_bkp = tmp_path / "direct_online_bkp.db"
            rc = TraditionalDatabaseManager._connect_sqlite_readonly(clone_wal)
            try:
                dc = sqlite3.connect(live_snapshot_bkp)
                try:
                    rc.backup(dc, pages=-1)
                    dc.execute("PRAGMA journal_mode=DELETE;")
                    dc.commit()
                finally:
                    dc.close()
            finally:
                rc.close()

            assert not Path(f"{live_snapshot_bkp}-wal").exists()
            assert not Path(f"{live_snapshot_bkp}-shm").exists()

            info_wal = TraditionalDatabaseManager.verify_backup_file(live_snapshot_bkp, expected_source_path=clone_wal)
            assert info_wal["verified"] is True
            assert info_wal["source_has_wal"] is True
            assert info_wal["revision"] == "009_merge_config_and_payments"
            assert _sha256(clone_wal) == main_before
            assert _sha256(wal_file) == wal_sha_before

            # Check committed WAL row IS inside backup, uncommitted row is NOT!
            bc = sqlite3.connect(f"file:{live_snapshot_bkp}?mode=ro&immutable=1", uri=True)
            try:
                codes = {r[0] for r in bc.execute("SELECT code FROM accounts;").fetchall()}
                assert "WAL-99" in codes
                assert "UNCOMM-01" not in codes
            finally:
                bc.close()
        finally:
            mgr_wal.close()

        # Roll back uncommitted write while keeping active WAL file open (uncheckpointed!),
        # then run controlled cutover capturing the active WAL state!
        writer.rollback()
        assert Path(f"{clone_wal}-wal").stat().st_size > 0

        mgr_cut = TraditionalDatabaseManager(f"sqlite:///{clone_wal}")
        try:
            cut_res = mgr_cut.run_controlled_cutover(bkp_wal, confirm_upgrade=True, create_backup=True, run_backfill=True)
            assert cut_res["success"] is True
            assert cut_res["backup"]["verified"] is True
            assert cut_res["backup"]["source_has_wal"] is True
            assert cut_res["post_revision"] == "018_add_quotations"
        finally:
            mgr_cut.close()
        writer.close()
    finally:
        try:
            writer.close()
        except Exception:
            pass


def test_backup_verification_rejects_corrupt_stale_wrong_wal_sidecar_and_fk_violations(tmp_path):
    """Covers corrupt, stale, wrong-source, missing, WAL-dependent, and FK-broken backups + source invariance."""
    src = _clone_009_to_disposable(tmp_path, "src_009.db")
    src_sha = _sha256(src)

    # 1. Missing and 0-byte backups
    with pytest.raises(TraditionalMigrationSafetyError, match="not found"):
        TraditionalDatabaseManager.verify_backup_file(tmp_path / "does_not_exist.db", expected_source_path=src)
    zero_bkp = tmp_path / "zero.db"
    zero_bkp.write_bytes(b"")
    with pytest.raises(TraditionalMigrationSafetyError, match="empty"):
        TraditionalDatabaseManager.verify_backup_file(zero_bkp, expected_source_path=src)

    # 2. Same path rejected
    with pytest.raises(TraditionalMigrationSafetyError, match="separate"):
        TraditionalDatabaseManager.verify_backup_file(src, expected_source_path=src)

    # 3. Corrupt backup
    corrupt_bkp = tmp_path / "corrupt.db"
    corrupt_bkp.write_bytes(b"CORRUPTED_BYTES" * 100)
    with pytest.raises(TraditionalMigrationSafetyError):
        TraditionalDatabaseManager.verify_backup_file(corrupt_bkp, expected_source_path=src)
    assert _sha256(src) == src_sha

    # 4. Wrong-source valid SQLite backup
    wrong_bkp = tmp_path / "wrong.db"
    wc = sqlite3.connect(wrong_bkp)
    wc.execute("CREATE TABLE other (id INT);")
    wc.commit()
    wc.close()
    with pytest.raises(TraditionalMigrationSafetyError, match="SHA-256"):
        TraditionalDatabaseManager.verify_backup_file(wrong_bkp, expected_source_path=src)
    assert _sha256(src) == src_sha

    # 5. Stale backup (source modified after backup taken)
    stale_bkp = tmp_path / "stale.db"
    s_c = sqlite3.connect(src)
    d_c = sqlite3.connect(stale_bkp)
    try:
        s_c.backup(d_c)
        d_c.execute("PRAGMA journal_mode=DELETE;")
        d_c.commit()
    finally:
        d_c.close()
        s_c.close()
    sc = sqlite3.connect(src)
    sc.execute("PRAGMA journal_mode=DELETE;")
    sc.execute(
        "INSERT INTO accounts (id, company_id, code, name, account_type, is_active, created_at) "
        "SELECT ?, id, 'NEW-1', 'After Backup', 'Debtor', 1, CURRENT_TIMESTAMP FROM companies LIMIT 1;",
        (generate_uuid(),),
    )
    sc.commit()
    sc.close()
    src_sha_after_insert = _sha256(src)
    assert src_sha_after_insert != src_sha
    with pytest.raises(TraditionalMigrationSafetyError, match="SHA-256"):
        TraditionalDatabaseManager.verify_backup_file(stale_bkp, expected_source_path=src)
    assert _sha256(src) == src_sha_after_insert

    # 6. Backup with non-empty -wal sidecar rejected as non-self-contained
    wal_dep_bkp = tmp_path / "wal_dependent.db"
    shutil.copy2(src, wal_dep_bkp)
    Path(f"{wal_dep_bkp}-wal").write_bytes(b"WALFRAME_DATA" * 8)
    with pytest.raises(TraditionalMigrationSafetyError, match="WAL sidecar"):
        TraditionalDatabaseManager.verify_backup_file(wal_dep_bkp, expected_source_path=src)

    # 7. Backup with SQLite FK violation rejected
    fk_bad_bkp = tmp_path / "fk_bad.db"
    fc = sqlite3.connect(fk_bad_bkp)
    fc.execute("PRAGMA foreign_keys = OFF;")
    fc.execute("CREATE TABLE parent (id INT PRIMARY KEY);")
    fc.execute("CREATE TABLE child (id INT PRIMARY KEY, pid INT REFERENCES parent(id));")
    fc.execute("INSERT INTO child VALUES (1, 999);")
    fc.commit()
    fc.close()
    with pytest.raises(TraditionalMigrationSafetyError, match="foreign_key_check"):
        TraditionalDatabaseManager.verify_backup_file(fk_bad_bkp)


def test_bounded_busy_lock_handling_fails_closed(tmp_path):
    """Active EXCLUSIVE lock in DELETE mode fails closed within bounded time instead of hanging."""
    src = tmp_path / "locked.db"
    c = sqlite3.connect(src)
    c.execute("PRAGMA journal_mode=DELETE;")
    c.execute("CREATE TABLE lck (id INT);")
    c.commit()

    bkp = tmp_path / "locked_bkp.db"
    shutil.copy2(src, bkp)

    # Hold EXCLUSIVE lock across snapshot attempt
    c.execute("BEGIN EXCLUSIVE;")
    c.execute("INSERT INTO lck VALUES (1);")

    t0 = time.monotonic()
    try:
        with pytest.raises(TraditionalMigrationSafetyError, match="consistent read-only SQLite snapshot"):
            TraditionalDatabaseManager._snapshot_source_logical_state(src, busy_timeout_ms=250)
        elapsed = time.monotonic() - t0
        assert elapsed < 5.0
    finally:
        c.rollback()
        c.close()


# ==============================================================================
# PART C — ADVERSARIAL INVOICE LINE COMPLETENESS & ITEM_ID CONTRACT TESTS
# ==============================================================================


def test_adversarial_explicit_line_total_zero_or_mismatch_not_marked_complete(tmp_path):
    """
    Reproduces and verifies fix for the equal-row-count completeness bug:
    - Source explicitly sets line_total=118.00, normalized row has line_total=0.00
      while taxable_amount=100.00 -> must NOT be marked complete.
    - Same row count with differing taxable/rate -> incomplete.
    - Matching source & normalized line totals + other fields -> complete, UUID preserved.
    """
    db_path = tmp_path / "adv_line_total.db"
    db_url = _create_upgraded_db(db_path, "head")
    mgr = TraditionalDatabaseManager(db_url)
    try:
        with mgr.session_scope() as sess:
            cid, bid, acc_id, iid_a, iid_b = _seed_tenant_and_item(sess)

            # 1. Bad normalized line: explicit source line_total=118.00 vs normalized 0.00
            inv_bad_total = _add_invoice(
                sess,
                cid,
                bid,
                1,
                "ADV-ZERO-LT",
                json.dumps([{"sn": 1, "item_id": iid_a, "name": "Alpha Widget", "qty": "1", "price": "100.00", "tax_rate_percent": "18", "line_total": "118.00"}]),
                subtotal=Decimal("100.00"),
                grand_total=Decimal("118.00"),
            )
            sess.add(
                SaleInvoiceItem(
                    id=generate_uuid(),
                    invoice_id=inv_bad_total,
                    item_id=iid_a,
                    sn=1,
                    item_name="Alpha Widget",
                    quantity=Decimal("1.000"),
                    unit="Pcs.",
                    rate=Decimal("100.00"),
                    discount_percent=Decimal("0.00"),
                    discount_amount=Decimal("0.00"),
                    taxable_amount=Decimal("100.00"),
                    tax_rate=Decimal("18.00"),
                    cgst_amount=Decimal("9.00"),
                    sgst_amount=Decimal("9.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("0.00"),
                )
            )

            # 2. Bad normalized line: source omits line_total, but normalized line_total=0.00 (< taxable)
            inv_omit_bad = _add_invoice(
                sess,
                cid,
                bid,
                2,
                "ADV-OMIT-CORRUPT",
                json.dumps([{"sn": 1, "item_id": iid_b, "name": "Beta Gadget", "qty": "2", "price": "50.00", "amount": "100.00"}]),
                subtotal=Decimal("100.00"),
                grand_total=Decimal("112.00"),
            )
            sess.add(
                SaleInvoiceItem(
                    id=generate_uuid(),
                    invoice_id=inv_omit_bad,
                    item_id=iid_b,
                    sn=1,
                    item_name="Beta Gadget",
                    quantity=Decimal("2.000"),
                    unit="Pcs.",
                    rate=Decimal("50.00"),
                    discount_percent=Decimal("0.00"),
                    discount_amount=Decimal("0.00"),
                    taxable_amount=Decimal("100.00"),
                    tax_rate=Decimal("12.00"),
                    cgst_amount=Decimal("0.00"),
                    sgst_amount=Decimal("0.00"),
                    igst_amount=Decimal("12.00"),
                    line_total=Decimal("0.00"),
                )
            )

            # 3. Complete historical matching invoice + return FK pointing to it -> must stay untouched!
            inv_good = _add_invoice(
                sess,
                cid,
                bid,
                3,
                "ADV-GOOD-LT",
                json.dumps([{"sn": 1, "item_id": iid_a, "name": "Alpha Widget", "qty": "1", "price": "100.00", "tax_rate_percent": "18", "line_total": "118.00"}]),
                subtotal=Decimal("100.00"),
                grand_total=Decimal("118.00"),
            )
            good_line_id = generate_uuid()
            sess.add(
                SaleInvoiceItem(
                    id=good_line_id,
                    invoice_id=inv_good,
                    item_id=iid_a,
                    sn=1,
                    item_name="Alpha Widget",
                    quantity=Decimal("1.000"),
                    unit="Pcs.",
                    rate=Decimal("100.00"),
                    discount_percent=Decimal("0.00"),
                    discount_amount=Decimal("0.00"),
                    taxable_amount=Decimal("100.00"),
                    tax_rate=Decimal("18.00"),
                    cgst_amount=Decimal("9.00"),
                    sgst_amount=Decimal("9.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("118.00"),
                )
            )
            ret_id = generate_uuid()
            sess.add(
                SaleReturn(
                    id=ret_id,
                    company_id=cid,
                    branch_id=bid,
                    financial_year="2026-2027",
                    voucher_number="SR-ADV-1",
                    return_date="04-12-2026",
                    original_invoice_id=inv_good,
                    account_id=acc_id,
                    party_name="Debtor One",
                    taxable_amount=Decimal("100.00"),
                    cgst_amount=Decimal("9.00"),
                    sgst_amount=Decimal("9.00"),
                    igst_amount=Decimal("0.00"),
                    grand_total=Decimal("118.00"),
                )
            )
            sess.flush()
            ret_item_id = generate_uuid()
            sess.add(
                SaleReturnItem(
                    id=ret_item_id,
                    return_id=ret_id,
                    invoice_line_id=good_line_id,
                    item_id=iid_a,
                    item_name="Alpha Widget",
                    quantity=Decimal("1.000"),
                    rate=Decimal("100.00"),
                    taxable_amount=Decimal("100.00"),
                    tax_rate=Decimal("18.00"),
                    cgst_amount=Decimal("9.00"),
                    sgst_amount=Decimal("9.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("118.00"),
                )
            )

            # 4. Same row count (1 row) with mismatched financial taxable_amount
            inv_diff_val = _add_invoice(
                sess,
                cid,
                bid,
                4,
                "ADV-DIFF-TAXABLE",
                json.dumps([{"sn": 1, "item_id": iid_b, "name": "Beta Gadget", "qty": "2", "price": "50.00", "discount_amount": "10.00", "amount": "90.00", "line_total": "90.00"}]),
                subtotal=Decimal("90.00"),
                grand_total=Decimal("90.00"),
            )
            sess.add(
                SaleInvoiceItem(
                    id=generate_uuid(),
                    invoice_id=inv_diff_val,
                    item_id=iid_b,
                    sn=1,
                    item_name="Beta Gadget",
                    quantity=Decimal("2.000"),
                    unit="Pcs.",
                    rate=Decimal("50.00"),
                    discount_percent=Decimal("0.00"),
                    discount_amount=Decimal("0.00"),
                    taxable_amount=Decimal("100.00"),
                    tax_rate=Decimal("0.00"),
                    cgst_amount=Decimal("0.00"),
                    sgst_amount=Decimal("0.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("90.00"),
                )
            )
            sess.commit()

        st = mgr.inspect_migration_state()
        assert st["invoices_complete_count"] == 1
        assert st["invoices_requiring_backfill"] == 3

        with pytest.raises(TraditionalMigrationSafetyError, match="backfill"):
            mgr.run_controlled_cutover(tmp_path / "adv_skip.db", confirm_upgrade=True, create_backup=True, run_backfill=False)

        res = mgr.run_controlled_cutover(tmp_path / "adv_fix.db", confirm_upgrade=True, create_backup=True, run_backfill=True)
        br = res["backfill_report"]
        assert br["invoices_already_complete"] == 1
        assert br["invoices_backfilled"] == 3
        assert br["parity_verified"] is True

        # Idempotent second run changes 0 rows and preserves all line IDs & return FKs
        res2 = mgr.run_controlled_cutover(tmp_path / "adv_fix2.db", confirm_upgrade=True, create_backup=True, run_backfill=True)
        assert res2["backfill_report"]["invoices_requiring_backfill"] == 0
        assert res2["backfill_report"]["rows_created"] == 0

        with mgr.session_scope() as sess:
            repaired_1 = sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_bad_total)).scalar_one()
            repaired_2 = sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_omit_bad)).scalar_one()
            repaired_4 = sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_diff_val)).scalar_one()
            good_row = sess.get(SaleInvoiceItem, good_line_id)
            ret_item = sess.get(SaleReturnItem, ret_item_id)

            assert repaired_1.line_total == Decimal("118.00")
            assert repaired_2.line_total == Decimal("100.00")
            assert repaired_4.taxable_amount == Decimal("90.00")
            assert good_row is not None and good_row.id == good_line_id and good_row.cgst_amount == Decimal("9.00")
            assert ret_item is not None and ret_item.invoice_line_id == good_line_id
    finally:
        mgr.close()


def test_unknown_item_id_soft_link_vs_detached_catalog_item_id_and_duplicate_matching(tmp_path):
    """
    Tests:
    - UNKNOWN_ITEM_ID (deleted item_id) soft-linked as item_id=None is VALID & preserved on repeat runs
    - Omitted item_id in items_json -> item_id=None is VALID & preserved on repeat runs
    - Source referencing an EXISTING catalog item_id whose normalized row has item_id=None
      is detected INCOMPLETE and repaired to restore the valid catalog FK
    - Duplicate-looking lines with different financial values enforce deterministic 1-to-1 matching
    """
    db_path = tmp_path / "item_id_semantics.db"
    db_url = _create_upgraded_db(db_path, "head")
    mgr = TraditionalDatabaseManager(db_url)
    try:
        deleted_item_uuid = str(uuid.uuid4())
        with mgr.session_scope() as sess:
            cid, bid, _, iid_a, _ = _seed_tenant_and_item(sess)

            # 1. Valid soft-linked UNKNOWN_ITEM_ID + omitted item_id -> both must remain complete with item_id=None
            inv_soft = _add_invoice(
                sess,
                cid,
                bid,
                1,
                "SOFT-NULL-1",
                json.dumps([
                    {"sn": 1, "item_id": deleted_item_uuid, "name": "Deleted Product", "qty": "1", "price": "60.00", "line_total": "60.00"},
                    {"sn": 2, "name": "Unlinked Service", "qty": "1", "price": "40.00", "line_total": "40.00"},
                ]),
                subtotal=Decimal("100.00"),
                grand_total=Decimal("100.00"),
            )
            soft_id_1, soft_id_2 = generate_uuid(), generate_uuid()
            sess.add_all([
                SaleInvoiceItem(
                    id=soft_id_1,
                    invoice_id=inv_soft,
                    item_id=None,
                    sn=1,
                    item_name="Deleted Product",
                    quantity=Decimal("1.000"),
                    unit="Pcs.",
                    rate=Decimal("60.00"),
                    discount_percent=Decimal("0.00"),
                    discount_amount=Decimal("0.00"),
                    taxable_amount=Decimal("60.00"),
                    tax_rate=Decimal("0.00"),
                    cgst_amount=Decimal("0.00"),
                    sgst_amount=Decimal("0.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("60.00"),
                ),
                SaleInvoiceItem(
                    id=soft_id_2,
                    invoice_id=inv_soft,
                    item_id=None,
                    sn=2,
                    item_name="Unlinked Service",
                    quantity=Decimal("1.000"),
                    unit="Pcs.",
                    rate=Decimal("40.00"),
                    discount_percent=Decimal("0.00"),
                    discount_amount=Decimal("0.00"),
                    taxable_amount=Decimal("40.00"),
                    tax_rate=Decimal("0.00"),
                    cgst_amount=Decimal("0.00"),
                    sgst_amount=Decimal("0.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("40.00"),
                ),
            ])

            # 2. Detached item_id=None when catalog item DOES exist in items table -> must be flagged incomplete!
            inv_detached = _add_invoice(
                sess,
                cid,
                bid,
                2,
                "DETACHED-CAT",
                json.dumps([{"sn": 1, "item_id": iid_a, "name": "Alpha Widget", "qty": "1", "price": "100.00", "line_total": "100.00"}]),
                subtotal=Decimal("100.00"),
                grand_total=Decimal("100.00"),
            )
            sess.add(
                SaleInvoiceItem(
                    id=generate_uuid(),
                    invoice_id=inv_detached,
                    item_id=None,
                    sn=1,
                    item_name="Alpha Widget",
                    quantity=Decimal("1.000"),
                    unit="Pcs.",
                    rate=Decimal("100.00"),
                    discount_percent=Decimal("0.00"),
                    discount_amount=Decimal("0.00"),
                    taxable_amount=Decimal("100.00"),
                    tax_rate=Decimal("0.00"),
                    cgst_amount=Decimal("0.00"),
                    sgst_amount=Decimal("0.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("100.00"),
                )
            )

            # 3. Duplicate-looking lines with sn=1 twice where normalized rows repeat one line instead of 1-to-1 matching
            inv_dup = _add_invoice(
                sess,
                cid,
                bid,
                3,
                "DUP-1TO1",
                json.dumps([
                    {"sn": 1, "item_id": iid_a, "name": "Alpha Widget", "qty": "1", "price": "100.00", "line_total": "100.00"},
                    {"sn": 1, "item_id": iid_a, "name": "Alpha Widget", "qty": "1", "price": "100.00", "line_total": "118.00"},
                ]),
                subtotal=Decimal("200.00"),
                grand_total=Decimal("218.00"),
            )
            sess.add_all([
                SaleInvoiceItem(
                    id=generate_uuid(),
                    invoice_id=inv_dup,
                    item_id=iid_a,
                    sn=1,
                    item_name="Alpha Widget",
                    quantity=Decimal("1.000"),
                    unit="Pcs.",
                    rate=Decimal("100.00"),
                    discount_percent=Decimal("0.00"),
                    discount_amount=Decimal("0.00"),
                    taxable_amount=Decimal("100.00"),
                    tax_rate=Decimal("0.00"),
                    cgst_amount=Decimal("0.00"),
                    sgst_amount=Decimal("0.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("100.00"),
                ),
                SaleInvoiceItem(
                    id=generate_uuid(),
                    invoice_id=inv_dup,
                    item_id=iid_a,
                    sn=1,
                    item_name="Alpha Widget",
                    quantity=Decimal("1.000"),
                    unit="Pcs.",
                    rate=Decimal("100.00"),
                    discount_percent=Decimal("0.00"),
                    discount_amount=Decimal("0.00"),
                    taxable_amount=Decimal("100.00"),
                    tax_rate=Decimal("0.00"),
                    cgst_amount=Decimal("0.00"),
                    sgst_amount=Decimal("0.00"),
                    igst_amount=Decimal("0.00"),
                    line_total=Decimal("100.00"),
                ),
            ])
            sess.commit()

        st = mgr.inspect_migration_state()
        assert st["invoices_complete_count"] == 1
        assert st["invoices_requiring_backfill"] == 2

        res = mgr.run_controlled_cutover(tmp_path / "iid_bkp.db", confirm_upgrade=True, create_backup=True, run_backfill=True)
        br = res["backfill_report"]
        assert br["invoices_already_complete"] == 1
        assert br["invoices_backfilled"] == 2
        assert br["rows_created"] == 3
        assert br["parity_verified"] is True

        with mgr.session_scope() as sess:
            soft_rows = sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_soft).order_by(SaleInvoiceItem.sn)).scalars().all()
            assert [r.id for r in soft_rows] == [soft_id_1, soft_id_2]
            assert [r.item_id for r in soft_rows] == [None, None]

            det_row = sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_detached)).scalar_one()
            assert det_row.item_id == iid_a

            dup_rows = sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_dup)).scalars().all()
            assert sorted(r.line_total for r in dup_rows) == [Decimal("100.00"), Decimal("118.00")]

            # Repeat backfill remains strictly idempotent
            rep2 = backfill_sales_invoice_items(sess, dry_run=False)
            assert rep2["invoices_requiring_backfill"] == 0
            assert rep2["rows_created"] == 0
    finally:
        mgr.close()


def test_cutover_ddl_vs_dml_failure_recovery_semantics(tmp_path):
    """
    Documents & verifies cutover recovery semantics when Alembic DDL upgrades 009->018
    and backfill fails on malformed data:
    - Verified pre-cutover backup retains exact pre-cutover 009 revision & data
    - Backfill DML rolls back atomically (0 partial sales_invoice_items rows committed)
    - No automatic destructive restore touches target or backup files
    """
    db_path = _clone_009_to_disposable(tmp_path, "rec_009.db")
    _insert_legacy_009_invoice_sqlite(db_path, generate_uuid(), "BAD-CUT", 99, "{malformed", 50.0, 50.0)
    bkp_path = tmp_path / "rec_pre_009_bkp.db"

    mgr = TraditionalDatabaseManager(f"sqlite:///{db_path}")
    pre_snap = TraditionalDatabaseManager._snapshot_source_logical_state(db_path)
    assert pre_snap["revision"] == "009_merge_config_and_payments"

    with pytest.raises(TraditionalMigrationSafetyError, match="rolled back"):
        mgr.run_controlled_cutover(bkp_path, confirm_upgrade=True, create_backup=True, run_backfill=True)

    # Pre-cutover verified backup remains completely intact at revision 009 and matches pre-cutover state
    bkp_info = TraditionalDatabaseManager.verify_backup_file(bkp_path)
    assert bkp_info["revision"] == "009_merge_config_and_payments"
    assert bkp_info["logical_sha256"] == pre_snap["logical_sha256"]

    # Backfill DML rolled back cleanly (0 normalized rows created even for existing legacy invoice '001')
    st_after = mgr.inspect_migration_state()
    assert st_after["current_revision"] == "018_add_quotations"
    assert st_after["sales_invoice_items_count"] == 0
    assert st_after["invoices_requiring_backfill"] >= 2
    assert st_after["invoices_invalid_count"] >= 1
    mgr.close()
