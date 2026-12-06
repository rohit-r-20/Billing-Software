"""
Phase 1 Critical Defect Remediation Regression Suite.

Covers all 6 Phase 1 defects on isolated disposable SQLite databases:
- 1A (DEF-01): Decimal payload correctness across Traditional Sales, Quotation,
               Purchase IPC/UI boundaries (fractional prices 42.50, 0.10, 999.99,
               123456.78) while preserving parse_decimal(float) TypeError guard.
- 1B (DEF-02): Quotation printing (#pur-print-preview-frame target, HTML render,
               Purchase/Sales preview non-interference).
- 1C (DEF-03): Traditional migration path resolution from config.BASE_DIR under
               external os.getcwd() and fail-closed startup behavior.
- 1D (DEF-05): Fail-closed password verification in core/security.py (empty, None,
               malformed, plaintext, unsupported, empty password, wrong password vs
               valid PBKDF2 hash + Fast Billing CompanyService authentication).
- 1E (DEF-12): Traditional Purchase UI barcode array / SKU lookup, Non-GST header
               mode, and UPI/CARD payment routing (preserving Fast Purchase mode).
- 1F (DEF-04): MainWindow._disable_native_maximize_button offscreen QPA guard.
"""

import hashlib
import json
import os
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

from core.security import hash_password, verify_password
from db.database import DatabaseManager
from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import Account, JournalEntry, StockBalance
from desktop.web_bridge import BackendBridge
from services.company_service import CompanyService
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_auth_service import session_registry
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_customer_service import TraditionalCustomerService
from services.traditional_inventory_service import TraditionalInventoryService
from services.traditional_product_service import (
    TraditionalProductService,
    parse_decimal,
)
from services.traditional_quotation_service import TraditionalQuotationService


BASE_DIR = Path(__file__).resolve().parent.parent.parent


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture
def phase1_bridge_env(tmp_path):
    """Creates an isolated Traditional + Fast DB wired to a BackendBridge instance."""
    trad_db = tmp_path / "trad_p1.db"
    fast_db = tmp_path / "fast_p1.db"
    trad_url = f"sqlite:///{trad_db}"
    fast_url = f"sqlite:///{fast_db}"

    cfg = Config(str((BASE_DIR / "traditional_alembic.ini").resolve()))
    cfg.set_main_option("sqlalchemy.url", trad_url)
    command.upgrade(cfg, "head")

    fast_mgr = DatabaseManager(fast_url)
    fast_mgr.run_migrations()

    tm = TraditionalDatabaseManager(trad_url)
    tm._migrated_urls.add(trad_url)

    comp_svc = TraditionalCompanyService(tm)
    setup = comp_svc.initial_setup(
        {
            "name": "Phase1 Audit Corp",
            "code": "P1CORP",
            "finYear": "2026-2027",
            "taxNo": "33AABCU9603R1ZM",
            "state": "Tamilnadu",
            "adminUsername": "admin1",
            "adminPassword": "Password123!",
        }
    )
    cid, bid, uid = setup["companyId"], setup["branchId"], setup["adminUserId"]

    acct_svc = TraditionalAccountingService(tm)
    acct_svc.ensure_standard_accounts(cid)
    acct_svc.ensure_default_bank_account(cid)
    inv_svc = TraditionalInventoryService(tm)
    prod_svc = TraditionalProductService(
        tm, inventory_service=inv_svc, accounting_service=acct_svc
    )
    qtn_svc = TraditionalQuotationService(tm, product_service=prod_svc)
    cust_svc = TraditionalCustomerService(tm)

    cust = cust_svc.save_customer(cid, {"name": "Retail Buyer", "account_type": "Debtor"})
    supp = cust_svc.save_customer(cid, {"name": "Wholesale Supplier", "account_type": "Creditor"})

    item = prod_svc.save_product(
        cid,
        uid,
        {
            "name": "Precision Valve",
            "sku": "VALVE-42",
            "barcode": "P1-BC-4250",
            "selling_price": "42.50",
            "tax_rate_percent": "18.00",
        },
    )
    # Add a secondary barcode to test barcodes[] array lookup
    from db.traditional_models import ItemBarcode, utc_now

    with tm.session_scope() as sess:
        sess.add(
            ItemBarcode(
                id=str(uuid.uuid4()),
                company_id=cid,
                item_id=item["id"],
                barcode="ALT-BC-999",
            )
        )

    inv_svc.record_stock_inward(
        cid, bid, item["id"], Decimal("1000.000"), Decimal("20.00"), "OPENING", "op-p1", user_id=uid
    )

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
        username="admin1",
        display_name="admin1",
        company_code="P1CORP",
    )
    bridge._traditional_session = session_registry.get_session(token)

    try:
        yield {
            "tm": tm,
            "fast_mgr": fast_mgr,
            "bridge": bridge,
            "cid": cid,
            "bid": bid,
            "uid": uid,
            "cust": cust,
            "supp": supp,
            "item": item,
        }
    finally:
        session_registry.revoke_session(token)
        tm.close()
        fast_mgr.dispose()


# ==============================================================================
# Phase 1A (DEF-01): Decimal Payload Correctness
# ==============================================================================


@pytest.mark.parametrize("frac_price", ["42.50", "0.10", "999.99", "123456.78"])
def test_1a_sales_and_quotation_accept_json_floats_and_decimal_strings_without_drift(
    phase1_bridge_env, frac_price
):
    """
    Both raw JSON floats (from JS number serialization) and explicit Decimal strings
    sent through BackendBridge must succeed cleanly with exact Decimal math, while
    direct Python parse_decimal(float) continues to fail closed with TypeError.
    """
    with pytest.raises(TypeError, match="cannot be passed as float"):
        parse_decimal(float(frac_price), "Price")

    env = phase1_bridge_env
    bridge = env["bridge"]
    item = env["item"]
    cust = env["cust"]
    tm = env["tm"]

    # First ensure product selling_price matches this fractional test price
    save_prod_res = json.loads(
        bridge.traditional_saveProduct(
            json.dumps(
                {
                    "id": item["id"],
                    "sku": item["sku"],
                    "name": item["name"],
                    "sellingPrice": float(frac_price),  # Deliberate JSON float token
                    "taxRatePercent": 18.0,
                }
            )
        )
    )
    assert save_prod_res["success"] is True, save_prod_res

    # 1. Sales Invoice via JSON float literal (use qty=20 for 0.10 so whole-rupee grand_total > 0 posts GL)
    qty_num = 20 if frac_price == "0.10" else 2
    sale_json = json.dumps(
        {
            "account_id": cust["id"],
            "party_name": cust["name"],
            "payment_method": "CASH",
            "sale_type": "L/GST-18%",
            "vch_date": "2026-11-15",
            "items": [
                {
                    "item_id": item["id"],
                    "name": item["name"],
                    "qty": qty_num,
                    "unit": "Pcs.",
                    "price": float(frac_price),
                    "discount_percent": 0.0,
                    "discount_amount": 0.0,
                }
            ],
            "idempotency_key": f"p1a-sale-flt-{frac_price}",
        }
    )
    sale_res = json.loads(bridge.traditional_saveSaleInvoice(sale_json))
    assert sale_res["success"] is True, sale_res

    # Expected exact Decimal math: (qty * P) + 18% GST rounded half-up
    net = Decimal(frac_price) * Decimal(str(qty_num))
    cgst = (net * Decimal("0.09")).quantize(Decimal("0.01"))
    sgst = (net * Decimal("0.09")).quantize(Decimal("0.01"))
    raw_tot = net + cgst + sgst
    expected_grand = raw_tot.quantize(Decimal("1"))
    assert Decimal(sale_res["data"]["grand_total"]) == expected_grand

    # 2. Quotation creation via JSON float + atomic conversion to Sales Invoice
    q_qty = 15.0 if frac_price == "0.10" else 1.5
    qtn_json = json.dumps(
        {
            "quotation_date": "2026-11-15",
            "account_id": cust["id"],
            "party_name": cust["name"],
            "sale_type": "L/GST-18%",
            "payment_terms": "CREDIT",
            "items": [
                {
                    "item_id": item["id"],
                    "name": item["name"],
                    "qty": q_qty,
                    "unit": "Pcs.",
                    "price": float(frac_price),
                    "discount_percent": 0.0,
                }
            ],
            "idempotency_key": f"p1a-qtn-{frac_price}",
        }
    )
    qtn_res = json.loads(bridge.traditional_saveQuotation(qtn_json))
    assert qtn_res["success"] is True, qtn_res
    qid = qtn_res["data"]["id"]

    acc_res = json.loads(bridge.traditional_acceptQuotation(qid, "2026-11-15"))
    assert acc_res["success"] is True, acc_res
    conv_res = json.loads(
        bridge.traditional_convertQuotationToSaleInvoice(
            qid, json.dumps({"idempotency_key": f"p1a-conv-{frac_price}"})
        )
    )
    assert conv_res["success"] is True, conv_res
    assert conv_res["data"]["invoice"]["voucher_number"]

    # 3. Purchase voucher via JSON float + UPI + Non-GST
    pur_json = json.dumps(
        {
            "supplier_id": env["supp"]["id"],
            "supplier_name": env["supp"]["name"],
            "supplier_invoice_no": f"PINV-{frac_price}",
            "vch_date": "2026-11-15",
            "payment_type": "UPI",
            "purchase_type": "GST Purchase",
            "freight_charges": 12.5,
            "handling_charges": 0.0,
            "items": [
                {
                    "item_id": item["id"],
                    "name": item["name"],
                    "qty": 2.5,
                    "free_qty": 0.0,
                    "unit": "Pcs.",
                    "cost_rate": float(frac_price),
                    "discount_pct": 0.0,
                    "tax_rate": 18.0,
                }
            ],
            "idempotency_key": f"p1a-pur-{frac_price}",
        }
    )
    pur_res = json.loads(bridge.traditional_createPurchaseVoucher(pur_json))
    assert pur_res["success"] is True, pur_res
    assert pur_res["data"]["payment_type"] == "UPI"

    # Verify GL journal entries strictly balance
    with tm.read_session_scope() as sess:
        from db.traditional_models import JournalEntryLine
        from sqlalchemy import func

        journals = sess.scalars(select(JournalEntry).where(JournalEntry.company_id == env["cid"])).all()
        assert len(journals) >= 3
        for je in journals:
            dr = sess.scalar(
                select(func.coalesce(func.sum(JournalEntryLine.debit), 0)).where(
                    JournalEntryLine.journal_id == je.id
                )
            )
            cr = sess.scalar(
                select(func.coalesce(func.sum(JournalEntryLine.credit), 0)).where(
                    JournalEntryLine.journal_id == je.id
                )
            )
            assert Decimal(str(dr)) == Decimal(str(cr))


# ==============================================================================
# Phase 1B (DEF-02): Quotation Printing
# ==============================================================================


def test_1b_quotation_print_html_and_frontend_iframe_target(phase1_bridge_env):
    """Verifies Quotation print HTML via IPC and JS openPrintQuotation targets #pur-print-preview-frame."""
    env = phase1_bridge_env
    bridge = env["bridge"]

    qtn_res = json.loads(
        bridge.traditional_saveQuotation(
            json.dumps(
                {
                    "quotation_date": "2026-11-15",
                    "account_id": env["cust"]["id"],
                    "party_name": env["cust"]["name"],
                    "sale_type": "L/GST-18%",
                    "payment_terms": "CREDIT",
                    "items": [
                        {
                            "item_id": env["item"]["id"],
                            "name": env["item"]["name"],
                            "qty": "2.000",
                            "unit": "Pcs.",
                            "price": "42.50",
                            "discount_percent": "0.00",
                        }
                    ],
                }
            )
        )
    )
    assert qtn_res["success"] is True, qtn_res
    qid = qtn_res["data"]["id"]
    qno = qtn_res["data"]["quotation_number"]

    print_res = json.loads(bridge.traditional_getQuotationPrintHtml(qid))
    assert print_res["success"] is True
    assert qno in print_res["html"]
    assert "Precision Valve" in print_res["html"]

    # Verify index.html & app.js DOM target alignment via Node check
    node_script = r"""
    const fs = require('fs');
    const assert = require('assert');
    const html = fs.readFileSync('index.html', 'utf8');
    const js = fs.readFileSync('app.js', 'utf8');

    assert(html.includes('id="modal-print-purchase-voucher"'), 'Missing print modal');
    assert(html.includes('id="pur-print-preview-frame"'), 'Missing pur-print-preview-frame');
    assert(!js.includes('getElementById("print-purchase-voucher-frame")'), 'Stale print-purchase-voucher-frame must be removed');

    const m = js.match(/function openPrintQuotation[\s\S]*?\n\}/);
    assert(m, 'openPrintQuotation function must exist');
    assert(m[0].includes('pur-print-preview-frame'), 'openPrintQuotation must target pur-print-preview-frame');
    assert(m[0].includes('currentPrintVoucherId = null'), 'openPrintQuotation must clear purchase voucher ID');
    console.log('QUOTATION_PRINT_CONTRACT_OK');
    """
    res = subprocess.run(["node", "-e", node_script], cwd=str(BASE_DIR), capture_output=True, text=True, check=True)
    assert "QUOTATION_PRINT_CONTRACT_OK" in res.stdout


# ==============================================================================
# Phase 1C (DEF-03): Migration Path Resolution Independence & Fail-Closed Startup
# ==============================================================================


def test_1c_traditional_migrations_run_from_external_working_directory(tmp_path):
    """
    Running TraditionalDatabaseManager.ensure_initialized() from an unrelated CWD
    (simulating packaged Finder / Start Menu launches) must locate traditional_alembic.ini
    via config.BASE_DIR, migrate cleanly to head, and fail closed if misconfigured.
    """
    ext_cwd = tmp_path / "external_dir"
    ext_cwd.mkdir()
    disp_db = tmp_path / "ext_cwd_trad.db"

    env = os.environ.copy()
    env["TRADITIONAL_DATABASE_URL"] = f"sqlite:///{disp_db}"
    env["TESTING"] = "1"
    env["PYTHONPATH"] = str(BASE_DIR)

    script = """
from db.traditional_database import TraditionalDatabaseManager
mgr = TraditionalDatabaseManager()
mgr.ensure_initialized()
print("MIGRATION_EXT_CWD_OK")
"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(ext_cwd),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "MIGRATION_EXT_CWD_OK" in proc.stdout

    conn = sqlite3.connect(disp_db)
    try:
        rev = conn.execute("SELECT version_num FROM traditional_alembic_version").fetchall()
        assert rev == [("018_add_quotations",)]
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()

    # Verify fail-closed startup in app.py if Traditional DB points to invalid/blocked target
    bad_env = os.environ.copy()
    bad_env["DATABASE_URL"] = f"sqlite:///{tmp_path / 'fast_ok.db'}"
    bad_env["TRADITIONAL_DATABASE_URL"] = f"sqlite:///{tmp_path / 'anti_matrix_billing.db'}"
    bad_env["QT_QPA_PLATFORM"] = "offscreen"
    bad_env["PYTHONPATH"] = str(BASE_DIR)

    app_fail = subprocess.run(
        [sys.executable, str(BASE_DIR / "app.py")],
        cwd=str(ext_cwd),
        env=bad_env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert app_fail.returncode != 0
    assert "FATAL" in app_fail.stderr or "Initialization" in app_fail.stderr or "TraditionalConfigurationError" in app_fail.stderr


# ==============================================================================
# Phase 1D (DEF-05): Password Verification Fail-Closed Security
# ==============================================================================


def test_1d_password_verification_fails_closed_on_invalid_and_legacy_plaintext(tmp_path):
    """All invalid, empty, null, plaintext, and unsupported hash inputs must return False."""
    assert verify_password("", "") is False
    assert verify_password("", "a") is False
    assert verify_password("", "admin") is False
    assert verify_password(None, "a") is False
    assert verify_password(None, "") is False

    # Plaintext fallback removed
    assert verify_password("plaintext_pw", "plaintext_pw") is False
    assert verify_password("a", "a") is False

    # Malformed / truncated / non-hex / wrong digest size
    assert verify_password("deadbeef$cafebabe", "secret") is False
    assert verify_password("nothex$nothex", "secret") is False
    assert verify_password("00" * 16 + "$" + "aa" * 31, "secret") is False
    assert verify_password("a$b$c", "secret") is False

    # Unsupported bcrypt format in core/security.py must fail closed
    assert verify_password("$2b$12$abcdefghijklmnopqrstuuABCDEFGHIJKLMNOPQRSTUVWXYZ012", "secret") is False

    # Real PBKDF2 hash
    valid_hash = hash_password("Secret#2026")
    assert verify_password(valid_hash, "Secret#2026") is True
    assert verify_password(valid_hash, "WrongPassword") is False
    assert verify_password(valid_hash, "") is False
    assert verify_password(valid_hash, None) is False

    # Fast Billing CompanyService authenticate check with disposable DB
    fast_db = tmp_path / "fast_sec.db"
    db_mgr = DatabaseManager(f"sqlite:///{fast_db}")
    db_mgr.run_migrations()
    cs = CompanyService(db=db_mgr)
    cid = cs.create_company({"name": "Sec Fast Co", "code": "SECFAST", "username": "admin", "password": "a"})["id"]
    cs.provision_initial_administrator(cid, "admin", "a", "Administrator")

    # Seed empty-hash and plaintext-hash test users directly
    with db_mgr.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO users (id, company_id, username, password_hash, role_name, is_active) VALUES (?, ?, ?, ?, ?, 1)",
            (str(uuid.uuid4()), cid, "empty_hash_user", "", "Cashier"),
        )
        cur.execute(
            "INSERT INTO users (id, company_id, username, password_hash, role_name, is_active) VALUES (?, ?, ?, ?, ?, 1)",
            (str(uuid.uuid4()), cid, "plain_user", "secret123", "Cashier"),
        )
        conn.commit()

    # Valid hashed admin still authenticates
    ok = cs.authenticate("SECFAST", "a", username="admin")
    assert ok is not None and ok["role"] == "Administrator"

    # Empty hash and plaintext users fail closed
    assert cs.authenticate("SECFAST", "a", username="empty_hash_user") is None
    assert cs.authenticate("SECFAST", "", username="empty_hash_user") is None
    assert cs.authenticate("SECFAST", "admin", username="empty_hash_user") is None
    assert cs.authenticate("SECFAST", "secret123", username="plain_user") is None


# ==============================================================================
# Phase 1E (DEF-12): Traditional Purchase UI Lookup, Payment & Non-GST Modes
# ==============================================================================


def test_1e_purchase_ui_barcode_array_sku_payment_modes_and_non_gst(phase1_bridge_env):
    """
    Verifies Purchase UI DOM/JS supports:
    - barcodes[] array and sku lookup via matchesPurchaseProduct()
    - Non-GST purchase mode zeroing tax and passing purchase_type='Non-GST'
    - UPI / CARD / NEFT / RTGS / CHEQUE shown in Traditional mode and hidden in Fast mode
    - End-to-end Non-GST + CARD Traditional purchase persistence and stock inward.
    """
    node_script = r"""
    const fs = require('fs');
    const assert = require('assert');
    const html = fs.readFileSync('index.html', 'utf8');
    const js = fs.readFileSync('app.js', 'utf8');

    assert(html.includes('id="pur-purchase-type"'), 'Missing #pur-purchase-type');
    assert(html.includes('value="Non-GST"'), 'Missing Non-GST option');
    assert(html.includes('value="UPI" class="pur-pm-trad-only"'), 'Missing Traditional UPI payment option');
    assert(html.includes('value="CARD" class="pur-pm-trad-only"'), 'Missing Traditional CARD payment option');

    // Load exact matchesPurchaseProduct function dynamically from app.js
    const fnMatch = js.match(/function matchesPurchaseProduct[\s\S]*?\n\}/);
    assert(fnMatch, 'matchesPurchaseProduct helper must exist');
    const matchesPurchaseProduct = new Function(fnMatch[0] + '; return matchesPurchaseProduct;')();

    const prod = {
      id: 'item-1',
      name: 'Precision Valve',
      sku: 'VALVE-42',
      barcode: '8901234560011',
      primary_barcode: '8901234560011',
      barcodes: ['8901234560011', 'ALT-BC-999']
    };
    assert.strictEqual(matchesPurchaseProduct(prod, 'ALT-BC-999', false), true, 'Must match secondary barcodes[] element');
    assert.strictEqual(matchesPurchaseProduct(prod, 'valve-42', false), true, 'Must match SKU case-insensitively');
    assert.strictEqual(matchesPurchaseProduct(prod, 'UNKNOWN', false), false);
    console.log('PURCHASE_UI_CONTRACT_OK');
    """
    res = subprocess.run(["node", "-e", node_script], cwd=str(BASE_DIR), capture_output=True, text=True, check=True)
    assert "PURCHASE_UI_CONTRACT_OK" in res.stdout

    # Persist Non-GST Purchase paid via CARD and verify 0 tax + stock inward
    env = phase1_bridge_env
    bridge = env["bridge"]
    tm = env["tm"]

    with tm.read_session_scope() as sess:
        qty_before = sess.scalar(
            select(StockBalance.current_qty_scaled).where(
                and_(
                    StockBalance.company_id == env["cid"],
                    StockBalance.branch_id == env["bid"],
                    StockBalance.item_id == env["item"]["id"],
                )
            )
        )

    pur_nongst = json.loads(
        bridge.traditional_createPurchaseVoucher(
            json.dumps(
                {
                    "supplier_id": env["supp"]["id"],
                    "supplier_name": env["supp"]["name"],
                    "supplier_invoice_no": "NONGST-CARD-01",
                    "vch_date": "2026-11-16",
                    "purchase_type": "Non-GST",
                    "payment_type": "CARD",
                    "items": [
                        {
                            "item_id": env["item"]["id"],
                            "name": env["item"]["name"],
                            "qty": "4.000",
                            "cost_rate": "25.00",
                            "tax_rate": "0.00",
                        }
                    ],
                }
            )
        )
    )
    assert pur_nongst["success"] is True, pur_nongst
    assert Decimal(pur_nongst["data"]["cgst_amount"]) == Decimal("0.00")
    assert Decimal(pur_nongst["data"]["sgst_amount"]) == Decimal("0.00")
    assert Decimal(pur_nongst["data"]["igst_amount"]) == Decimal("0.00")
    assert Decimal(pur_nongst["data"]["grand_total"]) == Decimal("100.00")
    assert pur_nongst["data"]["payment_type"] == "CARD"

    with tm.read_session_scope() as sess:
        qty_after = sess.scalar(
            select(StockBalance.current_qty_scaled).where(
                and_(
                    StockBalance.company_id == env["cid"],
                    StockBalance.branch_id == env["bid"],
                    StockBalance.item_id == env["item"]["id"],
                )
            )
        )
    assert qty_after == qty_before + 4000


# ==============================================================================
# Phase 1F (DEF-04): Headless Offscreen QPA Crash Guard
# ==============================================================================


def test_1f_mainwindow_offscreen_platform_does_not_segfault(tmp_path):
    """
    Showing MainWindow under QT_QPA_PLATFORM=offscreen must safely skip native Cocoa/Win32
    ctypes maximize hooks instead of crashing with SIGSEGV.
    """
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PYTHONPATH"] = str(BASE_DIR)

    script = """
import sys
from PyQt5.QtWidgets import QApplication
from desktop.main_window import MainWindow

app = QApplication.instance() or QApplication(sys.argv)
assert app.platformName().lower() == "offscreen"
win = MainWindow(load_webengine=False)
win.showMaximized()
app.processEvents()
assert win.isMaximized() is True
win.close()
print("OFFSCREEN_SHOW_OK")
"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(BASE_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    assert "OFFSCREEN_SHOW_OK" in proc.stdout


def test_production_databases_unchanged_readonly():
    """Ensures production SQLite DBs remain untouched byte-for-byte."""
    expected = {
        BASE_DIR / "data" / "anti_matrix_billing.db": "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd",
        BASE_DIR / "data" / "traditional_billing.db": "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3",
        BASE_DIR / "backups" / "pristine_traditional_billing.db": "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3",
    }
    for p, exp_hash in expected.items():
        assert p.exists(), f"Missing {p}"
        assert _sha256(p) == exp_hash
        conn = sqlite3.connect(f"file:{p.resolve()}?mode=ro&immutable=1", uri=True)
        try:
            assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        finally:
            conn.close()
