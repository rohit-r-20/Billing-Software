"""
Phase 2: Dynamic Workspace Tab Infrastructure Test Suite.
Validates:
1. Application startup, JavaScript syntax, and WorkspaceManager initialization.
2. Opening multiple workspace tabs with custom titles and badges.
3. Correct active-tab highlighting in the application tab strip.
4. Switching tabs without losing form state (form inputs, selects, textareas).
5. Closing an inactive workspace tab without disrupting the active tab.
6. Closing the active workspace tab with sensible fallback to adjacent/dashboard tab.
7. Opening multiple independent instances of the same form module with isolated states.
8. Seamless compatibility with existing sidebar navigation and showScreen().
9. Strict isolation between Traditional Billing workspaces and Fast Billing (Cashier POS).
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
def setup_workspace_suite(session_web_view):
    view = session_web_view
    eval_js(view, """
        if (window.WorkspaceManager) {
            window.WorkspaceManager.reset();
        }
        enterCompanyDashboard({ id: "COMP0001", name: "Anti Matrix", code: "COMP0001" });
    """)
    wait_ms(200)
    yield


def test_01_workspace_manager_initialization(session_web_view):
    """Verify WorkspaceManager is initialized, attached to window, and default dashboard is ready."""
    view = session_web_view
    
    # Ensure Traditional Billing is active
    eval_js(view, 'enterCompanyDashboard({ id: "COMP0001", name: "Anti Matrix", code: "COMP0001" });')
    wait_ms(200)

    is_defined = eval_js(view, 'typeof window.WorkspaceManager !== "undefined"')
    assert is_defined is True, "WorkspaceManager must be defined on window."

    ws_count = eval_js(view, 'window.WorkspaceManager.getWorkspaces().length')
    assert ws_count >= 1, "At least default Traditional Dashboard workspace should be open."

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None, "An active workspace must exist."
    assert active_ws["viewId"] == "view-dashboard" or active_ws["id"] == "ws-dashboard"


def test_02_open_multiple_workspaces_and_titles(session_web_view):
    """Verify opening multiple workspaces creates tabs with meaningful titles and icons."""
    view = session_web_view

    # Open Add Account and Add Item workspaces
    eval_js(view, '''
        window.openWorkspace({
            id: "ws-test-account",
            viewId: "view-add-account-master",
            title: "Add Account",
            badge: "Master"
        });
    ''')
    wait_ms(150)

    eval_js(view, '''
        window.openWorkspace({
            id: "ws-test-item",
            viewId: "view-add-item-master",
            title: "Add Product",
            badge: "Master"
        });
    ''')
    wait_ms(150)

    workspaces = eval_js(view, 'window.WorkspaceManager.getWorkspaces().map(w => ({ id: w.id, title: w.title, viewId: w.viewId }))')
    ws_ids = [w["id"] for w in workspaces]
    assert "ws-test-account" in ws_ids
    assert "ws-test-item" in ws_ids

    # Verify tab DOM elements rendered in #alpha-tabs-list
    tab_btns = eval_js(view, '''
        Array.from(document.querySelectorAll("#alpha-tabs-list .alpha-tab-btn")).map(b => ({
            id: b.dataset.workspaceId,
            text: b.querySelector(".tab-title") ? b.querySelector(".tab-title").textContent : ""
        }))
    ''')
    rendered_titles = [t["text"] for t in tab_btns]
    assert "Add Account" in rendered_titles
    assert "Add Product" in rendered_titles


def test_03_active_tab_highlighting(session_web_view):
    """Verify active tab is visually distinct with .active class."""
    view = session_web_view

    eval_js(view, 'window.activateWorkspace("ws-test-account");')
    wait_ms(100)

    active_btn = eval_js(view, '''(() => {
        const btn = document.querySelector("#alpha-tabs-list .alpha-tab-btn.active");
        return btn ? btn.dataset.workspaceId : null;
    })()''')
    assert active_btn == "ws-test-account"

    eval_js(view, 'window.activateWorkspace("ws-test-item");')
    wait_ms(100)

    active_btn2 = eval_js(view, '''(() => {
        const btn = document.querySelector("#alpha-tabs-list .alpha-tab-btn.active");
        return btn ? btn.dataset.workspaceId : null;
    })()''')
    assert active_btn2 == "ws-test-item"


def test_04_form_state_preservation_on_switch(session_web_view):
    """Verify switching tabs preserves form state (values in inputs, textareas, selects)."""
    view = session_web_view

    # Switch to Add Account and type values
    eval_js(view, 'window.activateWorkspace("ws-test-account");')
    wait_ms(100)
    eval_js(view, '''(() => {
        const nameInp = document.getElementById("acc-name");
        if (nameInp) nameInp.value = "Preserved Customer Pvt Ltd";
        const phoneInp = document.getElementById("acc-mobile");
        if (phoneInp) phoneInp.value = "9876543210";
    })()''')

    # Switch to Add Item and type different values
    eval_js(view, 'window.activateWorkspace("ws-test-item");')
    wait_ms(100)
    eval_js(view, '''(() => {
        const itemInp = document.getElementById("item-name");
        if (itemInp) itemInp.value = "Preserved Odonil 50g";
        const mrpInp = document.getElementById("item-mrp");
        if (mrpInp) mrpInp.value = "75.00";
    })()''')

    # Switch back to Add Account: verify values preserved
    eval_js(view, 'window.activateWorkspace("ws-test-account");')
    wait_ms(100)
    acc_name_val = eval_js(view, 'document.getElementById("acc-name") ? document.getElementById("acc-name").value : ""')
    acc_phone_val = eval_js(view, 'document.getElementById("acc-mobile") ? document.getElementById("acc-mobile").value : ""')
    assert acc_name_val == "Preserved Customer Pvt Ltd", f"Expected 'Preserved Customer Pvt Ltd', got '{acc_name_val}'"
    assert acc_phone_val == "9876543210", f"Expected '9876543210', got '{acc_phone_val}'"

    # Switch back to Add Item: verify values preserved
    eval_js(view, 'window.activateWorkspace("ws-test-item");')
    wait_ms(100)
    item_name_val = eval_js(view, 'document.getElementById("item-name") ? document.getElementById("item-name").value : ""')
    item_mrp_val = eval_js(view, 'document.getElementById("item-mrp") ? document.getElementById("item-mrp").value : ""')
    assert item_name_val == "Preserved Odonil 50g", f"Expected 'Preserved Odonil 50g', got '{item_name_val}'"
    assert item_mrp_val == "75.00", f"Expected '75.00', got '{item_mrp_val}'"


def test_05_closing_inactive_tab(session_web_view):
    """Verify closing an inactive tab removes it without disrupting the active tab."""
    view = session_web_view

    # Active is ws-test-item; close ws-test-account (inactive)
    eval_js(view, 'window.activateWorkspace("ws-test-item");')
    wait_ms(100)

    closed = eval_js(view, 'window.closeWorkspace("ws-test-account");')
    assert closed is True

    # Active should still be ws-test-item
    active_id = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace().id')
    assert active_id == "ws-test-item"

    # ws-test-account should be gone
    ws_ids = eval_js(view, 'window.WorkspaceManager.getWorkspaces().map(w => w.id)')
    assert "ws-test-account" not in ws_ids


def test_06_closing_active_tab_sensible_fallback(session_web_view):
    """Verify closing the active tab activates a sensible remaining tab (fallback to dashboard)."""
    view = session_web_view

    # Currently active is ws-test-item
    closed = eval_js(view, 'window.closeWorkspace("ws-test-item");')
    assert closed is True

    # Should fall back to remaining workspace (dashboard)
    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert active_ws["viewId"] == "view-dashboard"

    # Cannot close dashboard (isClosable: false)
    cannot_close_dash = eval_js(view, 'window.closeWorkspace("ws-dashboard");')
    assert cannot_close_dash is False


def test_07_multiple_instances_of_same_workspace(session_web_view):
    """Verify opening multiple instances of the same module form keeps independent state."""
    view = session_web_view

    # Instance 1: Add Account North
    eval_js(view, '''
        window.openWorkspace({
            id: "ws-acc-north",
            viewId: "view-add-account-master",
            title: "Add Account (North)",
            allowMultiple: true
        });
    ''')
    wait_ms(100)
    eval_js(view, 'if (document.getElementById("acc-name")) document.getElementById("acc-name").value = "North Depot Customer";')

    # Instance 2: Add Account South
    eval_js(view, '''
        window.openWorkspace({
            id: "ws-acc-south",
            viewId: "view-add-account-master",
            title: "Add Account (South)",
            allowMultiple: true
        });
    ''')
    wait_ms(100)
    eval_js(view, 'if (document.getElementById("acc-name")) document.getElementById("acc-name").value = "South Depot Customer";')

    # Verify both workspaces exist
    ws_ids = eval_js(view, 'window.WorkspaceManager.getWorkspaces().map(w => w.id)')
    assert "ws-acc-north" in ws_ids
    assert "ws-acc-south" in ws_ids

    # Switch to North: check state
    eval_js(view, 'window.activateWorkspace("ws-acc-north");')
    wait_ms(100)
    north_val = eval_js(view, 'document.getElementById("acc-name") ? document.getElementById("acc-name").value : ""')
    assert north_val == "North Depot Customer", f"Expected 'North Depot Customer', got '{north_val}'"

    # Switch to South: check state
    eval_js(view, 'window.activateWorkspace("ws-acc-south");')
    wait_ms(100)
    south_val = eval_js(view, 'document.getElementById("acc-name") ? document.getElementById("acc-name").value : ""')
    assert south_val == "South Depot Customer", f"Expected 'South Depot Customer', got '{south_val}'"

    # Cleanup instances
    eval_js(view, 'window.closeWorkspace("ws-acc-north"); window.closeWorkspace("ws-acc-south");')


def test_08_sidebar_navigation_compatibility(session_web_view):
    """Verify legacy showScreen() and sidebar menu calls seamlessly open/activate workspace tabs."""
    view = session_web_view

    eval_js(view, 'showScreen("view-purchase-entry");')
    wait_ms(150)

    # A workspace tab for purchase entry should be active
    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert active_ws["viewId"] == "view-purchase-entry"

    # Calling showScreen with another view opens/switches to it
    eval_js(view, 'showScreen("view-stock-summary");')
    wait_ms(150)
    active_ws2 = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws2["viewId"] == "view-stock-summary"


def test_09_traditional_and_fast_billing_isolation(session_web_view):
    """Verify Fast Billing POS cashier mode remains completely isolated from Traditional workspaces."""
    view = session_web_view

    # In Traditional mode, open an Account workspace and type data
    eval_js(view, '''
        window.openWorkspace({
            id: "ws-iso-trad",
            viewId: "view-add-account-master",
            title: "Traditional Customer"
        });
    ''')
    wait_ms(100)
    eval_js(view, 'if (document.getElementById("acc-name")) document.getElementById("acc-name").value = "Isolated Trad Account";')

    # Switch to Fast Billing
    eval_js(view, 'activateBillingTab("fast_billing");')
    wait_ms(200)

    # Active screen must be fast billing POS
    active_screen = eval_js(view, 'currentScreen')
    assert active_screen == "view-fast-billing"

    # Fast billing cart operation
    eval_js(view, '''
        posCart = [{ id: "ITEM-TEST-POS", name: "POS Fast Bread", price: 40.0, qty: 2, total: 80.0 }];
    ''')
    cart_len = eval_js(view, 'posCart.length')
    assert cart_len == 1

    # Switch back to Traditional Billing
    eval_js(view, 'activateBillingTab("traditional");')
    wait_ms(200)

    # Traditional workspace should be restored with data intact
    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert active_ws["id"] == "ws-iso-trad"
    acc_val = eval_js(view, 'document.getElementById("acc-name") ? document.getElementById("acc-name").value : ""')
    assert acc_val == "Isolated Trad Account"

    # Clean up
    eval_js(view, 'window.closeWorkspace("ws-iso-trad");')
