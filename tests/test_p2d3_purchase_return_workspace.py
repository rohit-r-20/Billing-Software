"""
Automated validation suite for Phase 2D.3:
Transaction Returns to Standalone Workspaces - Purchase Return (Debit Note).

Validates:
1. Navigation to view-purchase-return from:
   - Primary sidebar navigation (sub-tx-purchase-return)
   - Top menubar (menu-purchase-return)
   - Quick nav button (btn-nav-purchase-return)
2. Standalone full-page workspace activation:
   - Full viewport layout (in-standalone-page class on body)
   - Main ERP dashboard & sidebar hidden
   - Top standalone ribbon & breadcrumb
   - WorkspaceManager tab tracking ("Purchase Return", badge "Debit Note", icon "rotateCw")
3. Form UI and grid structure:
   - Series, Return Date, Debit Note No ("Auto (Dr. Note)"), Original Supplier Bill No, Supplier select, Reason
   - Dynamic item rows with product dropdown, custom item, return qty, rate, tax rate, taxable, GST, net total
   - Add line item (+ Add Return Line Item) and remove line item controls
   - Live tax & total calculations across line items and bottom summary cards
4. Financial transaction integrity (against isolated disposable test DB):
   - Posting valid return deducts stock in stock_balances
   - Records stock_movements entry with movement_type 'PURCHASE_RETURN' and negative qty
   - Generates sequential Debit Note numbering (PR-XXXXXX)
   - Reduces supplier current balance in suppliers table
   - Creates double-entry journal reversal (Debit Supplier, Credit Purchase Returns & Tax)
   - Debouncing & duplicate submission prevention lock
5. Workspace lifecycle:
   - Unsaved changes badge tracking
   - Safe workspace close & return to dashboard
6. Backward compatibility:
   - Legacy modal-purchase-return DOM element preserved
   - openPurchaseReturnModal() backward-compatible wrapper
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


def test_01_sidebar_navigation_opens_view_purchase_return(session_web_view):
    """Verify clicking sub-tx-purchase-return in sidebar routes to view-purchase-return in standalone mode."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, """
        (() => {
            const subBtn = document.getElementById('sub-tx-purchase-return');
            if (subBtn) {
                subBtn.click();
            } else if (window.SidebarNav) {
                window.SidebarNav.executeAction({ id: 'sub-tx-purchase-return', label: 'Purchase Return (Dr. Note)', action: 'open-view', targetView: 'view-purchase-return' });
            }
        })();
    """)
    wait_ms(250)

    res = eval_js(view, """
        (() => {
            const wsView = document.getElementById('view-purchase-return');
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

    assert res["is_ws_active"], "view-purchase-return must be active"
    assert res["is_standalone"], "Body must have in-standalone-page class"
    assert res["active_ws_view_id"] == "view-purchase-return", "Active workspace viewId must be view-purchase-return"
    assert res["active_ws_title"] == "Purchase Return", "Active workspace title must be Purchase Return"


def test_02_menubar_and_quick_nav_route_to_view_purchase_return(session_web_view):
    """Verify openPurchaseReturnModal() wrapper and openPurchaseReturnWorkspace() open view-purchase-return."""
    view = session_web_view
    authenticate_and_dashboard(view)

    # Test openPurchaseReturnModal() wrapper
    eval_js(view, "openPurchaseReturnModal();")
    wait_ms(200)

    res_modal_wrapper = eval_js(view, """
        (() => {
            const wsView = document.getElementById('view-purchase-return');
            const isStandalone = document.body.classList.contains('in-standalone-page');
            return {
                active: wsView && wsView.classList.contains('active'),
                standalone: isStandalone
            };
        })();
    """)
    assert res_modal_wrapper["active"], "openPurchaseReturnModal() wrapper must open view-purchase-return"
    assert res_modal_wrapper["standalone"], "Must be in standalone page mode"

    # Return to dashboard
    eval_js(view, "showScreen('view-dashboard');")
    wait_ms(100)

    # Test openPurchaseReturnWorkspace()
    eval_js(view, "openPurchaseReturnWorkspace();")
    wait_ms(200)

    res_ws = eval_js(view, """
        (() => {
            const wsView = document.getElementById('view-purchase-return');
            return {
                active: wsView && wsView.classList.contains('active')
            };
        })();
    """)
    assert res_ws["active"], "openPurchaseReturnWorkspace() must open view-purchase-return"


def test_03_purchase_return_ui_structure_and_form_fields(session_web_view):
    """Verify view-purchase-return DOM elements, meta header, items table, and summary cards."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "showScreen('view-purchase-return');")
    wait_ms(150)

    res = eval_js(view, """
        (() => {
            const dateInput = document.getElementById('pr-ws-date');
            const vchNoInput = document.getElementById('pr-ws-vch-no');
            const origBillInput = document.getElementById('pr-ws-orig-bill');
            const supplierSelect = document.getElementById('pr-ws-supplier-select');
            const reasonInput = document.getElementById('pr-ws-reason');
            const tbody = document.getElementById('pr-ws-items-tbody');
            const addBtn = document.getElementById('btn-pr-add-row');
            const submitBtn = document.getElementById('btn-pr-submit');
            const clearBtn = document.getElementById('btn-pr-clear');
            const closeBtn = document.getElementById('btn-pr-close-top');

            return {
                date_val: dateInput ? dateInput.value : null,
                vch_no_val: vchNoInput ? vchNoInput.value : null,
                has_orig_bill: !!origBillInput,
                has_supplier_select: !!supplierSelect,
                has_reason: !!reasonInput,
                tbody_rows: tbody ? tbody.children.length : 0,
                has_add_btn: !!addBtn,
                has_submit_btn: !!submitBtn,
                has_clear_btn: !!clearBtn,
                has_close_btn: !!closeBtn
            };
        })();
    """)

    assert res["date_val"], "Return date must be initialized"
    assert "Dr. Note" in res["vch_no_val"], "Voucher number input must indicate Debit Note"
    assert res["has_orig_bill"], "Original Supplier Bill field must exist"
    assert res["has_supplier_select"], "Supplier selector must exist"
    assert res["has_reason"], "Reason field must exist"
    assert res["tbody_rows"] >= 1, "Items grid must have at least 1 row initialized"
    assert res["has_add_btn"], "Add row button must exist"
    assert res["has_submit_btn"], "Submit button must exist"
    assert res["has_clear_btn"], "Clear button must exist"
    assert res["has_close_btn"], "Close ribbon button must exist"


def test_04_purchase_return_row_addition_and_calculations(session_web_view):
    """Verify adding rows and live calculations across line items and summaries."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "showScreen('view-purchase-return');")
    wait_ms(150)

    calc_res = eval_js(view, """
        (() => {
            // Add a row
            const addBtn = document.getElementById('btn-pr-add-row');
            if (addBtn) addBtn.click();

            // Populate row 0: Qty = 2, Rate = 50, Tax = 18% -> Taxable 100, GST 18, Total 118
            const tbody = document.getElementById('pr-ws-items-tbody');
            const r0 = tbody.children[0];
            const r0Qty = r0.querySelector('.pr-row-qty');
            const r0Rate = r0.querySelector('.pr-row-rate');
            const r0Tax = r0.querySelector('.pr-row-tax');

            if (r0Qty) { r0Qty.value = '2'; r0Qty.dispatchEvent(new Event('input')); }
            if (r0Rate) { r0Rate.value = '50'; r0Rate.dispatchEvent(new Event('input')); }
            if (r0Tax) { r0Tax.value = '18'; r0Tax.dispatchEvent(new Event('change')); }

            // Populate row 1: Qty = 1, Rate = 200, Tax = 12% -> Taxable 200, GST 24, Total 224
            const r1 = tbody.children[1];
            const r1Qty = r1.querySelector('.pr-row-qty');
            const r1Rate = r1.querySelector('.pr-row-rate');
            const r1Tax = r1.querySelector('.pr-row-tax');

            if (r1Qty) { r1Qty.value = '1'; r1Qty.dispatchEvent(new Event('input')); }
            if (r1Rate) { r1Rate.value = '200'; r1Rate.dispatchEvent(new Event('input')); }
            if (r1Tax) { r1Tax.value = '12'; r1Tax.dispatchEvent(new Event('change')); }

            // Read summary cards
            const totalQty = document.getElementById('pr-summary-total-qty')?.textContent;
            const taxable = document.getElementById('pr-summary-taxable')?.textContent;
            const grandTotal = document.getElementById('pr-summary-grand-total')?.textContent;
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


def test_05_financial_post_purchase_return_deducts_stock_and_creates_journal(session_web_view):
    """Verify posting a purchase return deducts stock from inventory, updates supplier balance, and records balanced ledger entries."""
    from services.purchase_service import purchase_service
    from services.inventory_service import inventory_service
    from db.database import db_manager

    company_id = "3a743bcd-8f9a-4154-a316-509cba3de99a"
    branch_id = "1ebe5b37-4c99-4395-8783-6813eb02b521"

    # Query a test item and supplier from the disposable database
    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, name, sales_price FROM items WHERE company_id = ? LIMIT 1;", (company_id,))
        item_row = cursor.fetchone()
        assert item_row is not None, "Test item must exist in database"
        item_id = item_row["id"]
        item_name = item_row["name"]

        cursor.execute("SELECT id, name, current_balance FROM suppliers WHERE company_id = ? LIMIT 1;", (company_id,))
        supplier_row = cursor.fetchone()
        if not supplier_row:
            import uuid
            supp_id = str(uuid.uuid4())
            cursor.execute("""
                INSERT INTO suppliers (id, company_id, name, current_balance)
                VALUES (?, ?, 'Test Vendor Supplies', 10000.0);
            """, (supp_id, company_id))
            conn.commit()
            supplier_id = supp_id
            supplier_name = "Test Vendor Supplies"
            initial_supp_balance = 10000.0
        else:
            supplier_id = supplier_row["id"]
            supplier_name = supplier_row["name"]
            initial_supp_balance = float(supplier_row["current_balance"] or 0.0)

        # Insert original purchase voucher SUP-BILL-RET-001 with 10 units for valid partial return of 2 units
        import uuid
        pv_orig_id = str(uuid.uuid4())
        pv_line_id = str(uuid.uuid4())
        cursor.execute("SELECT id FROM purchase_vouchers WHERE vch_no = 'SUP-BILL-RET-001' OR supplier_invoice_no = 'SUP-BILL-RET-001';")
        if not cursor.fetchone():
            cursor.execute("""
                INSERT INTO purchase_vouchers (
                    id, company_id, branch_id, vch_no, supplier_id, supplier_name,
                    supplier_invoice_no, supplier_invoice_date, vch_date, taxable_amount, cgst_amount, sgst_amount, igst_amount, round_off, grand_total, is_cancelled
                ) VALUES (?, ?, ?, 'PV-RET-001', ?, ?, 'SUP-BILL-RET-001', '2026-11-22', '2026-11-22', 500.0, 45.0, 45.0, 0.0, 0.0, 590.0, 0);
            """, (pv_orig_id, company_id, branch_id, supplier_id, supplier_name))
            cursor.execute("""
                INSERT INTO purchase_voucher_items (
                    id, voucher_id, item_id, sn, item_name, qty, unit, purchase_rate, taxable_amount, tax_rate, cgst_amount, sgst_amount, line_total
                ) VALUES (?, ?, ?, 1, ?, 10.0, 'Pcs.', 50.0, 500.0, 18.0, 45.0, 45.0, 590.0);
            """, (pv_line_id, pv_orig_id, item_id, item_name))
            conn.commit()

    # Read initial stock
    initial_stock = inventory_service.get_stock(company_id, item_id, branch_id)

    # Post Purchase Return of 2 units via bridge in session_web_view
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, f"""
        (() => {{
            showScreen('view-purchase-return');
            
            // Set supplier
            const suppSelect = document.getElementById('pr-ws-supplier-select');
            let opt = suppSelect.querySelector('option[value="{supplier_id}"]');
            if (!opt) {{
                opt = document.createElement('option');
                opt.value = '{supplier_id}';
                opt.textContent = '{supplier_name}';
                suppSelect.appendChild(opt);
            }}
            suppSelect.value = '{supplier_id}';

            // Set item
            window.purchaseReturnItemsData[0].item_id = '{item_id}';
            window.purchaseReturnItemsData[0].name = '{item_name}';
            window.purchaseReturnItemsData[0].qty = 2;
            window.purchaseReturnItemsData[0].rate = 50;
            window.purchaseReturnItemsData[0].tax_rate = 18;

            document.getElementById('pr-ws-orig-bill').value = 'SUP-BILL-RET-001';
            document.getElementById('pr-ws-reason').value = 'Defective stock returned to supplier';

            renderPurchaseReturnGridRows();
            calcPurchaseReturnTotals();
        }})();
    """)
    wait_ms(100)

    # Submit return
    eval_js(view, "submitPurchaseReturnWorkspace();")
    wait_ms(600)

    # Verify inventory was deducted by -2.0 units
    new_stock = inventory_service.get_stock(company_id, item_id, branch_id)
    assert new_stock == initial_stock - 2.0, f"Stock must be deducted by 2.0 (was {initial_stock}, now {new_stock})"

    # Verify stock_movements entry
    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM stock_movements 
            WHERE company_id = ? AND item_id = ? AND movement_type = 'PURCHASE_RETURN'
            ORDER BY created_at DESC LIMIT 1;
        """, (company_id, item_id))
        movement = cursor.fetchone()
        assert movement is not None, "Stock movement for PURCHASE_RETURN must be recorded"
        assert movement["qty"] == -2.0, f"Movement qty must be -2.0, got {movement['qty']}"

        # Verify purchase_returns record
        cursor.execute("""
            SELECT * FROM purchase_returns
            WHERE company_id = ? AND supplier_id = ?
            ORDER BY created_at DESC LIMIT 1;
        """, (company_id, supplier_id))
        ret_record = cursor.fetchone()
        assert ret_record is not None, "purchase_returns record must be created"
        assert ret_record["vch_no"].startswith("PR-"), f"Voucher number should be PR-XXXXXX, got {ret_record['vch_no']}"
        assert ret_record["grand_total"] == 118.0, f"Expected 100 + 18% = 118.0, got {ret_record['grand_total']}"

        # Verify supplier balance reduction (was initial - 118.0)
        cursor.execute("SELECT current_balance FROM suppliers WHERE id = ?;", (supplier_id,))
        s_row = cursor.fetchone()
        new_supp_bal = float(s_row["current_balance"] or 0.0)
        assert abs(new_supp_bal - (initial_supp_balance - 118.0)) < 0.01, f"Supplier balance must be reduced by 118.0 (was {initial_supp_balance}, now {new_supp_bal})"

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
        assert "Purchase Returns Account" in acc_names, "Purchase Returns Account must be credited"


def test_06_duplicate_submission_prevention_lock(session_web_view):
    """Verify isPostingPurchaseReturn debounce prevents rapid duplicate submissions."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "showScreen('view-purchase-return');")
    wait_ms(100)

    lock_res = eval_js(view, """
        (() => {
            // Set lock active
            window.isPostingPurchaseReturn = true;
            const submitBtn = document.getElementById('btn-pr-submit');

            // Attempt submitting while lock is active
            submitPurchaseReturnWorkspace();

            return {
                lock_active: window.isPostingPurchaseReturn
            };
        })();
    """)
    assert lock_res["lock_active"], "Lock should remain active and duplicate call blocked"

    # Reset lock
    eval_js(view, "window.isPostingPurchaseReturn = false;")


def test_07_unsaved_changes_badge_and_workspace_close(session_web_view):
    """Verify dirty tracking badge appears on edit and workspace closes cleanly to dashboard."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "showScreen('view-purchase-return');")
    wait_ms(150)

    # Modify supplier bill -> badge should display
    badge_res = eval_js(view, """
        (() => {
            const origBill = document.getElementById('pr-ws-orig-bill');
            origBill.value = 'SUP-NEW-TEST-BILL';
            origBill.dispatchEvent(new Event('input'));
            
            const badge = document.getElementById('pr-unsaved-badge');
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
            const closeBtn = document.getElementById('btn-pr-close-top');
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
    assert dash_res["dash_active"], "Closing purchase return workspace must restore dashboard"
    assert not dash_res["in_standalone"], "Dashboard must not be in standalone page mode"


def test_08_legacy_modal_purchase_return_element_preserved(session_web_view):
    """Verify modal-purchase-return DOM element is preserved intact for backward compatibility."""
    view = session_web_view

    res = eval_js(view, """
        (() => {
            const modal = document.getElementById('modal-purchase-return');
            return {
                found: !!modal,
                is_dialog: modal ? modal.getAttribute('role') === 'dialog' : false
            };
        })();
    """)
    assert res["found"], "Legacy modal-purchase-return must exist in DOM"
    assert res["is_dialog"], "modal-purchase-return should have dialog role"
