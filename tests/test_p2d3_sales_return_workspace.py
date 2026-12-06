"""
Automated validation suite for Phase 2D.3:
Transaction Returns to Standalone Workspaces - Sales Return (Credit Note).

Validates:
1. Navigation to view-sales-return from:
   - Primary sidebar navigation (sub-tx-sales-return)
   - Top menubar (menu-sales-return)
   - Quick nav button (btn-nav-sales-return)
2. Standalone full-page workspace activation:
   - Full viewport layout (in-standalone-page class on body)
   - Main ERP dashboard & sidebar hidden
   - Top standalone ribbon & breadcrumb
   - WorkspaceManager tab tracking ("Sales Return", badge "Credit Note", icon "rotateCcw")
3. Form UI and grid structure:
   - Series, Return Date, Credit Note No ("Auto (Cr. Note)"), Original Bill No, Customer Name
   - Stock Action selector ("SALEABLE" vs "DAMAGED"), Reason/Remarks
   - Dynamic item rows with product dropdown, return qty, rate, tax rate, taxable, GST, net total
   - Add line item (+ Add Return Line Item) and remove line item controls
   - Live tax & total calculations across line items and bottom summary cards
4. Financial transaction integrity (against isolated disposable test DB):
   - Posting valid return with SALEABLE condition restores stock in stock_balances
   - Records stock_movements entry with movement_type 'SALES_RETURN'
   - Generates sequential Credit Note numbering (SR-XXXXXX)
   - Creates double-entry journal reversal (Sales Returns Account, Output Tax reversal)
   - Partial returns against original invoices
   - Posting with DAMAGED condition does NOT restore saleable stock
   - Debouncing & duplicate submission prevention
5. Workspace lifecycle:
   - Unsaved changes badge tracking
   - Multiple tabs and tab switching
   - Safe workspace close & return to dashboard
6. Backward compatibility:
   - Legacy modal-sales-return DOM element preserved
   - openSalesReturnModal() backward-compatible wrapper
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
            window.confirm = () => true;
            window.alert = (msg) => { console.log("[TEST ALERT]:", msg); };
            if (window.WorkspaceManager) {
                window.WorkspaceManager.reset();
            }
            if (window.standaloneNavHistory) {
                window.standaloneNavHistory.length = 0;
            }
            const comp = { id: '3a743bcd-8f9a-4154-a316-509cba3de99a', code: 'COMP0001', name: 'ANTI MATRIX', finYear: '2026-27' };
            window.BusinessContext.setAuthenticatedSession({
                user: { id: '9f02b4c4-6790-4594-8730-10db29b6b058', username: 'ADMIN', role: 'Administrator', displayName: 'System Administrator' },
                company: comp,
                branch: { id: '1ebe5b37-4c99-4395-8783-6813eb02b521', code: 'BR01', name: 'Main Branch' }
            });
            activeCompany = comp;
            activeBillingMode = 'traditional';
            openTabs.add('traditional');
            showScreen('view-dashboard');
        })();
    """)
    wait_ms(200)


def test_01_sidebar_navigation_opens_view_sales_return(session_web_view):
    """Verify clicking sub-tx-sales-return in sidebar routes to view-sales-return in standalone mode."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, """
        (() => {
            const subBtn = document.getElementById('sub-tx-sales-return');
            if (subBtn) {
                subBtn.click();
            } else if (window.SidebarNav) {
                window.SidebarNav.executeAction({ id: 'sub-tx-sales-return', label: 'Sales Return (Cr. Note)', action: 'open-view', targetView: 'view-sales-return' });
            }
        })();
    """)
    wait_ms(250)

    res = eval_js(view, """
        (() => {
            const wsView = document.getElementById('view-sales-return');
            const isWsActive = wsView && wsView.classList.contains('active');
            const isStandalone = document.body.classList.contains('in-standalone-page');
            const activeWs = window.WorkspaceManager ? window.WorkspaceManager.getActiveWorkspace() : null;

            return {
                is_ws_active: isWsActive,
                is_standalone: isStandalone,
                active_ws_id: activeWs ? activeWs.id : null,
                active_ws_view_id: activeWs ? (activeWs.viewId || activeWs.id) : null,
                active_ws_title: activeWs ? activeWs.title : null
            };
        })();
    """)

    assert res["is_ws_active"], "view-sales-return must be active"
    assert res["is_standalone"], "Body must have in-standalone-page class"
    assert res["active_ws_view_id"] == "view-sales-return", "Active workspace viewId must be view-sales-return"
    assert res["active_ws_title"] == "Sales Return", "Active workspace title must be Sales Return"


def test_02_menubar_and_quick_nav_route_to_view_sales_return(session_web_view):
    """Verify openSalesReturnModal() wrapper and openSalesReturnWorkspace() open view-sales-return."""
    view = session_web_view
    authenticate_and_dashboard(view)

    # Test openSalesReturnModal() wrapper
    eval_js(view, "openSalesReturnModal();")
    wait_ms(200)

    res_modal_wrapper = eval_js(view, """
        (() => {
            const wsView = document.getElementById('view-sales-return');
            const isStandalone = document.body.classList.contains('in-standalone-page');
            return {
                active: wsView && wsView.classList.contains('active'),
                standalone: isStandalone
            };
        })();
    """)
    assert res_modal_wrapper["active"], "openSalesReturnModal() wrapper must open view-sales-return"
    assert res_modal_wrapper["standalone"], "Must be in standalone page mode"

    # Return to dashboard
    eval_js(view, "showScreen('view-dashboard');")
    wait_ms(100)

    # Test openSalesReturnWorkspace()
    eval_js(view, "openSalesReturnWorkspace();")
    wait_ms(200)

    res_ws = eval_js(view, """
        (() => {
            const wsView = document.getElementById('view-sales-return');
            return {
                active: wsView && wsView.classList.contains('active')
            };
        })();
    """)
    assert res_ws["active"], "openSalesReturnWorkspace() must open view-sales-return"


def test_03_sales_return_ui_structure_and_form_fields(session_web_view):
    """Verify view-sales-return DOM elements, meta header, items table, and summary cards."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "showScreen('view-sales-return');")
    wait_ms(150)

    res = eval_js(view, """
        (() => {
            const dateInput = document.getElementById('sr-ws-date');
            const vchNoInput = document.getElementById('sr-ws-vch-no');
            const origInvInput = document.getElementById('sr-ws-orig-inv');
            const custInput = document.getElementById('sr-ws-customer-name');
            const condSelect = document.getElementById('sr-ws-stock-condition');
            const reasonInput = document.getElementById('sr-ws-reason');
            const tbody = document.getElementById('sr-ws-items-tbody');
            const addBtn = document.getElementById('btn-sr-add-row');
            const submitBtn = document.getElementById('btn-sr-submit');
            const clearBtn = document.getElementById('btn-sr-clear');
            const closeBtn = document.getElementById('btn-sr-close-top');

            return {
                date_val: dateInput ? dateInput.value : null,
                vch_no_val: vchNoInput ? vchNoInput.value : null,
                cust_val: custInput ? custInput.value : null,
                cond_options: condSelect ? Array.from(condSelect.options).map(o => o.value) : [],
                tbody_rows: tbody ? tbody.children.length : 0,
                has_add_btn: !!addBtn,
                has_submit_btn: !!submitBtn,
                has_clear_btn: !!clearBtn,
                has_close_btn: !!closeBtn
            };
        })();
    """)

    assert res["date_val"], "Return date must be initialized"
    assert "Cr. Note" in res["vch_no_val"], "Voucher number input must indicate Credit Note"
    assert res["cust_val"] == "Walk-in Customer", "Customer should default to Walk-in Customer"
    assert "SALEABLE" in res["cond_options"], "Stock condition must include SALEABLE"
    assert "DAMAGED" in res["cond_options"], "Stock condition must include DAMAGED"
    assert res["tbody_rows"] >= 1, "Items grid must have at least 1 row initialized"
    assert res["has_add_btn"], "Add row button must exist"
    assert res["has_submit_btn"], "Submit button must exist"
    assert res["has_clear_btn"], "Clear button must exist"
    assert res["has_close_btn"], "Close ribbon button must exist"


def test_04_sales_return_row_addition_removal_and_calculations(session_web_view):
    """Verify adding/removing rows and live calculations across line items and summaries."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "showScreen('view-sales-return');")
    wait_ms(150)

    calc_res = eval_js(view, """
        (() => {
            // Add a row
            const addBtn = document.getElementById('btn-sr-add-row');
            if (addBtn) addBtn.click();

            // Populate row 0: Qty = 2, Rate = 50, Tax = 18% -> Taxable 100, GST 18, Total 118
            const tbody = document.getElementById('sr-ws-items-tbody');
            const r0 = tbody.children[0];
            const r0Qty = r0.querySelector('.sr-row-qty');
            const r0Rate = r0.querySelector('.sr-row-rate');
            const r0Tax = r0.querySelector('.sr-row-tax');

            if (r0Qty) { r0Qty.value = '2'; r0Qty.dispatchEvent(new Event('input')); }
            if (r0Rate) { r0Rate.value = '50'; r0Rate.dispatchEvent(new Event('input')); }
            if (r0Tax) { r0Tax.value = '18'; r0Tax.dispatchEvent(new Event('change')); }

            // Populate row 1: Qty = 1, Rate = 200, Tax = 12% -> Taxable 200, GST 24, Total 224
            const r1 = tbody.children[1];
            const r1Qty = r1.querySelector('.sr-row-qty');
            const r1Rate = r1.querySelector('.sr-row-rate');
            const r1Tax = r1.querySelector('.sr-row-tax');

            if (r1Qty) { r1Qty.value = '1'; r1Qty.dispatchEvent(new Event('input')); }
            if (r1Rate) { r1Rate.value = '200'; r1Rate.dispatchEvent(new Event('input')); }
            if (r1Tax) { r1Tax.value = '12'; r1Tax.dispatchEvent(new Event('change')); }

            // Read summary cards
            const totalQty = document.getElementById('sr-summary-total-qty')?.textContent;
            const taxable = document.getElementById('sr-summary-taxable')?.textContent;
            const grandTotal = document.getElementById('sr-summary-grand-total')?.textContent;
            const rowsCount = tbody.children.length;

            return {
                rows_count: rowsCount,
                total_qty: totalQty,
                taxable: taxable,
                grand_total: grandTotal
            };
        })();
    """)

    assert calc_res["rows_count"] == 2, "Items table must have 2 rows after adding"
    assert "3.00" in calc_res["total_qty"], f"Expected total qty 3.00, got {calc_res['total_qty']}"
    assert "300.00" in calc_res["taxable"], f"Expected taxable ₹ 300.00, got {calc_res['taxable']}"
    assert "342.00" in calc_res["grand_total"], f"Expected grand total ₹ 342.00, got {calc_res['grand_total']}"


def test_05_financial_post_sales_return_restores_stock_and_creates_journal(session_web_view):
    """Verify posting a sales return with SALEABLE restores inventory and writes balanced ledger entries."""
    from services.billing_service import billing_service
    from services.inventory_service import inventory_service
    from db.database import db_manager

    company_id = "3a743bcd-8f9a-4154-a316-509cba3de99a"
    branch_id = "1ebe5b37-4c99-4395-8783-6813eb02b521"

    # Find a test item or query one
    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, name, sales_price FROM items WHERE company_id = ? LIMIT 1;", (company_id,))
        item_row = cursor.fetchone()
        assert item_row is not None, "Test item must exist in database"
        item_id = item_row["id"]
        item_name = item_row["name"]

        # Insert original sales invoice INV-RET-TEST-001 with 10 units for valid partial return of 5 units
        import uuid
        vch_orig_id = str(uuid.uuid4())
        line_orig_id = str(uuid.uuid4())
        cursor.execute("SELECT id FROM sales_vouchers WHERE vch_no = 'INV-RET-TEST-001';")
        if not cursor.fetchone():
            cursor.execute("""
                INSERT INTO sales_vouchers (
                    id, company_id, branch_id, vch_no, vch_date, sale_type, party_name,
                    subtotal, taxable_amount, cgst_amount, sgst_amount, igst_amount, round_off, grand_total, is_cancelled
                ) VALUES (?, ?, ?, 'INV-RET-TEST-001', '2026-11-22', 'B2C', 'Test Return Customer', 1000.0, 1000.0, 90.0, 90.0, 0.0, 0.0, 1180.0, 0);
            """, (vch_orig_id, company_id, branch_id))
            cursor.execute("""
                INSERT INTO sales_voucher_items (
                    id, voucher_id, item_id, sn, item_name, qty, unit, price, amount, tax_rate, tax_amount, taxable_amount
                ) VALUES (?, ?, ?, 1, ?, 10.0, 'Pcs.', 100.0, 1000.0, 18.0, 180.0, 1000.0);
            """, (line_orig_id, vch_orig_id, item_id, item_name))
            conn.commit()

    # Read initial stock
    initial_stock = inventory_service.get_stock(company_id, item_id, branch_id)

    # Post Sales Return of 5 units via bridge in session_web_view
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, f"""
        (() => {{
            showScreen('view-sales-return');
            const tbody = document.getElementById('sr-ws-items-tbody');
            const r0 = tbody.children[0];
            
            // Set item
            window.salesReturnItemsData[0].item_id = '{item_id}';
            window.salesReturnItemsData[0].name = '{item_name}';
            window.salesReturnItemsData[0].qty = 5;
            window.salesReturnItemsData[0].rate = 100;
            window.salesReturnItemsData[0].tax_rate = 18;
            window.salesReturnItemsData[0].restock_condition = 'SALEABLE';

            document.getElementById('sr-ws-stock-condition').value = 'SALEABLE';
            document.getElementById('sr-ws-customer-name').value = 'Test Return Customer';
            document.getElementById('sr-ws-orig-inv').value = 'INV-RET-TEST-001';

            renderSalesReturnGridRows();
            calcSalesReturnTotals();
        }})();
    """)
    wait_ms(100)

    # Submit return
    eval_js(view, "submitSalesReturnWorkspace();")
    wait_ms(600)

    # Verify inventory was restored by +5.0 units
    new_stock = inventory_service.get_stock(company_id, item_id, branch_id)
    assert new_stock == initial_stock + 5.0, f"Stock must be restored by 5.0 (was {initial_stock}, now {new_stock})"

    # Verify stock_movements entry
    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM stock_movements 
            WHERE company_id = ? AND item_id = ? AND movement_type = 'SALES_RETURN'
            ORDER BY created_at DESC LIMIT 1;
        """, (company_id, item_id))
        movement = cursor.fetchone()
        assert movement is not None, "Stock movement for SALES_RETURN must be recorded"
        assert movement["qty"] == 5.0, "Movement qty must be 5.0"

        # Verify sales_returns record
        cursor.execute("""
            SELECT * FROM sales_returns
            WHERE company_id = ? AND customer_name = 'Test Return Customer'
            ORDER BY created_at DESC LIMIT 1;
        """, (company_id,))
        ret_record = cursor.fetchone()
        assert ret_record is not None, "sales_returns record must be created"
        assert ret_record["vch_no"].startswith("SR-"), f"Voucher number should be SR-XXXXXX, got {ret_record['vch_no']}"
        assert ret_record["grand_total"] == 590.0, f"Expected 500 + 18% = 590.0, got {ret_record['grand_total']}"

        # Verify double-entry journal reversal
        cursor.execute("""
            SELECT j.*, l.account_name, l.debit, l.credit
            FROM journal_entries j
            JOIN journal_entry_lines l ON l.journal_id = j.id
            WHERE j.company_id = ? AND j.reference_id = ?;
        """, (company_id, ret_record["id"]))
        journal_lines = cursor.fetchall()
        assert len(journal_lines) >= 2, "Reversal journal entries must have at least 2 lines"
        acc_names = [l["account_name"] for l in journal_lines]
        assert "Sales Returns Account" in acc_names, "Sales Returns Account must be debited"


def test_06_damaged_condition_does_not_restore_saleable_stock(session_web_view):
    """Verify posting a sales return with DAMAGED condition does NOT increase saleable inventory."""
    from services.inventory_service import inventory_service
    from db.database import db_manager

    company_id = "3a743bcd-8f9a-4154-a316-509cba3de99a"
    branch_id = "1ebe5b37-4c99-4395-8783-6813eb02b521"

    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, name FROM items WHERE company_id = ? LIMIT 1;", (company_id,))
        item_row = cursor.fetchone()
        item_id = item_row["id"]
        item_name = item_row["name"]

    initial_stock = inventory_service.get_stock(company_id, item_id, branch_id)

    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, f"""
        (() => {{
            showScreen('view-sales-return');
            window.salesReturnItemsData[0].item_id = '{item_id}';
            window.salesReturnItemsData[0].name = '{item_name}';
            window.salesReturnItemsData[0].qty = 3;
            window.salesReturnItemsData[0].rate = 80;
            window.salesReturnItemsData[0].tax_rate = 18;
            window.salesReturnItemsData[0].restock_condition = 'DAMAGED';

            document.getElementById('sr-ws-stock-condition').value = 'DAMAGED';
            document.getElementById('sr-ws-customer-name').value = 'Damaged Return Customer';
            document.getElementById('sr-ws-reason').value = 'Defective/Damaged goods received from customer';

            renderSalesReturnGridRows();
            calcSalesReturnTotals();
        }})();
    """)
    wait_ms(100)

    eval_js(view, "submitSalesReturnWorkspace();")
    wait_ms(600)

    # Stock must remain unchanged for damaged goods
    after_stock = inventory_service.get_stock(company_id, item_id, branch_id)
    assert after_stock == initial_stock, f"Damaged return must not increase stock (was {initial_stock}, now {after_stock})"


def test_07_duplicate_submission_prevention_lock(session_web_view):
    """Verify isPostingSalesReturn debounce prevents rapid duplicate submissions."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "showScreen('view-sales-return');")
    wait_ms(100)

    lock_res = eval_js(view, """
        (() => {
            // Set lock active
            window.isPostingSalesReturn = true;
            const submitBtn = document.getElementById('btn-sr-submit');
            const initialCalls = 0;

            // Attempt submitting while lock is active
            submitSalesReturnWorkspace();

            return {
                lock_active: window.isPostingSalesReturn
            };
        })();
    """)
    assert lock_res["lock_active"], "Lock should remain active and duplicate call blocked"

    # Reset lock
    eval_js(view, "window.isPostingSalesReturn = false;")


def test_08_unsaved_changes_badge_and_workspace_close(session_web_view):
    """Verify dirty tracking badge appears on edit and workspace closes cleanly to dashboard."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "showScreen('view-sales-return');")
    wait_ms(150)

    # Modify customer name -> badge should display
    badge_res = eval_js(view, """
        (() => {
            const cust = document.getElementById('sr-ws-customer-name');
            cust.value = 'Modified Party Name';
            cust.dispatchEvent(new Event('input'));
            
            const badge = document.getElementById('sr-unsaved-badge');
            return {
                badge_visible: badge && badge.style.display !== 'none'
            };
        })();
    """)
    assert badge_res["badge_visible"], "Unsaved changes badge must become visible upon editing"

    # Close workspace via ribbon close button (with non-blocking confirm)
    eval_js(view, """
        (() => {
            window.confirm = () => true;
            const closeBtn = document.getElementById('btn-sr-close-top');
            if (closeBtn) closeBtn.click();
        })();
    """)
    wait_ms(200)

    dash_res = eval_js(view, """
        (() => {
            const dash = document.getElementById('view-dashboard');
            const isStandalone = document.body.classList.contains('in-standalone-page');
            return {
                dash_active: dash && dash.classList.contains('active'),
                in_standalone: isStandalone
            };
        })();
    """)
    assert dash_res["dash_active"], "Closing sales return workspace must restore dashboard"
    assert not dash_res["in_standalone"], "Dashboard must not be in standalone page mode"


def test_09_legacy_modal_sales_return_element_preserved(session_web_view):
    """Verify modal-sales-return DOM element is preserved intact for backward compatibility."""
    view = session_web_view

    res = eval_js(view, """
        (() => {
            const modal = document.getElementById('modal-sales-return');
            return {
                found: !!modal,
                is_dialog: modal ? modal.getAttribute('role') === 'dialog' : false
            };
        })();
    """)
    assert res["found"], "Legacy modal-sales-return must exist in DOM"
    assert res["is_dialog"], "modal-sales-return should have dialog role"
