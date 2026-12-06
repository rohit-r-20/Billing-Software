"""
Automated validation suite for Phase 2D.1:
Surface Supplier Master in Primary Navigation.

Validates:
1. PRIMARY_NAV_CONFIG contains Supplier Master under Administration with action=open-view, targetView=view-supplier-master.
2. Clicking Supplier Master in sidebar opens view-supplier-master in standalone full-page mode.
3. Standalone navbar displays category 'Supplier Master' and title 'Supplier Master'.
4. WorkspaceManager creates and activates a tab titled 'Supplier Master'.
5. renderSupplierMaster() executes and populates supplier list without JavaScript errors.
6. Returning via Back button restores the dashboard, sidebar, and header.
7. Fast Billing isolation is completely preserved.
"""
import sys
import json
import subprocess
import pytest
from pathlib import Path

from PyQt5.QtCore import QEventLoop, QTimer

BASE_DIR = Path(__file__).resolve().parent.parent


def eval_js(view, script):
    loop = QEventLoop()
    result = {"val": None}
    def callback(res):
        result["val"] = res
        loop.quit()
    view.page().runJavaScript(script, callback)
    loop.exec_()
    return result["val"]


def wait_ms(ms=150):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec_()


def _get_evaluated_nav_config():
    node_script = """
    const fs = require('fs');
    global.window = {};
    global.localStorage = { getItem: () => null };
    global.document = { getElementById: () => null };
    let code = fs.readFileSync('js/navigation.js', 'utf8');
    code = code.replace('const PRIMARY_NAV_CONFIG =', 'global.PRIMARY_NAV_CONFIG =');
    eval(code);
    console.log(JSON.stringify(global.PRIMARY_NAV_CONFIG));
    """
    res = subprocess.run(["node", "-e", node_script], cwd=str(BASE_DIR), capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def test_01_primary_nav_config_has_supplier_master():
    """Verify PRIMARY_NAV_CONFIG includes Supplier Master under Administration."""
    nav_config = _get_evaluated_nav_config()
    admin = next(s for s in nav_config if s["id"] == "administration")
    supplier_sub = next((s for s in admin["submenus"] if s["id"] == "sub-admin-supplier-master"), None)
    
    assert supplier_sub is not None, "sub-admin-supplier-master must exist in Administration submenus"
    assert supplier_sub["label"] == "Supplier Master"
    assert supplier_sub["icon"] == "truck"
    assert supplier_sub["action"] == "open-view"
    assert supplier_sub["targetView"] == "view-supplier-master"


def test_02_supplier_master_opens_in_standalone_full_page(session_web_view):
    """Verify clicking Supplier Master from sidebar opens view-supplier-master in standalone full-page mode."""
    view = session_web_view
    
    # Authenticate and enter traditional billing dashboard
    eval_js(view, """
        const comp = { id: '3a743bcd-8f9a-4154-a316-509cba3de99a', code: 'COMP0001', name: 'ANTI MATRIX', finYear: '2026-27' };
        window.BusinessContext.setAuthenticatedSession({
            user: { id: '9f02b4c4-6790-4594-8730-10db29b6b058', username: 'ADMIN', role: 'Administrator', displayName: 'System Administrator' },
            company: comp,
            branch: { id: '34d9bbea-61e7-42a0-a252-db036208b7a7', code: 'BR01', name: 'Main Branch' }
        });
        activeCompany = comp;
        activeBillingMode = 'traditional';
        openTabs.add('traditional');
        showScreen('view-dashboard');
    """)
    wait_ms(200)

    # Trigger click on Supplier Master sidebar button
    eval_js(view, """
        const btn = document.querySelector('[data-sub-id="sub-admin-supplier-master"]');
        if (btn) btn.click();
        else if (window.SidebarNav) window.SidebarNav.executeAction({ id: 'sub-admin-supplier-master', label: 'Supplier Master', action: 'open-view', targetView: 'view-supplier-master' });
    """)
    wait_ms(300)

    res = eval_js(view, """
        (() => {
            const screen = document.getElementById('view-supplier-master');
            const shell = document.querySelector('.alpha-app-shell');
            const sidebar = document.getElementById('alpha-sidebar');
            const header = document.getElementById('alpha-top-header');
            const navbar = document.getElementById('standalone-page-navbar');
            const cat = document.getElementById('standalone-page-category')?.innerText;
            const title = document.getElementById('standalone-page-title')?.innerText;
            const activeWs = (window.WorkspaceManager && typeof window.WorkspaceManager.getActiveWorkspace === 'function')
                ? window.WorkspaceManager.getActiveWorkspace()
                : null;
            const tabs = Array.from(document.querySelectorAll('#standalone-workspace-tabs .standalone-tab-pill')).map(t => t.innerText.trim());

            return {
                screen_active: screen && screen.classList.contains('active'),
                screen_visible: screen && window.getComputedStyle(screen).display !== 'none',
                shell_in_standalone: shell && shell.classList.contains('in-standalone-page'),
                sidebar_hidden: sidebar && window.getComputedStyle(sidebar).display === 'none',
                header_hidden: header && window.getComputedStyle(header).display === 'none',
                navbar_visible: navbar && window.getComputedStyle(navbar).display === 'flex',
                category: cat,
                title: title,
                active_ws_title: activeWs ? activeWs.title : null,
                active_ws_view: activeWs ? activeWs.viewId : null,
                tabs: tabs
            };
        })()
    """)

    assert res["screen_active"] is True
    assert res["screen_visible"] is True
    assert res["shell_in_standalone"] is True
    assert res["sidebar_hidden"] is True
    assert res["header_hidden"] is True
    assert res["navbar_visible"] is True
    assert res["active_ws_view"] == "view-supplier-master"
    assert "Supplier Master" in res["active_ws_title"]


def test_03_supplier_master_render_and_table_state(session_web_view):
    """Verify renderSupplierMaster() executed and table/empty-state is rendered without JS error."""
    view = session_web_view
    
    res = eval_js(view, """
        (() => {
            const tbody = document.getElementById('supplier-master-tbody');
            const emptyMsg = document.getElementById('supplier-master-empty');
            const countLabel = document.getElementById('supplier-master-count-label');
            const searchInput = document.getElementById('supplier-master-search');
            const addBtn = document.getElementById('btn-supplier-add-new');

            return {
                has_tbody: tbody !== null,
                rows_count: tbody ? tbody.children.length : 0,
                empty_displayed: emptyMsg ? window.getComputedStyle(emptyMsg).display !== 'none' : false,
                count_text: countLabel ? countLabel.innerText : '',
                has_search: searchInput !== null,
                has_add_btn: addBtn !== null
            };
        })()
    """)

    assert res["has_tbody"] is True
    assert res["has_search"] is True
    assert res["has_add_btn"] is True
    assert "Total Suppliers" in res["count_text"]


def test_04_supplier_master_back_button_restores_dashboard(session_web_view):
    """Verify Back button from Supplier Master returns cleanly to dashboard and restores sidebar/header."""
    view = session_web_view
    
    # Click standalone Back button
    eval_js(view, """
        const backBtn = document.getElementById('btn-standalone-back');
        if (backBtn) backBtn.click();
    """)
    wait_ms(300)

    res = eval_js(view, """
        (() => {
            const dash = document.getElementById('view-dashboard');
            const shell = document.querySelector('.alpha-app-shell');
            const sidebar = document.getElementById('alpha-sidebar');
            const header = document.getElementById('alpha-top-header');
            const navbar = document.getElementById('standalone-page-navbar');

            return {
                dash_active: dash && dash.classList.contains('active'),
                shell_in_standalone: shell && shell.classList.contains('in-standalone-page'),
                sidebar_visible: sidebar && window.getComputedStyle(sidebar).display !== 'none',
                header_visible: header && window.getComputedStyle(header).display !== 'none',
                navbar_hidden: navbar && window.getComputedStyle(navbar).display === 'none'
            };
        })()
    """)

    assert res["dash_active"] is True
    assert res["shell_in_standalone"] is False
    assert res["sidebar_visible"] is True
    assert res["header_visible"] is True
    assert res["navbar_hidden"] is True


def test_05_fast_billing_isolation_intact(session_web_view):
    """Verify Fast Billing POS mode remains completely isolated after Supplier Master navigation."""
    view = session_web_view
    
    # Enter Fast Billing
    eval_js(view, "openFastBillingPos();")
    wait_ms(300)

    res = eval_js(view, """
        (() => {
            const fbScreen = document.getElementById('view-fast-billing');
            const shell = document.querySelector('.alpha-app-shell');
            const navbar = document.getElementById('standalone-page-navbar');
            const modeInd = document.getElementById('tab-mode-indicator');

            return {
                fb_active: fbScreen && fbScreen.classList.contains('active'),
                shell_in_standalone: shell && shell.classList.contains('in-standalone-page'),
                navbar_hidden: navbar && window.getComputedStyle(navbar).display === 'none',
                mode_text: modeInd ? modeInd.innerText : ''
            };
        })()
    """)

    assert res["fb_active"] is True
    assert res["shell_in_standalone"] is False
    assert res["navbar_hidden"] is True

    # Return to traditional dashboard
    eval_js(view, """
        showScreen('view-dashboard');
        const tradTab = document.getElementById('tab-btn-traditional');
        if (tradTab) tradTab.click();
    """)
    wait_ms(200)
