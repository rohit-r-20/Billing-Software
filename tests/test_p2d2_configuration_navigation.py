"""
Automated validation suite for Phase 2D.2:
Configuration Navigation Consolidation.

Validates:
1. btn-nav-config routes to view-configuration in standalone full-page mode.
2. btn-nav-customer-categories routes to view-configuration in standalone full-page mode.
3. btn-header-settings routes to view-configuration in standalone full-page mode.
4. sub-admin-configuration in sidebar routes to view-configuration in standalone full-page mode.
5. Legacy modal-configuration DOM element is preserved intact and functional without global openModal interception.
6. Standalone workspace lifecycle: tab creation, switching between tabs, back navigation, and dashboard restoration.
7. Configuration module functionality: category switching between paper, bill-layout, voucher-numbering, gst-tax, inventory.
8. Fast Billing isolation is completely preserved.
"""
import sys
import json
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


def authenticate_and_dashboard(view):
    eval_js(view, """
        (() => {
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
        })();
    """)
    wait_ms(200)


def test_01_btn_nav_config_routes_to_standalone_view_configuration(session_web_view):
    """Verify btn-nav-config in navMappings activates view-configuration in standalone full-page mode."""
    view = session_web_view
    authenticate_and_dashboard(view)

    # Trigger action for btn-nav-config by calling showScreen via mapped action or element
    eval_js(view, """
        (() => {
            let btn = document.getElementById('btn-nav-config');
            if (!btn) {
                btn = document.createElement('button');
                btn.id = 'btn-nav-config';
                document.body.appendChild(btn);
                if (typeof setupSidebarAndDashboardNav === 'function') setupSidebarAndDashboardNav();
            }
            btn.click();
        })();
    """)
    wait_ms(300)

    res = eval_js(view, """
        (() => {
            const screen = document.getElementById('view-configuration');
            const shell = document.querySelector('.alpha-app-shell');
            const sidebar = document.getElementById('alpha-sidebar');
            const header = document.getElementById('alpha-top-header');
            const navbar = document.getElementById('standalone-page-navbar');
            const cat = document.getElementById('standalone-nav-module')?.innerText;
            const title = document.getElementById('standalone-nav-title')?.innerText;
            const activeWs = window.WorkspaceManager ? window.WorkspaceManager.getActiveWorkspace() : null;

            return {
                screen_active: screen && screen.classList.contains('active'),
                in_standalone: shell && shell.classList.contains('in-standalone-page'),
                sidebar_hidden: sidebar && (sidebar.style.display === 'none' || window.getComputedStyle(sidebar).display === 'none'),
                header_hidden: header && (header.style.display === 'none' || window.getComputedStyle(header).display === 'none'),
                navbar_visible: navbar && (navbar.style.display === 'flex' || window.getComputedStyle(navbar).display === 'flex'),
                nav_category: cat,
                nav_title: title,
                workspace_id: activeWs ? activeWs.id : null,
                workspace_view: activeWs ? activeWs.viewId : null,
                workspace_title: activeWs ? activeWs.title : null
            };
        })()
    """)

    assert res["screen_active"], "view-configuration must be the active screen"
    assert res["in_standalone"], "alpha-app-shell must have 'in-standalone-page' class"
    assert res["sidebar_hidden"], "alpha-sidebar must be hidden in standalone configuration workspace"
    assert res["header_hidden"], "alpha-top-header must be hidden in standalone configuration workspace"
    assert res["navbar_visible"], "standalone-page-navbar must be visible"
    assert res["nav_category"].upper() == "CONFIGURATION", f"Expected category 'Configuration', got: {res['nav_category']}"
    assert res["nav_title"] in ["Configuration", "Paper & Hardware Configuration"], f"Unexpected title: {res['nav_title']}"
    assert res["workspace_view"] == "view-configuration"
    assert res["workspace_title"] == "Configuration"


def test_02_btn_nav_customer_categories_routes_to_standalone_view_configuration(session_web_view):
    """Verify btn-nav-customer-categories in navMappings activates view-configuration in standalone mode."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, """
        (() => {
            let btn = document.getElementById('btn-nav-customer-categories');
            if (!btn) {
                btn = document.createElement('button');
                btn.id = 'btn-nav-customer-categories';
                document.body.appendChild(btn);
                if (typeof setupSidebarAndDashboardNav === 'function') setupSidebarAndDashboardNav();
            }
            btn.click();
        })();
    """)
    wait_ms(300)

    res = eval_js(view, """
        (() => {
            const screen = document.getElementById('view-configuration');
            const shell = document.querySelector('.alpha-app-shell');
            const activeWs = window.WorkspaceManager ? window.WorkspaceManager.getActiveWorkspace() : null;
            return {
                screen_active: screen && screen.classList.contains('active'),
                in_standalone: shell && shell.classList.contains('in-standalone-page'),
                workspace_view: activeWs ? activeWs.viewId : null
            };
        })()
    """)

    assert res["screen_active"], "view-configuration must be active"
    assert res["in_standalone"], "Must be in standalone page mode"
    assert res["workspace_view"] == "view-configuration"


def test_03_btn_header_settings_routes_to_standalone_view_configuration(session_web_view):
    """Verify btn-header-settings in top header activates view-configuration in standalone mode."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, """
        (() => {
            const btn = document.getElementById('btn-header-settings');
            if (btn) btn.click();
        })();
    """)
    wait_ms(300)

    res = eval_js(view, """
        (() => {
            const screen = document.getElementById('view-configuration');
            const shell = document.querySelector('.alpha-app-shell');
            const activeWs = window.WorkspaceManager ? window.WorkspaceManager.getActiveWorkspace() : null;
            return {
                screen_active: screen && screen.classList.contains('active'),
                in_standalone: shell && shell.classList.contains('in-standalone-page'),
                workspace_view: activeWs ? activeWs.viewId : null
            };
        })()
    """)

    assert res["screen_active"], "view-configuration must be active when btn-header-settings is clicked"
    assert res["in_standalone"], "Must be in standalone page mode"
    assert res["workspace_view"] == "view-configuration"


def test_04_sidebar_sub_admin_configuration_routes_to_standalone_view_configuration(session_web_view):
    """Verify clicking Configuration in sidebar routes to view-configuration in standalone mode."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, """
        (() => {
            const btn = document.querySelector('[data-sub-id="sub-admin-configuration"]');
            if (btn) {
                btn.click();
            } else if (window.SidebarNav) {
                window.SidebarNav.executeAction({
                    id: 'sub-admin-configuration',
                    label: 'Configuration',
                    icon: 'settings',
                    action: 'open-view',
                    targetView: 'view-configuration'
                });
            }
        })();
    """)
    wait_ms(300)

    res = eval_js(view, """
        (() => {
            const screen = document.getElementById('view-configuration');
            const shell = document.querySelector('.alpha-app-shell');
            const activeWs = window.WorkspaceManager ? window.WorkspaceManager.getActiveWorkspace() : null;
            return {
                screen_active: screen && screen.classList.contains('active'),
                in_standalone: shell && shell.classList.contains('in-standalone-page'),
                workspace_view: activeWs ? activeWs.viewId : null
            };
        })()
    """)

    assert res["screen_active"], "view-configuration must be active from sidebar"
    assert res["in_standalone"], "Must be in standalone mode"
    assert res["workspace_view"] == "view-configuration"


def test_04b_btn_user_settings_in_user_menu_routes_to_configuration(session_web_view):
    """Verify clicking btn-user-settings from user profile dropdown routes to view-configuration and closes dropdown."""
    view = session_web_view
    authenticate_and_dashboard(view)

    # 1. Click user button to open dropdown
    eval_js(view, """
        (() => {
            const userBtn = document.getElementById('btn-header-user');
            if (userBtn) userBtn.click();
        })();
    """)
    wait_ms(200)

    dropdown_open = eval_js(view, """
        (() => {
            const dropdown = document.getElementById('dropdown-header-user');
            const btn = document.getElementById('btn-user-settings');
            return {
                dropdown_active: dropdown && (dropdown.classList.contains('active') || dropdown.style.display === 'block'),
                btn_exists: !!btn
            };
        })()
    """)
    assert dropdown_open["btn_exists"], "btn-user-settings must exist in the user profile dropdown"

    # 2. Click Settings & Preferences button inside user menu
    eval_js(view, """
        (() => {
            const btn = document.getElementById('btn-user-settings');
            if (btn) btn.click();
        })();
    """)
    wait_ms(300)

    res = eval_js(view, """
        (() => {
            const screen = document.getElementById('view-configuration');
            const shell = document.querySelector('.alpha-app-shell');
            const sidebar = document.getElementById('alpha-sidebar');
            const header = document.getElementById('alpha-top-header');
            const navbar = document.getElementById('standalone-page-navbar');
            const dropdown = document.getElementById('dropdown-header-user');
            const cat = document.getElementById('standalone-nav-module')?.innerText;
            const title = document.getElementById('standalone-nav-title')?.innerText;
            const activeWs = window.WorkspaceManager ? window.WorkspaceManager.getActiveWorkspace() : null;

            return {
                screen_active: screen && screen.classList.contains('active'),
                in_standalone: shell && shell.classList.contains('in-standalone-page'),
                sidebar_hidden: sidebar && (sidebar.style.display === 'none' || window.getComputedStyle(sidebar).display === 'none'),
                header_hidden: header && (header.style.display === 'none' || window.getComputedStyle(header).display === 'none'),
                navbar_visible: navbar && (navbar.style.display === 'flex' || window.getComputedStyle(navbar).display === 'flex'),
                dropdown_closed: dropdown && !dropdown.classList.contains('active') && dropdown.style.display !== 'block',
                nav_category: cat,
                nav_title: title,
                workspace_view: activeWs ? activeWs.viewId : null,
                workspace_title: activeWs ? activeWs.title : null
            };
        })()
    """)

    assert res["dropdown_closed"], "User profile dropdown must close after selecting Settings & Preferences"
    assert res["screen_active"], "view-configuration must be active after clicking btn-user-settings"
    assert res["in_standalone"], "Must be in standalone workspace mode"
    assert res["sidebar_hidden"], "Sidebar must be hidden in standalone workspace"
    assert res["header_hidden"], "Header must be hidden in standalone workspace"
    assert res["navbar_visible"], "Standalone navbar must be visible"
    assert res["nav_category"].upper() == "CONFIGURATION", f"Expected category CONFIGURATION, got: {res['nav_category']}"
    assert res["workspace_view"] == "view-configuration"
    assert res["workspace_title"] == "Configuration"


def test_05_legacy_modal_configuration_preserved_and_intact(session_web_view):
    """Verify legacy modal-configuration DOM element is preserved intact with form and input controls."""
    view = session_web_view

    res = eval_js(view, """
        (() => {
            const modal = document.getElementById('modal-configuration');
            const form = document.getElementById('form-configuration');
            const vchStart = document.getElementById('cfg-vch-start');
            const vchDigits = document.getElementById('cfg-vch-digits');
            const vchPrefix = document.getElementById('cfg-vch-prefix');
            const defaultTax = document.getElementById('cfg-default-tax');
            const autoRound = document.getElementById('cfg-auto-round');

            return {
                modal_exists: !!modal,
                form_exists: !!form,
                vch_start_exists: !!vchStart,
                vch_digits_exists: !!vchDigits,
                vch_prefix_exists: !!vchPrefix,
                default_tax_exists: !!defaultTax,
                auto_round_exists: !!autoRound
            };
        })()
    """)

    assert res["modal_exists"], "Legacy #modal-configuration must exist in DOM"
    assert res["form_exists"], "#form-configuration must exist"
    assert res["vch_start_exists"], "#cfg-vch-start must exist"
    assert res["vch_digits_exists"], "#cfg-vch-digits must exist"
    assert res["vch_prefix_exists"], "#cfg-vch-prefix must exist"
    assert res["default_tax_exists"], "#cfg-default-tax must exist"
    assert res["auto_round_exists"], "#cfg-auto-round must exist"


def test_05b_legacy_fallback_open_modal_config_resolution(session_web_view):
    """Verify that openModal('modal-config') resolves properly and does not reference a nonexistent modal."""
    view = session_web_view
    authenticate_and_dashboard(view)

    # 1. Normal call with showScreen available routes to view-configuration
    eval_js(view, """
        (() => {
            openModal('modal-config');
        })();
    """)
    wait_ms(250)

    res_route = eval_js(view, """
        (() => {
            const screen = document.getElementById('view-configuration');
            const shell = document.querySelector('.alpha-app-shell');
            return {
                screen_active: screen && screen.classList.contains('active'),
                in_standalone: shell && shell.classList.contains('in-standalone-page')
            };
        })()
    """)
    assert res_route["screen_active"], "openModal('modal-config') must route to view-configuration"

    # Return to dashboard
    eval_js(view, "showScreen('view-dashboard');")
    wait_ms(200)

    # 2. Edge-case test: If showScreen is absent, openModal('modal-config') falls back to actual DOM element 'modal-configuration'
    res_fallback = eval_js(view, """
        (() => {
            const origShowScreen = window.showScreen;
            window.showScreen = null;
            try {
                openModal('modal-config');
                const modal = document.getElementById('modal-configuration');
                const isOpen = modal && (modal.classList.contains('show') || modal.style.display === 'flex');
                closeModal('modal-config');
                const isClosed = modal && !modal.classList.contains('show') && modal.style.display === 'none';
                return {
                    fallback_opened: isOpen,
                    fallback_closed: isClosed
                };
            } finally {
                window.showScreen = origShowScreen;
            }
        })()
    """)
    assert res_fallback["fallback_opened"], "openModal('modal-config') must resolve to modal-configuration when showScreen is unavailable"
    assert res_fallback["fallback_closed"], "closeModal('modal-config') must resolve to modal-configuration when closing"


def test_06_configuration_back_navigation_and_workspace_lifecycle(session_web_view):
    """Verify opening multiple workspaces, switching tabs, and navigating back returns safely."""
    view = session_web_view
    authenticate_and_dashboard(view)

    # 1. Open Sales Voucher
    eval_js(view, "showScreen('view-sales-voucher');")
    wait_ms(250)

    # 2. Open Configuration Workspace
    eval_js(view, "showScreen('view-configuration');")
    wait_ms(250)

    # Verify both workspaces exist in WorkspaceManager
    res = eval_js(view, """
        (() => {
            const wm = window.WorkspaceManager;
            const workspaces = wm ? wm.getWorkspaces() : [];
            const activeWs = wm ? wm.getActiveWorkspace() : null;
            return {
                ws_count: workspaces.length,
                ws_views: workspaces.map(w => w.viewId),
                active_view: activeWs ? activeWs.viewId : null
            };
        })()
    """)

    assert "view-sales-voucher" in res["ws_views"], "Sales Voucher workspace must be tracked"
    assert "view-configuration" in res["ws_views"], "Configuration workspace must be tracked"
    assert res["active_view"] == "view-configuration", "Configuration must be active"

    # 3. Test Back navigation via #btn-standalone-back
    eval_js(view, """
        (() => {
            const btnBack = document.getElementById('btn-standalone-back');
            if (btnBack) btnBack.click();
            else if (typeof navigateBack === 'function') navigateBack();
        })();
    """)
    wait_ms(300)

    res_back = eval_js(view, """
        (() => {
            const wm = window.WorkspaceManager;
            const activeWs = wm ? wm.getActiveWorkspace() : null;
            return {
                active_screen: currentScreen,
                active_ws_view: activeWs ? activeWs.viewId : null
            };
        })()
    """)

    assert res_back["active_screen"] in ["view-sales-voucher", "view-dashboard"]

    # 4. Return to dashboard
    eval_js(view, "showScreen('view-dashboard');")
    wait_ms(200)

    res_dash = eval_js(view, """
        (() => {
            const shell = document.querySelector('.alpha-app-shell');
            const sidebar = document.getElementById('alpha-sidebar');
            const header = document.getElementById('alpha-top-header');
            const navbar = document.getElementById('standalone-page-navbar');
            return {
                in_standalone: shell && shell.classList.contains('in-standalone-page'),
                sidebar_visible: sidebar && sidebar.style.display !== 'none',
                header_visible: header && header.style.display !== 'none',
                navbar_hidden: navbar && (navbar.style.display === 'none' || window.getComputedStyle(navbar).display === 'none')
            };
        })()
    """)

    assert not res_dash["in_standalone"], "Standalone mode must be removed on Dashboard return"
    assert res_dash["sidebar_visible"], "Sidebar must be restored"
    assert res_dash["header_visible"], "Header must be restored"
    assert res_dash["navbar_hidden"], "Standalone navbar must be hidden"


def test_07_configuration_category_navigation(session_web_view):
    """Verify switching configuration categories updates panes inside view-configuration."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "showScreen('view-configuration');")
    wait_ms(300)

    # Test Paper Category Pane
    res_paper = eval_js(view, """
        (() => {
            const catPaper = document.getElementById('cfg-cat-paper');
            if (catPaper) catPaper.click();
            const pane = document.getElementById('pane-paper-config');
            return {
                pane_display: pane ? pane.style.display : null
            };
        })()
    """)
    assert res_paper["pane_display"] in ["flex", "block", ""], "Paper pane should be active"

    # Test Bill Layout Category Pane
    res_layout = eval_js(view, """
        (() => {
            const catLayout = document.getElementById('cfg-cat-bill-layout');
            if (catLayout) catLayout.click();
            const pane = document.getElementById('pane-bill-layout-config');
            return {
                pane_display: pane ? pane.style.display : null
            };
        })()
    """)
    assert res_layout["pane_display"] in ["flex", "block"], "Bill layout pane should be active"

    # Test Voucher Numbering Category Pane
    res_vch = eval_js(view, """
        (() => {
            const catVch = document.getElementById('cfg-cat-voucher-numbering');
            if (catVch) catVch.click();
            const pane = document.getElementById('pane-voucher-numbering-config');
            return {
                pane_display: pane ? pane.style.display : null
            };
        })()
    """)
    assert res_vch["pane_display"] in ["flex", "block"], "Voucher numbering pane should be active"

    # Test GST Tax Category Pane
    res_gst = eval_js(view, """
        (() => {
            const catGst = document.getElementById('cfg-cat-gst-tax');
            if (catGst) catGst.click();
            const pane = document.getElementById('pane-gst-tax-config');
            return {
                pane_display: pane ? pane.style.display : null
            };
        })()
    """)
    assert res_gst["pane_display"] in ["flex", "block"], "GST tax pane should be active"

    # Test Inventory Category Pane
    res_inv = eval_js(view, """
        (() => {
            const catInv = document.getElementById('cfg-cat-inventory');
            if (catInv) catInv.click();
            const pane = document.getElementById('pane-inventory-config');
            return {
                pane_display: pane ? pane.style.display : null
            };
        })()
    """)
    assert res_inv["pane_display"] in ["flex", "block"], "Inventory pane should be active"


def test_08_fast_billing_isolation(session_web_view):
    """Verify Fast Billing POS mode remains strictly isolated and unaffected."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "showScreen('view-fast-billing');")
    wait_ms(250)

    res = eval_js(view, """
        (() => {
            const screen = document.getElementById('view-fast-billing');
            const shell = document.querySelector('.alpha-app-shell');
            const sidebar = document.getElementById('alpha-sidebar');
            const header = document.getElementById('alpha-top-header');
            const navbar = document.getElementById('standalone-page-navbar');
            return {
                screen_active: screen && screen.classList.contains('active'),
                mode: activeBillingMode,
                in_standalone: shell && shell.classList.contains('in-standalone-page'),
                navbar_hidden: navbar && (navbar.style.display === 'none' || window.getComputedStyle(navbar).display === 'none')
            };
        })()
    """)

    assert res["screen_active"], "Fast Billing POS screen must be active"
    assert res["mode"] == "fast_billing", "activeBillingMode must be fast_billing"
    assert not res["in_standalone"], "Fast Billing POS must not be in standalone mode"
    assert res["navbar_hidden"], "Standalone navbar must not be visible in Fast Billing POS"
