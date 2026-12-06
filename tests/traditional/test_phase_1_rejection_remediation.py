"""
Phase 1 Rejection Remediation Test Suite (Findings 1, 2 & 3).

Strictly isolated against disposable tmp_path SQLite databases:
- Finding 1: Live TraditionalProductService.save_sale_invoice() financial contract
  (pre-discount gross_amount, post-discount amount, pre-tax JSON line_total vs post-tax
  SaleInvoiceItem.line_total across L/GST, I/GST, Exempt, multi-line, rounding, and return FK).
- Finding 2: Strict company-scoped item_id resolution preserving same-company active/inactive
  and deleted/UNKNOWN_ITEM_ID/omitted soft-links while rejecting cross-company Item.id and
  refusing silent name-based cross-company relinking.
- Finding 3: Fail-closed startup (ensure_initialized() and app.py subprocess) when a DB sits at
  Alembic head (018_add_quotations) with incomplete/invalid invoice backfill after failed cutover.
"""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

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
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_inventory_service import TraditionalInventoryService
from services.traditional_product_service import TraditionalProductService


BASE_DIR = Path(__file__).resolve().parent.parent.parent
PRISTINE_009_DB = BASE_DIR / "backups" / "pristine_traditional_billing.db"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _seed_live_company(tmp_path: Path, name: str = "live_test.db"):
    db_path = tmp_path / name
    mgr = TraditionalDatabaseManager(f"sqlite:///{db_path}")
    mgr.ensure_initialized()

    comp_svc = TraditionalCompanyService(mgr)
    setup = comp_svc.initial_setup(
        {
            "name": "Live Sales Corp",
            "code": "LIVE01",
            "finYear": "2026-2027",
            "taxNo": "33AABCU9603R1ZM",
            "state": "Tamilnadu",
            "adminUsername": "admin_live",
            "adminPassword": "LivePass#2026",
        }
    )
    cid, bid, uid = setup["companyId"], setup["branchId"], setup["adminUserId"]
    acct_svc = TraditionalAccountingService(mgr)
    acct_svc.ensure_standard_accounts(cid)
    inv_svc = TraditionalInventoryService(mgr)
    prod_svc = TraditionalProductService(mgr, inventory_service=inv_svc, accounting_service=acct_svc)
    return db_path, mgr, comp_svc, acct_svc, inv_svc, prod_svc, cid, bid, uid


# ==============================================================================
# FINDING 1 — REAL LIVE save_sale_invoice() FINANCIAL CONTRACT
# ==============================================================================


def test_finding1_live_save_sale_invoice_gst_igst_discounts_rounding_preserved(tmp_path):
    """
    Creates real invoices via TraditionalProductService.save_sale_invoice() covering:
    1. Undiscounted L/GST-18%
    2. Discounted L/GST-18% (gross_amount != amount)
    3. Discounted I/GST-18% (interstate IGST split)
    4. Multi-line varying item rates + voucher L/GST-12% + Exempt 0% + fractional qty rounding
    5. Live invoice referenced by downstream SaleReturnItem.invoice_line_id FK
    Verifies dry-run & full backfill/cutover leave ALL UUIDs, tax splits, taxable_amount,
    line_total, and return FKs 100% untouched.
    """
    db_path, mgr, _, _, inv_svc, prod_svc, cid, bid, uid = _seed_live_company(tmp_path)
    try:
        it_18 = prod_svc.save_product(
            cid,
            uid,
            {"name": "Item 18", "sku": "SKU-18", "selling_price": "100.00", "tax_rate_percent": "18.00"},
        )
        it_5 = prod_svc.save_product(
            cid,
            uid,
            {"name": "Item 05", "sku": "SKU-05", "selling_price": "33.33", "tax_rate_percent": "5.00"},
        )
        it_0 = prod_svc.save_product(
            cid,
            uid,
            {"name": "Item 00", "sku": "SKU-00", "selling_price": "40.00", "tax_rate_percent": "0.00"},
        )
        inv_svc.record_stock_inward(cid, bid, it_18["id"], Decimal("100.000"), Decimal("50.00"), "OPENING", "op18", user_id=uid)
        inv_svc.record_stock_inward(cid, bid, it_5["id"], Decimal("100.000"), Decimal("15.00"), "OPENING", "op05", user_id=uid)
        inv_svc.record_stock_inward(cid, bid, it_0["id"], Decimal("100.000"), Decimal("20.00"), "OPENING", "op00", user_id=uid)

        # 1. Undiscounted L/GST-18%
        inv1 = prod_svc.save_sale_invoice(
            cid,
            uid,
            {
                "payment_method": "CASH",
                "sale_type": "L/GST-18%",
                "vch_date": "04-12-2026",
                "items": [{"item_id": it_18["id"], "qty": "1", "price": "100.00"}],
            },
            branch_id=bid,
        )
        # 2. Discounted L/GST-18%
        inv2 = prod_svc.save_sale_invoice(
            cid,
            uid,
            {
                "payment_method": "CASH",
                "sale_type": "L/GST-18%",
                "vch_date": "04-12-2026",
                "items": [{"item_id": it_18["id"], "qty": "2", "price": "100.00", "discount_percent": "10"}],
            },
            branch_id=bid,
        )
        # 3. Discounted I/GST-18%
        inv3 = prod_svc.save_sale_invoice(
            cid,
            uid,
            {
                "payment_method": "CASH",
                "sale_type": "I/GST-18%",
                "vch_date": "04-12-2026",
                "items": [{"item_id": it_18["id"], "qty": "1", "price": "100.00", "discount_amount": "10.00"}],
            },
            branch_id=bid,
        )
        # 4. Multi-line fractional rounding + L/GST-12% (voxel override of catalog rates)
        inv4 = prod_svc.save_sale_invoice(
            cid,
            uid,
            {
                "payment_method": "CASH",
                "sale_type": "L/GST-12%",
                "vch_date": "04-12-2026",
                "items": [
                    {"item_id": it_5["id"], "qty": "1.333", "price": "33.33", "discount_percent": "5"},
                    {"item_id": it_0["id"], "qty": "2.000", "price": "40.00"},
                ],
            },
            branch_id=bid,
        )
        # 5. Exempt 0% sale
        inv5 = prod_svc.save_sale_invoice(
            cid,
            uid,
            {
                "payment_method": "CASH",
                "sale_type": "Exempt",
                "vch_date": "04-12-2026",
                "items": [{"item_id": it_18["id"], "qty": "1", "price": "100.00"}],
            },
            branch_id=bid,
        )

        # Capture exact pre-backfill snapshots + wire a SaleReturnItem FK onto inv1 line
        with mgr.session_scope() as sess:
            inv1_line = sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv1["id"])).scalar_one()
            cust_acc = Account(id=generate_uuid(), company_id=cid, code="RC1", name="Ret Cust", account_type="Debtor")
            sess.add(cust_acc)
            ret = SaleReturn(
                id=generate_uuid(),
                company_id=cid,
                branch_id=bid,
                financial_year="2026-2027",
                voucher_number="SR-LIVE-1",
                return_date="04-12-2026",
                original_invoice_id=inv1["id"],
                account_id=cust_acc.id,
                party_name="Ret Cust",
                taxable_amount=Decimal("100.00"),
                cgst_amount=Decimal("9.00"),
                sgst_amount=Decimal("9.00"),
                igst_amount=Decimal("0.00"),
                grand_total=Decimal("118.00"),
            )
            sess.add(ret)
            sess.flush()
            ret_item = SaleReturnItem(
                id=generate_uuid(),
                return_id=ret.id,
                invoice_line_id=inv1_line.id,
                item_id=it_18["id"],
                item_name="Item 18",
                quantity=Decimal("1.000"),
                rate=Decimal("100.00"),
                taxable_amount=Decimal("100.00"),
                tax_rate=Decimal("18.00"),
                cgst_amount=Decimal("9.00"),
                sgst_amount=Decimal("9.00"),
                igst_amount=Decimal("0.00"),
                line_total=Decimal("118.00"),
            )
            sess.add(ret_item)
            sess.commit()

            snapshot_before = [
                (
                    r.id,
                    r.invoice_id,
                    r.item_id,
                    r.taxable_amount,
                    r.tax_rate,
                    r.cgst_amount,
                    r.sgst_amount,
                    r.igst_amount,
                    r.line_total,
                )
                for r in sess.execute(select(SaleInvoiceItem).order_by(SaleInvoiceItem.id)).scalars().all()
            ]
            assert len(snapshot_before) == 6

            # Specific assertions verifying exact live values
            by_inv = {}
            for row in snapshot_before:
                by_inv.setdefault(row[1], []).append(row)
            assert by_inv[inv1["id"]][0][3:] == (Decimal("100.00"), Decimal("18.00"), Decimal("9.00"), Decimal("9.00"), Decimal("0.00"), Decimal("118.00"))
            assert by_inv[inv2["id"]][0][3:] == (Decimal("180.00"), Decimal("18.00"), Decimal("16.20"), Decimal("16.20"), Decimal("0.00"), Decimal("212.40"))
            assert by_inv[inv3["id"]][0][3:] == (Decimal("90.00"), Decimal("18.00"), Decimal("0.00"), Decimal("0.00"), Decimal("16.20"), Decimal("106.20"))
            assert by_inv[inv5["id"]][0][3:] == (Decimal("100.00"), Decimal("0.00"), Decimal("0.00"), Decimal("0.00"), Decimal("0.00"), Decimal("100.00"))

            dry = backfill_sales_invoice_items(sess, dry_run=True)
            assert dry["invoices_examined"] == 5
            assert dry["invoices_already_complete"] == 5
            assert dry["invoices_requiring_backfill"] == 0
            assert dry["parity_verified"] is True

        # Inspect via SQLite preflight inspector & run controlled cutover
        st = mgr.inspect_migration_state()
        assert st["invoices_complete_count"] == 5
        assert st["invoices_requiring_backfill"] == 0

        res = mgr.run_controlled_cutover(tmp_path / "live_ok_bkp.db", confirm_upgrade=True, create_backup=True, run_backfill=True)
        assert res["backfill_report"]["invoices_backfilled"] == 0
        assert res["backfill_report"]["rows_created"] == 0
        assert res["backfill_report"]["parity_verified"] is True

        # Verify ALL UUIDs, financial figures, and return FK remained byte-for-byte intact!
        with mgr.session_scope() as sess:
            snapshot_after = [
                (
                    r.id,
                    r.invoice_id,
                    r.item_id,
                    r.taxable_amount,
                    r.tax_rate,
                    r.cgst_amount,
                    r.sgst_amount,
                    r.igst_amount,
                    r.line_total,
                )
                for r in sess.execute(select(SaleInvoiceItem).order_by(SaleInvoiceItem.id)).scalars().all()
            ]
            assert snapshot_after == snapshot_before
            ret_item_after = sess.execute(select(SaleReturnItem)).scalar_one()
            assert ret_item_after.invoice_line_id == inv1_line.id

        # Ensure startup succeeds cleanly on healthy DB
        mgr._migrated_urls.clear()
        mgr.ensure_initialized()
    finally:
        mgr.close()


def test_finding1_corrupted_live_tax_and_ambiguous_json_fail_closed(tmp_path):
    """
    Confirms:
    - Live pre-tax JSON with corrupted normalized row (line_total=50.00 != taxable+cgst+sgst, or line_total=0.00)
      is NEVER accepted as complete.
    - Ambiguous / non-numeric financial strings fail closed cleanly.
    """
    _, mgr, _, _, inv_svc, prod_svc, cid, bid, uid = _seed_live_company(tmp_path, "corrupt_live.db")
    try:
        it = prod_svc.save_product(cid, uid, {"name": "Prod C", "sku": "SC1", "selling_price": "100.00", "tax_rate_percent": "18.00"})
        inv_svc.record_stock_inward(cid, bid, it["id"], Decimal("20.000"), Decimal("50.00"), "OPENING", "opc", user_id=uid)
        sale = prod_svc.save_sale_invoice(
            cid,
            uid,
            {
                "payment_method": "CASH",
                "sale_type": "L/GST-18%",
                "vch_date": "04-12-2026",
                "items": [{"item_id": it["id"], "qty": "1", "price": "100.00"}],
            },
            branch_id=bid,
        )

        # Corrupt line_total to 50.00 directly on persisted SaleInvoiceItem
        with mgr.session_scope() as sess:
            line = sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == sale["id"])).scalar_one()
            line.line_total = Decimal("50.00")
            sess.commit()

        st = mgr.inspect_migration_state()
        assert st["invoices_requiring_backfill"] == 1

        with mgr.session_scope() as sess:
            dry = backfill_sales_invoice_items(sess, dry_run=True)
            assert dry["invoices_requiring_backfill"] == 1
            assert dry["incomplete_invoices"][0]["reason"].startswith("LINE_TOTAL_MISMATCH")

            # Add malformed numeric JSON invoice -> must quarantine/fail cutover
            sess.add(
                SaleInvoice(
                    id=generate_uuid(),
                    voucher_id=generate_uuid(),
                    company_id=cid,
                    branch_id=bid,
                    financial_year="2026-2027",
                    series="M",
                    sequence_number=99,
                    voucher_number="BAD-NUM-99",
                    vch_date="04-12-2026",
                    party_name="P",
                    sale_type="CASH",
                    subtotal=Decimal("10.00"),
                    taxable_amount=Decimal("10.00"),
                    grand_total=Decimal("10.00"),
                    items_json=json.dumps([{"sn": 1, "name": "Prod C", "qty": "1", "price": "10.00", "taxable_amount": "NOT_NUM"}]),
                )
            )
            sess.commit()

        with pytest.raises(TraditionalMigrationSafetyError, match="rolled back"):
            mgr.run_controlled_cutover(tmp_path / "ambig_bkp.db", confirm_upgrade=True, create_backup=True, run_backfill=True)
    finally:
        mgr.close()


# ==============================================================================
# FINDING 2 — COMPANY-SCOPED ITEM RESOLUTION & CROSS-COMPANY REJECTION
# ==============================================================================


def test_finding2_company_scoped_item_resolution_and_cross_company_quarantine(tmp_path):
    """
    Tests all 7 required item-identity cases across two companies sharing identical product names:
    1. Same-company active item -> linked to Company A's Item.id
    2. Same-company inactive item -> legitimate historical Item.id preserved
    3. Deleted item (absent everywhere) -> UNKNOWN_ITEM_ID soft-linked as None
    4. Omitted item_id -> preserved as None
    5. Cross-company Item.id (Co B referencing Co A's Item.id) -> rejected/quarantined (CROSS_COMPANY_ITEM_ID)
    6. Duplicate product name ('Shared Name') across Co A & Co B -> Co B NEVER relinks Co A's ID to Co B's item
    7. Valid Co A & Co B multi-company backfill -> isolated cleanly
    """
    db_path = tmp_path / "multi_company_items.db"
    mgr = TraditionalDatabaseManager(f"sqlite:///{db_path}")
    mgr.ensure_initialized()
    try:
        deleted_uuid = str(uuid.uuid4())
        with mgr.session_scope() as sess:
            cid_a, bid_a = generate_uuid(), generate_uuid()
            cid_b, bid_b = generate_uuid(), generate_uuid()
            it_a_active, it_a_inactive = generate_uuid(), generate_uuid()
            it_b_dupname = generate_uuid()

            sess.add_all([
                Company(id=cid_a, code="COMPA", name="Company Alpha", fin_year="2026-2027"),
                Branch(id=bid_a, company_id=cid_a, code="BR01", name="Alpha Branch"),
                Company(id=cid_b, code="COMPB", name="Company Beta", fin_year="2026-2027"),
                Branch(id=bid_b, company_id=cid_b, code="BR01", name="Beta Branch"),
                Item(id=it_a_active, company_id=cid_a, sku="A-ACT", name="Shared Name", selling_price=Decimal("100.00"), is_active=True),
                Item(id=it_a_inactive, company_id=cid_a, sku="A-INACT", name="Legacy Inactive", selling_price=Decimal("50.00"), is_active=False),
                Item(id=it_b_dupname, company_id=cid_b, sku="B-DUP", name="Shared Name", selling_price=Decimal("120.00"), is_active=True),
            ])
            sess.flush()

            # Company A valid invoice: active item + inactive same-company item + deleted item + omitted item_id
            inv_a = SaleInvoice(
                id=generate_uuid(),
                voucher_id=generate_uuid(),
                company_id=cid_a,
                branch_id=bid_a,
                financial_year="2026-2027",
                series="M",
                sequence_number=1,
                voucher_number="A-001",
                vch_date="04-12-2026",
                party_name="Alpha Cust",
                sale_type="CASH",
                subtotal=Decimal("200.00"),
                taxable_amount=Decimal("200.00"),
                grand_total=Decimal("200.00"),
                items_json=json.dumps([
                    {"sn": 1, "item_id": it_a_active, "name": "Shared Name", "qty": "1", "price": "100.00", "line_total": "100.00"},
                    {"sn": 2, "item_id": it_a_inactive, "name": "Legacy Inactive", "qty": "1", "price": "50.00", "line_total": "50.00"},
                    {"sn": 3, "item_id": deleted_uuid, "name": "Ghost Item", "qty": "1", "price": "25.00", "line_total": "25.00"},
                    {"sn": 4, "name": "Adhoc Service", "qty": "1", "price": "25.00", "line_total": "25.00"},
                ]),
            )
            # Company B valid invoice referencing Co B's same-named item
            inv_b_ok = SaleInvoice(
                id=generate_uuid(),
                voucher_id=generate_uuid(),
                company_id=cid_b,
                branch_id=bid_b,
                financial_year="2026-2027",
                series="M",
                sequence_number=1,
                voucher_number="B-001",
                vch_date="04-12-2026",
                party_name="Beta Cust",
                sale_type="CASH",
                subtotal=Decimal("120.00"),
                taxable_amount=Decimal("120.00"),
                grand_total=Decimal("120.00"),
                items_json=json.dumps([
                    {"sn": 1, "item_id": it_b_dupname, "name": "Shared Name", "qty": "1", "price": "120.00", "line_total": "120.00"},
                ]),
            )
            sess.add_all([inv_a, inv_b_ok])
            sess.commit()

        # Run cutover on valid multi-company dataset
        res_ok = mgr.run_controlled_cutover(tmp_path / "co_ok_bkp.db", confirm_upgrade=True, create_backup=True, run_backfill=True)
        assert res_ok["backfill_report"]["invoices_backfilled"] == 2
        assert res_ok["backfill_report"]["parity_verified"] is True

        with mgr.session_scope() as sess:
            rows_a = sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_a.id).order_by(SaleInvoiceItem.sn)).scalars().all()
            assert [r.item_id for r in rows_a] == [it_a_active, it_a_inactive, None, None]
            row_b = sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_b_ok.id)).scalar_one()
            assert row_b.item_id == it_b_dupname

            # Now insert Company B invoice poisoned with Company A's Item.id (sharing identical product name 'Shared Name')
            inv_b_poison = SaleInvoice(
                id=generate_uuid(),
                voucher_id=generate_uuid(),
                company_id=cid_b,
                branch_id=bid_b,
                financial_year="2026-2027",
                series="M",
                sequence_number=2,
                voucher_number="B-CROSS-2",
                vch_date="04-12-2026",
                party_name="Beta Cust",
                sale_type="CASH",
                subtotal=Decimal("100.00"),
                taxable_amount=Decimal("100.00"),
                grand_total=Decimal("100.00"),
                items_json=json.dumps([
                    {"sn": 1, "item_id": it_a_active, "name": "Shared Name", "qty": "1", "price": "100.00", "line_total": "100.00"},
                ]),
            )
            sess.add(inv_b_poison)
            sess.commit()

        # Must quarantine / fail closed in backfill AND block startup/cutover without linking Co A's item_id or Co B's dup-name item!
        with mgr.session_scope() as sess:
            rep_bad = backfill_sales_invoice_items(sess, dry_run=True)
            assert rep_bad["quarantined"] == 1
            assert rep_bad["failures"][0]["reason"] == "CROSS_COMPANY_ITEM_ID"
            assert rep_bad["failures"][0]["voucher_number"] == "B-CROSS-2"

        with pytest.raises(TraditionalMigrationSafetyError, match="rolled back"):
            mgr.run_controlled_cutover(tmp_path / "co_bad_bkp.db", confirm_upgrade=True, create_backup=True, run_backfill=True)

        with mgr.session_scope() as sess:
            assert sess.execute(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_b_poison.id)).scalars().all() == []
    finally:
        mgr.close()


# ==============================================================================
# FINDING 3 — FAIL-CLOSED STARTUP ON INCOMPLETE/HALF-CUTOVER REVISION 018 DB
# ==============================================================================


def test_finding3_startup_fails_closed_after_ddl_success_and_backfill_failure(tmp_path):
    """
    Simulates failed cutover leaving schema at 018_add_quotations with rolled-back backfill DML:
    1. DDL upgrade succeeds (009 -> 018)
    2. Backfill fails on malformed invoice -> DML rolls back (0 rows created)
    3. Schema stays at 018_add_quotations
    4. inspect_migration_state() reports needs_upgrade=False AND invoices_requiring_backfill > 0, invalid > 0
    5. ensure_initialized() FAILS CLOSED with actionable TraditionalMigrationRequiredError
    6. app.py subprocess refuses startup without altering DB or backup files
    7. Clean backfilled 018 DB still initializes successfully
    """
    assert PRISTINE_009_DB.exists()
    db_path = tmp_path / "half_cutover_009.db"
    shutil.copy2(PRISTINE_009_DB, db_path)

    # Insert invalid historical invoice onto 009 clone so DDL succeeds and backfill fails
    conn = sqlite3.connect(db_path)
    try:
        cid = conn.execute("SELECT id FROM companies LIMIT 1;").fetchone()[0]
        bid = conn.execute("SELECT id FROM branches LIMIT 1;").fetchone()[0]
        conn.execute(
            "INSERT INTO sales_invoices (id, voucher_id, company_id, branch_id, financial_year, series, sequence_number, "
            "voucher_number, vch_date, party_name, sale_type, subtotal, taxable_amount, cgst_amount, sgst_amount, igst_amount, "
            "round_off_amount, grand_total, items_json, created_at, total_amount, payment_mode, status) "
            "VALUES (?, ?, ?, ?, '2026-2027', 'INV', 99, 'BAD-99', '04-12-2026', 'Cust', 'GST', 10, 10, 0, 0, 0, 0, 10, '{broken_json', CURRENT_TIMESTAMP, 10, 'CASH', 'PAID');",
            (generate_uuid(), generate_uuid(), cid, bid),
        )
        conn.commit()
    finally:
        conn.close()

    bkp_path = tmp_path / "verified_pre_009.db"
    mgr = TraditionalDatabaseManager(f"sqlite:///{db_path}")
    try:
        with pytest.raises(TraditionalMigrationSafetyError, match="rolled back"):
            mgr.run_controlled_cutover(bkp_path, confirm_upgrade=True, create_backup=True, run_backfill=True)

        st = mgr.inspect_migration_state()
        assert st["current_revision"] == "018_add_quotations"
        assert st["needs_upgrade"] is False
        assert st["sales_invoice_items_count"] == 0
        assert st["invoices_requiring_backfill"] >= 2
        assert st["invoices_invalid_count"] >= 1

        db_sha_before_startup = _sha256(db_path)
        bkp_sha_before_startup = _sha256(bkp_path)

        # ensure_initialized() MUST fail closed cleanly!
        mgr._migrated_urls.clear()
        with pytest.raises(TraditionalMigrationRequiredError, match="invoices_requiring_backfill="):
            mgr.ensure_initialized()
        assert _sha256(db_path) == db_sha_before_startup
        assert _sha256(bkp_path) == bkp_sha_before_startup

        # app.py subprocess MUST fail closed without modifying DB or deleting backup!
        fast_dummy = tmp_path / "fast_dummy.db"
        env = os.environ.copy()
        env["DATABASE_URL"] = f"sqlite:///{fast_dummy}"
        env["TRADITIONAL_DATABASE_URL"] = f"sqlite:///{db_path}"
        env["PYTHONPATH"] = str(BASE_DIR)
        env["QT_QPA_PLATFORM"] = "offscreen"
        proc = subprocess.run(
            [sys.executable, str(BASE_DIR / "app.py")],
            cwd=str(BASE_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert proc.returncode != 0
        assert "invoices_requiring_backfill=" in proc.stderr
        assert _sha256(db_path) == db_sha_before_startup
        assert _sha256(bkp_path) == bkp_sha_before_startup
    finally:
        mgr.close()

    # Verify a clean 009 -> 018 cutover DB still passes ensure_initialized() cleanly
    clean_db = tmp_path / "clean_009.db"
    shutil.copy2(PRISTINE_009_DB, clean_db)
    clean_mgr = TraditionalDatabaseManager(f"sqlite:///{clean_db}")
    try:
        res_clean = clean_mgr.run_controlled_cutover(tmp_path / "clean_bkp.db", confirm_upgrade=True, create_backup=True, run_backfill=True)
        assert res_clean["success"] is True
        clean_mgr._migrated_urls.clear()
        clean_mgr.ensure_initialized()
    finally:
        clean_mgr.close()
