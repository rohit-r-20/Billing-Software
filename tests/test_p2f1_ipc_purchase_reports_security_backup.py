"""
Comprehensive Regression Suite for Milestone 2F.1:
Configuration IPC, Purchase Workflow Mapping, Reports Date/Unwrap Fixes,
Configuration & Backup RBAC Security, and Multi-Asset Backup & Restore Lifecycle.
"""
import json
import os
import sqlite3
import uuid
import zipfile
from pathlib import Path
from unittest import mock

import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from db.database import DatabaseManager
from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import TraditionalBase
from desktop.web_bridge import BackendBridge
from services.accounting_service import accounting_service
from services.backup_service import BackupService, FAST_CONFIG_FILENAMES
from services.company_service import company_service
from services.gst_tax_config_service import GstTaxConfigService
from services.inventory_config_service import InventoryConfigService
from services.purchase_service import purchase_service
from services.reporting_service import ReportingService, normalize_to_iso_date, reporting_service
from services.supplier_service import supplier_service


BASE_DIR = Path(__file__).resolve().parent.parent


def eval_js(view, script):
    loop = QEventLoop()
    result = {"val": None}

    def _cb(val):
        result["val"] = val
        loop.quit()

    view.page().runJavaScript(script, _cb)
    loop.exec_()
    return result["val"]


def wait_ms(ms=200):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec_()


def _setup_dashboard_context(view, mode="traditional"):
    eval_js(view, f"""
        (() => {{
            const comp = {{ id: '3a743bcd-8f9a-4154-a316-509cba3de99a', code: 'COMP0001', name: 'ANTI MATRIX', finYear: '2026-27' }};
            if (window.BusinessContext && typeof window.BusinessContext.setAuthenticatedSession === 'function') {{
                window.BusinessContext.setAuthenticatedSession({{
                    user: {{ id: '9f02b4c4-6790-4594-8730-10db29b6b058', username: 'ADMIN', role: 'Administrator', displayName: 'System Administrator' }},
                    company: comp,
                    branch: {{ id: '34d9bbea-61e7-42a0-a252-db036208b7a7', code: 'BR01', name: 'Main Branch' }}
                }});
            }}
            activeCompany = comp;
            activeBillingMode = {json.dumps(mode)};
            if (typeof showScreen === 'function') showScreen('view-dashboard');
        }})();
    """)
    wait_ms(200)


# ===========================================================================
# Workstream A: QWebChannel IPC & Config Persistence
# ===========================================================================

def test_a1_no_live_backendBridge_or_fake_local_saves_in_app_js():
    src = (BASE_DIR / "app.js").read_text(encoding="utf-8")
    assert "window.backendBridge" not in src
    assert "GST & Tax Configuration saved locally." not in src
    assert "Inventory Configuration saved locally." not in src


def test_a2_default_config_json_paths_use_data_dir():
    from core.configuration import config
    gst_svc = GstTaxConfigService()
    inv_svc = InventoryConfigService()
    assert gst_svc._fast_storage_path == config.DATA_DIR / "fast_gst_tax_configurations.json"
    assert inv_svc._fast_storage_path == config.DATA_DIR / "fast_inventory_configurations.json"


def _get_fast_company(code: str = "COMP0001"):
    for c in company_service.list_companies():
        if str(c.get("code", "")).upper() == code.upper():
            return c
    raise AssertionError(f"Company '{code}' not found in test database")


@pytest.fixture
def preserve_fast_json_configs():
    data_dir = BASE_DIR / "data"
    snapshots = {}
    for _, fname in FAST_CONFIG_FILENAMES:
        p = data_dir / fname
        snapshots[p] = p.read_bytes() if p.exists() else None
    yield
    for p, raw in snapshots.items():
        if raw is None:
            if p.exists():
                p.unlink()
        else:
            p.write_bytes(raw)


def test_a3_all_four_config_modules_use_async_backend_and_persist(session_web_view, preserve_fast_json_configs):
    view = session_web_view
    _setup_dashboard_context(view, mode="fast_billing")

    # 1. BillLayoutConfigModule async load + save + reload roundtrip
    eval_js(view, """
        (() => {
            if (typeof showScreen === 'function') showScreen('view-configuration');
            activeBillingMode = 'fast_billing';
            const btnLayout = document.getElementById('cfg-cat-bill-layout');
            if (btnLayout) btnLayout.click();
            else if (window.BillLayoutConfigModule) window.BillLayoutConfigModule.initScreen();
        })();
    """)
    wait_ms(500)
    save_debug = eval_js(view, """
        (() => {
            window.__p2f1_notifs = [];
            window.__orig_notif = window.showNotification;
            window.showNotification = (m, t) => {
                window.__p2f1_notifs.push({ m, t });
                if (window.__orig_notif) window.__orig_notif(m, t);
            };
            const el = document.getElementById('input-layout-name');
            if (!el) return { missing: true };
            el.value = 'P2F1 TEST INVOICE TITLE';
            el.dispatchEvent(new Event('input', { bubbles: true }));
            const gathered = window.BillLayoutConfigModule.gatherForm();
            window.BillLayoutConfigModule.saveLayout();
            return {
                valueAfterSet: el.value,
                gatheredName: gathered.layout_name,
                colsCount: (gathered.columns_config || []).length,
                vchType: window.BillLayoutConfigModule.currentVoucherType,
                mode: activeBillingMode
            };
        })();
    """)
    assert save_debug.get("valueAfterSet") == "P2F1 TEST INVOICE TITLE", f"Debug: {save_debug}"
    wait_ms(600)
    save_notifs = eval_js(view, """
        (() => {
            const res = window.__p2f1_notifs || [];
            if (window.__orig_notif) window.showNotification = window.__orig_notif;
            return { notifs: res, ind: document.getElementById('layout-persistence-indicator')?.textContent };
        })();
    """)
    assert any("saved successfully" in (n.get("m") or "").lower() for n in save_notifs.get("notifs", [])), f"Save failed! {save_notifs} | {save_debug}"
    eval_js(view, """
        (() => {
            const el = document.getElementById('input-layout-name');
            if (el) el.value = 'TEMPORARY OVERWRITE';
            window.BillLayoutConfigModule.loadLayoutConfig(window.BillLayoutConfigModule.currentVoucherType);
        })();
    """)
    wait_ms(500)
    layout_title = eval_js(view, "document.getElementById('input-layout-name')?.value")
    assert layout_title == "P2F1 TEST INVOICE TITLE"

    # 2. VoucherNumberingConfigModule async load + save + reload
    eval_js(view, """
        (() => {
            if (window.VoucherNumberingConfigModule) window.VoucherNumberingConfigModule.initScreen();
        })();
    """)
    wait_ms(400)
    eval_js(view, """
        (() => {
            const pref = document.getElementById('cfg-vch-prefix');
            if (pref) pref.value = 'P2F1-';
            window.VoucherNumberingConfigModule.saveConfiguration();
        })();
    """)
    wait_ms(400)
    eval_js(view, """
        (() => {
            const pref = document.getElementById('cfg-vch-prefix');
            if (pref) pref.value = 'TEMP-';
            window.VoucherNumberingConfigModule.loadConfiguration(window.VoucherNumberingConfigModule.currentVoucherType);
        })();
    """)
    wait_ms(400)
    assert eval_js(view, "document.getElementById('cfg-vch-prefix')?.value") == "P2F1-"

    # 3. GstTaxConfigModule async load + GSTIN validation + save + reload
    eval_js(view, """
        (() => {
            window.GstTaxConfigModule.initScreen();
        })();
    """)
    wait_ms(400)
    badge = eval_js(view, "document.getElementById('gst-tax-scope-badge')?.textContent")
    assert badge and "Scope" in badge

    eval_js(view, """
        (() => {
            const g = document.getElementById('cfg-gst-gstin');
            if (g) g.value = '33AAAPL9876C1Z2';
            window.GstTaxConfigModule.verifyGstin();
        })();
    """)
    wait_ms(300)
    valid_msg = eval_js(view, "document.getElementById('gstin-validation-msg')?.textContent || ''")
    assert "Valid GSTIN" in valid_msg

    eval_js(view, """
        (() => {
            const g = document.getElementById('cfg-gst-gstin');
            if (g) g.value = 'INVALID123';
            window.GstTaxConfigModule.verifyGstin();
        })();
    """)
    wait_ms(300)
    invalid_msg = eval_js(view, "document.getElementById('gstin-validation-msg')?.textContent || ''")
    assert "Invalid GSTIN" in invalid_msg

    eval_js(view, """
        (() => {
            const legal = document.getElementById('cfg-gst-legal-name');
            if (legal) legal.value = 'P2F1 LEGAL ENTITY PVT LTD';
            const g = document.getElementById('cfg-gst-gstin');
            if (g) g.value = '33AAAPL9876C1Z2';
            window.GstTaxConfigModule.saveConfiguration();
        })();
    """)
    wait_ms(400)
    eval_js(view, """
        (() => {
            const legal = document.getElementById('cfg-gst-legal-name');
            if (legal) legal.value = 'MUTATED';
            window.GstTaxConfigModule.loadConfiguration();
        })();
    """)
    wait_ms(400)
    assert eval_js(view, "document.getElementById('cfg-gst-legal-name')?.value") == "P2F1 LEGAL ENTITY PVT LTD"

    # 4. InventoryConfigModule async load + save + reload
    eval_js(view, """
        (() => {
            window.InventoryConfigModule.initScreen();
        })();
    """)
    wait_ms(400)
    eval_js(view, """
        (() => {
            const mat = document.getElementById('cfg-inv-default-mat-centre');
            if (mat) mat.value = 'P2F1 Hub Store';
            const chk = document.getElementById('cfg-inv-enable-low-stock-alert');
            if (chk) chk.checked = false;
            window.InventoryConfigModule.saveConfiguration();
        })();
    """)
    wait_ms(400)
    eval_js(view, """
        (() => {
            const mat = document.getElementById('cfg-inv-default-mat-centre');
            if (mat) mat.value = 'WRONG';
            const chk = document.getElementById('cfg-inv-enable-low-stock-alert');
            if (chk) chk.checked = true;
            window.InventoryConfigModule.loadConfiguration();
        })();
    """)
    wait_ms(400)
    assert eval_js(view, "document.getElementById('cfg-inv-default-mat-centre')?.value") == "P2F1 Hub Store"
    assert eval_js(view, "document.getElementById('cfg-inv-enable-low-stock-alert')?.checked") is False


def test_a4_missing_bridge_reports_error_instead_of_fake_local_save(session_web_view):
    view = session_web_view
    _setup_dashboard_context(view, mode="fast_billing")
    res = eval_js(view, """
        (() => {
            const savedBackend = window.backend;
            const notifications = [];
            const origNotif = window.showNotification;
            window.showNotification = (msg, type) => notifications.push({ msg, type });
            try {
                window.backend = null;
                window.GstTaxConfigModule.saveConfiguration();
                window.InventoryConfigModule.saveConfiguration();
            } finally {
                window.backend = savedBackend;
                window.showNotification = origNotif;
            }
            return notifications;
        })();
    """)
    assert len(res) >= 2
    assert all(n["type"] == "error" for n in res)
    assert all("unavailable" in n["msg"].lower() for n in res)


# ===========================================================================
# Workstream B: Purchase Modify, Register, Supplier Ledger & Isolation
# ===========================================================================

def _seed_fast_company_and_supplier():
    comp = _get_fast_company("COMP0001")
    assert comp is not None
    cid = comp["id"]
    supp = supplier_service.save_supplier(cid, {
        "name": f"P2F1 Supplier {uuid.uuid4().hex[:6]}",
        "phone": "9876543210",
        "state": "Tamilnadu",
        "opening_balance": 100.0,
    })
    return cid, supp


def test_b1_supplier_ledger_no_double_subtraction_and_tenant_isolation():
    cid, supp = _seed_fast_company_and_supplier()
    sid = supp["id"]

    pv = purchase_service.create_purchase_voucher(cid, {
        "supplier_id": sid,
        "supplier_name": supp["name"],
        "supplier_invoice_no": f"SB-{uuid.uuid4().hex[:6]}",
        "supplier_invoice_date": "2026-11-20",
        "vch_date": "2026-11-20",
        "payment_type": "CREDIT",
        "amount_paid": 400.0,
        "items": [{"name": "P2F1 LEDGER ITEM", "qty": 10, "purchase_rate": 100.0, "tax_rate": 0.0}],
    })
    assert pv["grand_total"] == pytest.approx(1000.0, abs=0.01)
    assert pv["amount_paid"] == pytest.approx(400.0, abs=0.01)
    assert pv["outstanding_balance"] == pytest.approx(600.0, abs=0.01)

    ledger = supplier_service.get_supplier_ledger(cid, sid)
    # Expected closing: opening 100 + bill 1000 - immediate payment 400 = 700 (NOT 300!)
    assert ledger["closing_balance"] == pytest.approx(700.0, abs=0.01)
    types = [e["type"] for e in ledger["entries"]]
    assert types == ["OPENING_BALANCE", "PURCHASE", "PAYMENT"]
    assert ledger["entries"][1]["balance"] == pytest.approx(1100.0, abs=0.01)
    assert ledger["entries"][2]["balance"] == pytest.approx(700.0, abs=0.01)

    # Cross-company isolation: non-existent/other company fails cleanly without leaking supplier
    with pytest.raises(ValueError):
        supplier_service.get_supplier_ledger("non-existent-company-id", sid)


def test_b2_purchase_modify_preserves_credit_amount_paid_and_ui_fields(session_web_view):
    cid, supp = _seed_fast_company_and_supplier()
    pv = purchase_service.create_purchase_voucher(cid, {
        "supplier_id": supp["id"],
        "supplier_name": supp["name"],
        "supplier_invoice_no": "INV-P2F1-MOD",
        "supplier_invoice_date": "18-11-2026",
        "vch_date": "20-11-2026",
        "payment_type": "CREDIT",
        "amount_paid": 250.0,
        "items": [{"name": "P2F1 MOD ITEM", "qty": 5, "purchase_rate": 100.0, "discount_percent": 10.0, "tax_rate": 0.0}],
    })
    assert pv["amount_paid"] == pytest.approx(250.0, abs=0.01)

    # Backend modify preserving amount_paid when omitted
    mod_summary = purchase_service.modify_purchase_voucher(cid, pv["id"], {
        "supplier_id": supp["id"],
        "supplier_name": supp["name"],
        "supplier_invoice_no": "INV-P2F1-MOD",
        "supplier_invoice_date": "2026-11-18",
        "vch_date": "2026-11-20",
        "payment_type": "CREDIT",
        "items": [{"name": "P2F1 MOD ITEM", "qty": 6, "purchase_rate": 100.0, "discount_percent": 10.0, "tax_rate": 0.0}],
    })
    mod_res = purchase_service.get_purchase_voucher_details(cid, pv["id"])
    assert mod_res["amount_paid"] == pytest.approx(250.0, abs=0.01)
    assert mod_res["outstanding_balance"] == pytest.approx(mod_summary["grand_total"] - 250.0, abs=0.01)

    # UI openModifyPurchaseVoucher field mapping in live web view
    _setup_dashboard_context(session_web_view, mode="fast_billing")
    ui_state = eval_js(session_web_view, f"""
        (() => {{
            activeCompany = {{ id: {json.dumps(cid)}, code: 'COMP0001', name: 'ANTI MATRIX' }};
            openModifyPurchaseVoucher({json.dumps(mod_res)});
            return {{
                purDate: document.getElementById('pur-date')?.value,
                supInvDate: document.getElementById('pur-supplier-inv-date')?.value,
                paymentMode: document.getElementById('pur-payment-mode')?.value,
                supInvNo: document.getElementById('pur-supplier-inv-no')?.value,
                firstCostRate: purchaseItemsData[0]?.cost_rate,
                firstDiscountPct: purchaseItemsData[0]?.discount_pct,
                preservedPaid: currentModifyPurchaseAmountPaid
            }};
        }})();
    """)
    assert ui_state["purDate"] == "2026-11-20"
    assert ui_state["supInvDate"] == "2026-11-18"
    assert ui_state["paymentMode"] == "CREDIT"
    assert ui_state["supInvNo"] == "INV-P2F1-MOD"
    assert ui_state["firstCostRate"] == pytest.approx(100.0, abs=0.01)
    assert ui_state["firstDiscountPct"] == pytest.approx(10.0, abs=0.01)
    assert ui_state["preservedPaid"] == pytest.approx(250.0, abs=0.01)


def test_b3_purchase_register_and_supplier_ledger_ui_rendering(session_web_view):
    cid, supp = _seed_fast_company_and_supplier()
    # Paid voucher, partial voucher, unpaid voucher
    purchase_service.create_purchase_voucher(cid, {
        "supplier_id": supp["id"],
        "supplier_name": supp["name"],
        "supplier_invoice_no": "REG-PAID-01",
        "supplier_invoice_date": "2026-11-21",
        "vch_date": "21-11-2026",
        "payment_type": "CASH",
        "items": [{"name": "ITEM-P", "qty": 1, "purchase_rate": 500.0, "tax_rate": 0.0}],
    })
    purchase_service.create_purchase_voucher(cid, {
        "supplier_id": supp["id"],
        "supplier_name": supp["name"],
        "supplier_invoice_no": "REG-PART-02",
        "supplier_invoice_date": "2026-11-21",
        "vch_date": "2026-11-21",
        "payment_type": "CREDIT",
        "amount_paid": 200.0,
        "items": [{"name": "ITEM-PT", "qty": 1, "purchase_rate": 500.0, "tax_rate": 0.0}],
    })
    purchase_service.create_purchase_voucher(cid, {
        "supplier_id": supp["id"],
        "supplier_name": supp["name"],
        "supplier_invoice_no": "REG-UNP-03",
        "supplier_invoice_date": "2026-11-21",
        "vch_date": "2026-11-21",
        "payment_type": "CREDIT",
        "amount_paid": 0.0,
        "items": [{"name": "ITEM-U", "qty": 1, "purchase_rate": 500.0, "tax_rate": 0.0}],
    })

    _setup_dashboard_context(session_web_view, mode="fast_billing")
    eval_js(session_web_view, f"""
        (() => {{
            activeCompany = {{ id: {json.dumps(cid)}, code: 'COMP0001', name: 'ANTI MATRIX' }};
            const sIn = document.getElementById('pur-list-supplier-filter');
            if (sIn) {{
                const opt = document.createElement('option');
                opt.value = {json.dumps(supp["id"])};
                sIn.appendChild(opt);
                sIn.value = {json.dumps(supp["id"])};
            }}
            renderPurchaseRegister();
        }})();
    """)
    wait_ms(400)
    reg_html = eval_js(session_web_view, "document.getElementById('pur-register-tbody')?.innerText || ''")
    assert "PAID" in reg_html
    assert "PARTIALLY PAID" in reg_html
    assert "UNPAID" in reg_html
    assert "undefined" not in reg_html.lower()
    assert "21-11-2026" in reg_html

    # Supplier Ledger modal renders real closing balance & entry types
    eval_js(session_web_view, f"""
        (() => {{
            activeCompany = {{ id: {json.dumps(cid)}, code: 'COMP0001', name: 'ANTI MATRIX' }};
            openSupplierLedgerModal({json.dumps(supp)});
        }})();
    """)
    wait_ms(400)
    sup_led = eval_js(session_web_view, """
        (() => ({
            bal: document.getElementById('sup-ledger-balance')?.textContent || '',
            rows: document.getElementById('sup-ledger-tbody')?.innerText || ''
        }))();
    """)
    assert sup_led["bal"].strip() == "₹ 900.00 Cr"
    assert "PURCHASE" in sup_led["rows"]
    assert "PAYMENT" in sup_led["rows"]


# ===========================================================================
# Workstream C: Reports Canonical Date Normalization & Outstanding Unwrap
# ===========================================================================

def test_c1_date_normalization_across_reporting_accounting_and_purchase():
    assert normalize_to_iso_date("25-11-2026") == "2026-11-25"
    assert normalize_to_iso_date("2026-11-25") == "2026-11-25"
    assert normalize_to_iso_date("25/11/2026") == "2026-11-25"
    assert normalize_to_iso_date("2026-11-25T10:30:00Z") == "2026-11-25"
    assert normalize_to_iso_date("") is None

    comp = _get_fast_company("COMP0001")
    cid = comp["id"]
    from db.database import db_manager
    with db_manager.get_connection() as conn:
        cur = conn.cursor()
        v1 = f"vch-c1-{uuid.uuid4().hex[:8]}"
        v2 = f"vch-c2-{uuid.uuid4().hex[:8]}"
        for vid, vdate, vno in [(v1, "19-11-2026", "D-01"), (v2, "2026-11-19", "D-02")]:
            cur.execute("""
                INSERT INTO sales_vouchers (
                    id, company_id, series, vch_no, vch_date, sale_type, party_name,
                    subtotal, taxable_amount, cgst_amount, sgst_amount, igst_amount, grand_total, is_cancelled
                ) VALUES (?, ?, 'Main', ?, ?, 'TAX_INVOICE', 'C1 Party', 100.0, 100.0, 9.0, 9.0, 0.0, 118.0, 0);
            """, (vid, cid, vno, vdate))
        conn.commit()

    daily = reporting_service.get_daily_sales_report(cid, from_date="2026-11-19", to_date="2026-11-19")
    assert len(daily) == 1
    assert daily[0]["date"] == "2026-11-19"
    assert daily[0]["total_bills"] >= 2

    day_book = accounting_service.get_day_book(cid, "2026-11-19")
    nos = {row["vch_no"] for row in day_book}
    assert "D-01" in nos and "D-02" in nos


def test_c2_outstanding_reports_unwrap_without_empty_id_bug(session_web_view):
    view = session_web_view
    _setup_dashboard_context(view, mode="traditional")

    # Verify cust_outstanding & supp_outstanding invoke list endpoints instead of "" ID
    eval_js(view, "window.openReportsWorkspace('cust_outstanding');")
    wait_ms(400)
    co_text = eval_js(view, "document.getElementById('report-active-view-container')?.innerText || ''")
    assert "Customer Outstanding error" not in co_text
    assert "Customer context is required" not in co_text

    eval_js(view, "window.openReportsWorkspace('supp_outstanding');")
    wait_ms(400)
    so_text = eval_js(view, "document.getElementById('report-active-view-container')?.innerText || ''")
    assert "Supplier Outstanding error" not in so_text

    # Verify renderDailySalesReport filters DD-MM-YYYY and YYYY-MM-DD canonically
    eval_js(view, """
        (() => {
            const fd = document.getElementById('report-filter-from-date');
            const td = document.getElementById('report-filter-to-date');
            if (fd) fd.value = '2026-11-05';
            if (td) td.value = '2026-11-10';
            renderDailySalesReport([
                { date: '07-11-2026', total_bills: 2, total_taxable: 200, total_tax: 36, total_revenue: 236 },
                { date: '01-11-2026', total_bills: 1, total_taxable: 100, total_tax: 18, total_revenue: 118 }
            ]);
        })();
    """)
    wait_ms(100)
    rows_count = eval_js(view, "document.querySelectorAll('#report-active-view-container tbody tr').length")
    assert rows_count == 1
    row_txt = eval_js(view, "document.querySelector('#report-active-view-container tbody tr td')?.innerText")
    assert row_txt == "07-11-2026"


# ===========================================================================
# Workstream D: Security, Role Checks & Tenant Isolation Across Config/Backup
# ===========================================================================

def test_d1_unauthenticated_blocked_across_all_config_and_backup_slots():
    bridge = BackendBridge()
    bridge._authenticated_session = None
    bridge._traditional_session = None

    calls = [
        bridge.getPaperConfig("a4", "traditional"),
        bridge.savePaperConfig("a4", "{}", "traditional"),
        bridge.resetPaperConfig("a4", "fast_billing"),
        bridge.testPrintPaper("Default", "a4", "{}"),
        bridge.getBillLayoutConfig("sales_invoice", "traditional"),
        bridge.saveBillLayoutConfig("sales_invoice", "{}", "traditional"),
        bridge.resetBillLayoutConfig("sales_invoice", "", "fast_billing"),
        bridge.duplicateBillLayoutConfig("sales_invoice", "quotation", "traditional"),
        bridge.getCompanyDetailsForBillLayout("traditional"),
        bridge.renderInvoicePDF("sales_invoice", "a4", "{}", "traditional"),
        bridge.renderInvoiceThermal("sales_invoice", "{}", "traditional"),
        bridge.getVoucherNumberingConfig("sales_invoice", "traditional"),
        bridge.saveVoucherNumberingConfig("sales_invoice", "{}", "traditional"),
        bridge.getGstTaxConfig("traditional"),
        bridge.saveGstTaxConfig("{}", "traditional"),
        bridge.getInventoryConfig("traditional"),
        bridge.saveInventoryConfig("{}", "traditional"),
        bridge.performBackup(""),
        bridge.listBackups(),
        bridge.preflightBackup("/tmp/does_not_exist.zip"),
        bridge.restoreBackup("/tmp/does_not_exist.zip"),
    ]
    for raw in calls:
        parsed = json.loads(raw)
        assert parsed["success"] is False
        msg = parsed.get("error") or parsed.get("message") or ""
        assert "Authentication required" in msg


def test_d2_cashier_blocked_and_cross_tenant_blocked():
    comp = _get_fast_company("COMP0001")
    cid = comp["id"]

    bridge = BackendBridge()
    bridge._authenticated_session = {
        "session_id": str(uuid.uuid4()),
        "company_id": cid,
        "company_code": "COMP0001",
        "company_name": "ANTI MATRIX",
        "branch_id": None,
        "user_id": "usr-cashier",
        "username": "cashier",
        "role": "Cashier",
    }

    # Reads allowed for Cashier
    assert json.loads(bridge.getPaperConfig("a4", "fast_billing"))["success"] is True
    assert json.loads(bridge.getBillLayoutConfig("sales_invoice", "fast_billing"))["success"] is True

    # Config writes & backup/restore strictly blocked for Cashier
    denied_calls = [
        bridge.savePaperConfig("a4", "{}", "fast_billing"),
        bridge.resetPaperConfig("a4", "fast_billing"),
        bridge.saveBillLayoutConfig("sales_invoice", "{}", "fast_billing"),
        bridge.resetBillLayoutConfig("sales_invoice", "", "fast_billing"),
        bridge.duplicateBillLayoutConfig("sales_invoice", "quotation", "fast_billing"),
        bridge.saveVoucherNumberingConfig("sales_invoice", "{}", "fast_billing"),
        bridge.saveGstTaxConfig("{}", "fast_billing"),
        bridge.saveInventoryConfig("{}", "fast_billing"),
        bridge.saveCompanyConfig("COMP0001", "{}"),
        bridge.performBackup(""),
        bridge.listBackups(),
        bridge.preflightBackup("/tmp/nonexistent.zip"),
        bridge.restoreBackup("/tmp/nonexistent.zip"),
    ]
    for raw in denied_calls:
        parsed = json.loads(raw)
        assert parsed["success"] is False
        assert parsed.get("permission_denied") is True

    # Cross-company rejection on reports & spoofed traditional company without Company.first() leak
    bridge._authenticated_session["role"] = "Administrator"
    bridge._authenticated_session["company_id"] = "fake-tenant-id-999"
    bridge._authenticated_session["company_code"] = "FAKE999"
    trad_cfg_res = json.loads(bridge.getPaperConfig("a4", "traditional"))
    assert trad_cfg_res["success"] is False
    assert "Access denied" in trad_cfg_res["error"]

    rpt_res = json.loads(bridge.getReportFiltered("COMP0001", "daily_sales", "", ""))
    assert rpt_res["success"] is False
    assert "Access denied" in rpt_res["error"]


# ===========================================================================
# Workstream E: Extended Multi-Asset Backup & Restore Lifecycle
# ===========================================================================

def test_e1_multi_asset_backup_preflight_restore_tamper_and_rollback(tmp_path):
    fast_db_path = tmp_path / "fast_billing.db"
    trad_db_path = tmp_path / "traditional_billing.db"
    data_dir = tmp_path / "data"
    local_backup_dir = tmp_path / "backups_local"
    ext_backup_dir = tmp_path / "backups_ext"
    data_dir.mkdir(parents=True)
    local_backup_dir.mkdir()
    ext_backup_dir.mkdir()

    # Initialize isolated disposable Fast & Traditional SQLite DBs
    fast_mgr = DatabaseManager(f"sqlite:///{fast_db_path}")
    with fast_mgr.get_connection() as conn:
        conn.execute("CREATE TABLE sample_fast (id TEXT PRIMARY KEY, val TEXT);")
        conn.execute("INSERT INTO sample_fast (id, val) VALUES ('k1', 'ORIGINAL_FAST');")
        conn.commit()

    trad_mgr = TraditionalDatabaseManager(f"sqlite:///{trad_db_path}")
    with sqlite3.connect(str(trad_db_path)) as conn:
        conn.execute("CREATE TABLE sample_trad (id TEXT PRIMARY KEY, val TEXT);")
        conn.execute("INSERT INTO sample_trad (id, val) VALUES ('t1', 'ORIGINAL_TRAD');")
        conn.commit()

    # Populate all 5 Fast Billing JSON configs
    for _, fname in FAST_CONFIG_FILENAMES:
        (data_dir / fname).write_text(json.dumps({"marker": f"ORIG_{fname}"}), encoding="utf-8")

    svc = BackupService(db=fast_mgr, traditional_db=trad_mgr, data_dir=data_dir)
    res = svc.perform_backup(local_dest=local_backup_dir, external_dest=ext_backup_dir)
    assert res["success"] is True
    assert res["external_status"] == "SUCCESS"
    bundle_path = Path(res["local_bundle_file"])
    ext_bundle_path = Path(res["external_bundle_file"])
    assert bundle_path.exists()
    assert ext_bundle_path.exists()

    expected_assets = {"fast_db", "traditional_db"} | {k for k, _ in FAST_CONFIG_FILENAMES}
    assert set(res["bundle_assets"]) == expected_assets

    listed = svc.list_backups(backup_dir=local_backup_dir)
    bundle_entries = [b for b in listed if b["backup_type"] == "FULL_BUNDLE"]
    assert len(bundle_entries) == 1
    assert set(bundle_entries[0]["assets"]) == expected_assets

    # Mutate every live target post-backup
    with fast_mgr.get_connection() as conn:
        conn.execute("UPDATE sample_fast SET val = 'TAMPERED_FAST' WHERE id = 'k1';")
        conn.commit()
    with sqlite3.connect(str(trad_db_path)) as conn:
        conn.execute("UPDATE sample_trad SET val = 'TAMPERED_TRAD' WHERE id = 't1';")
        conn.commit()
    for _, fname in FAST_CONFIG_FILENAMES:
        (data_dir / fname).write_text(json.dumps({"marker": "TAMPERED_JSON"}), encoding="utf-8")

    # 1. Corrupt copy of bundle -> preflight & restore must reject cleanly without mutating targets
    tampered_zip = tmp_path / "tampered_bundle.zip"
    with zipfile.ZipFile(bundle_path, "r") as zin, zipfile.ZipFile(tampered_zip, "w") as zout:
        for item in zin.infolist():
            content = zin.read(item.filename)
            if item.filename.endswith("fast_paper_configurations.json"):
                content = b'{"marker": "EVIL_TAMPERED"}'
            zout.writestr(item, content)

    bad_preflight = svc.preflight_restore(str(tampered_zip))
    assert bad_preflight["valid"] is False
    bad_restore = svc.restore_from_file(str(tampered_zip))
    assert bad_restore["success"] is False

    # 2. Simulate post-restore validation failure -> must roll back EVERY asset cleanly
    with mock.patch.object(svc, "_verify_sqlite_file", side_effect=[True, True, False]):
        # Wait: preflight validates 2 sqlite files (side_effect True, True), then post-restore fails on 1st sqlite check (False)!
        rb_res = svc.restore_from_file(str(bundle_path))
        assert rb_res["success"] is False
        assert rb_res.get("rolled_back") is True
    # Confirm live targets are still TAMPERED state from before failed restore (properly rolled back)
    assert json.loads((data_dir / "fast_paper_configurations.json").read_text())["marker"] == "TAMPERED_JSON"

    # 3. Clean full restore
    ok_preflight = svc.preflight_restore(str(bundle_path))
    assert ok_preflight["valid"] is True
    restore_res = svc.restore_from_file(str(bundle_path))
    assert restore_res["success"] is True
    assert set(restore_res["restored_assets"]) == expected_assets

    with sqlite3.connect(str(fast_db_path)) as conn:
        assert conn.execute("SELECT val FROM sample_fast WHERE id = 'k1';").fetchone()[0] == "ORIGINAL_FAST"
    with sqlite3.connect(str(trad_db_path)) as conn:
        assert conn.execute("SELECT val FROM sample_trad WHERE id = 't1';").fetchone()[0] == "ORIGINAL_TRAD"
    for _, fname in FAST_CONFIG_FILENAMES:
        assert json.loads((data_dir / fname).read_text(encoding="utf-8"))["marker"] == f"ORIG_{fname}"

    trad_mgr.close()
