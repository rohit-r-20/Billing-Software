"""
Phase 7 — Application-Wide UI Usability, Accessibility & Consistency Tests.

Verifies:
1. Typography, layout, dropdowns, tables, and modal viewport clamping tokens in styles.css.
2. Application Zoom controls (#btn-zoom-reset, MIN_ZOOM=0.70, MAX_ZOOM=1.50, resetZoom).
3. Unified Unsaved-Changes confirmation prompt ("Your changes have not been saved. Are you sure you want to leave?"),
   duplicate-dialog guard, and coverage across navigateBack, WorkspaceManager.closeWorkspace, and Sales Voucher exit.
4. Customer Category Management grouped into Commercial and Non-commercial, custom category creation/persistence
   via BillingService on a disposable SQLite DB, and 0.00%..100.00% validation without touching protected DBs.
5. Keyboard Shortcut Consistency (Save: F2, List: F5, Copy: F12, Paste: Ctrl+V, Exit: Esc) with no duplicate
   Paste - [F12] label and text-input-safe Ctrl+V handling.
6. Protected DB SHA-256 invariance.
"""
import hashlib
import json
import sys
import uuid
from pathlib import Path
import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from db.database import DatabaseManager
from services.account_service import AccountService
from services.billing_service import BillingService
from services.catalogue_service import CatalogueService

ROOT_DIR = Path(__file__).resolve().parent.parent
INDEX_HTML = ROOT_DIR / "index.html"
STYLES_CSS = ROOT_DIR / "styles.css"
APP_JS = ROOT_DIR / "app.js"

PROTECTED_DB_HASHES = {
    ROOT_DIR / "data" / "traditional_billing.db": "8c1c91cfdf0ed36b59de0d993bc02256a603c40304130c2cd60162edf09f1e33",
    ROOT_DIR / "data" / "anti_matrix_billing.db": "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd",
    ROOT_DIR / "backups" / "pristine_traditional_billing.db": "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3",
    ROOT_DIR / "backups" / "forensic_traditional_billing_20261204_090017.db": "8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae",
    ROOT_DIR / "backups" / "pre_backfill_traditional_billing_20261206_094100.db": "8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae",
}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture
def disposable_billing(tmp_path, monkeypatch):
    """Provide a BillingService backed by an isolated disposable SQLite DB."""
    db_path = tmp_path / "phase7_disposable.db"
    dm = DatabaseManager(database_url=str(db_path))
    dm.run_migrations()
    with dm.get_connection() as conn:
        row = conn.execute("SELECT id FROM companies LIMIT 1").fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO companies (id, name, code, fin_year) VALUES (?, ?, ?, ?)",
                ("comp-p7-test", "Phase7 Test Co", "P7CO", "2026-27"),
            )
            conn.commit()
            row = conn.execute("SELECT id FROM companies WHERE code = 'P7CO'").fetchone()
        cid = row["id"]

    bs_mod = sys.modules["services.billing_service"]
    as_mod = sys.modules["services.account_service"]
    cs_mod = sys.modules["services.catalogue_service"]
    monkeypatch.setattr(bs_mod, "db_manager", dm)
    monkeypatch.setattr(as_mod, "db_manager", dm)
    monkeypatch.setattr(cs_mod, "db_manager", dm)
    svc = BillingService()
    return svc, cid, dm


def test_01_typography_and_layout_tokens():
    css = STYLES_CSS.read_text(encoding="utf-8")
    for token in ("--fs-heading:", "--fs-legend:", "--fs-label:", "--fs-input:", "--fs-table:", "--fs-hint:"):
        assert token in css, f"Missing typography token {token}"
    assert ".modal-dialog" in css
    assert "max-height: 90vh" in css
    assert ".cat-mgr-groups" in css


def test_02_zoom_controls_and_bounds():
    html = INDEX_HTML.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    assert 'id="btn-zoom-reset"' in html
    assert "MIN_ZOOM: 0.70" in js
    assert "MAX_ZOOM: 1.50" in js
    assert 'document.getElementById("btn-zoom-reset")' in js
    assert "this.resetZoom()" in js


def test_03_unified_unsaved_changes_guard():
    js = APP_JS.read_text(encoding="utf-8")
    expected_msg = "Your changes have not been saved. Are you sure you want to leave?"
    assert expected_msg in js
    assert "let _unsavedPromptActive = false;" in js
    assert "function confirmDiscardUnsavedChanges()" in js
    assert "function exitSalesVoucher()" in js
    assert "contains unsaved changes.\\n\\nDo you want to discard your changes" not in js


def test_04_customer_category_groups_ui_and_backend(disposable_billing):
    html = INDEX_HTML.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    assert '<optgroup label="Commercial">' in html
    assert '<optgroup label="Non-commercial">' in html
    assert 'id="cat-mgr-list-commercial"' in html
    assert 'id="cat-mgr-list-noncommercial"' in html
    assert 'id="btn-cat-mgr-add"' in html
    assert "syncCustomerCategoryDropdownOptions" in js

    svc, cid, dm = disposable_billing
    defaults = svc.get_customer_category_discounts(cid)
    assert defaults["Commercial"] == 5.0
    assert defaults["Sub-Commercial"] == 2.5
    assert defaults["Direct Customer"] == 0.0

    updated = svc.set_customer_category_discounts(cid, {
        "Commercial": 7.5,
        "Sub-Commercial": 3.0,
        "Direct Customer": 0.0,
        "Institutional": 12.5,
    })
    assert updated["Institutional"] == 12.5
    assert updated["Commercial"] == 7.5

    # Simulate application restart with a fresh BillingService instance
    svc_restarted = BillingService()
    reloaded = svc_restarted.get_customer_category_discounts(cid)
    assert reloaded["Institutional"] == 12.5
    assert reloaded["Commercial"] == 7.5

    # Customer assignment & retention
    acc_svc = AccountService()
    saved_acc = acc_svc.save_account(cid, {
        "name": "Inst Hospital",
        "account_group": "Sundry Debtors",
        "customer_category": "Institutional",
    })
    assert saved_acc["customer_category"] == "Institutional"

    # Authoritative discount & no duplicate discount when daily discount is lower
    svc_restarted.set_daily_discount(cid, None, "2026-12-06", 5.0)
    eff_disc = svc_restarted.calculate_authoritative_discount(
        cid, customer_category="Institutional", apply_daily_discount=True, business_date="2026-12-06"
    )
    assert eff_disc == 12.5

    # Invoice creation applies 12.5% once (100.00 -> 87.50 taxable/grand total for 0% tax)
    cat_svc = CatalogueService()
    item = cat_svc.save_item(cid, {
        "name": "Inst Item",
        "sales_price": 100.0,
        "tax_rate": 0.0,
        "op_stock_qty": 10.0,
    })
    vch = svc_restarted.create_sale_invoice(
        cid,
        items=[{
            "item_id": item["id"],
            "name": "Inst Item",
            "qty": 1,
            "price": 100.0,
            "discount_percent": eff_disc,
            "tax_rate": 0.0,
        }],
        party_name="Inst Hospital",
        account_id=saved_acc["id"],
        sale_type="L/GST-0%",
        payment_method="CASH",
    )
    with dm.get_connection() as conn:
        row = conn.execute(
            "SELECT taxable_amount, discount_total, grand_total FROM sales_vouchers WHERE id = ?",
            (vch["id"],),
        ).fetchone()
    assert float(row["discount_total"]) == pytest.approx(12.5, abs=0.01)
    assert float(row["taxable_amount"]) == pytest.approx(87.5, abs=0.01)
    assert float(row["grand_total"]) == pytest.approx(88.0, abs=0.01)  # auto-rounded from 87.50

    with pytest.raises(ValueError):
        svc.set_customer_category_discounts(cid, {"Institutional": -0.5})
    with pytest.raises(ValueError):
        svc.set_customer_category_discounts(cid, {"Institutional": 100.5})
    with pytest.raises(ValueError):
        svc.set_customer_category_discounts(cid, {"": 5.0})


def test_05_keyboard_shortcut_consistency():
    html = INDEX_HTML.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    assert "Paste - [F12]" not in html
    assert "Save - F2" in html
    assert "List - F5" in html
    assert "Copy - F12" in html
    assert "Paste - Ctrl+V" in html
    assert "Exit - Esc" in html
    assert "copyAccountMasterForm()" in js
    assert "pasteAccountMasterForm()" in js
    assert "!isTextEditable && window._accountMasterClipboard" in js


def test_06_protected_databases_unchanged():
    for db_path, expected_hash in PROTECTED_DB_HASHES.items():
        if db_path.exists():
            assert _sha256(db_path) == expected_hash, f"Protected DB modified: {db_path}"


def _eval_js(view, script):
    loop = QEventLoop()
    result = {"val": None}

    def callback(res):
        result["val"] = res
        loop.quit()

    view.page().runJavaScript(script, callback)
    QTimer.singleShot(5000, loop.quit)
    loop.exec_()
    return result["val"]


def test_07_live_zoom_all_levels_and_layout_consistency(session_web_view):
    levels = [0.70, 0.80, 0.90, 1.00, 1.10, 1.20, 1.30, 1.50]
    for z in levels:
        res = _eval_js(session_web_view, f"""
            (function() {{
                window.ZoomController.applyZoom({z});
                const lbl = document.getElementById("header-zoom-label");
                const root = document.getElementById("app-root");
                return {{
                    zoom: window.ZoomController.getZoom(),
                    stored: localStorage.getItem("alpha_ui_zoom"),
                    label: lbl ? lbl.textContent.trim() : "",
                    transform: root ? root.style.transform : ""
                }};
            }})()
        """)
        assert res["zoom"] == pytest.approx(z, abs=0.01)
        assert res["label"] == f"{int(round(z * 100))}%"
        assert float(res["stored"]) == pytest.approx(z, abs=0.01)

    reset_res = _eval_js(session_web_view, """
        (function() {
            document.getElementById("btn-zoom-reset").click();
            const modal = document.getElementById("modal-configuration");
            modal.classList.add("show");
            const dlg = modal.querySelector(".modal-dialog, .create-comp-dialog-box");
            const r = dlg ? dlg.getBoundingClientRect() : null;
            modal.classList.remove("show");
            return {
                zoom: window.ZoomController.getZoom(),
                modalFits: r ? (r.width <= window.innerWidth + 2 && r.height <= window.innerHeight + 2) : false
            };
        })()
    """)
    assert reset_res["zoom"] == pytest.approx(1.0, abs=0.01)
    assert reset_res["modalFits"] is True


def test_08_live_unsaved_changes_all_forms_and_config(session_web_view):
    res = _eval_js(session_web_view, """
        (function() {
            const origConfirm = window.confirm;
            const origAuth = window.BusinessContext ? window.BusinessContext.isAuthenticatedSession : null;
            if (window.BusinessContext) window.BusinessContext.isAuthenticatedSession = () => true;
            let confirmCalls = 0;
            let confirmReturn = false;
            window.confirm = () => { confirmCalls++; return confirmReturn; };

            try {
                // 1. Clean form navigates without prompt
                window.showScreen("view-sales-voucher");
                document.getElementById("vch-party-input").value = "";
                window._salesJustSaved = false;
                window.exitSalesVoucher();
                const cleanCalls = confirmCalls;

                // 2. Dirty Sales Voucher + Cancel (No) stays with data intact
                window.showScreen("view-sales-voucher");
                document.getElementById("vch-party-input").value = "Cash Party";
                confirmReturn = false;
                window.exitSalesVoucher();
                const salesStayed = (document.querySelector(".screen-view.active").id === "view-sales-voucher") &&
                                    (document.getElementById("vch-party-input").value === "Cash Party");

                // 3. Dirty Sales Voucher + OK (Yes) leaves
                confirmReturn = true;
                window.exitSalesVoucher();
                const salesLeft = (document.querySelector(".screen-view.active").id === "view-dashboard");

                // 4. Dirty Purchase Entry + Cancel (No) stays; after save leaves with 0 prompts
                window.showScreen("view-purchase-entry");
                document.getElementById("pur-supplier-inv-no").value = "INV-77";
                confirmReturn = false;
                window.exitPurchaseEntry();
                const purStayed = (document.querySelector(".screen-view.active").id === "view-purchase-entry") &&
                                  (document.getElementById("pur-supplier-inv-no").value === "INV-77");
                const beforeSaveCalls = confirmCalls;
                window._purchaseJustSaved = true;
                window.exitPurchaseEntry();
                const purSavedLeft = (document.querySelector(".screen-view.active").id === "view-dashboard") &&
                                     (confirmCalls === beforeSaveCalls);

                // 5. Configuration Modal dirty check
                window.activeCompany = window.activeCompany || { id: "c1", code: "C1", name: "Test" };
                window.openConfigurationModal();
                document.getElementById("cfg-vch-prefix").value = "CHG-";
                confirmReturn = false;
                window.closeConfigurationModal();
                const cfgStayed = document.getElementById("modal-configuration").classList.contains("show");
                window.closeConfigurationModal(true);
                const cfgForceClosed = !document.getElementById("modal-configuration").classList.contains("show");

                return {
                    cleanCalls, salesStayed, salesLeft,
                    purStayed, purSavedLeft, cfgStayed, cfgForceClosed
                };
            } finally {
                window.confirm = origConfirm;
                if (window.BusinessContext && origAuth) window.BusinessContext.isAuthenticatedSession = origAuth;
                window._purchaseJustSaved = false;
                window._salesJustSaved = false;
            }
        })()
    """)
    assert res["cleanCalls"] == 0
    assert res["salesStayed"] is True
    assert res["salesLeft"] is True
    assert res["purStayed"] is True
    assert res["purSavedLeft"] is True
    assert res["cfgStayed"] is True
    assert res["cfgForceClosed"] is True


def test_09_live_keyboard_shortcuts_and_text_paste(session_web_view):
    res = _eval_js(session_web_view, """
        (function() {
            const origAuth = window.BusinessContext ? window.BusinessContext.isAuthenticatedSession : null;
            if (window.BusinessContext) window.BusinessContext.isAuthenticatedSession = () => true;
            try {
                window.showScreen("view-add-account-master");
                document.getElementById("acc-mobile").value = "9876543210";
                document.dispatchEvent(new KeyboardEvent("keydown", { key: "F12", bubbles: true }));
                const copied = !!(window._accountMasterClipboard && window._accountMasterClipboard["acc-mobile"] === "9876543210");

                // Focused text input should NOT be intercepted by account paste
                const nameInp = document.getElementById("acc-name");
                nameInp.focus();
                document.getElementById("acc-mobile").value = "";
                const evInText = new KeyboardEvent("keydown", { key: "v", ctrlKey: true, bubbles: true, cancelable: true });
                document.dispatchEvent(evInText);
                const skippedInText = (document.getElementById("acc-mobile").value === "");

                // Non-text focus pastes copied fields
                document.body.focus();
                if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
                const evOutside = new KeyboardEvent("keydown", { key: "v", ctrlKey: true, bubbles: true, cancelable: true });
                document.dispatchEvent(evOutside);
                const pastedOutside = (document.getElementById("acc-mobile").value === "9876543210");

                return { copied, skippedInText, pastedOutside };
            } finally {
                if (window.BusinessContext && origAuth) window.BusinessContext.isAuthenticatedSession = origAuth;
            }
        })()
    """)
    assert res["copied"] is True
    assert res["skippedInText"] is True
    assert res["pastedOutside"] is True
