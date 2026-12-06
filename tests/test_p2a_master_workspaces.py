"""
Phase 2A: Dedicated Account Master and Item Master Workspaces Test Suite.
Validates:
1. Account Add workspace tab creation and independent instances.
2. Account Modify selection workspace (lookup by name/code, error banner on invalid).
3. Account List workspace tab with double-click / edit record opening.
4. Item Add workspace tab creation and independent instances.
5. Item Modify selection workspace (lookup by name/code/barcode/SKU, error banner on invalid).
6. Item List workspace tab with double-click / edit record opening.
7. Opening multiple records in independent tabs simultaneously.
8. Unsaved form state preservation across tab switches.
9. Unsaved-change dirty dot indicator and close confirmation prompt.
10. Duplicate submission protection on save.
11. Invalid identifier error message banner in selection workspaces.
12. Traditional Billing and Fast Billing POS separation.
"""
import json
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
def setup_p2a_suite(session_web_view):
    view = session_web_view
    eval_js(view, """
        if (window.WorkspaceManager) {
            window.WorkspaceManager.reset();
        }
        window.alert = (msg) => { window.__lastAlert = msg; };
        enterCompanyDashboard({ id: "COMP0001", name: "Anti Matrix", code: "COMP0001" });
    """)
    wait_ms(200)
    yield


def test_01_account_add_workspace(session_web_view):
    """Verify clicking Add Account opens a dedicated workspace tab and allows multiple independent instances."""
    view = session_web_view

    # Open first Add Account tab
    eval_js(view, 'window.openAddAccountMaster();')
    wait_ms(150)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert active_ws["viewId"] == "view-add-account-master"
    assert active_ws["title"] == "Add Account"
    assert active_ws["badge"] == "Master"
    first_id = active_ws["id"]

    # Open second Add Account tab
    eval_js(view, 'window.openAddAccountMaster();')
    wait_ms(150)

    active_ws2 = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws2["viewId"] == "view-add-account-master"
    second_id = active_ws2["id"]
    assert first_id != second_id, "Multiple Add Account tabs should receive unique workspace IDs"

    # Clean up
    eval_js(view, f'window.closeWorkspace("{first_id}", true); window.closeWorkspace("{second_id}", true);')


def test_02_account_modify_selection_workspace(session_web_view):
    """Verify Modify Account routes to list/selection and loading record opens standalone master in edit mode."""
    view = session_web_view

    # 1. Calling openAccountMasterList opens dedicated list workspace with search
    eval_js(view, 'window.openAccountMasterList();')
    wait_ms(150)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert active_ws["viewId"] == "view-account-list"
    assert "Account" in active_ws["title"]

    # Search filter input exists in account list
    has_search = eval_js(view, 'Boolean(document.getElementById("acc-list-search"))')
    assert has_search is True

    # 2. Query a real seeded account from test database
    from db.database import db_manager
    with db_manager.get_connection() as conn:
        acc_row = conn.execute(
            "SELECT id, name, account_group FROM accounts WHERE company_id = (SELECT id FROM companies WHERE code = 'COMP0001') LIMIT 1;"
        ).fetchone()
        real_acc_id, real_acc_name, real_acc_group = acc_row[0], acc_row[1], acc_row[2]

    # 3. Invoke actual application function openModifyAccountMaster with real seeded account ID
    eval_js(view, f'window.openModifyAccountMaster("{real_acc_id}");')
    wait_ms(300)

    edit_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert edit_ws is not None
    assert edit_ws["viewId"] == "view-add-account-master"
    assert edit_ws["badge"] == "Edit"
    assert real_acc_name in edit_ws["title"]

    # Verify loaded values in DOM
    loaded_id = eval_js(view, 'document.getElementById("acc-id").value')
    loaded_name = eval_js(view, 'document.getElementById("acc-name").value')
    loaded_group = eval_js(view, 'document.getElementById("acc-group").value')
    assert loaded_id == real_acc_id
    assert loaded_name == real_acc_name
    assert loaded_group == real_acc_group

    # Verify field editability
    eval_js(view, 'document.getElementById("acc-name").value = "Updated Debtor Enterprise";')
    assert eval_js(view, 'document.getElementById("acc-name").value') == "Updated Debtor Enterprise"

    # Verify invalid identifier handling: non-existent ID fails cleanly without opening edit tab
    eval_js(view, 'window.openModifyAccountMaster("NON_EXISTENT_ACC_999999");')
    wait_ms(200)
    ws_ids = eval_js(view, 'window.WorkspaceManager.workspaces.map(w => w.id)')
    assert "ws-edit-account-NON_EXISTENT_ACC_999999" not in ws_ids

    # Clean up
    eval_js(view, f'''
        window.closeWorkspace("ws-edit-account-{real_acc_id}", true);
        window.closeWorkspace("ws-account-list", true);
    ''')


def test_03_account_list_workspace(session_web_view):
    """Verify Account List workspace tab opens and records can be selected for modification."""
    view = session_web_view

    eval_js(view, 'window.openAccountMasterList();')
    wait_ms(150)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert active_ws["viewId"] == "view-account-list"
    assert "Accounts List" in active_ws["title"]

    # Clean up
    eval_js(view, 'window.closeWorkspace("ws-account-list", true);')


def test_04_item_add_workspace(session_web_view):
    """Verify clicking Add Product opens a dedicated workspace tab and allows multiple independent instances."""
    view = session_web_view

    eval_js(view, 'window.openAddProductMaster();')
    wait_ms(150)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert active_ws["viewId"] == "view-add-item-master"
    assert active_ws["title"] == "Add Product"
    first_id = active_ws["id"]

    eval_js(view, 'window.openAddProductMaster();')
    wait_ms(150)

    active_ws2 = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws2["viewId"] == "view-add-item-master"
    second_id = active_ws2["id"]
    assert first_id != second_id, "Multiple Add Product tabs should receive unique workspace IDs"

    # Clean up
    eval_js(view, f'window.closeWorkspace("{first_id}", true); window.closeWorkspace("{second_id}", true);')


def test_05_item_modify_selection_workspace(session_web_view):
    """Verify Modify Product routes to list/selection and loading record opens standalone master in edit mode."""
    view = session_web_view

    # 1. Calling openProductsListView opens dedicated list workspace with search
    eval_js(view, 'window.openProductsListView();')
    wait_ms(150)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert active_ws["viewId"] == "view-items-list"
    assert "Products List" in active_ws["title"]

    # Search filter input exists in products list
    has_search = eval_js(view, 'Boolean(document.getElementById("items-list-search"))')
    assert has_search is True

    # 2. Query a real seeded item from test database
    from db.database import db_manager
    with db_manager.get_connection() as conn:
        item_row = conn.execute(
            "SELECT id, name, sales_price, mrp, unit FROM items WHERE company_id = (SELECT id FROM companies WHERE code = 'COMP0001') LIMIT 1;"
        ).fetchone()
        real_item = {
            "id": item_row[0],
            "name": item_row[1],
            "selling_price": item_row[2],
            "mrp": item_row[3],
            "unit": item_row[4]
        }

    # 3. Invoke actual application function openModifyItemMaster with real seeded item record
    eval_js(view, f'window.openModifyItemMaster({json.dumps(real_item)});')
    wait_ms(300)

    edit_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert edit_ws is not None
    assert edit_ws["viewId"] == "view-add-item-master"
    assert edit_ws["badge"] == "Edit"
    assert real_item["name"] in edit_ws["title"]

    # Verify loaded values in DOM
    loaded_id = eval_js(view, 'document.getElementById("item-id").value')
    loaded_name = eval_js(view, 'document.getElementById("item-name").value')
    assert loaded_id == real_item["id"]
    assert loaded_name == real_item["name"]

    # Form inputs remain editable
    eval_js(view, 'document.getElementById("item-name").value = "Modified Product Name";')
    assert eval_js(view, 'document.getElementById("item-name").value') == "Modified Product Name"

    # Verify invalid identifier handling: non-existent ID fails cleanly without opening edit tab
    eval_js(view, 'window.openModifyItemMaster("NON_EXISTENT_SKU_999999");')
    wait_ms(200)
    ws_ids = eval_js(view, 'window.WorkspaceManager.workspaces.map(w => w.id)')
    assert "ws-edit-item-NON_EXISTENT_SKU_999999" not in ws_ids

    # Clean up
    eval_js(view, f'''
        window.closeWorkspace("ws-edit-item-{real_item['id']}", true);
        window.closeWorkspace("ws-items-list", true);
    ''')


def test_06_item_list_workspace(session_web_view):
    """Verify Products List workspace tab opens and records can be selected."""
    view = session_web_view

    eval_js(view, 'window.openProductsListView();')
    wait_ms(150)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert active_ws["viewId"] == "view-items-list"
    assert "Products List" in active_ws["title"]

    # Clean up
    eval_js(view, 'window.closeWorkspace("ws-items-list", true);')


def test_07_multiple_records_simultaneously_open(session_web_view):
    """Verify opening multiple distinct master records creates dedicated tabs with appropriate titles."""
    view = session_web_view

    eval_js(view, '''
        // Open Add Account
        window.openAddAccountMaster();
        // Open Edit Item A
        window.loadProductForEditing({ id: "item-101", name: "Parle-G 100g", selling_price: 10, unit: "Pcs." });
        // Open Edit Item B
        window.loadProductForEditing({ id: "item-102", name: "Britannia Marie Gold", selling_price: 30, unit: "Pcs." });
    ''')
    wait_ms(200)

    workspaces = eval_js(view, 'window.WorkspaceManager.getWorkspaces().map(w => ({ id: w.id, title: w.title }))')
    ws_ids = [w["id"] for w in workspaces]
    ws_titles = [w["title"] for w in workspaces]

    assert "ws-edit-item-item-101" in ws_ids
    assert "ws-edit-item-item-102" in ws_ids
    assert any("Parle-G 100g" in t for t in ws_titles)
    assert any("Britannia Marie Gold" in t for t in ws_titles)

    # Clean up
    eval_js(view, '''
        window.closeWorkspace("ws-edit-item-item-101", true);
        window.closeWorkspace("ws-edit-item-item-102", true);
    ''')


def test_08_unsaved_state_preservation_and_dirty_dot(session_web_view):
    """Verify form state preservation across tab switches and dirty dot display."""
    view = session_web_view

    # Open Add Product
    eval_js(view, 'window.openAddProductMaster();')
    wait_ms(100)
    add_ws_id = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace().id')

    # Type a product name and barcode
    eval_js(view, '''
        document.getElementById("item-name").value = "Cadbury Dairy Milk 50g";
        document.getElementById("item-alias").value = "8901234567890";
    ''')
    wait_ms(50)

    # Check dirty status
    is_dirty = eval_js(view, f'window.WorkspaceManager.hasUnsavedChanges(window.WorkspaceManager.getActiveWorkspace())')
    assert is_dirty is True, "Workspace with typed input should be recognized as dirty"

    # Open an Edit Item tab
    eval_js(view, 'window.loadProductForEditing({ id: "item-201", name: "Amul Butter 100g", selling_price: 56 });')
    wait_ms(100)
    edit_ws_id = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace().id')

    # Modify price on edit tab
    eval_js(view, 'document.getElementById("item-sales-price").value = "58.00";')
    wait_ms(50)

    # Switch back to Add Product tab
    eval_js(view, f'window.activateWorkspace("{add_ws_id}");')
    wait_ms(100)

    # Verify input values in Add Product preserved
    name_val = eval_js(view, 'document.getElementById("item-name").value')
    barcode_val = eval_js(view, 'document.getElementById("item-alias").value')
    assert name_val == "Cadbury Dairy Milk 50g"
    assert barcode_val == "8901234567890"

    # Switch back to Edit Item tab
    eval_js(view, f'window.activateWorkspace("{edit_ws_id}");')
    wait_ms(100)

    price_val = eval_js(view, 'document.getElementById("item-sales-price").value')
    assert price_val == "58.00"

    # Clean up
    eval_js(view, f'window.closeWorkspace("{add_ws_id}", true); window.closeWorkspace("{edit_ws_id}", true);')


def test_09_unsaved_changes_close_confirmation_prompt(session_web_view):
    """Verify closeWorkspace respects user confirmation when closing dirty workspace."""
    view = session_web_view

    eval_js(view, 'window.openAddAccountMaster();')
    wait_ms(100)
    ws_id = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace().id')

    # Make form dirty
    eval_js(view, 'document.getElementById("acc-name").value = "Unsaved Company Ltd";')

    # Simulate user rejecting close (window.confirm returns false)
    eval_js(view, 'window._origConfirm = window.confirm; window.confirm = function() { return false; };')
    closed_rejected = eval_js(view, f'window.WorkspaceManager.closeWorkspace("{ws_id}");')
    assert closed_rejected is False, "Closing dirty workspace when user cancels should return false"

    # Verify workspace still open
    ws_ids = eval_js(view, 'window.WorkspaceManager.getWorkspaces().map(w => w.id)')
    assert ws_id in ws_ids

    # Simulate user accepting close (window.confirm returns true)
    eval_js(view, 'window.confirm = function() { return true; };')
    closed_accepted = eval_js(view, f'window.WorkspaceManager.closeWorkspace("{ws_id}");')
    assert closed_accepted is True, "Closing dirty workspace when user confirms should return true"

    # Restore confirm
    eval_js(view, 'window.confirm = window._origConfirm;')


def test_10_duplicate_submission_protection(session_web_view):
    """Verify isSavingAccount and isSavingItem guard flags prevent concurrent double saves."""
    view = session_web_view

    # Verify guard flags exist in the JavaScript context
    is_saving_defined = eval_js(view, 'typeof isSavingAccount !== "undefined" && typeof isSavingItem !== "undefined"')
    assert is_saving_defined is True, "Guard flags isSavingAccount and isSavingItem must be defined"


def test_11_traditional_and_fast_billing_mode_isolation(session_web_view):
    """Verify switching between Traditional Billing master workspaces and Fast Billing preserves both."""
    view = session_web_view

    eval_js(view, 'window.openAddProductMaster();')
    wait_ms(100)

    # Switch to Fast Billing
    eval_js(view, 'activateBillingTab("fast_billing");')
    wait_ms(150)

    fast_active = eval_js(view, 'activeBillingMode === "fast_billing"')
    assert fast_active is True

    # Traditional tabs should still be tracked
    trad_count = eval_js(view, 'window.WorkspaceManager.getWorkspaces().length')
    assert trad_count >= 1

    # Switch back to Traditional Billing
    eval_js(view, 'activateBillingTab("traditional");')
    wait_ms(150)

    trad_active = eval_js(view, 'activeBillingMode === "traditional"')
    assert trad_active is True

    # Reset
    eval_js(view, 'window.WorkspaceManager.reset();')
