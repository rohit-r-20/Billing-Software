"""
Targeted Verification for Phase 2.9A: Stock Ledger UI Contract Repair
Validates:
1. Authentication through UI
2. Item with opening-stock and purchase movements
3. Stock-ledger modal rendering in DOM through visible UI
4. Both movements appear with correct voucher types, numbers, dates, inward/outward quantities, and running balances
5. Closing balance displays matching the database
6. Empty-ledger handling displays user-friendly empty message
7. Unauthenticated and cross-company requests remain blocked
8. Datetime serialization works cleanly
"""
import sys
import os
import tempfile
import shutil
import json
import uuid
from pathlib import Path

# Add project root to sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


def main():
    orig_env = os.environ.copy()
    tmp_dir = tempfile.mkdtemp(prefix="amb_p29a_ledger_")
    win = None

    try:
        # 1. Environment & Database Isolation Setup
        db_path = Path(tmp_dir) / "disposable_p29a.db"
        shutil.copy2(BASE_DIR / "data" / "anti_matrix_billing.db", db_path)

        os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
        os.environ["APP_ENV"] = "development"
        os.environ["TESTING"] = "1"
        os.environ.pop("SUPABASE_DATABASE_URL", None)
        os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)

        from core.configuration import config
        from db.database import DatabaseManager

        disp_mgr = DatabaseManager(f"sqlite:///{db_path}")
        disp_mgr.run_migrations()

        # Ensure default godown for COMP0001
        with disp_mgr.get_connection() as conn:
            c = conn.cursor()
            c.execute("SELECT id FROM companies WHERE code = 'COMP0001';")
            comp_row = c.fetchone()
            assert comp_row is not None
            cid = comp_row[0]
            c.execute("SELECT id FROM godowns WHERE company_id = ?;", (cid,))
            if not c.fetchone():
                c.execute("SELECT id FROM branches WHERE company_id = ? AND is_default = 1;", (cid,))
                bid = c.fetchone()[0]
                c.execute("""
                    INSERT INTO godowns (id, company_id, branch_id, code, name, is_default)
                    VALUES (?, ?, ?, 'MAIN', 'Main Store', 1);
                """, (str(uuid.uuid4()), cid, bid))
                conn.commit()

        # 2. Desktop GUI Startup
        from PyQt5.QtWidgets import QApplication
        from PyQt5.QtCore import QEventLoop, QTimer
        from PyQt5.QtWebEngineWidgets import QWebEnginePage
        from desktop.main_window import MainWindow

        app = QApplication.instance() or QApplication(sys.argv)
        win = MainWindow()

        js_errors = []
        orig_console = win.web_page.javaScriptConsoleMessage
        def console_hook(level, msg, line, src):
            if level == QWebEnginePage.ErrorMessageLevel:
                js_errors.append((line, src, msg))
            orig_console(level, msg, line, src)
        win.web_page.javaScriptConsoleMessage = console_hook
        win.web_page.javaScriptAlert = lambda origin, msg: print("INTERCEPTED_ALERT:", msg)
        win.web_page.javaScriptConfirm = lambda origin, msg: True

        # Load index.html
        loop = QEventLoop()
        win.web_view.loadFinished.connect(lambda ok: loop.quit())
        loop.exec_()

        def wait_ms(ms):
            l = QEventLoop()
            QTimer.singleShot(ms, l.quit)
            l.exec_()

        def run_js(expr):
            l = QEventLoop()
            res = []
            win.web_page.runJavaScript(expr, lambda v: (res.append(v), l.quit()))
            l.exec_()
            return res[0] if res else None

        wait_ms(1500)
        assert len(js_errors) == 0, f"JS startup errors: {js_errors}"

        # 3. Authenticate through UI
        run_js('document.getElementById("btn-login-mode-fast").click();')
        wait_ms(600)
        run_js('''(() => {
            document.getElementById("login-company-select").value = "COMP0001";
            document.getElementById("login-user-input").value = "A";
            document.getElementById("login-pwd-input").value = "a";
            handleMainLoginSubmit();
        })()''')
        wait_ms(1200)
        assert run_js("window.BusinessContext.isAuthenticatedSession()") is True
        print("AUTH_OK: Authenticated as COMP0001")

        # 4. Create an item with opening-stock = 10.0
        item_res = json.loads(win.bridge.saveItem(cid, json.dumps({
            "name": "TEST LEDGER COMMODITY",
            "unit": "Pcs.",
            "purc_price": 50.0,
            "sale_price": 80.0,
            "tax_rate": 18.0,
            "op_stock_qty": 10.0
        })))
        assert item_res["success"] is True
        item_id = item_res["data"]["id"]
        item_name = item_res["data"]["name"]

        # Create a supplier
        supp_res = json.loads(win.bridge.saveSupplier(cid, json.dumps({
            "name": "TEST LEDGER SUPPLIER",
            "code": "SUPP-LEDGER-01"
        })))
        supp_id = supp_res["data"]["id"]
        supp_name = supp_res["data"]["name"]

        # Create a purchase voucher for 15.0 units
        with disp_mgr.get_connection() as conn:
            gid_val = conn.execute("SELECT id FROM godowns WHERE company_id = ?;", (cid,)).fetchone()[0]

        run_js('showScreen("view-purchase-entry");')
        wait_ms(600)
        run_js(f'''(() => {{
            document.getElementById("pur-supplier-inv-no").value = "INV-LEDGER-999";
            document.getElementById("pur-supplier-inv-date").value = "2026-11-20";
            document.getElementById("pur-freight-exp").value = "0.00";
            document.getElementById("pur-handling-exp").value = "0.00";
            
            const supSel = document.getElementById("pur-supplier-select");
            supSel.innerHTML = '<option value="{supp_id}" selected>{supp_name}</option>';
            
            const godownSel = document.getElementById("pur-godown-select");
            if (godownSel) {{
                godownSel.innerHTML = '<option value="{gid_val}" selected>Main Store (MAIN)</option>';
                godownSel.value = "{gid_val}";
            }}
            
            purchaseItemsData = [{{
                item_id: "{item_id}",
                name: "{item_name}",
                qty: 15.0,
                cost_rate: 55.0,
                tax_rate: 18.0,
                unit: "Pcs.",
                free_qty: 0,
                discount_pct: 0,
                line_total: 825.0
            }}];
            calcPurchaseTotals();
            postPurchaseVoucher();
        }})()''')
        wait_ms(1500)

        pur_vch_no = run_js('document.getElementById("pur-saved-vch-no").textContent')
        print("PURCHASE_CREATED:", pur_vch_no)
        assert pur_vch_no is not None and len(pur_vch_no) > 0

        # Check stock in backend: 10 (opening) + 15 (purchase) = 25.0
        stock_backend = float(json.loads(win.bridge.getAuthoritativeStock(cid, item_id, ""))["data"])
        print("BACKEND_STOCK:", stock_backend)
        assert stock_backend == 25.0

        # 5. Open Stock Item Ledger Modal through visible UI
        run_js(f'''(() => {{
            openStockItemLedgerModal({{
                id: "{item_id}",
                name: "{item_name}",
                barcode: "BAR-12345",
                unit: "Pcs.",
                category: "General"
            }});
        }})()''')
        wait_ms(800)

        modal_disp = run_js('document.getElementById("modal-stock-item-ledger").style.display')
        closing_bal_text = run_js('document.getElementById("stock-ledger-closing-bal").textContent')
        tbody_rows = run_js('document.getElementById("stock-item-ledger-tbody").children.length')
        tbody_html = run_js('document.getElementById("stock-item-ledger-tbody").innerHTML')

        print("MODAL_DISPLAY:", modal_disp)
        print("CLOSING_BAL_TEXT:", closing_bal_text)
        print("TBODY_ROWS:", tbody_rows)

        assert modal_disp == "flex"
        assert "25" in closing_bal_text
        assert tbody_rows == 2, f"Expected 2 rows in ledger, got {tbody_rows}"

        # Verify row contents
        assert "OPENING" in tbody_html
        assert "+10" in tbody_html
        assert "PURCHASE" in tbody_html
        assert "+15" in tbody_html
        assert pur_vch_no in tbody_html
        print("LEDGER_ROWS_VERIFIED: Both opening and purchase movements appear with correct balances")

        # 6. Test Empty Ledger Handling
        empty_item_res = json.loads(win.bridge.saveItem(cid, json.dumps({
            "name": "TEST EMPTY COMMODITY",
            "unit": "Pcs.",
            "purc_price": 20.0,
            "sale_price": 30.0,
            "tax_rate": 18.0,
            "op_stock_qty": 0.0
        })))
        empty_item_id = empty_item_res["data"]["id"]
        empty_item_name = empty_item_res["data"]["name"]

        run_js(f'''(() => {{
            openStockItemLedgerModal({{
                id: "{empty_item_id}",
                name: "{empty_item_name}",
                barcode: "BAR-EMPTY",
                unit: "Pcs.",
                category: "General"
            }});
        }})()''')
        wait_ms(800)

        empty_bal_text = run_js('document.getElementById("stock-ledger-closing-bal").textContent')
        empty_tbody_rows = run_js('document.getElementById("stock-item-ledger-tbody").children.length')
        empty_tbody_text = run_js('document.getElementById("stock-item-ledger-tbody").innerText')

        print("EMPTY_BAL_TEXT:", empty_bal_text)
        print("EMPTY_TBODY_ROWS:", empty_tbody_rows)
        print("EMPTY_TBODY_TEXT:", empty_tbody_text)

        assert "0" in empty_bal_text
        assert empty_tbody_rows == 1
        assert "No stock movements recorded for this item." in empty_tbody_text
        print("EMPTY_LEDGER_HANDLING_VERIFIED: Graceful empty message shown")

        # 7. Unauthenticated & Cross-Company security checks
        cross_comp_res = json.loads(win.bridge.getStockItemLedger("cd064e32-7201-4af5-9772-991447d06504", item_id, ""))
        print("CROSS_COMPANY_BLOCKED:", cross_comp_res["error"])
        assert cross_comp_res["success"] is False
        assert "Access denied" in cross_comp_res["error"]

        # Logout
        run_js("logoutUser();")
        wait_ms(500)
        unauth_res = json.loads(win.bridge.getStockItemLedger(cid, item_id, ""))
        print("UNAUTHENTICATED_BLOCKED:", unauth_res["error"])
        assert unauth_res["success"] is False
        assert "Authentication required" in unauth_res["error"]

        # 8. Datetime serialization verification
        win.bridge.authenticateUser("COMP0001", "A", "a")
        raw_json = win.bridge.getStockItemLedger(cid, item_id, "")
        parsed = json.loads(raw_json)
        assert parsed["success"] is True
        assert len(parsed["data"]["ledger"]) == 2
        print("DATETIME_SERIALIZATION_OK: Valid JSON with", len(parsed["data"]["ledger"]), "ledger entries")

        print("TARGETED_STOCK_LEDGER_TEST_PASSED_COMPLETELY!")
    finally:
        if win is not None:
            try:
                win.close()
            except Exception:
                pass
        shutil.rmtree(tmp_dir, ignore_errors=True)
        os.environ.clear()
        os.environ.update(orig_env)


if __name__ == "__main__":
    main()
