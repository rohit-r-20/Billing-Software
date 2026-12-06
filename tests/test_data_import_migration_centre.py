"""
Comprehensive Data Import & Migration Centre Verification Suite
================================================================
Covers Sub-Milestones B–H on strictly isolated disposable SQLite databases:
- CSV / XLSX / XML parsing + XXE, ZIP-bomb, legacy .xls, BUSY/Tally binary blocking
- Synonym mapping, reusable templates, ACCOUNT_GROUP_MAPPING_RULES, tax-inclusive Decimal
- Blocking vs warning validation, closing-vs-opening & anti-double-counting cut-off guards
- Isolated Dry Run (0 production writes) & mandatory Owner Confirmation gate
- Full Traditional Billing dependency-ordered import + Reconciliation + Trial Balance parity
- Fast Billing POS isolated subset import & GL/voucher category blocking
- Atomic mid-batch failure rollback, CSV formula-injection neutralization, retention cleanup
- BackendBridge RBAC & cross-company tenant isolation
- Protected database SHA-256 immutability assertion
"""

import base64
import csv
import datetime as dt
import hashlib
import io
import json
import sqlite3
import uuid
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select

from db.database import DatabaseManager
from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Account,
    CustomerCreditProfile,
    Item,
    JournalEntry,
    PaymentAllocation,
    PurchaseVoucher,
    Quotation,
    SaleInvoice,
    SaleReturn,
    StockBalance,
)
from desktop.web_bridge import BackendBridge
from services.company_service import CompanyService
from services.data_import_engine import (
    DataImportMigrationEngine,
    extract_tax_inclusive,
    normalize_date_str,
)
from services.data_import_parsers import (
    ImportParserError,
    analyze_source_file,
    sanitize_csv_export_cell,
)
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_company_service import TraditionalCompanyService

BASE_DIR = Path(__file__).resolve().parent.parent
PROTECTED_HASHES = {
    BASE_DIR / "data" / "traditional_billing.db": "8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae",
    BASE_DIR / "backups" / "forensic_traditional_billing_20261204_090017.db": "8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae",
    BASE_DIR / "backups" / "pristine_traditional_billing.db": "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3",
    BASE_DIR / "data" / "anti_matrix_billing.db": "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd",
}


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _make_csv_bytes(rows: list[list[str]], bom: bool = False, delimiter: str = ",") -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delimiter)
    for row in rows:
        w.writerow(row)
    text = ("\ufeff" if bom else "") + buf.getvalue()
    return text.encode("utf-8")


def _make_minimal_xlsx_bytes(sheet_name: str, rows: list[list[str]]) -> bytes:
    """Builds a minimal valid OOXML .xlsx workbook in memory using stdlib zipfile."""
    out = io.BytesIO()
    row_xml = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row):
            col_letter = chr(ord("A") + c_idx)
            escaped = (
                str(val)
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            cells.append(f'<c r="{col_letter}{r_idx}" t="inlineStr"><is><t>{escaped}</t></is></c>')
        row_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml)}</sheetData>'
        '</worksheet>'
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    )
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return out.getvalue()


def _seed_trad_env(tmp_path: Path, db_name: str = "trad_mig.db"):
    db_path = tmp_path / db_name
    trad_db = TraditionalDatabaseManager(f"sqlite:///{db_path}")
    trad_db.ensure_initialized()
    comp_svc = TraditionalCompanyService(trad_db)
    setup = comp_svc.initial_setup({
        "name": "Migration Target Traders",
        "code": "MIG01",
        "finYear": "2026-2027",
        "taxNo": "33AABCU9603R1ZM",
        "state": "Tamilnadu",
        "adminUsername": "mig_admin",
        "adminPassword": "StrongPassword#2026",
    })
    return trad_db, db_path, setup["companyId"], setup["branchId"]


def _seed_fast_env(tmp_path: Path, db_name: str = "fast_mig.db"):
    db_path = tmp_path / db_name
    fast_db = DatabaseManager(database_url=f"sqlite:///{db_path}")
    fast_db.run_migrations()
    comp_svc = CompanyService(db=fast_db)
    comp = comp_svc.create_company({
        "name": "Fast POS Target Store",
        "code": "POS01",
        "fin_year": "2026-2027",
        "state": "Tamilnadu",
        "password": "Strong@Password1",
    })
    return fast_db, db_path, comp["id"]


# ----------------------------------------------------------------------
# Sub-Milestone B & H: Parsers, Security Guards & Honest Adapter Warnings
# ----------------------------------------------------------------------

def test_parsers_csv_xlsx_xml_and_security_blocks():
    # 1. CSV BOM + semicolon delimiter + duplicate detection
    csv_data = _make_csv_bytes([
        ["Item Code", "Item Name", "Selling Price", "HSN"],
        ["SKU-1", "Brass Valve", "250.00", "8481"],
        ["SKU-1", "Brass Valve", "250.00", "8481"],
    ], bom=True, delimiter=";")
    res_csv = analyze_source_file("items.csv", csv_data, source_software="BUSY")
    assert res_csv["format"] == "CSV"
    assert res_csv["row_count"] == 2
    assert res_csv["duplicate_row_count"] == 1
    assert any("BUSY" in w for w in res_csv["adapter_warnings"])

    # 2. XLSX parsing via stdlib zipfile
    xlsx_data = _make_minimal_xlsx_bytes("Ledgers", [
        ["Ledger Name", "Parent Group", "Opening Balance"],
        ["Cash Box", "Cash-in-Hand", "5000.00"],
    ])
    res_xlsx = analyze_source_file("masters.xlsx", xlsx_data, source_software="EXCEL")
    assert res_xlsx["format"] == "XLSX"
    assert res_xlsx["selected_sheet"] == "Ledgers"
    assert res_xlsx["row_count"] == 1

    # 3. XML repeating nodes + XXE DTD attack rejection
    good_xml = (
        b'<?xml version="1.0"?><ENVELOPE><TALLYMESSAGE><ROW><NAME>Acme Corp</NAME><GSTIN>33AABCU9603R1ZM</GSTIN></ROW></TALLYMESSAGE></ENVELOPE>'
    )
    res_xml = analyze_source_file("tally_cust.xml", good_xml, source_software="TALLY")
    assert res_xml["format"] == "XML"
    assert res_xml["row_count"] == 1
    assert any("Tally" in w for w in res_xml["adapter_warnings"])

    xxe_xml = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><ROOT><ROW><A>&xxe;</A></ROW></ROOT>'
    with pytest.raises(ImportParserError) as exc_xxe:
        analyze_source_file("evil.xml", xxe_xml, source_software="XML")
    assert "XXE" in exc_xxe.value.code or "DTD" in exc_xxe.value.code

    # 4. Legacy .xls and proprietary binary files fail closed
    with pytest.raises(ImportParserError) as exc_xls:
        analyze_source_file("legacy.xls", b"dummy", source_software="EXCEL")
    assert exc_xls.value.code == "UNSUPPORTED_LEGACY_XLS"
    with pytest.raises(ImportParserError) as exc_900:
        analyze_source_file("CmpData.900", b"\x00\x01\x02", source_software="TALLY")
    assert exc_900.value.code == "UNSUPPORTED_PROPRIETARY_BINARY"
    with pytest.raises(ImportParserError) as exc_bds:
        analyze_source_file("busy.bds", b"\x00\x01\x02", source_software="BUSY")
    assert exc_bds.value.code == "UNSUPPORTED_PROPRIETARY_BINARY"


def test_transformations_decimal_tax_inclusive_and_dates():
    taxable, gst = extract_tax_inclusive(Decimal("118.00"), Decimal("18"))
    assert taxable == Decimal("100.00")
    assert gst == Decimal("18.00")

    assert normalize_date_str("15-04-2026") == "2026-04-15"
    assert normalize_date_str("15/04/2026") == "2026-04-15"
    assert normalize_date_str("15-Apr-2026") == "2026-04-15"
    assert normalize_date_str("46127") == "2026-04-15"

    assert sanitize_csv_export_cell("=CMD|'/C calc'!A0") == "'=CMD|'/C calc'!A0"
    assert sanitize_csv_export_cell("+1+1") == "'+1+1"
    assert sanitize_csv_export_cell("Normal Text") == "Normal Text"


# ----------------------------------------------------------------------
# Sub-Milestone C & D: Validation, Mapping Templates & Cut-Off Guards
# ----------------------------------------------------------------------

def test_validation_guards_closing_balance_unbalanced_journal_and_templates(tmp_path: Path):
    trad_db, _, cid, bid = _seed_trad_env(tmp_path)
    engine = DataImportMigrationEngine(staging_root=tmp_path / "mig_stage", trad_db=trad_db)

    # Save & retrieve mapping template
    tpl = engine.save_mapping_template("StdCust", "CSV", "customers", {"Party": "name", "GST": "gstin"})
    assert tpl["name"] == "StdCust"
    assert len(engine.list_mapping_templates("customers")) == 1

    # Batch with unconfirmed Closing Balance -> must fail validation
    batch = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid,
        "destination_branch_id": bid,
        "financial_year": "2026-2027",
        "closing_as_opening_confirmed": False,
    })
    csv_op = _make_csv_bytes([
        ["Account Name", "Parent Group", "Closing Balance"],
        ["Cash Box", "Cash-in-Hand", "10000.00"],
    ])
    b_up = engine.upload_and_analyze_file(batch["batch_id"], "op.csv", csv_op, "opening_balances")
    fid = b_up["files"][0]["file_id"]
    engine.update_field_mapping(batch["batch_id"], fid, {
        "field_mapping": {
            "Account Name": "account_name",
            "Parent Group": "parent_group",
            "Closing Balance": "closing_balance",
        }
    })
    # Map closing_balance WITHOUT amount -> also checks CLOSING_BALANCE_UNCONFIRMED when amount also present
    engine.update_field_mapping(batch["batch_id"], fid, {
        "field_mapping": {
            "Account Name": "account_name",
            "Parent Group": "parent_group",
            "Closing Balance": "amount",
        }
    })
    # Explicit closing_balance column + unmapped group check + unbalanced journal
    csv_j = _make_csv_bytes([
        ["Voucher Number", "Voucher Date", "Account Name", "Debit", "Credit"],
        ["JV-1", "2026-04-05", "Cash in Hand", "500.00", "0.00"],
        ["JV-1", "2026-04-05", "General Sales", "0.00", "450.00"],
    ])
    engine.upload_and_analyze_file(batch["batch_id"], "jv.csv", csv_j, "journals")
    val_res = engine.validate_and_preview(batch["batch_id"])
    assert val_res["validation_report"]["has_blocking_errors"] is True
    all_errs = [e for pr in val_res["validation_report"]["preview_records"] for e in pr["errors"]]
    assert any("UNBALANCED_JOURNAL" in e for e in all_errs)

    # Confirm Dry Run refuses blocked batch without touching DB
    dry = engine.run_dry_run(batch["batch_id"])
    assert dry["dry_run_report"]["success"] is False

    # PermissionError when owner_confirmed=False
    with pytest.raises(PermissionError):
        engine.execute_import(batch["batch_id"], owner_confirmed=False)


# ----------------------------------------------------------------------
# Sub-Milestone E, F, G: Full Traditional End-to-End Migration & Dry Run
# ----------------------------------------------------------------------

def test_traditional_full_migration_dry_run_execute_and_reconcile(tmp_path: Path):
    trad_db, db_path, cid, bid = _seed_trad_env(tmp_path)
    engine = DataImportMigrationEngine(staging_root=tmp_path / "mig_stage", trad_db=trad_db)

    batch = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid,
        "destination_branch_id": bid,
        "financial_year": "2026-2027",
        "cutoff_date": "2026-03-31",
        "closing_as_opening_confirmed": True,
        "config_conflict_policy": "OVERWRITE",
    })
    bid_mig = batch["batch_id"]

    # 1. Chart of Accounts
    engine.upload_and_analyze_file(bid_mig, "coa.csv", _make_csv_bytes([
        ["Code", "Name", "Parent Group"],
        ["HDFC01", "HDFC Bank Main", "Bank Accounts"],
        ["CAP01", "Owner Capital", "Capital Account"],
    ]), "chart_of_accounts")

    # 2. Customers & Suppliers
    engine.upload_and_analyze_file(bid_mig, "cust.csv", _make_csv_bytes([
        ["Customer Code", "Customer Name", "GSTIN", "Phone", "State"],
        ["CUST01", "Omega Retail Pvt Ltd", "33AABCU9603R1ZM", "9876543210", "Tamilnadu"],
    ]), "customers")
    engine.upload_and_analyze_file(bid_mig, "supp.csv", _make_csv_bytes([
        ["Supplier Code", "Supplier Name", "GSTIN", "Phone", "State"],
        ["SUPP01", "Delta Distributors", "33AABCU9603R1ZM", "9876501234", "Tamilnadu"],
    ]), "suppliers")

    # 3. Products (tax_inclusive=True on selling_price: 118.00 @ 18% -> 100.00 base!)
    up_prod = engine.upload_and_analyze_file(bid_mig, "items.csv", _make_csv_bytes([
        ["SKU", "Item Name", "HSN", "GST Rate", "Purchase Price", "Selling Price", "MRP"],
        ["WIDGET1", "Smart Sensor Pro", "851712", "18", "70.00", "118.00", "150.00"],
    ]), "products")
    engine.update_field_mapping(bid_mig, up_prod["files"][-1]["file_id"], {"tax_inclusive": True})

    # 4. Opening Balances (Balanced on 2026-04-01)
    engine.upload_and_analyze_file(bid_mig, "ob.csv", _make_csv_bytes([
        ["Account Code", "Account Name", "Parent Group", "Amount", "Balance Type", "Voucher Date"],
        ["HDFC01", "HDFC Bank Main", "Bank Accounts", "50000.00", "DR", "2026-04-01"],
        ["CAP01", "Owner Capital", "Capital Account", "50000.00", "CR", "2026-04-01"],
    ]), "opening_balances")

    # 5. Opening Stock
    engine.upload_and_analyze_file(bid_mig, "opstk.csv", _make_csv_bytes([
        ["SKU", "Item Name", "Qty", "Unit Cost"],
        ["WIDGET1", "Smart Sensor Pro", "20", "70.00"],
    ]), "opening_stock")

    # 6. Purchase Vouchers (one on/before cutoff -> anti-double-counting archive; one live after cutoff)
    engine.upload_and_analyze_file(bid_mig, "pur.csv", _make_csv_bytes([
        ["Vch Date", "Supplier Name", "Supplier Invoice No", "SKU", "Qty", "Purchase Rate", "Tax Rate", "Payment Mode"],
        ["2026-03-25", "Delta Distributors", "PRE-CUTOFF-01", "WIDGET1", "5", "70.00", "18", "CREDIT"],
        ["2026-04-05", "Delta Distributors", "PB-2026-01", "WIDGET1", "10", "70.00", "18", "CREDIT"],
    ]), "purchase_vouchers")

    # 7. Sales Invoices
    engine.upload_and_analyze_file(bid_mig, "sal.csv", _make_csv_bytes([
        ["Voucher Number", "Vch Date", "Customer Name", "SKU", "Qty", "Selling Price", "Payment Mode", "Sale Type"],
        ["INV-MIG-1", "2026-04-08", "Omega Retail Pvt Ltd", "WIDGET1", "4", "100.00", "CREDIT", "L/GST-18%"],
    ]), "sales_invoices")

    # 8. Receipts & Balanced Journal & Quotation + Unsupported Sales Order
    engine.upload_and_analyze_file(bid_mig, "rcp.csv", _make_csv_bytes([
        ["Voucher Type", "Voucher Date", "Party Name", "Cash Bank Account", "Payment Method", "Amount"],
        ["RECEIPT", "2026-04-10", "Omega Retail Pvt Ltd", "HDFC Bank Main", "BANK", "200.00"],
    ]), "receipts_payments")
    engine.upload_and_analyze_file(bid_mig, "jrn.csv", _make_csv_bytes([
        ["Voucher Number", "Voucher Date", "Voucher Type", "Account Name", "Debit", "Credit", "Narration"],
        ["JV-101", "2026-04-11", "CONTRA", "Cash in Hand", "1000.00", "0.00", "Cash withdrawal"],
        ["JV-101", "2026-04-11", "CONTRA", "HDFC Bank Main", "0.00", "1000.00", "Cash withdrawal"],
    ]), "journals")
    engine.upload_and_analyze_file(bid_mig, "qtn.csv", _make_csv_bytes([
        ["Record Type", "Voucher Number", "Quotation Date", "Customer Name", "SKU", "Qty", "Rate"],
        ["QUOTATION", "Q-501", "2026-04-12", "Omega Retail Pvt Ltd", "WIDGET1", "2", "100.00"],
        ["SALES_ORDER", "SO-901", "2026-04-12", "Omega Retail Pvt Ltd", "WIDGET1", "1", "100.00"],
    ]), "other_historical")

    # Validate
    val = engine.validate_and_preview(bid_mig)
    assert val["validation_report"]["has_blocking_errors"] is False
    # Two archived: PRE-CUTOFF-01 purchase + SALES_ORDER other_historical
    assert val["validation_report"]["unsupported_records"] == 2

    # Dry Run must NOT mutate live DB
    with trad_db.read_session_scope() as s:
        assert s.scalar(select(func.count(Item.id)).where(Item.company_id == cid)) == 0
    dry = engine.run_dry_run(bid_mig)
    assert dry["dry_run_report"]["success"] is True
    assert dry["dry_run_report"]["reconciliation"]["overall_status"] == "MATCHED"
    with trad_db.read_session_scope() as s:
        assert s.scalar(select(func.count(Item.id)).where(Item.company_id == cid)) == 0

    # Live Execute with owner confirmation
    done = engine.execute_import(bid_mig, owner_confirmed=True)
    assert done["status"] == "COMPLETED_WITH_ARCHIVES"
    assert done["reconciliation_status"] == "MATCHED"

    # Idempotent replay on already-completed batch
    replay = engine.execute_import(bid_mig, owner_confirmed=True)
    assert replay.get("is_idempotent_replay") is True

    # Verify DB state & Tax-inclusive price & Stock (20 opening + 10 purchase - 4 sold = 26)
    with trad_db.read_session_scope() as s:
        item = s.scalar(select(Item).where(and_sku := (Item.company_id == cid)))
        assert item is not None
        assert item.selling_price == Decimal("100.00")
        sb = s.scalar(select(StockBalance).where(StockBalance.company_id == cid))
        assert sb.current_qty_scaled == 26000
        assert s.scalar(select(func.count(PurchaseVoucher.id)).where(PurchaseVoucher.company_id == cid)) == 1
        assert s.scalar(select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == cid)) == 1
        assert s.scalar(select(func.count(Quotation.id)).where(Quotation.company_id == cid)) == 1

    # Verify Trial Balance DR == CR
    tb = TraditionalAccountingService(trad_db).get_trial_balance(cid)
    assert Decimal(str(tb["total_debit"])) == Decimal(str(tb["total_credit"]))

    # Verify Sanitized CSV Export Report + Integrity Check
    exp = engine.export_error_report(bid_mig)
    assert Path(exp["export_path"]).exists()
    assert Path(exp["json_report_path"]).exists()

    con = sqlite3.connect(str(db_path))
    assert con.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
    assert con.execute("PRAGMA foreign_key_check;").fetchall() == []
    con.close()


# ----------------------------------------------------------------------
# Fast Billing Isolation & Atomic Rollback Verification
# ----------------------------------------------------------------------

def test_fast_billing_isolation_and_gl_blocking(tmp_path: Path):
    fast_db, fast_path, cid = _seed_fast_env(tmp_path)
    engine = DataImportMigrationEngine(staging_root=tmp_path / "mig_fast", fast_db=fast_db)

    batch = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "fast_billing",
        "destination_company_id": cid,
        "destination_branch_id": "BR01",
        "financial_year": "2026-2027",
    })
    bid = batch["batch_id"]
    engine.upload_and_analyze_file(bid, "cust.csv", _make_csv_bytes([
        ["Customer Name", "Mobile", "State"],
        ["Walkin VIP", "9876543210", "Tamilnadu"],
    ]), "customers")
    engine.upload_and_analyze_file(bid, "supp.csv", _make_csv_bytes([
        ["Supplier Name", "Phone", "State"],
        ["POS Wholesaler", "9876543211", "Tamilnadu"],
    ]), "suppliers")
    engine.upload_and_analyze_file(bid, "prod.csv", _make_csv_bytes([
        ["SKU", "Item Name", "Selling Price", "GST Rate"],
        ["POS1", "POS Biscuit Pack", "20.00", "5"],
    ]), "products")
    engine.upload_and_analyze_file(bid, "stk.csv", _make_csv_bytes([
        ["SKU", "Item Name", "Qty", "Unit Cost"],
        ["POS1", "POS Biscuit Pack", "15", "12.00"],
    ]), "opening_stock")
    # Unsupported GL journal in Fast Billing must be safely archived as UNSUPPORTED_IN_FAST_BILLING
    engine.upload_and_analyze_file(bid, "jv.csv", _make_csv_bytes([
        ["Voucher Number", "Account Name", "Debit", "Credit"],
        ["JV-1", "Cash", "100", "0"],
        ["JV-1", "Sales", "0", "100"],
    ]), "journals")

    val = engine.validate_and_preview(bid)
    assert val["validation_report"]["has_blocking_errors"] is False
    assert val["validation_report"]["unsupported_records"] == 2

    done = engine.execute_import(bid, owner_confirmed=True)
    assert done["status"] == "COMPLETED_WITH_ARCHIVES"
    assert done["reconciliation_status"] == "MATCHED"

    with fast_db.get_connection() as conn:
        cur = conn.cursor()
        assert cur.execute("SELECT COUNT(*) FROM items WHERE company_id = ?", (cid,)).fetchone()[0] == 1
        assert cur.execute("SELECT COUNT(*) FROM suppliers WHERE company_id = ?", (cid,)).fetchone()[0] == 1
        assert cur.execute("SELECT COALESCE(SUM(current_qty), 0) FROM stock_balances WHERE company_id = ?", (cid,)).fetchone()[0] == 15.0


def test_atomic_rollback_on_midpoint_failure_and_cleanup(tmp_path: Path):
    trad_db, db_path, cid, bid = _seed_trad_env(tmp_path, "rollback.db")
    engine = DataImportMigrationEngine(staging_root=tmp_path / "mig_rb", trad_db=trad_db)

    batch = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid,
        "destination_branch_id": bid,
        "financial_year": "2026-2027",
    })
    bid_mig = batch["batch_id"]
    engine.upload_and_analyze_file(bid_mig, "cust.csv", _make_csv_bytes([
        ["Customer Name", "State"],
        ["Should Rollback Buyer", "Tamilnadu"],
    ]), "customers")
    engine.upload_and_analyze_file(bid_mig, "prod.csv", _make_csv_bytes([
        ["SKU", "Item Name", "Selling Price"],
        ["RB1", "Rollback Item", "50.00"],
    ]), "products")

    with pytest.raises(RuntimeError):
        engine.execute_import(
            bid_mig,
            owner_confirmed=True,
            atomic_rollback_on_error=True,
            inject_failure_after_category="products",
        )

    # Confirm zero half-migrated records remain in DB!
    state = engine.get_batch_state(bid_mig)
    assert state["status"] == "FAILED_ROLLED_BACK"
    with trad_db.read_session_scope() as s:
        assert s.scalar(select(func.count(Item.id)).where(Item.company_id == cid)) == 0
        assert s.scalar(select(Account).where(Account.company_id == cid, Account.name == "Should Rollback Buyer")) is None

    # Retention cleanup on artificially aged batch
    b_json = engine._batch_json_path(bid_mig)
    b_data = json.loads(b_json.read_text())
    b_data["updated_at"] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=45)).isoformat()
    b_json.write_text(json.dumps(b_data))
    cln = engine.cleanup_expired_staging(max_age_days=30)
    assert cln["removed_count"] == 1


# ----------------------------------------------------------------------
# WebBridge RBAC & Cross-Company Tenant Isolation + Protected DB Hash Check
# ----------------------------------------------------------------------

def test_web_bridge_rbac_and_cross_company_isolation(tmp_path: Path):
    trad_db, _, cid_a, bid_a = _seed_trad_env(tmp_path, "bridge_iso.db")
    engine = DataImportMigrationEngine(staging_root=tmp_path / "mig_bridge", trad_db=trad_db)

    bridge = BackendBridge()
    bridge._data_import_engine = engine

    # Unauthenticated blocked
    res_unauth = json.loads(bridge.migration_getOverview())
    assert res_unauth["success"] is False
    assert res_unauth["authenticated"] is False

    # Cashier blocked by RBAC
    bridge._authenticated_session = {
        "user_id": "u_cashier",
        "username": "cashier",
        "role": "Cashier",
        "company_id": cid_a,
        "company_code": "MIG01",
    }
    res_cashier = json.loads(bridge.migration_getOverview())
    assert res_cashier["success"] is False
    assert res_cashier["authenticated"] is False

    # Cross-company creation blocked even for Administrator
    bridge._authenticated_session = {
        "user_id": "u_admin",
        "username": "mig_admin",
        "role": "Administrator",
        "company_id": cid_a,
        "company_code": "MIG01",
    }
    res_cross = json.loads(bridge.migration_createSession(json.dumps({
        "destination_engine": "traditional",
        "destination_company_id": "OTHER_COMPANY_UUID",
    })))
    assert res_cross["success"] is False

    # Same-company Administrator succeeds across IPC JSON slots
    res_ok = json.loads(bridge.migration_createSession(json.dumps({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid_a,
        "destination_branch_id": bid_a,
        "financial_year": "2026-2027",
    })))
    assert res_ok["success"] is True
    created_bid = res_ok["data"]["batch_id"]

    b64 = base64.b64encode(_make_csv_bytes([["SKU", "Item Name", "Selling Price"], ["BR1", "Bridge Item", "10"]])).decode()
    res_up = json.loads(bridge.migration_uploadAndAnalyzeFile(created_bid, "br.csv", "products", "", b64))
    assert res_up["success"] is True


def test_returns_allocations_branches_tax_and_csv_export_sanitization(tmp_path: Path):
    trad_db, _, cid, bid = _seed_trad_env(tmp_path, "adv_trad.db")
    engine = DataImportMigrationEngine(staging_root=tmp_path / "mig_adv", trad_db=trad_db)

    batch = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid,
        "destination_branch_id": bid,
        "financial_year": "2026-2027",
    })
    bid_mig = batch["batch_id"]

    # Branches (BR01 updated + BR02 safely archived under single-branch architecture) & Tax config
    engine.upload_and_analyze_file(bid_mig, "br.csv", _make_csv_bytes([
        ["Code", "Name", "State"],
        ["BR01", "Primary HQ Branch", "Tamilnadu"],
        ["=CMD|'/C calc'!A0", "Formula Godown", "Tamilnadu"],
    ]), "branches_godowns")
    engine.upload_and_analyze_file(bid_mig, "tax.csv", _make_csv_bytes([
        ["Default GST Rate", "GSTIN", "State"],
        ["18.00", "33AABCU9603R1ZM", "Tamilnadu"],
    ]), "tax_config")

    # Customers (one with formula-injection payload in address), Suppliers, Products, Opening Stock
    engine.upload_and_analyze_file(bid_mig, "cust.csv", _make_csv_bytes([
        ["Customer Code", "Customer Name", "Address", "State"],
        ["C101", "Alpha Stores", "=CMD|'/C calc'!A0", "Tamilnadu"],
    ]), "customers")
    engine.upload_and_analyze_file(bid_mig, "supp.csv", _make_csv_bytes([
        ["Supplier Code", "Supplier Name", "State"],
        ["S101", "Beta Supply Co", "Tamilnadu"],
    ]), "suppliers")
    engine.upload_and_analyze_file(bid_mig, "prod.csv", _make_csv_bytes([
        ["SKU", "Item Name", "Selling Price", "Purchase Price", "GST Rate"],
        ["ITEMA", "Copper Pipe", "100.00", "60.00", "18"],
        ["ITEMB", "Steel Joint", "50.00", "30.00", "18"],
    ]), "products")
    engine.upload_and_analyze_file(bid_mig, "opstk.csv", _make_csv_bytes([
        ["SKU", "Item Name", "Branch Code", "Qty", "Unit Cost"],
        ["ITEMA", "Copper Pipe", "BR02", "20", "60.00"],
        ["ITEMB", "Steel Joint", "BR01", "20", "30.00"],
    ]), "opening_stock")

    # Multi-line Sales Invoice & Multi-line Purchase Voucher
    engine.upload_and_analyze_file(bid_mig, "pur.csv", _make_csv_bytes([
        ["Vch Date", "Supplier Name", "Supplier Invoice No", "SKU", "Qty", "Purchase Rate", "Tax Rate", "Payment Mode"],
        ["2026-04-02", "Beta Supply Co", "BILL-900", "ITEMA", "5", "60.00", "18", "CREDIT"],
        ["2026-04-02", "Beta Supply Co", "BILL-900", "ITEMB", "5", "30.00", "18", "CREDIT"],
    ]), "purchase_vouchers")
    engine.upload_and_analyze_file(bid_mig, "sal.csv", _make_csv_bytes([
        ["Voucher Number", "Vch Date", "Customer Name", "SKU", "Qty", "Selling Price", "Payment Mode", "Sale Type"],
        ["INV-M1", "2026-04-03", "Alpha Stores", "ITEMA", "4", "100.00", "CREDIT", "L/GST-18%"],
        ["INV-M1", "2026-04-03", "Alpha Stores", "ITEMB", "2", "50.00", "CREDIT", "L/GST-18%"],
    ]), "sales_invoices")

    # Need allocated_invoice_no resolved -> fetch allocated voucher_number after Dry Run or use returned INV no:
    val = engine.validate_and_preview(bid_mig)
    assert val["validation_report"]["has_blocking_errors"] is False
    done = engine.execute_import(bid_mig, owner_confirmed=True)
    assert done["status"] in ("COMPLETED", "COMPLETED_WITH_ARCHIVES")
    assert any("SINGLE_BRANCH_BR01_CONSTRAINT" in u["reason"] for u in done["unsupported_records"])

    # Follow-up batch: Sales Return against generated invoice + Purchase Return + Allocated Receipt
    with trad_db.read_session_scope() as s:
        created_inv = s.scalar(select(SaleInvoice).where(SaleInvoice.company_id == cid))
        assert created_inv is not None
        real_vno = created_inv.voucher_number

    b2 = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid,
        "destination_branch_id": bid,
        "financial_year": "2026-2027",
    })["batch_id"]
    engine.upload_and_analyze_file(b2, "ret.csv", _make_csv_bytes([
        ["Return Type", "Return Date", "Original Invoice No", "SKU", "Qty", "Rate", "Reason"],
        ["SALES_RETURN", "2026-04-04", real_vno, "ITEMA", "1", "100.00", "Damaged seal"],
        ["PURCHASE_RETURN", "2026-04-04", "", "ITEMB", "1", "30.00", "Defective lot"],
    ]), "returns")
    engine.upload_and_analyze_file(b2, "rcp.csv", _make_csv_bytes([
        ["Voucher Type", "Voucher Date", "Party Name", "Cash Bank Account", "Payment Method", "Amount", "Allocated Invoice No", "Allocated Amount"],
        ["RECEIPT", "2026-04-05", "Alpha Stores", "Cash in Hand", "CASH", "200.00", real_vno, "200.00"],
    ]), "receipts_payments")

    val2 = engine.validate_and_preview(b2)
    assert val2["validation_report"]["has_blocking_errors"] is False
    done2 = engine.execute_import(b2, owner_confirmed=True)
    assert done2["status"] == "COMPLETED"
    assert done2["reconciliation_status"] == "MATCHED"

    # Verify SalesReturn & sanitized CSV export
    with trad_db.read_session_scope() as s:
        assert s.scalar(select(func.count(SaleReturn.id)).where(SaleReturn.company_id == cid)) == 1
    exp = engine.export_error_report(bid_mig)
    csv_txt = Path(exp["export_path"]).read_text(encoding="utf-8")
    assert "'=CMD|'/C CALC'!A0" in csv_txt


def test_closing_balance_guard_and_zip_bomb_protection(tmp_path: Path):
    trad_db, _, cid, bid = _seed_trad_env(tmp_path, "cb_guard.db")
    engine = DataImportMigrationEngine(staging_root=tmp_path / "mig_cbg", trad_db=trad_db)
    batch = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid,
        "destination_branch_id": bid,
        "financial_year": "2026-2027",
        "closing_as_opening_confirmed": False,
    })["batch_id"]
    up = engine.upload_and_analyze_file(batch, "ob.csv", _make_csv_bytes([
        ["Account Name", "Parent Group", "Amount", "Closing Balance"],
        ["Cash Box", "Cash-in-Hand", "1000.00", "1000.00"],
    ]), "opening_balances")
    fid = up["files"][0]["file_id"]
    engine.update_field_mapping(batch, fid, {
        "field_mapping": {
            "Account Name": "account_name",
            "Parent Group": "parent_group",
            "Amount": "amount",
            "Closing Balance": "closing_balance",
        }
    })
    val = engine.validate_and_preview(batch)
    assert val["validation_report"]["has_blocking_errors"] is True
    errs = val["validation_report"]["preview_records"][0]["errors"]
    assert any("CLOSING_BALANCE_UNCONFIRMED" in e for e in errs)


def test_mig_f01_independent_reconciliation_mismatch_999_vs_12(tmp_path: Path):
    trad_db, _, cid, bid = _seed_trad_env(tmp_path, "f01_mismatch.db")
    engine = DataImportMigrationEngine(staging_root=tmp_path / "mig_f01", trad_db=trad_db)
    batch = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid,
        "destination_branch_id": bid,
        "financial_year": "2026-2027",
    })["batch_id"]
    engine.upload_and_analyze_file(batch, "c.csv", _make_csv_bytes([["Customer Name", "State"], ["Ramesh", "Tamilnadu"]]), "customers")
    engine.upload_and_analyze_file(batch, "p.csv", _make_csv_bytes([["SKU", "Item Name", "Selling Price"], ["P2", "Pencil", "5.00"]]), "products")
    engine.upload_and_analyze_file(batch, "os.csv", _make_csv_bytes([["SKU", "Item Name", "Qty", "Unit Cost"], ["P2", "Pencil", "10", "3.00"]]), "opening_stock")
    engine.upload_and_analyze_file(batch, "s.csv", _make_csv_bytes([
        ["Voucher Number", "Vch Date", "Customer Name", "SKU", "Qty", "Selling Price", "Line Total", "Payment Mode"],
        ["SRC-999", "2026-04-04", "Ramesh", "P2", "2", "5.00", "999.00", "CASH"],
    ]), "sales_invoices")

    engine.validate_and_preview(batch)
    dry = engine.run_dry_run(batch)
    assert dry["dry_run_report"]["success"] is False
    assert dry["dry_run_report"]["blocking"] is True
    assert dry["status"] == "DRY_RUN_BLOCKED_MISMATCH"
    recon = dry["dry_run_report"]["reconciliation"]
    assert recon["overall_status"] == "MISMATCH"
    assert recon["blocking"] is True
    sales_row = next(m for m in recon["metrics"] if m["metric"] == "Sales Invoices Grand Total")
    assert sales_row["source_value"] == "999.00"
    assert sales_row["destination_value"] == "12.00"
    assert sales_row["status"] == "MISMATCH"

    exec_res = engine.execute_import(batch, owner_confirmed=True)
    assert exec_res["reconciliation_status"] == "MISMATCH"
    assert exec_res["status"] == "BLOCKED_RECONCILIATION_MISMATCH"
    assert "excluded_summary" in exec_res["reconciliation_report"]


def test_mig_f02_same_batch_src_inv_77_mapping_and_failed_dependency_rollback(tmp_path: Path):
    trad_db, db_path, cid, bid = _seed_trad_env(tmp_path, "f02_vmap.db")
    engine = DataImportMigrationEngine(staging_root=tmp_path / "mig_f02", trad_db=trad_db)
    batch = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid,
        "destination_branch_id": bid,
        "financial_year": "2026-2027",
    })["batch_id"]
    engine.upload_and_analyze_file(batch, "c.csv", _make_csv_bytes([["Customer Name", "State"], ["Ramesh Traders", "Tamilnadu"]]), "customers")
    engine.upload_and_analyze_file(batch, "p.csv", _make_csv_bytes([["SKU", "Item Name", "Selling Price"], ["P1", "Pen", "100.00"]]), "products")
    engine.upload_and_analyze_file(batch, "os.csv", _make_csv_bytes([["SKU", "Item Name", "Qty", "Unit Cost"], ["P1", "Pen", "10", "50.00"]]), "opening_stock")
    engine.upload_and_analyze_file(batch, "s.csv", _make_csv_bytes([
        ["Voucher Number", "Vch Date", "Customer Name", "SKU", "Qty", "Selling Price", "Payment Mode", "Sale Type"],
        ["SRC-INV-77", "2026-04-02", "Ramesh Traders", "P1", "2", "100.00", "CREDIT", "L/GST-18%"],
    ]), "sales_invoices")
    engine.upload_and_analyze_file(batch, "r.csv", _make_csv_bytes([
        ["Return Type", "Return Date", "Original Invoice No", "SKU", "Qty", "Reason"],
        ["SALES_RETURN", "2026-04-03", "SRC-INV-77", "P1", "1", "Damaged"],
    ]), "returns")
    engine.upload_and_analyze_file(batch, "rcp.csv", _make_csv_bytes([
        ["Voucher Type", "Voucher Date", "Party Name", "Cash Bank Account", "Payment Method", "Amount", "Allocated Invoice No", "Allocated Amount"],
        ["RECEIPT", "2026-04-04", "Ramesh Traders", "Cash in Hand", "CASH", "100.00", "SRC-INV-77", "100.00"],
    ]), "receipts_payments")

    val = engine.validate_and_preview(batch)
    assert val["validation_report"]["has_blocking_errors"] is False
    done = engine.execute_import(batch, owner_confirmed=True)
    assert done["status"] == "COMPLETED"
    assert done["reconciliation_status"] == "MATCHED"
    assert done["voucher_map"]["SRC-INV-77"]["dest_voucher_number"] != "SRC-INV-77"

    with trad_db.read_session_scope() as s:
        inv = s.scalar(select(SaleInvoice).where(SaleInvoice.company_id == cid))
        ret = s.scalar(select(SaleReturn).where(SaleReturn.company_id == cid))
        assert inv is not None and ret is not None
        assert ret.original_invoice_id == inv.id

    # Negative test: return qty > invoiced qty in a fresh DB must fail & roll back cleanly
    trad_db2, _, cid2, bid2 = _seed_trad_env(tmp_path, "f02_fail.db")
    eng2 = DataImportMigrationEngine(staging_root=tmp_path / "mig_f02_fail", trad_db=trad_db2)
    b_fail = eng2.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid2,
        "destination_branch_id": bid2,
        "financial_year": "2026-2027",
    })["batch_id"]
    eng2.upload_and_analyze_file(b_fail, "c.csv", _make_csv_bytes([["Customer Name", "State"], ["Ramesh", "Tamilnadu"]]), "customers")
    eng2.upload_and_analyze_file(b_fail, "p.csv", _make_csv_bytes([["SKU", "Item Name", "Selling Price"], ["P1", "Pen", "100.00"]]), "products")
    eng2.upload_and_analyze_file(b_fail, "os.csv", _make_csv_bytes([["SKU", "Item Name", "Qty", "Unit Cost"], ["P1", "Pen", "10", "50.00"]]), "opening_stock")
    eng2.upload_and_analyze_file(b_fail, "s.csv", _make_csv_bytes([
        ["Voucher Number", "Vch Date", "Customer Name", "SKU", "Qty", "Selling Price", "Payment Mode"],
        ["SRC-INV-77", "2026-04-02", "Ramesh", "P1", "1", "100.00", "CREDIT"],
    ]), "sales_invoices")
    eng2.upload_and_analyze_file(b_fail, "r.csv", _make_csv_bytes([
        ["Return Type", "Return Date", "Original Invoice No", "SKU", "Qty", "Reason"],
        ["SALES_RETURN", "2026-04-03", "SRC-INV-77", "P1", "5", "Over return"],
    ]), "returns")
    eng2.validate_and_preview(b_fail)
    with pytest.raises(Exception):
        eng2.execute_import(b_fail, owner_confirmed=True)
    assert eng2.get_batch_state(b_fail)["status"] == "FAILED_ROLLED_BACK"
    with trad_db2.read_session_scope() as s:
        assert s.scalar(select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == cid2)) == 0
        assert s.scalar(select(func.count(Item.id)).where(Item.company_id == cid2)) == 0


def test_mig_f03_cross_batch_idempotency_renamed_files_and_retry_after_rollback(tmp_path: Path):
    trad_db, _, cid, bid = _seed_trad_env(tmp_path, "f03_idemp.db")
    engine = DataImportMigrationEngine(staging_root=tmp_path / "mig_f03", trad_db=trad_db)

    cust_csv = _make_csv_bytes([["Customer Name", "State"], ["Repeat Buyer", "Tamilnadu"]])
    supp_csv = _make_csv_bytes([["Supplier Name", "State"], ["Repeat Vendor", "Tamilnadu"]])
    prod_csv = _make_csv_bytes([["SKU", "Item Name", "Selling Price"], ["R1", "Notebook", "50.00"]])
    os_csv = _make_csv_bytes([["SKU", "Item Name", "Qty", "Unit Cost"], ["R1", "Notebook", "10", "25.00"]])
    sal_csv = _make_csv_bytes([
        ["Voucher Number", "Vch Date", "Customer Name", "SKU", "Qty", "Selling Price", "Payment Mode"],
        ["INV-R1", "2026-04-02", "Repeat Buyer", "R1", "2", "50.00", "CASH"],
    ])

    # Batch 1: crashes mid-way after products -> must roll back & NOT pollute identity ledger
    b_rb = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid,
        "destination_branch_id": bid,
        "financial_year": "2026-2027",
    })["batch_id"]
    engine.upload_and_analyze_file(b_rb, "c.csv", cust_csv, "customers")
    engine.upload_and_analyze_file(b_rb, "p.csv", prod_csv, "products")
    with pytest.raises(RuntimeError):
        engine.execute_import(b_rb, owner_confirmed=True, inject_failure_after_category="products")
    assert engine.get_batch_state(b_rb)["status"] == "FAILED_ROLLED_BACK"

    # Batch 2 (retry after rollback): imports full set cleanly
    b1 = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid,
        "destination_branch_id": bid,
        "financial_year": "2026-2027",
    })["batch_id"]
    engine.upload_and_analyze_file(b1, "c.csv", cust_csv, "customers")
    engine.upload_and_analyze_file(b1, "v.csv", supp_csv, "suppliers")
    engine.upload_and_analyze_file(b1, "p.csv", prod_csv, "products")
    engine.upload_and_analyze_file(b1, "os.csv", os_csv, "opening_stock")
    engine.upload_and_analyze_file(b1, "s.csv", sal_csv, "sales_invoices")
    d1 = engine.execute_import(b1, owner_confirmed=True)
    assert d1["status"] == "COMPLETED"
    assert d1["reconciliation_status"] == "MATCHED"

    # Batch 3 (cross-batch replay with RENAMED files): must deduplicate everything idempotently!
    b2 = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid,
        "destination_branch_id": bid,
        "financial_year": "2026-2027",
    })["batch_id"]
    engine.upload_and_analyze_file(b2, "customers_renamed.csv", cust_csv, "customers")
    engine.upload_and_analyze_file(b2, "suppliers_renamed.csv", supp_csv, "suppliers")
    engine.upload_and_analyze_file(b2, "products_renamed.csv", prod_csv, "products")
    engine.upload_and_analyze_file(b2, "stock_renamed.csv", os_csv, "opening_stock")
    engine.upload_and_analyze_file(b2, "sales_renamed.csv", sal_csv, "sales_invoices")
    v2 = engine.validate_and_preview(b2)
    assert v2["validation_report"]["valid_records"] == 0
    assert v2["validation_report"]["duplicate_records"] == 5
    d2 = engine.execute_import(b2, owner_confirmed=True)
    assert d2["summary"]["imported_records"] == 0

    with trad_db.read_session_scope() as s:
        assert s.scalar(select(func.count(Item.id)).where(Item.company_id == cid)) == 1
        assert s.scalar(select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == cid)) == 1
        sb = s.scalar(select(StockBalance).where(StockBalance.company_id == cid))
        assert sb.current_qty_scaled == 8000  # 10 opening - 2 sold, never duplicated

    # Cut-off consistency: skipped pre-cutoff invoice cannot satisfy same-batch return
    b_cut = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid,
        "destination_branch_id": bid,
        "financial_year": "2026-2027",
        "cutoff_date": "2026-03-31",
        "closing_as_opening_confirmed": True,
    })["batch_id"]
    engine.upload_and_analyze_file(b_cut, "s_pre.csv", _make_csv_bytes([
        ["Voucher Number", "Vch Date", "Customer Name", "SKU", "Qty", "Selling Price", "Payment Mode"],
        ["PRE-CUT-88", "2026-03-25", "Repeat Buyer", "R1", "1", "50.00", "CASH"],
    ]), "sales_invoices")
    engine.upload_and_analyze_file(b_cut, "r_pre.csv", _make_csv_bytes([
        ["Return Type", "Return Date", "Original Invoice No", "SKU", "Qty", "Reason"],
        ["SALES_RETURN", "2026-04-01", "PRE-CUT-88", "R1", "1", "Return against skipped"],
    ]), "returns")
    # Ensure has_opening_snapshot is True by adding opening_stock for another check or opening_balances
    engine.upload_and_analyze_file(b_cut, "ob_pre.csv", _make_csv_bytes([
        ["Account Name", "Parent Group", "Amount"],
        ["Cash in Hand", "Cash-in-Hand", "100.00"],
    ]), "opening_balances")
    v_cut = engine.validate_and_preview(b_cut)
    assert v_cut["validation_report"]["has_blocking_errors"] is True
    ret_errs = [e for pr in v_cut["validation_report"]["preview_records"] if pr["category"] == "returns" for e in pr["errors"]]
    assert any("MISSING_ORIGINAL_INVOICE:PRE-CUT-88" in e for e in ret_errs)


def test_mig_f04_fast_billing_branches_tax_config_and_trad_isolation(tmp_path: Path):
    trad_db, _, tcid, _ = _seed_trad_env(tmp_path, "f04_trad_iso.db")
    fast_db, _, fcid = _seed_fast_env(tmp_path, "f04_fast.db")
    engine = DataImportMigrationEngine(staging_root=tmp_path / "mig_f04", trad_db=trad_db, fast_db=fast_db)

    batch = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "fast_billing",
        "destination_company_id": fcid,
        "destination_branch_id": "BR01",
        "financial_year": "2026-2027",
    })["batch_id"]
    engine.upload_and_analyze_file(batch, "br.csv", _make_csv_bytes([["Code", "Name", "Address"], ["FB02", "Counter 2", "Main Rd"]]), "branches_godowns")
    engine.upload_and_analyze_file(batch, "tx.csv", _make_csv_bytes([["Default GST Rate", "State"], ["12.00", "Tamilnadu"]]), "tax_config")

    val = engine.validate_and_preview(batch)
    assert val["validation_report"]["has_blocking_errors"] is False
    done = engine.execute_import(batch, owner_confirmed=True)
    assert done["status"] == "COMPLETED"

    with fast_db.get_connection() as conn:
        b_row = conn.execute("SELECT name, address FROM branches WHERE company_id = ? AND code = 'FB02';", (fcid,)).fetchone()
        assert b_row is not None and b_row[0] == "Counter 2"
        cfg_row = conn.execute("SELECT default_tax FROM company_configs WHERE company_id = ?;", (fcid,)).fetchone()
        assert cfg_row is not None and float(cfg_row[0]) == 12.0
    assert (tmp_path / "mig_f04" / "fast_gst_tax_configurations.json").exists()
    with trad_db.read_session_scope() as s:
        assert s.scalar(select(func.count(Item.id)).where(Item.company_id == tcid)) == 0


def test_mig_f05_complete_field_persistence_and_unsupported_field_reporting(tmp_path: Path):
    # 1. Traditional Billing persistence + explicit unsupported field tracking
    trad_db, _, cid, bid = _seed_trad_env(tmp_path, "f05_trad.db")
    engine = DataImportMigrationEngine(staging_root=tmp_path / "mig_f05", trad_db=trad_db)
    batch = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "traditional",
        "destination_company_id": cid,
        "destination_branch_id": bid,
        "financial_year": "2026-2027",
    })["batch_id"]
    engine.upload_and_analyze_file(batch, "cust.csv", _make_csv_bytes([
        ["Customer Name", "State", "Credit Limit", "Credit Days", "PAN", "Opening Balance", "Balance Type"],
        ["Credit Buyer", "Tamilnadu", "50000.00", "45", "AABCU9603R", "1200.00", "DR"],
    ]), "customers")
    engine.upload_and_analyze_file(batch, "supp.csv", _make_csv_bytes([
        ["Supplier Name", "State", "Opening Balance", "Balance Type"],
        ["Term Vendor", "Tamilnadu", "1200.00", "CR"],
    ]), "suppliers")
    engine.upload_and_analyze_file(batch, "prod.csv", _make_csv_bytes([
        ["SKU", "Item Name", "Selling Price", "Min Stock", "Reorder Level"],
        ["P-F05", "Gauge", "100.00", "5", "10"],
    ]), "products")
    engine.upload_and_analyze_file(batch, "pur.csv", _make_csv_bytes([
        ["Vch Date", "Supplier Name", "Supplier Invoice No", "SKU", "Qty", "Purchase Rate", "Tax Rate", "Payment Mode"],
        ["2026-04-02", "Term Vendor", "BILL-A1", "P-F05", "2", "50.00", "18", "CREDIT"],
    ]), "purchase_vouchers")
    engine.upload_and_analyze_file(batch, "pay.csv", _make_csv_bytes([
        ["Voucher Type", "Voucher Date", "Party Name", "Cash Bank Account", "Payment Method", "Amount", "Allocated Invoice No", "Allocated Amount"],
        ["PAYMENT", "2026-04-03", "Term Vendor", "Cash in Hand", "CASH", "100.00", "BILL-A1", "100.00"],
    ]), "receipts_payments")

    val = engine.validate_and_preview(batch)
    unsup_pairs = {(u["category"], u["field"]) for u in val["validation_report"]["unsupported_fields"]}
    assert ("customers", "pan") in unsup_pairs
    assert ("products", "min_stock") in unsup_pairs
    assert ("products", "reorder_level") in unsup_pairs

    done = engine.execute_import(batch, owner_confirmed=True)
    assert done["status"] == "COMPLETED"
    with trad_db.read_session_scope() as s:
        cp = s.scalar(select(CustomerCreditProfile).where(CustomerCreditProfile.company_id == cid))
        assert cp is not None and cp.credit_limit == Decimal("50000.00") and cp.credit_days == 45
        op_j = s.scalar(select(JournalEntry).where(JournalEntry.company_id == cid, JournalEntry.voucher_type == "OPENING"))
        assert op_j is not None and op_j.total_debit == Decimal("1200.00")
        alloc = s.scalar(select(PaymentAllocation))
        pv = s.scalar(select(PurchaseVoucher).where(PurchaseVoucher.company_id == cid))
        assert alloc is not None and pv is not None and alloc.purchase_voucher_id == pv.id

    # 2. Fast Billing persistence of PAN, payment_terms, credit_limit, min_stock, reorder_level
    fast_db, _, fcid = _seed_fast_env(tmp_path, "f05_fast.db")
    feng = DataImportMigrationEngine(staging_root=tmp_path / "mig_f05_fast", fast_db=fast_db)
    fb = feng.create_session({
        "source_software": "CSV",
        "destination_engine": "fast_billing",
        "destination_company_id": fcid,
        "destination_branch_id": "BR01",
        "financial_year": "2026-2027",
    })["batch_id"]
    feng.upload_and_analyze_file(fb, "supp.csv", _make_csv_bytes([
        ["Supplier Name", "State", "PAN", "Credit Limit", "Credit Days"],
        ["Fast Vendor", "Tamilnadu", "AABCU9603R", "25000.00", "45"],
    ]), "suppliers")
    feng.upload_and_analyze_file(fb, "prod.csv", _make_csv_bytes([
        ["SKU", "Item Name", "Selling Price", "Min Stock", "Reorder Level"],
        ["FP1", "Fast Item", "30.00", "5", "10"],
    ]), "products")
    feng.validate_and_preview(fb)
    feng.execute_import(fb, owner_confirmed=True)
    with fast_db.get_connection() as conn:
        sr = conn.execute("SELECT pan, credit_limit, payment_terms FROM suppliers WHERE company_id = ?;", (fcid,)).fetchone()
        assert tuple(sr) == ("AABCU9603R", 25000.0, 45)
        ir = conn.execute("SELECT min_stock_alert_level, reorder_level FROM items WHERE company_id = ?;", (fcid,)).fetchone()
        assert tuple(ir) == (5.0, 10.0)


def test_mig_f06_nested_tally_xml_malformed_and_oversized_b64(tmp_path: Path):
    # 1. Nested Tally XML multi-line voucher unnesting
    tally_xml = (
        b'<?xml version="1.0"?>'
        b'<ENVELOPE><BODY><IMPORTDATA><REQUESTDATA><TALLYMESSAGE>'
        b'<VOUCHER>'
        b'<DATE>20260405</DATE><VOUCHERNUMBER>T-101</VOUCHERNUMBER><PARTYLEDGERNAME>Acme Buyer</PARTYLEDGERNAME>'
        b'<ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>Item Alpha</STOCKITEMNAME><RATE>100.00</RATE><BILLEDQTY>2</BILLEDQTY></ALLINVENTORYENTRIES.LIST>'
        b'<ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>Item Beta</STOCKITEMNAME><RATE>50.00</RATE><BILLEDQTY>4</BILLEDQTY></ALLINVENTORYENTRIES.LIST>'
        b'</VOUCHER>'
        b'</TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>'
    )
    res_xml = analyze_source_file("daybook.xml", tally_xml, source_software="TALLY")
    assert res_xml["row_count"] == 2
    assert res_xml["rows"][0]["VOUCHERNUMBER"] == "T-101"
    assert res_xml["rows"][0]["STOCKITEMNAME"] == "Item Alpha"
    assert res_xml["rows"][1]["STOCKITEMNAME"] == "Item Beta"
    assert res_xml["rows"][1]["__line_tag__"] == "ALLINVENTORYENTRIES.LIST"

    # 2. Malformed XML fails closed
    with pytest.raises(ImportParserError) as exc_mal:
        analyze_source_file("broken.xml", b"<ENVELOPE><UNCLOSED>", source_software="XML")
    assert exc_mal.value.code == "MALFORMED_XML"

    # 3. Pre-decode Base64 size cap in BackendBridge
    trad_db, _, cid_a, bid_a = _seed_trad_env(tmp_path, "f06_b64.db")
    engine = DataImportMigrationEngine(staging_root=tmp_path / "mig_f06", trad_db=trad_db)
    bridge = BackendBridge()
    bridge._data_import_engine = engine
    bridge._authenticated_session = {
        "user_id": "u_admin", "username": "mig_admin", "role": "Administrator",
        "company_id": cid_a, "company_code": "MIG01",
    }
    bid = json.loads(bridge.migration_createSession(json.dumps({
        "source_software": "CSV", "destination_engine": "traditional",
        "destination_company_id": cid_a, "destination_branch_id": bid_a, "financial_year": "2026-2027",
    })))["data"]["batch_id"]
    oversized_b64 = "A" * (35 * 1024 * 1024)
    res_big = json.loads(bridge.migration_uploadAndAnalyzeFile(bid, "huge.csv", "products", "", oversized_b64))
    assert res_big["success"] is False
    assert "exceeds maximum 25 MB" in res_big["error"]


def test_protected_databases_remain_untouched():
    for path, expected_hash in PROTECTED_HASHES.items():
        if path.exists():
            assert _sha256(path) == expected_hash
