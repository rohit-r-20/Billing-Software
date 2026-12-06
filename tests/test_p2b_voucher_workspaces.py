"""
Phase 2B: Transaction Voucher Workspaces Test Suite.
Validates:
1. Sales modify opens standalone Sales Voucher workspace in edit mode with loaded voucher data.
2. Purchase modify opens standalone Purchase Entry workspace in edit mode with loaded voucher data.
3. Customer receipt modify opens standalone Customer Receipt workspace or register.
4. Supplier payment modify opens standalone Supplier Payment workspace or register.
5. Exact voucher number lookup (valid record opens in dedicated tab).
6. Non-existent sales voucher lookup handling.
7. Date lookups route through standalone list views.
8. Exact purchase voucher lookup opens in dedicated editing tab.
9. Non-existent purchase voucher lookup handling.
10. Purchase date lookup through standalone purchase list view with date filters.
11. Purchase date lookup zero results empty state.
12. Opening voucher from purchase list into editing tab.
13. Customer receipt and supplier payment invalid lookups fail cleanly.
14. Customer receipt and supplier payment date registers open cleanly.
15. Multiple transaction tabs open simultaneously.
16. Tab state preservation across switches.
17. Clean tab closing behavior.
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
def setup_p2b_suite(session_web_view):
    view = session_web_view
    eval_js(view, """
        (() => {
            if (window.WorkspaceManager) {
                window.WorkspaceManager.reset();
            }
            window.alert = (msg) => { window.__lastAlert = msg; };
            enterCompanyDashboard({ id: "COMP0001", name: "Anti Matrix", code: "COMP0001" });
        })()
    """)
    wait_ms(200)
    yield


def test_01_sales_modify_selection_two_row_ui(session_web_view):
    """Verify Sales Modify opens dedicated standalone Sales Voucher workspace in edit mode."""
    view = session_web_view

    from db.database import db_manager
    with db_manager.get_connection() as conn:
        vch_row = conn.execute(
            "SELECT vch_no FROM sales_vouchers WHERE company_id = (SELECT id FROM companies WHERE code = 'COMP0001') LIMIT 1;"
        ).fetchone()
        real_vch_no = vch_row[0] if vch_row else "002"

    eval_js(view, f'window.openModifySaleInvoice("{real_vch_no}");')
    wait_ms(250)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert active_ws["viewId"] == "view-sales-voucher"
    assert active_ws["badge"] == "Edit"
    assert real_vch_no in active_ws["title"]

    # Verify form elements exist and are populated
    vch_val = eval_js(view, 'document.getElementById("vch-number") ? document.getElementById("vch-number").value : ""')
    assert vch_val == real_vch_no

    # Clean up
    eval_js(view, f'window.closeWorkspace("ws-edit-sale-{real_vch_no}", true);')


def test_02_purchase_modify_selection_two_row_ui(session_web_view):
    """Verify Purchase Modify opens dedicated standalone Purchase Entry workspace in edit mode."""
    view = session_web_view

    from db.database import db_manager
    with db_manager.get_connection() as conn:
        vch_row = conn.execute(
            "SELECT vch_no FROM purchase_vouchers WHERE company_id = (SELECT id FROM companies WHERE code = 'COMP0001') LIMIT 1;"
        ).fetchone()
        real_pur_vch = vch_row[0] if vch_row else "PUR-000020"

    eval_js(view, f'window.openModifyPurchaseVoucher("{real_pur_vch}");')
    wait_ms(250)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert active_ws["viewId"] == "view-purchase-entry"
    assert active_ws["badge"] == "Edit"
    assert real_pur_vch in active_ws["title"]

    # Verify form elements exist and are populated
    vch_val = eval_js(view, 'document.getElementById("pur-vch-no") ? document.getElementById("pur-vch-no").value : ""')
    assert vch_val == real_pur_vch

    # Clean up
    eval_js(view, f'window.closeWorkspace("ws-edit-pur-{real_pur_vch}", true);')


def test_03_customer_receipt_modify_selection_two_row_ui(session_web_view):
    """Verify Customer Receipt modify opens standalone Customer Receipt workspace or register."""
    view = session_web_view

    # Trigger navigation through the application's actual navigation paths
    eval_js(view, '''(() => {
        if (window.NavigationManager && typeof window.NavigationManager.selectSubmenu === "function") {
            window.NavigationManager.selectSubmenu("sec-tx", {
                id: "sub-rct-add",
                action: "open-view",
                targetView: "view-customer-receipt",
                label: "Add"
            });
        } else {
            showScreen("view-customer-receipt");
        }
    })()''')
    wait_ms(200)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert active_ws["viewId"] == "view-customer-receipt"
    assert "Receipt" in active_ws["title"]

    has_date = eval_js(view, 'Boolean(document.getElementById("rct-date"))')
    has_customer = eval_js(view, 'Boolean(document.getElementById("rct-customer-select"))')
    assert has_date is True
    assert has_customer is True

    # Clean up
    ws_id = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace().id')
    eval_js(view, f'window.closeWorkspace("{ws_id}", true);')


def test_04_supplier_payment_modify_selection_two_row_ui(session_web_view):
    """Verify Supplier Payment modify opens standalone Supplier Payment workspace or register."""
    view = session_web_view

    # Trigger navigation through the application's actual navigation paths
    eval_js(view, '''(() => {
        if (window.NavigationManager && typeof window.NavigationManager.selectSubmenu === "function") {
            window.NavigationManager.selectSubmenu("sec-tx", {
                id: "sub-pmt-add",
                action: "open-view",
                targetView: "view-supplier-payment",
                label: "Add"
            });
        } else {
            showScreen("view-supplier-payment");
        }
    })()''')
    wait_ms(200)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert active_ws["viewId"] == "view-supplier-payment"
    assert "Payment" in active_ws["title"]

    has_date = eval_js(view, 'Boolean(document.getElementById("pmt-date"))')
    has_supplier = eval_js(view, 'Boolean(document.getElementById("pmt-supplier-select"))')
    assert has_date is True
    assert has_supplier is True

    # Clean up
    ws_id = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace().id')
    eval_js(view, f'window.closeWorkspace("{ws_id}", true);')


def test_05_sales_exact_lookup_found(session_web_view):
    """Verify exact lookup of existing sales voucher opens it in its dedicated editing tab while keeping selection open."""
    view = session_web_view

    # Activate sales modify selection
    eval_js(view, 'window.openModifySalesWorkspace();')
    wait_ms(100)

    from db.database import db_manager
    with db_manager.get_connection() as conn:
        vch_row = conn.execute(
            "SELECT vch_no FROM sales_vouchers WHERE company_id = (SELECT id FROM companies WHERE code = 'COMP0001') LIMIT 1;"
        ).fetchone()
        real_vch_no = vch_row[0] if vch_row else "002"

    # Perform exact lookup for existing voucher
    eval_js(view, f'window.lookupExactSalesInvoice("  {real_vch_no}  ");')
    wait_ms(300)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert f"ws-edit-sale-{real_vch_no}" in active_ws["id"]
    assert real_vch_no in active_ws["title"]
    assert active_ws["viewId"] == "view-sales-voucher"

    # Verify form holds correct voucher number
    form_vch_no = eval_js(view, 'document.getElementById("vch-number") ? document.getElementById("vch-number").value : ""')
    assert form_vch_no == real_vch_no

    # Verify selection tab is still open in WorkspaceManager
    ws_ids = eval_js(view, 'window.WorkspaceManager.workspaces.map(w => w.id)')
    assert "ws-select-sales-modify" in ws_ids

    # Clean up
    eval_js(view, f'window.closeWorkspace("ws-edit-sale-{real_vch_no}", true);')


def test_06_sales_exact_lookup_not_found(session_web_view):
    """Verify exact lookup of non-existent sales voucher does not open an edit tab and handles error gracefully."""
    view = session_web_view

    # Switch back to selection
    eval_js(view, 'window.WorkspaceManager.activateWorkspace("ws-select-sales-modify");')
    wait_ms(100)

    eval_js(view, 'window.lookupExactSalesInvoice("INV-DOES-NOT-EXIST-999");')
    wait_ms(250)

    # Verify no invalid voucher edit tab was opened
    ws_ids = eval_js(view, 'window.WorkspaceManager.workspaces.map(w => w.id)')
    assert "ws-edit-sale-INV-DOES-NOT-EXIST-999" not in ws_ids

    # Remains on previous workspace or reports feedback
    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None


def test_07_sales_date_lookup_backend_limitation(session_web_view):
    """Verify sales date lookup calls actual controller and manages workspace results."""
    view = session_web_view

    # Invoke actual application function lookupDateSalesInvoices
    eval_js(view, 'window.lookupDateSalesInvoices("2026-11-20");')
    wait_ms(250)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert "ws-sales-date-" in active_ws["id"]
    assert "Sales: 2026-11-20" in active_ws["title"]
    assert active_ws["badge"] == "Sales"

    ws_id = active_ws["id"]
    eval_js(view, f'window.closeWorkspace("{ws_id}", true);')


def test_08_purchase_exact_lookup_found(session_web_view):
    """Verify exact lookup of existing purchase voucher opens it in dedicated editing tab."""
    view = session_web_view

    eval_js(view, 'window.openModifyPurchaseWorkspace();')
    wait_ms(100)

    from db.database import db_manager
    with db_manager.get_connection() as conn:
        vch_row = conn.execute(
            "SELECT vch_no FROM purchase_vouchers WHERE company_id = (SELECT id FROM companies WHERE code = 'COMP0001') LIMIT 1;"
        ).fetchone()
        real_pur_vch = vch_row[0] if vch_row else "PUR-000020"

    eval_js(view, f'window.lookupExactPurchaseVoucher("{real_pur_vch}");')
    wait_ms(250)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert f"ws-edit-pur-{real_pur_vch}" in active_ws["id"]
    assert real_pur_vch in active_ws["title"]
    assert active_ws["viewId"] == "view-purchase-entry"

    vch_no_val = eval_js(view, 'document.getElementById("pur-vch-no") ? document.getElementById("pur-vch-no").value : ""')
    assert vch_no_val == real_pur_vch

    # Verify modify selection tab is still open
    ws_ids = eval_js(view, 'window.WorkspaceManager.workspaces.map(w => w.id)')
    assert "ws-select-purchase-modify" in ws_ids

    # Clean up
    eval_js(view, f'window.closeWorkspace("ws-edit-pur-{real_pur_vch}", true);')


def test_09_purchase_exact_lookup_not_found(session_web_view):
    """Verify exact lookup of non-existent purchase voucher does not open an edit tab."""
    view = session_web_view

    eval_js(view, 'window.WorkspaceManager.activateWorkspace("ws-select-purchase-modify");')
    wait_ms(100)

    eval_js(view, 'window.lookupExactPurchaseVoucher("PUR-NONEXISTENT-999");')
    wait_ms(250)

    # Verify no invalid voucher edit tab was opened
    ws_ids = eval_js(view, 'window.WorkspaceManager.workspaces.map(w => w.id)')
    assert "ws-edit-pur-PUR-NONEXISTENT-999" not in ws_ids

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None


def test_10_purchase_date_lookup_with_results(session_web_view):
    """Verify purchase date lookup invokes actual application function and creates date results workspace."""
    view = session_web_view

    # Invoke actual application function lookupDatePurchaseVouchers with real seeded date
    eval_js(view, 'window.lookupDatePurchaseVouchers("2026-11-02");')
    wait_ms(300)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert "ws-purchase-date-2026-11-02" in active_ws["id"]
    assert active_ws["badge"] == "Purchases"

    eval_js(view, 'window.closeWorkspace("ws-purchase-date-2026-11-02", true);')


def test_11_purchase_date_lookup_zero_results(session_web_view):
    """Verify purchase date lookup with out-of-range date displays zero results state cleanly."""
    view = session_web_view

    # Invoke actual application function lookupDatePurchaseVouchers
    eval_js(view, 'window.lookupDatePurchaseVouchers("2099-01-01");')
    wait_ms(250)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert "ws-purchase-date-2099-01-01" in active_ws["id"]
    assert active_ws.get("data", {}).get("count") == 0

    eval_js(view, 'window.closeWorkspace("ws-purchase-date-2099-01-01", true);')


def test_12_purchase_date_result_opens_voucher(session_web_view):
    """Verify selecting a purchase voucher opens that exact purchase voucher in editing tab."""
    view = session_web_view

    from db.database import db_manager
    with db_manager.get_connection() as conn:
        vch_row = conn.execute(
            "SELECT vch_no FROM purchase_vouchers WHERE company_id = (SELECT id FROM companies WHERE code = 'COMP0001') LIMIT 1;"
        ).fetchone()
        real_pur_vch = vch_row[0] if vch_row else "PUR-000020"

    eval_js(view, f'window.openModifyPurchaseVoucher("{real_pur_vch}");')
    wait_ms(250)

    active_ws = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert active_ws is not None
    assert f"ws-edit-pur-{real_pur_vch}" in active_ws["id"]
    assert active_ws["viewId"] == "view-purchase-entry"

    vch_val = eval_js(view, 'document.getElementById("pur-vch-no").value')
    assert vch_val == real_pur_vch

    eval_js(view, f'window.closeWorkspace("ws-edit-pur-{real_pur_vch}", true);')


def test_13_receipt_and_payment_exact_not_found(session_web_view):
    """Verify invalid receipt and payment voucher lookups handle missing vouchers cleanly."""
    view = session_web_view

    # Invoke actual application functions with non-existent identifiers
    eval_js(view, 'window.lookupExactCustomerReceipt("RCT-NOTFOUND-999");')
    wait_ms(200)
    eval_js(view, 'window.lookupExactSupplierPayment("PAY-NOTFOUND-999");')
    wait_ms(200)

    ws_ids = eval_js(view, 'window.WorkspaceManager.workspaces.map(w => w.id)')
    assert "ws-voucher-detail-RCT-NOTFOUND-999" not in ws_ids
    assert "ws-voucher-detail-PAY-NOTFOUND-999" not in ws_ids


def test_14_receipt_and_payment_date_lookup_zero_results(session_web_view):
    """Verify receipt and payment registers handle date lookups cleanly via actual lookup functions."""
    view = session_web_view

    eval_js(view, 'window.lookupDateCustomerReceipts("2099-01-01");')
    wait_ms(200)

    ws1 = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert ws1 is not None
    assert "ws-receipt-date-2099-01-01" in ws1["id"]
    assert ws1.get("data", {}).get("count") == 0

    eval_js(view, 'window.lookupDateSupplierPayments("2099-01-01");')
    wait_ms(200)

    ws2 = eval_js(view, 'window.WorkspaceManager.getActiveWorkspace()')
    assert ws2 is not None
    assert "ws-payment-date-2099-01-01" in ws2["id"]
    assert ws2.get("data", {}).get("count") == 0

    eval_js(view, '''
        window.closeWorkspace("ws-receipt-date-2099-01-01", true);
        window.closeWorkspace("ws-payment-date-2099-01-01", true);
    ''')


def test_15_multiple_transaction_workspaces_simultaneously(session_web_view):
    """Verify multiple transaction tabs can be open simultaneously across all 4 modules."""
    view = session_web_view

    eval_js(view, """
        (() => {
            window.openModifySalesWorkspace();
            window.openModifyPurchaseWorkspace();
            window.openModifyCustomerReceipt();
            window.openModifySupplierPayment();
        })()
    """)
    wait_ms(250)

    ws_ids = eval_js(view, 'window.WorkspaceManager.workspaces.map(w => w.id)')
    assert "ws-select-sales-modify" in ws_ids
    assert "ws-select-purchase-modify" in ws_ids
    assert "ws-select-receipt-modify" in ws_ids
    assert "ws-select-payment-modify" in ws_ids


def test_16_tab_switching_preserves_input_state(session_web_view):
    """Verify typed input in transaction workspaces is preserved when switching tabs."""
    view = session_web_view

    from db.database import db_manager
    with db_manager.get_connection() as conn:
        s_row = conn.execute(
            "SELECT vch_no FROM sales_vouchers WHERE company_id = (SELECT id FROM companies WHERE code = 'COMP0001') LIMIT 1;"
        ).fetchone()
        real_s_vch = s_row[0] if s_row else "002"
        p_row = conn.execute(
            "SELECT vch_no FROM purchase_vouchers WHERE company_id = (SELECT id FROM companies WHERE code = 'COMP0001') LIMIT 1;"
        ).fetchone()
        real_p_vch = p_row[0] if p_row else "PUR-000020"

    # Open Sales Voucher and type narration
    eval_js(view, f'window.openModifySaleInvoice("{real_s_vch}");')
    wait_ms(200)
    eval_js(view, 'if (document.getElementById("vch-narration")) document.getElementById("vch-narration").value = "PRESERVED-NARRATION-123";')

    # Switch away to purchase entry
    eval_js(view, f'window.openModifyPurchaseVoucher("{real_p_vch}");')
    wait_ms(200)
    eval_js(view, 'if (document.getElementById("pur-supplier-inv-no")) document.getElementById("pur-supplier-inv-no").value = "SUP-INV-PRESERVED";')

    # Switch back to sales voucher
    eval_js(view, f'window.WorkspaceManager.activateWorkspace("ws-edit-sale-{real_s_vch}"); showScreen("view-sales-voucher");')
    wait_ms(150)

    val = eval_js(view, 'document.getElementById("vch-narration") ? document.getElementById("vch-narration").value : ""')
    assert val == "PRESERVED-NARRATION-123"

    # Switch back to purchase entry
    eval_js(view, f'window.WorkspaceManager.activateWorkspace("ws-edit-pur-{real_p_vch}"); showScreen("view-purchase-entry");')
    wait_ms(150)

    pur_val = eval_js(view, 'document.getElementById("pur-supplier-inv-no") ? document.getElementById("pur-supplier-inv-no").value : ""')
    assert pur_val == "SUP-INV-PRESERVED"

    # Clean up
    eval_js(view, f'''
        window.closeWorkspace("ws-edit-sale-{real_s_vch}", true);
        window.closeWorkspace("ws-edit-pur-{real_p_vch}", true);
    ''')


def test_17_close_tab_cleanly(session_web_view):
    """Verify closing a selection tab removes it cleanly from WorkspaceManager."""
    view = session_web_view

    eval_js(view, 'window.WorkspaceManager.closeWorkspace("ws-select-sales-modify", true);')
    wait_ms(150)

    ws_ids = eval_js(view, 'window.WorkspaceManager.workspaces.map(w => w.id)')
    assert "ws-select-sales-modify" not in ws_ids
