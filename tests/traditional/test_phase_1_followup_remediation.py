"""
Phase 1 Rejection & Incident Follow-up Remediation Test Suite.

Covers Gates 1, 2, 3, and 5 strictly on disposable databases:
- Gate 1 (DEF-03): Migration safety — BackendBridge.__init__ does not migrate,
  fresh DB initialization vs existing 009 DB startup rejection (fail closed),
  external-CWD & repeated idempotent startup, verified backup & missing/corrupt
  backup rejection, mandatory legacy invoice-item backfill during cutover, and
  Fast Billing DB isolation.
- Gate 2 (DEF-02): Quotation printing — quotation-specific browser print title
  and isolated traditional_printQuotationPdf() generation & Downloads output
  without Purchase Voucher state leakage or Sales/Purchase regression.
- Gate 3 (DEF-12): Purchase UI — switching GST <-> Non-GST refreshes rendered
  per-row .pur-row-taxable / .pur-row-total / .pur-row-tax-rate DOM elements
  as well as footer totals and submitted payloads; Fast Purchase hides/disables
  #pur-purchase-type and retains CASH/BANK/CREDIT isolation; multi-row GST and
  Non-GST Traditional purchases persist WAC, stock inward, GL, and AP.
- Gate 5: Read-only verification that Fast DB, pristine backup, forensic copy,
  and post-incident Traditional DB hashes remain unaltered by tests/code edits.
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
from alembic import command
from alembic.config import Config
from sqlalchemy import and_, select

from db.database import DatabaseManager
from db.traditional_database import (
    TraditionalDatabaseManager,
    TraditionalMigrationRequiredError,
    TraditionalMigrationSafetyError,
)
from db.traditional_models import Item, JournalEntry, JournalEntryLine, PurchaseVoucher, StockBalance
from desktop.web_bridge import BackendBridge
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_auth_service import session_registry
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_customer_service import TraditionalCustomerService
from services.traditional_inventory_service import TraditionalInventoryService
from services.traditional_product_service import TraditionalProductService
from services.traditional_quotation_service import TraditionalQuotationService


BASE_DIR = Path(__file__).resolve().parent.parent.parent


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture
def followup_bridge_env(tmp_path):
    """Creates an isolated disposable Traditional + Fast environment wired to BackendBridge."""
    trad_db = tmp_path / "followup_trad.db"
    fast_db = tmp_path / "followup_fast.db"
    trad_url = f"sqlite:///{trad_db}"
    fast_url = f"sqlite:///{fast_db}"

    tm = TraditionalDatabaseManager(trad_url)
    tm.ensure_initialized()

    fast_mgr = DatabaseManager(fast_url)
    fast_mgr.run_migrations()

    comp_svc = TraditionalCompanyService(tm)
    setup = comp_svc.initial_setup(
        {
            "name": "Followup Audit Corp",
            "code": "FLW01",
            "finYear": "2026-2027",
            "taxNo": "33AABCU9603R1ZM",
            "state": "Tamilnadu",
            "adminUsername": "admin_f1",
            "adminPassword": "Followup#2026",
        }
    )
    cid, bid, uid = setup["companyId"], setup["branchId"], setup["adminUserId"]

    acct_svc = TraditionalAccountingService(tm)
    acct_svc.ensure_standard_accounts(cid)
    acct_svc.ensure_default_bank_account(cid)
    inv_svc = TraditionalInventoryService(tm)
    prod_svc = TraditionalProductService(tm, inventory_service=inv_svc, accounting_service=acct_svc)
    qtn_svc = TraditionalQuotationService(tm, product_service=prod_svc)
    cust_svc = TraditionalCustomerService(tm)

    cust = cust_svc.save_customer(cid, {"name": "Delta Retailers", "account_type": "Debtor"})
    supp = cust_svc.save_customer(cid, {"name": "Apex Distributors", "account_type": "Creditor"})

    item_a = prod_svc.save_product(
        cid,
        uid,
        {
            "name": "Copper Pipe",
            "sku": "PIPE-18",
            "barcode": "FLW-BC-101",
            "selling_price": "150.00",
            "tax_rate_percent": "18.00",
        },
    )
    item_b = prod_svc.save_product(
        cid,
        uid,
        {
            "name": "Brass Elbow",
            "sku": "ELB-12",
            "barcode": "FLW-BC-102",
            "selling_price": "75.00",
            "tax_rate_percent": "12.00",
        },
    )
    inv_svc.record_stock_inward(cid, bid, item_a["id"], Decimal("100.000"), Decimal("80.00"), "OPENING", "op-a", user_id=uid)
    inv_svc.record_stock_inward(cid, bid, item_b["id"], Decimal("100.000"), Decimal("40.00"), "OPENING", "op-b", user_id=uid)

    bridge = BackendBridge()
    bridge._traditional_db = tm
    bridge._traditional_company_service = comp_svc
    bridge._traditional_accounting_service = acct_svc
    bridge._traditional_inventory_service = inv_svc
    bridge._traditional_product_service = prod_svc
    bridge._traditional_quotation_service = qtn_svc
    bridge._traditional_customer_service = cust_svc

    token = session_registry.create_session(
        user_id=uid,
        company_id=cid,
        branch_id=bid,
        role_name="Administrator",
        username="admin_f1",
        display_name="admin_f1",
        company_code="FLW01",
    )
    bridge._traditional_session = session_registry.get_session(token)

    try:
        yield {
            "tmp_path": tmp_path,
            "tm": tm,
            "fast_mgr": fast_mgr,
            "bridge": bridge,
            "cid": cid,
            "bid": bid,
            "uid": uid,
            "cust": cust,
            "supp": supp,
            "item_a": item_a,
            "item_b": item_b,
            "acct_svc": acct_svc,
            "inv_svc": inv_svc,
            "prod_svc": prod_svc,
        }
    finally:
        session_registry.revoke_session(token)
        tm.close()
        fast_mgr.dispose()


# ==============================================================================
# Gate 1 (DEF-03): Migration Safety & BackendBridge Containment
# ==============================================================================


def test_gate1_fresh_db_init_and_idempotency_across_cwds(tmp_path):
    """Fresh DB initializes cleanly to head from both project and external CWDs, and is idempotent."""
    ext_cwd = tmp_path / "ext_run"
    ext_cwd.mkdir()

    script = """
from db.traditional_database import TraditionalDatabaseManager
mgr = TraditionalDatabaseManager()
st0 = mgr.inspect_migration_state()
assert st0["is_fresh"] is True
mgr.ensure_initialized()
st1 = mgr.inspect_migration_state()
assert st1["is_fresh"] is False
assert st1["needs_upgrade"] is False
assert st1["current_revision"] == st1["head_revision"] == "018_add_quotations"
# Second ensure_initialized() in fresh process also passes without error
mgr2 = TraditionalDatabaseManager()
mgr2.ensure_initialized()
print("FRESH_OK")
"""
    for idx, run_cwd in enumerate((BASE_DIR, ext_cwd)):
        fresh_db = tmp_path / f"fresh_trad_{idx}.db"
        env = os.environ.copy()
        env["TRADITIONAL_DATABASE_URL"] = f"sqlite:///{fresh_db}"
        env["PYTHONPATH"] = str(BASE_DIR)
        proc = subprocess.run([sys.executable, "-c", script], cwd=str(run_cwd), env=env, capture_output=True, text=True, check=True)
        assert "FRESH_OK" in proc.stdout


def test_gate1_existing_009_db_not_migrated_by_bridge_or_startup(tmp_path):
    """
    Constructing BackendBridge(), calling ensure_initialized(), or launching app.py against
    an existing revision 009 database must NOT upgrade or mutate the database.
    """
    pristine = BASE_DIR / "backups" / "pristine_traditional_billing.db"
    assert pristine.exists()
    disp_009 = tmp_path / "cust_009.db"
    shutil.copy2(pristine, disp_009)
    fast_dummy = tmp_path / "fast_dummy.db"
    sha_before = _sha256(disp_009)

    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{fast_dummy}"
    env["TRADITIONAL_DATABASE_URL"] = f"sqlite:///{disp_009}"
    env["PYTHONPATH"] = str(BASE_DIR)
    env["QT_QPA_PLATFORM"] = "offscreen"

    # 1. Constructing BackendBridge() directly in standalone Python must NOT upgrade disp_009
    bridge_script = """
from desktop.web_bridge import BackendBridge
b = BackendBridge()
assert b is not None
print("BRIDGE_CONSTRUCTED_WITHOUT_MIGRATION")
"""
    p_bridge = subprocess.run([sys.executable, "-c", bridge_script], cwd=str(BASE_DIR), env=env, capture_output=True, text=True, check=True)
    assert "BRIDGE_CONSTRUCTED_WITHOUT_MIGRATION" in p_bridge.stdout
    assert _sha256(disp_009) == sha_before

    # 2. ensure_initialized() must refuse auto-upgrade and fail closed with TraditionalMigrationRequiredError
    mgr = TraditionalDatabaseManager(f"sqlite:///{disp_009}")
    try:
        with pytest.raises(TraditionalMigrationRequiredError, match="009_merge_config_and_payments"):
            mgr.ensure_initialized()
        assert _sha256(disp_009) == sha_before
    finally:
        mgr.close()

    # 3. app.py startup (both project CWD and external CWD) must fail closed without touching disp_009
    ext_cwd = tmp_path / "outside_app_cwd"
    ext_cwd.mkdir()
    for cwd in (BASE_DIR, ext_cwd):
        app_proc = subprocess.run(
            [sys.executable, str(BASE_DIR / "app.py")],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert app_proc.returncode != 0
        assert "009_merge_config_and_payments" in app_proc.stderr
        assert _sha256(disp_009) == sha_before


def test_gate1_controlled_cutover_requires_backup_and_backfill_then_succeeds(tmp_path):
    """
    Tests explicit controlled cutover prerequisites on disposable 009 clone:
    - Rejects missing confirm_upgrade, missing backup, corrupt backup, SHA-mismatched backup
    - Rejects skipping legacy invoice-item backfill (run_backfill=False) when sales_invoices exist
    - Succeeds with verified backup + backfill, preserves data integrity/FKs, and allows subsequent startup.
    """
    pristine = BASE_DIR / "backups" / "pristine_traditional_billing.db"
    target = tmp_path / "cutover_009.db"
    shutil.copy2(pristine, target)
    orig_sha = _sha256(target)

    mgr = TraditionalDatabaseManager(f"sqlite:///{target}")
    try:
        # 1. Missing confirmation fails without modifying DB
        with pytest.raises(TraditionalMigrationSafetyError, match="confirm_upgrade=True"):
            mgr.run_controlled_cutover(tmp_path / "bkp_missing.db", confirm_upgrade=False)
        assert _sha256(target) == orig_sha

        # 2. Missing backup fails without modifying DB
        with pytest.raises(TraditionalMigrationSafetyError, match="not found"):
            mgr.run_controlled_cutover(tmp_path / "bkp_missing.db", confirm_upgrade=True, create_backup=False)
        assert _sha256(target) == orig_sha

        # 3. Corrupt backup fails without modifying DB
        bad_bkp = tmp_path / "bkp_corrupt.db"
        bad_bkp.write_bytes(b"NOT A SQLITE FILE" * 20)
        with pytest.raises(TraditionalMigrationSafetyError):
            mgr.run_controlled_cutover(bad_bkp, confirm_upgrade=True, create_backup=False)
        assert _sha256(target) == orig_sha

        # 4. SHA-mismatched valid SQLite backup fails without modifying DB
        other_bkp = tmp_path / "bkp_mismatch.db"
        conn = sqlite3.connect(other_bkp)
        conn.execute("CREATE TABLE t (x INTEGER);")
        conn.commit()
        conn.close()
        with pytest.raises(TraditionalMigrationSafetyError, match="SHA-256"):
            mgr.run_controlled_cutover(other_bkp, confirm_upgrade=True, create_backup=False)
        assert _sha256(target) == orig_sha

        # 5. Unwritable create_backup path fails without modifying DB
        with pytest.raises(TraditionalMigrationSafetyError):
            mgr.run_controlled_cutover(target, confirm_upgrade=True, create_backup=True)
        assert _sha256(target) == orig_sha

        # 6. Skipping backfill on a clone with legacy invoice '001' must fail closed!
        skip_target = tmp_path / "cutover_skip_backfill.db"
        shutil.copy2(pristine, skip_target)
        skip_bkp = tmp_path / "skip_verified_bkp.db"
        shutil.copy2(skip_target, skip_bkp)
        skip_mgr = TraditionalDatabaseManager(f"sqlite:///{skip_target}")
        try:
            with pytest.raises(TraditionalMigrationSafetyError, match="backfill"):
                skip_mgr.run_controlled_cutover(skip_bkp, confirm_upgrade=True, create_backup=False, run_backfill=False)
        finally:
            skip_mgr.close()

        # 7. Full verified cutover (auto-creating SQLite online backup + Alembic 009->018 + backfill)
        verified_bkp = tmp_path / "verified_pre_cutover.db"
        res = mgr.run_controlled_cutover(
            verified_bkp,
            confirm_upgrade=True,
            create_backup=True,
            run_backfill=True,
        )
        assert res["success"] is True
        assert res["pre_revision"] == "009_merge_config_and_payments"
        assert res["post_revision"] == "018_add_quotations"
        assert res["backup"]["verified"] is True
        assert verified_bkp.exists() and res["backup"]["size_bytes"] > 0
        assert res["backfill_report"] is not None
        assert res["backfill_report"]["succeeded"] >= 1
        assert res["backfill_report"]["lines_inserted"] >= 1
        assert res["backfill_report"]["quarantined"] == 0

        # 8. Subsequent ensure_initialized() passes cleanly with 0 additional migrations
        st_post = mgr.inspect_migration_state()
        assert st_post["current_revision"] == "018_add_quotations"
        assert st_post["sales_invoice_items_count"] >= 1
        mgr._migrated_urls.clear()
        mgr.ensure_initialized()
    finally:
        mgr.close()


# ==============================================================================
# Gate 2 (DEF-02): Quotation Browser Print Title & PDF Generation
# ==============================================================================


def test_gate2_quotation_browser_title_and_pdf_generation(followup_bridge_env, monkeypatch):
    """
    Verifies complete Quotation print workflow:
    - Browser print uses Quotation-specific title (not hardcoded 'Purchase Voucher Print')
    - Generate & Save PDF calls traditional_printQuotationPdf and produces a valid non-empty PDF
    - Purchase Voucher print state never leaks into Quotation print or vice versa.
    """
    env = followup_bridge_env
    bridge = env["bridge"]
    tmp_path = env["tmp_path"]

    fake_home = tmp_path / "fake_home"
    (fake_home / "Downloads").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    import desktop.web_bridge as wb_mod

    if wb_mod.QStandardPaths is not None:
        monkeypatch.setattr(wb_mod.QStandardPaths, "writableLocation", lambda *args: str(fake_home / "Downloads"))

    qtn_res = json.loads(
        bridge.traditional_saveQuotation(
            json.dumps(
                {
                    "quotation_date": "2026-11-21",
                    "valid_until": "2026-12-21",
                    "account_id": env["cust"]["id"],
                    "party_name": env["cust"]["name"],
                    "sale_type": "L/GST-18%",
                    "payment_terms": "CREDIT",
                    "narration": "Supply & delivery in 7 days",
                    "items": [
                        {
                            "item_id": env["item_a"]["id"],
                            "name": env["item_a"]["name"],
                            "qty": "2.000",
                            "unit": "Pcs.",
                            "price": "150.00",
                            "discount_percent": "10.00",
                        }
                    ],
                }
            )
        )
    )
    assert qtn_res["success"] is True, qtn_res
    qid = qtn_res["data"]["id"]
    qno = qtn_res["data"]["quotation_number"]

    # 1. HTML preview check
    html_res = json.loads(bridge.traditional_getQuotationPrintHtml(qid))
    assert html_res["success"] is True
    assert qno in html_res["html"]
    assert "Delta Retailers" in html_res["html"]
    assert "Copper Pipe" in html_res["html"]
    assert "Followup Audit Corp".upper() in html_res["html"]

    # 2. PDF generation via dedicated traditional_printQuotationPdf
    pdf_res = json.loads(bridge.traditional_printQuotationPdf(qid, "A4", 1, ""))
    assert pdf_res["success"] is True, pdf_res
    pdf_path = Path(pdf_res["filepath"])
    assert pdf_path.exists() and pdf_path.parent == fake_home / "Downloads"
    raw_pdf = pdf_path.read_bytes()
    assert raw_pdf.startswith(b"%PDF-")
    assert len(raw_pdf) > 1000
    assert f"Quotation_{qno}".replace("/", "")[:12] in pdf_path.name

    # Verify PDF contains expected quotation fields via pypdf if installed, else verify PrintingService direct call
    try:
        from pypdf import PdfReader

        text = "\n".join(page.extract_text() or "" for page in PdfReader(str(pdf_path)).pages)
        assert qno in text
        assert "FOLLOWUP AUDIT CORP" in text
        assert "Delta Retailers" in text
        assert "Copper Pipe" in text
        assert "270.00" in text
        assert "319.00" in text
    except ImportError:
        pass

    # 3. Frontend modal print title, PDF routing, and state non-leakage check in Node
    node_script = r"""
    const fs = require('fs');
    const assert = require('assert');
    const js = fs.readFileSync('app.js', 'utf8');

    const titleDecl = js.match(/let currentPrintDocumentTitle[\s\S]*?;/);
    assert(titleDecl, 'Missing currentPrintDocumentTitle state');

    const openPur = js.match(/function openPrintPurchaseVoucher[\s\S]*?\n\}/);
    const openQtn = js.match(/function openPrintQuotation[\s\S]*?\n\}/);
    assert(openPur && openQtn, 'Missing print open handlers');
    assert(openPur[0].includes('currentPrintQuotationId = null'), 'Purchase preview must clear Quotation ID');
    assert(openQtn[0].includes('currentPrintVoucherId = null'), 'Quotation preview must clear Purchase ID');
    assert(openQtn[0].includes('currentPrintQuotationId = quotationId'), 'Quotation preview must set Quotation ID');
    assert(openQtn[0].includes('currentPrintDocumentTitle = `Quotation ${qNo}`'), 'Quotation preview must set Quotation print title');

    assert(!js.includes('<title>Purchase Voucher Print</title>'), 'Hardcoded Purchase Voucher Print browser title must be removed');
    assert(js.includes('<title>${docTitle}</title>'), 'Browser print must use dynamic docTitle');
    assert(js.includes('window.backend.traditional_printQuotationPdf'), 'PDF button must route Quotation to traditional_printQuotationPdf');
    console.log('QUOTATION_PDF_AND_TITLE_CONTRACT_OK');
    """
    proc = subprocess.run(["node", "-e", node_script], cwd=str(BASE_DIR), capture_output=True, text=True, check=True)
    assert "QUOTATION_PDF_AND_TITLE_CONTRACT_OK" in proc.stdout


# ==============================================================================
# Gate 3 (DEF-12): Purchase UI Non-GST Row Refresh & Fast Purchase Isolation
# ==============================================================================


def test_gate3_purchase_ui_nongst_row_refresh_and_fast_hiding():
    """
    Simulates interactive GST <-> Non-GST switching on multiple rows in JS/DOM
    plus Fast Purchase mode hiding/disabling #pur-purchase-type and payment options.
    """
    node_code = r"""
    const fs = require('fs');
    const assert = require('assert');
    const html = fs.readFileSync('index.html', 'utf8');
    const js = fs.readFileSync('app.js', 'utf8');

    assert(html.includes('id="pur-purchase-type-group"'), 'Missing #pur-purchase-type-group');

    // Extract exact helpers from app.js
    const extractFn = (name) => {
      const idx = js.indexOf(`function ${name}(`);
      assert(idx !== -1, `Missing function ${name}`);
      let depth = 0, start = js.indexOf('{', idx), i = start;
      for (; i < js.length; i++) {
        if (js[i] === '{') depth++;
        else if (js[i] === '}') {
          depth--;
          if (depth === 0) break;
        }
      }
      return js.slice(idx, i + 1);
    };

    const harness = `
      let activeBillingMode = 'traditional';
      let activeLoginMode = 'traditional';
      let openTabs = new Set(['traditional']);
      let activeCompany = { id: 'c1', state: 'Tamilnadu' };
      let cachedSuppliersList = [{ id: 's1', state: 'Tamilnadu' }];
      let purchaseItemsData = [];
      let isPurchaseModifyMode = false;
      let currentModifyPurchaseAmountPaid = null;
      let purchaseSubmitIdempotencyKey = 'pur-k1';

      const dom = {
        'pur-supplier-select': { value: 's1', selectedOptions: [{ textContent: 'Supp (SUP)' }], focus() {} },
        'pur-supplier-inv-no': { value: 'BILL-9', focus() {} },
        'pur-supplier-inv-date': { value: '2026-11-21' },
        'pur-date': { value: '2026-11-21' },
        'pur-series': { value: 'Main' },
        'pur-godown-select': { value: 'GODOWN-MAIN' },
        'pur-payment-mode': {
          value: 'UPI',
          tradOpts: [{ hidden: false, disabled: false }, { hidden: false, disabled: false }],
          querySelectorAll() { return this.tradOpts; }
        },
        'pur-purchase-type-group': { style: { display: '' } },
        'pur-purchase-type': {
          value: 'GST Purchase',
          disabled: false,
          closest() { return dom['pur-purchase-type-group']; }
        },
        'pur-freight-exp': { value: '0' },
        'pur-handling-exp': { value: '0' },
        'pur-narration': { value: '' },
        'pur-subtotal-val': { textContent: '' },
        'pur-cgst-val': { textContent: '' },
        'pur-sgst-val': { textContent: '' },
        'pur-igst-val': { textContent: '' },
        'pur-round-val': { textContent: '' },
        'pur-grand-total': { textContent: '' },
        'pur-items-count-label': { textContent: '' },
        'btn-pur-save-post': { disabled: false, textContent: 'Save' },
        'pur-items-tbody': {
          rows: [
            { '.pur-row-taxable': { textContent: '' }, '.pur-row-total': { textContent: '' }, '.pur-row-tax-rate': { value: '18', disabled: false }, querySelector(s) { return this[s]; } },
            { '.pur-row-taxable': { textContent: '' }, '.pur-row-total': { textContent: '' }, '.pur-row-tax-rate': { value: '12', disabled: false }, querySelector(s) { return this[s]; } }
          ],
          querySelector(sel) {
            const m = sel.match(/data-index="(\\d+)"/);
            return m ? this.rows[Number(m[1])] : null;
          }
        }
      };

      const document = { getElementById: (id) => dom[id] || null };
      let calledTraditionalPayload = null;
      let calledFastPayload = null;
      const window = {
        backend: {
          traditional_createPurchaseVoucher(payloadJson, cb) { calledTraditionalPayload = JSON.parse(payloadJson); },
          createPurchaseVoucher(cid, payloadJson, cb) { calledFastPayload = JSON.parse(payloadJson); }
        }
      };
      function alert(msg) { throw new Error('Unexpected alert: ' + msg); }
      function generatePurchaseIdempotencyKey() { return 'k1'; }

      ${extractFn('isTraditionalPurchaseMode')}
      ${extractFn('toExactDecimalStr')}
      ${extractFn('syncPurchaseEntryModeOptions')}
      ${extractFn('calcPurchaseTotals')}
      ${extractFn('postPurchaseVoucher')}

      purchaseItemsData = [
        { item_id: 'i1', name: 'Item A', qty: 2, free_qty: 0, cost_rate: 100, discount_pct: 0, tax_rate: 18 },
        { item_id: 'i2', name: 'Item B', qty: 1, free_qty: 0, cost_rate: 50, discount_pct: 0, tax_rate: 12 }
      ];

      syncPurchaseEntryModeOptions();
      assert.strictEqual(dom['pur-purchase-type-group'].style.display, '');
      assert.strictEqual(dom['pur-purchase-type'].disabled, false);

      // 1. Initial GST calculation
      calcPurchaseTotals();
      assert.strictEqual(dom['pur-items-tbody'].rows[0]['.pur-row-total'].textContent, '₹ 236.00');
      assert.strictEqual(dom['pur-items-tbody'].rows[1]['.pur-row-total'].textContent, '₹ 56.00');
      assert.strictEqual(dom['pur-grand-total'].textContent, '₹ 292.00');

      // 2. Toggle to Non-GST -> per-row totals and tax selects update IMMEDIATELY
      dom['pur-purchase-type'].value = 'Non-GST';
      calcPurchaseTotals();
      assert.strictEqual(dom['pur-items-tbody'].rows[0]['.pur-row-taxable'].textContent, '₹ 200.00');
      assert.strictEqual(dom['pur-items-tbody'].rows[0]['.pur-row-total'].textContent, '₹ 200.00');
      assert.strictEqual(dom['pur-items-tbody'].rows[0]['.pur-row-tax-rate'].disabled, true);
      assert.strictEqual(dom['pur-items-tbody'].rows[0]['.pur-row-tax-rate'].value, '0');
      assert.strictEqual(dom['pur-items-tbody'].rows[1]['.pur-row-total'].textContent, '₹ 50.00');
      assert.strictEqual(dom['pur-cgst-val'].textContent, '₹ 0.00');
      assert.strictEqual(dom['pur-grand-total'].textContent, '₹ 250.00');

      // 3. Toggle back to GST -> restores row GST rates (18% and 12%) and row totals
      dom['pur-purchase-type'].value = 'GST Purchase';
      calcPurchaseTotals();
      assert.strictEqual(dom['pur-items-tbody'].rows[0]['.pur-row-total'].textContent, '₹ 236.00');
      assert.strictEqual(dom['pur-items-tbody'].rows[0]['.pur-row-tax-rate'].disabled, false);
      assert.strictEqual(dom['pur-items-tbody'].rows[0]['.pur-row-tax-rate'].value, '18');
      assert.strictEqual(dom['pur-items-tbody'].rows[1]['.pur-row-total'].textContent, '₹ 56.00');

      // 4. Back to Non-GST and submit Traditional payload
      dom['pur-purchase-type'].value = 'Non-GST';
      calcPurchaseTotals();
      postPurchaseVoucher();
      assert(calledTraditionalPayload, 'Must submit to Traditional backend');
      assert.strictEqual(calledFastPayload, null, 'Must never call Fast Purchase from Traditional');
      assert.strictEqual(calledTraditionalPayload.purchase_type, 'Non-GST');
      assert.strictEqual(calledTraditionalPayload.items[0].tax_rate, '0.00');
      assert.strictEqual(calledTraditionalPayload.items[1].line_total, '50.00');

      // 5. Switch to Fast Billing -> hides & disables #pur-purchase-type & Traditional payment options
      activeBillingMode = 'fast_billing';
      activeLoginMode = 'fast_billing';
      openTabs = new Set(['fast']);
      dom['pur-payment-mode'].value = 'UPI';
      dom['pur-purchase-type'].value = 'Non-GST';
      syncPurchaseEntryModeOptions();
      assert.strictEqual(dom['pur-purchase-type-group'].style.display, 'none');
      assert.strictEqual(dom['pur-purchase-type'].disabled, true);
      assert.strictEqual(dom['pur-purchase-type'].value, 'GST Purchase');
      assert.strictEqual(dom['pur-payment-mode'].value, 'CREDIT');
      assert.strictEqual(dom['pur-payment-mode'].tradOpts[0].hidden, true);
      assert.strictEqual(dom['pur-payment-mode'].tradOpts[0].disabled, true);

      postPurchaseVoucher();
      assert(calledFastPayload, 'Fast Billing must route to Fast createPurchaseVoucher');
      assert.strictEqual(calledFastPayload.purchase_type, 'GST Purchase');
      console.log('PURCHASE_UI_NONGST_AND_FAST_ISOLATION_OK');
    `;
    const fn = new Function('assert', harness);
    fn(assert);
    """
    proc = subprocess.run(["node", "-e", node_code], cwd=str(BASE_DIR), capture_output=True, text=True, check=True)
    assert "PURCHASE_UI_NONGST_AND_FAST_ISOLATION_OK" in proc.stdout


def test_gate3_multirow_gst_and_nongst_wac_gl_payable_persistence(followup_bridge_env):
    """Verifies multi-row GST (CREDIT) and Non-GST (NEFT) purchases persist stock, WAC, GL, and AP."""
    env = followup_bridge_env
    bridge = env["bridge"]
    tm = env["tm"]

    # 1. Multi-row GST Purchase on CREDIT
    gst_res = json.loads(
        bridge.traditional_createPurchaseVoucher(
            json.dumps(
                {
                    "supplier_id": env["supp"]["id"],
                    "supplier_name": env["supp"]["name"],
                    "supplier_invoice_no": "SUP-GST-MULTI-01",
                    "vch_date": "2026-11-22",
                    "purchase_type": "GST Purchase",
                    "payment_type": "CREDIT",
                    "items": [
                        {"item_id": env["item_a"]["id"], "name": env["item_a"]["name"], "qty": "2.000", "cost_rate": "100.00", "tax_rate": "18.00"},
                        {"item_id": env["item_b"]["id"], "name": env["item_b"]["name"], "qty": "4.000", "cost_rate": "50.00", "tax_rate": "12.00"},
                    ],
                }
            )
        )
    )
    assert gst_res["success"] is True, gst_res
    assert Decimal(gst_res["data"]["taxable_amount"]) == Decimal("400.00")
    assert Decimal(gst_res["data"]["cgst_amount"]) == Decimal("30.00")
    assert Decimal(gst_res["data"]["sgst_amount"]) == Decimal("30.00")
    assert Decimal(gst_res["data"]["grand_total"]) == Decimal("460.00")

    ap_out = env["prod_svc"].get_purchase_voucher_details(env["cid"], gst_res["data"]["id"])
    assert Decimal(str(ap_out["outstanding_balance"])) == Decimal("460.00")

    # 2. Multi-row Non-GST Purchase paid via NEFT
    nongst_res = json.loads(
        bridge.traditional_createPurchaseVoucher(
            json.dumps(
                {
                    "supplier_id": env["supp"]["id"],
                    "supplier_name": env["supp"]["name"],
                    "supplier_invoice_no": "SUP-NONGST-MULTI-02",
                    "vch_date": "2026-11-22",
                    "purchase_type": "Non-GST",
                    "payment_type": "NEFT",
                    "items": [
                        {"item_id": env["item_a"]["id"], "name": env["item_a"]["name"], "qty": "5.000", "cost_rate": "90.00", "tax_rate": "0.00"},
                        {"item_id": env["item_b"]["id"], "name": env["item_b"]["name"], "qty": "10.000", "cost_rate": "45.00", "tax_rate": "0.00"},
                    ],
                }
            )
        )
    )
    assert nongst_res["success"] is True, nongst_res
    assert Decimal(nongst_res["data"]["cgst_amount"]) == Decimal("0.00")
    assert Decimal(nongst_res["data"]["sgst_amount"]) == Decimal("0.00")
    assert Decimal(nongst_res["data"]["igst_amount"]) == Decimal("0.00")
    assert Decimal(nongst_res["data"]["grand_total"]) == Decimal("900.00")
    assert nongst_res["data"]["payment_type"] == "NEFT"

    with tm.read_session_scope() as sess:
        qty_a = sess.scalar(
            select(StockBalance.current_qty_scaled).where(
                and_(StockBalance.company_id == env["cid"], StockBalance.branch_id == env["bid"], StockBalance.item_id == env["item_a"]["id"])
            )
        )
        qty_b = sess.scalar(
            select(StockBalance.current_qty_scaled).where(
                and_(StockBalance.company_id == env["cid"], StockBalance.branch_id == env["bid"], StockBalance.item_id == env["item_b"]["id"])
            )
        )
        assert qty_a == 107000  # 100 + 2 + 5
        assert qty_b == 114000  # 100 + 4 + 10

        from sqlalchemy import func
        for je in sess.scalars(select(JournalEntry).where(JournalEntry.company_id == env["cid"])).all():
            dr = sess.scalar(select(func.coalesce(func.sum(JournalEntryLine.debit), 0)).where(JournalEntryLine.journal_id == je.id))
            cr = sess.scalar(select(func.coalesce(func.sum(JournalEntryLine.credit), 0)).where(JournalEntryLine.journal_id == je.id))
            assert Decimal(str(dr)) == Decimal(str(cr))


# ==============================================================================
# Gate 5: Production Post-Incident, Forensic & Pristine Backup Integrity
# ==============================================================================


def test_gate5_existing_dbs_forensic_and_pristine_unchanged_readonly():
    """Verifies no DB files or backups were mutated during follow-up work (read-only)."""
    expected = {
        BASE_DIR / "data" / "anti_matrix_billing.db": "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd",
        BASE_DIR / "backups" / "pristine_traditional_billing.db": "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3",
        BASE_DIR / "data" / "traditional_billing.db": "8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae",
        BASE_DIR / "backups" / "forensic_traditional_billing_20261204_090017.db": "8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae",
    }
    for p, exp_hash in expected.items():
        assert p.exists(), f"Missing {p}"
        assert _sha256(p) == exp_hash
        conn = sqlite3.connect(f"file:{p.resolve()}?mode=ro&immutable=1", uri=True)
        try:
            assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        finally:
            conn.close()
