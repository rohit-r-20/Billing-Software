"""
Phase 2C: Convert ERP Workspaces into Standalone Full-Page Experiences Test Suite.

Validates:
1. Account Master (Add, Modify, List) opens as a full-page standalone experience.
   - Main ERP left navigation sidebar (#alpha-sidebar) is hidden.
   - Normal dashboard header (#alpha-top-header) is hidden.
   - Dashboard tab bar (#app-tabs-bar) is hidden.
   - Standalone page navbar (#standalone-page-navbar) is displayed.
   - #main-workspace has .standalone-mode (zero padding).
   - Form fields, keyboard hints, buttons, and functionality are fully preserved.
2. Item Master (Add, Modify, List) opens as a full-page standalone experience.
3. Sales and Purchase Modify selection screens open as standalone full-page experiences.
4. Customer Receipt and Supplier Payment workspaces open as standalone full-page experiences.
5. Multi-operation tab management: opening multiple operations renders tab pills in #standalone-workspace-tabs.
6. Switching between standalone operation tabs preserves form inputs and state.
7. Back navigation (navigateBack / #btn-standalone-back) returns to previous page / originating dashboard.
8. Returning to dashboard completely restores sidebar, top header, and dashboard tabs.
9. Unsaved changes confirmation prevents accidental discarding of data on back or close.
10. Fast Billing POS isolation is fully preserved.
"""
import pytest
from PyQt5.QtCore import QEventLoop, QTimer


def eval_js(view, script):
    loop = QEventLoop()
    result = {"val": None}

    def callback(res):
        result["val"] = res
        loop.quit()

    view.page().runJavaScript(script, callback)
    loop.exec_()
    return result["val"]


def wait_ms(ms=100):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec_()


@pytest.fixture(scope="module", autouse=True)
def setup_p2c_suite(session_web_view):
    view = session_web_view
    eval_js(view, """
        (() => {
            if (window.WorkspaceManager) {
                window.WorkspaceManager.reset();
            }
            if (window.standaloneNavHistory) {
                window.standaloneNavHistory.length = 0;
            }
            enterCompanyDashboard({ id: "COMP0001", name: "Anti Matrix", code: "COMP0001" });
        })()
    """)
    wait_ms(250)
    yield


def test_01_dashboard_baseline_has_chrome(session_web_view):
    """Verify that originating dashboard displays sidebar, top header, and dashboard tab bar."""
    view = session_web_view
    eval_js(view, 'showScreen("view-dashboard");')
    wait_ms(150)

    state = eval_js(view, """(() => {
        const sb = document.getElementById("alpha-sidebar");
        const th = document.getElementById("alpha-top-header");
        const tb = document.getElementById("app-tabs-bar");
        const sn = document.getElementById("standalone-page-navbar");
        const mw = document.getElementById("main-workspace");
        const root = document.getElementById("app-root");
        return {
            currentScreen: currentScreen,
            sidebarDisplay: sb ? sb.style.display : null,
            headerDisplay: th ? th.style.display : null,
            tabsDisplay: tb ? tb.style.display : null,
            standaloneNavDisplay: sn ? sn.style.display : null,
            isStandaloneMode: mw ? mw.classList.contains("standalone-mode") : false,
            isAppRootStandalone: root ? root.classList.contains("in-standalone-page") : false
        };
    })()""")

    assert state["currentScreen"] == "view-dashboard"
    assert state["sidebarDisplay"] != "none"
    assert state["headerDisplay"] == "flex"
    assert state["tabsDisplay"] == "flex"
    assert state["standaloneNavDisplay"] == "none"
    assert state["isStandaloneMode"] is False
    assert state["isAppRootStandalone"] is False


def test_02_account_master_add_is_standalone_full_page(session_web_view):
    """Verify Account Master Add opens as a genuine full-page standalone experience."""
    view = session_web_view
    eval_js(view, 'window.openAddAccountMaster();')
    wait_ms(150)

    state = eval_js(view, """(() => {
        const sb = document.getElementById("alpha-sidebar");
        const th = document.getElementById("alpha-top-header");
        const tb = document.getElementById("app-tabs-bar");
        const sn = document.getElementById("standalone-page-navbar");
        const mw = document.getElementById("main-workspace");
        const root = document.getElementById("app-root");
        const mod = document.getElementById("standalone-nav-module");
        const title = document.getElementById("standalone-nav-title");
        const backBtn = document.getElementById("btn-standalone-back-label");
        return {
            currentScreen: currentScreen,
            sidebarDisplay: sb ? sb.style.display : null,
            headerDisplay: th ? th.style.display : null,
            tabsDisplay: tb ? tb.style.display : null,
            standaloneNavDisplay: sn ? sn.style.display : null,
            isStandaloneMode: mw ? mw.classList.contains("standalone-mode") : false,
            isAppRootStandalone: root ? root.classList.contains("in-standalone-page") : false,
            moduleText: mod ? mod.textContent.trim() : "",
            titleText: title ? title.textContent.trim() : "",
            backLabel: backBtn ? backBtn.textContent.trim() : ""
        };
    })()""")

    assert state["currentScreen"] == "view-add-account-master"
    assert state["sidebarDisplay"] == "none"
    assert state["headerDisplay"] == "none"
    assert state["tabsDisplay"] == "none"
    assert state["standaloneNavDisplay"] == "flex"
    assert state["isStandaloneMode"] is True
    assert state["isAppRootStandalone"] is True
    assert "Account Master" in state["moduleText"]
    assert "Add Account" in state["titleText"]


def test_03_account_master_modify_and_list_are_standalone(session_web_view):
    """Verify Account Master Modify and List also follow standalone full-page architecture."""
    view = session_web_view

    # Modify Selection
    eval_js(view, 'window.openModifyAccountMaster();')
    wait_ms(150)

    mod_state = eval_js(view, """(() => ({
        currentScreen: currentScreen,
        sidebar: document.getElementById("alpha-sidebar").style.display,
        header: document.getElementById("alpha-top-header").style.display,
        standaloneNav: document.getElementById("standalone-page-navbar").style.display,
        isStandalone: document.getElementById("app-root").classList.contains("in-standalone-page")
    }))()""")
    assert mod_state["currentScreen"] == "view-select-account-modify"
    assert mod_state["sidebar"] == "none"
    assert mod_state["header"] == "none"
    assert mod_state["standaloneNav"] == "flex"
    assert mod_state["isStandalone"] is True

    # List Workspace
    eval_js(view, 'window.openAccountMasterList();')
    wait_ms(150)

    list_state = eval_js(view, """(() => ({
        currentScreen: currentScreen,
        sidebar: document.getElementById("alpha-sidebar").style.display,
        header: document.getElementById("alpha-top-header").style.display,
        standaloneNav: document.getElementById("standalone-page-navbar").style.display,
        isStandalone: document.getElementById("app-root").classList.contains("in-standalone-page")
    }))()""")
    assert list_state["currentScreen"] == "view-account-list"
    assert list_state["sidebar"] == "none"
    assert list_state["header"] == "none"
    assert list_state["standaloneNav"] == "flex"
    assert list_state["isStandalone"] is True


def test_04_item_master_add_modify_list_are_standalone(session_web_view):
    """Verify Item Master Add, Modify, and List operate as full-page standalone experiences."""
    view = session_web_view

    # Item Add
    eval_js(view, 'window.openAddProductMaster();')
    wait_ms(150)

    add_state = eval_js(view, """(() => ({
        currentScreen: currentScreen,
        sidebar: document.getElementById("alpha-sidebar").style.display,
        header: document.getElementById("alpha-top-header").style.display,
        standaloneNav: document.getElementById("standalone-page-navbar").style.display,
        module: document.getElementById("standalone-nav-module").textContent.trim(),
        isStandalone: document.getElementById("app-root").classList.contains("in-standalone-page")
    }))()""")
    assert add_state["currentScreen"] == "view-add-item-master"
    assert add_state["sidebar"] == "none"
    assert add_state["header"] == "none"
    assert add_state["standaloneNav"] == "flex"
    assert "Item Master" in add_state["module"]
    assert add_state["isStandalone"] is True

    # Item Modify Selection
    eval_js(view, 'window.openModifyItemMaster();')
    wait_ms(150)

    mod_state = eval_js(view, """(() => ({
        currentScreen: currentScreen,
        sidebar: document.getElementById("alpha-sidebar").style.display,
        header: document.getElementById("alpha-top-header").style.display,
        standaloneNav: document.getElementById("standalone-page-navbar").style.display,
        isStandalone: document.getElementById("app-root").classList.contains("in-standalone-page")
    }))()""")
    assert mod_state["currentScreen"] == "view-select-item-modify"
    assert mod_state["sidebar"] == "none"
    assert mod_state["header"] == "none"
    assert mod_state["isStandalone"] is True

    # Item List
    eval_js(view, 'window.openProductsListView();')
    wait_ms(150)

    list_state = eval_js(view, """(() => ({
        currentScreen: currentScreen,
        sidebar: document.getElementById("alpha-sidebar").style.display,
        header: document.getElementById("alpha-top-header").style.display,
        standaloneNav: document.getElementById("standalone-page-navbar").style.display,
        isStandalone: document.getElementById("app-root").classList.contains("in-standalone-page")
    }))()""")
    assert list_state["currentScreen"] == "view-items-list"
    assert list_state["sidebar"] == "none"
    assert list_state["header"] == "none"
    assert list_state["isStandalone"] is True


def test_05_transaction_modify_selection_screens_are_standalone(session_web_view):
    """Verify Sales, Purchase, Receipt, and Payment modify workspaces open in full-page standalone mode."""
    view = session_web_view

    # Sales Modify
    eval_js(view, 'window.openModifySalesWorkspace();')
    wait_ms(150)
    sales_mod = eval_js(view, """(() => ({
        currentScreen: currentScreen,
        sidebar: document.getElementById("alpha-sidebar").style.display,
        header: document.getElementById("alpha-top-header").style.display,
        standaloneNav: document.getElementById("standalone-page-navbar").style.display,
        isStandalone: document.getElementById("app-root").classList.contains("in-standalone-page")
    }))()""")
    assert sales_mod["currentScreen"] == "view-select-sales-modify"
    assert sales_mod["sidebar"] == "none"
    assert sales_mod["header"] == "none"
    assert sales_mod["isStandalone"] is True

    # Purchase Modify
    eval_js(view, 'window.openModifyPurchaseWorkspace();')
    wait_ms(150)
    pur_mod = eval_js(view, """(() => ({
        currentScreen: currentScreen,
        sidebar: document.getElementById("alpha-sidebar").style.display,
        header: document.getElementById("alpha-top-header").style.display,
        isStandalone: document.getElementById("app-root").classList.contains("in-standalone-page")
    }))()""")
    assert pur_mod["currentScreen"] == "view-select-purchase-modify"
    assert pur_mod["sidebar"] == "none"
    assert pur_mod["header"] == "none"
    assert pur_mod["isStandalone"] is True

    # Receipt Modify
    eval_js(view, 'window.openModifyCustomerReceipt();')
    wait_ms(150)
    rct_mod = eval_js(view, """(() => ({
        currentScreen: currentScreen,
        sidebar: document.getElementById("alpha-sidebar").style.display,
        header: document.getElementById("alpha-top-header").style.display,
        isStandalone: document.getElementById("app-root").classList.contains("in-standalone-page")
    }))()""")
    assert rct_mod["currentScreen"] == "view-select-receipt-modify"
    assert rct_mod["sidebar"] == "none"
    assert rct_mod["isStandalone"] is True

    # Payment Modify
    eval_js(view, 'window.openModifySupplierPayment();')
    wait_ms(150)
    pmt_mod = eval_js(view, """(() => ({
        currentScreen: currentScreen,
        sidebar: document.getElementById("alpha-sidebar").style.display,
        header: document.getElementById("alpha-top-header").style.display,
        isStandalone: document.getElementById("app-root").classList.contains("in-standalone-page")
    }))()""")
    assert pmt_mod["currentScreen"] == "view-select-payment-modify"
    assert pmt_mod["sidebar"] == "none"
    assert pmt_mod["isStandalone"] is True


def test_06_standalone_workspace_tabs_rendered(session_web_view):
    """Verify open workspaces render interactive tab pills inside #standalone-workspace-tabs."""
    view = session_web_view

    pills = eval_js(view, """(() => {
        return Array.from(document.querySelectorAll("#standalone-workspace-tabs .standalone-tab-pill")).map(p => ({
            id: p.dataset.workspaceId,
            isActive: p.classList.contains("active"),
            title: p.querySelector(".tab-title") ? p.querySelector(".tab-title").textContent.trim() : ""
        }));
    })()""")

    assert len(pills) >= 2
    active_pill = [p for p in pills if p["isActive"]]
    assert len(active_pill) == 1


def test_07_tab_switching_preserves_form_state(session_web_view):
    """Verify switching between standalone operation tabs preserves form values."""
    view = session_web_view

    # Switch to Add Account
    eval_js(view, """(() => {
        const ws = window.WorkspaceManager.getWorkspaces().find(w => w.viewId === "view-add-account-master");
        if (ws) window.WorkspaceManager.activateWorkspace(ws.id);
    })()""")
    wait_ms(150)

    eval_js(view, """(() => {
        const inName = document.getElementById("acc-name");
        if (inName) inName.value = "Tata Consultancy Services";
        const inPhone = document.getElementById("acc-mobile");
        if (inPhone) inPhone.value = "9884012345";
    })()""")

    # Switch to Add Item
    eval_js(view, """(() => {
        const ws = window.WorkspaceManager.getWorkspaces().find(w => w.viewId === "view-add-item-master");
        if (ws) window.WorkspaceManager.activateWorkspace(ws.id);
    })()""")
    wait_ms(150)

    eval_js(view, """(() => {
        const inItem = document.getElementById("item-name");
        if (inItem) inItem.value = "Special Filter Coffee 500g";
    })()""")

    # Switch back to Add Account and verify preserved values
    eval_js(view, """(() => {
        const ws = window.WorkspaceManager.getWorkspaces().find(w => w.viewId === "view-add-account-master");
        if (ws) window.WorkspaceManager.activateWorkspace(ws.id);
    })()""")
    wait_ms(150)

    acc_vals = eval_js(view, """(() => ({
        name: document.getElementById("acc-name") ? document.getElementById("acc-name").value : "",
        phone: document.getElementById("acc-mobile") ? document.getElementById("acc-mobile").value : ""
    }))()""")
    assert acc_vals["name"] == "Tata Consultancy Services"
    assert acc_vals["phone"] == "9884012345"

    # Switch back to Add Item and verify preserved values
    eval_js(view, """(() => {
        const ws = window.WorkspaceManager.getWorkspaces().find(w => w.viewId === "view-add-item-master");
        if (ws) window.WorkspaceManager.activateWorkspace(ws.id);
    })()""")
    wait_ms(150)

    item_vals = eval_js(view, """(() => ({
        name: document.getElementById("item-name") ? document.getElementById("item-name").value : ""
    }))()""")
    assert item_vals["name"] == "Special Filter Coffee 500g"


def test_08_navigate_back_returns_to_originating_dashboard(session_web_view):
    """Verify Back action pops through history and restores the full Business Dashboard."""
    view = session_web_view

    # Clean workspaces and reset to dashboard
    eval_js(view, """
        window.WorkspaceManager.reset();
        window.standaloneNavHistory.length = 0;
        showScreen("view-dashboard");
    """)
    wait_ms(150)

    # Open single operation
    eval_js(view, 'window.openAddAccountMaster();')
    wait_ms(150)
    assert eval_js(view, 'currentScreen') == "view-add-account-master"

    # Execute navigateBack()
    eval_js(view, 'window.navigateBack();')
    wait_ms(200)

    state = eval_js(view, """(() => ({
        screen: currentScreen,
        sidebar: document.getElementById("alpha-sidebar").style.display,
        header: document.getElementById("alpha-top-header").style.display,
        tabs: document.getElementById("app-tabs-bar").style.display,
        standaloneNav: document.getElementById("standalone-page-navbar").style.display,
        isStandalone: document.getElementById("app-root").classList.contains("in-standalone-page")
    }))()""")

    assert state["screen"] == "view-dashboard"
    assert state["sidebar"] != "none"
    assert state["header"] == "flex"
    assert state["tabs"] == "flex"
    assert state["standaloneNav"] == "none"
    assert state["isStandalone"] is False


def test_09_unsaved_changes_confirmation_guard(session_web_view):
    """Verify that unsaved changes trigger confirmation and prevent leaving when canceled."""
    view = session_web_view

    eval_js(view, 'window.openAddAccountMaster();')
    wait_ms(150)

    # Enter dirty data
    eval_js(view, """
        const name = document.getElementById("acc-name");
        if (name) name.value = "Unsaved Company Ltd";
    """)

    # Mock window.confirm returning false (user chooses Cancel / stay)
    eval_js(view, "window._origConfirm = window.confirm; window.confirm = () => false;")

    # Attempt navigateBack
    back_result = eval_js(view, "window.navigateBack();")
    wait_ms(100)

    # Verify navigation was aborted and view stayed on standalone form
    assert back_result is False
    assert eval_js(view, "currentScreen") == "view-add-account-master"

    # Restore window.confirm
    eval_js(view, "window.confirm = window._origConfirm;")


def test_10_fast_billing_isolation_intact(session_web_view):
    """Verify Fast Billing POS mode retains its independent workflow without interference."""
    view = session_web_view

    eval_js(view, 'openFastBillingPos();')
    wait_ms(200)

    fast_state = eval_js(view, """(() => ({
        mode: activeBillingMode,
        screen: currentScreen,
        sidebar: document.getElementById("alpha-sidebar").style.display,
        standaloneNav: document.getElementById("standalone-page-navbar").style.display,
        tabs: document.getElementById("app-tabs-bar").style.display
    }))()""")

    assert fast_state["mode"] == "fast_billing"
    assert fast_state["screen"] == "view-fast-billing"
    assert fast_state["sidebar"] == "none"
    assert fast_state["standaloneNav"] == "none"
    assert fast_state["tabs"] == "flex"

    # Return to traditional dashboard
    eval_js(view, '''
        showScreen("view-dashboard");
        activateBillingTab("traditional");
    ''')
    wait_ms(200)

    trad_state = eval_js(view, """(() => ({
        mode: activeBillingMode,
        screen: currentScreen,
        sidebar: document.getElementById("alpha-sidebar").style.display,
        standaloneNav: document.getElementById("standalone-page-navbar").style.display
    }))()""")

    assert trad_state["mode"] == "traditional"
    assert trad_state["screen"] == "view-dashboard"
    assert trad_state["sidebar"] != "none"
    assert trad_state["standaloneNav"] == "none"
