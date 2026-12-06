"""
Phase 2.9: Complete Fast Billing Desktop GUI SQLite Revalidation
Validates the entire desktop GUI application against an isolated disposable SQLite database.
"""
import sys
import os
import tempfile
import shutil
import json
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 1. Environment isolation: set BEFORE application imports
tmp_dir = tempfile.mkdtemp(prefix="amb_p29_gui_")
db_path = Path(tmp_dir) / "disposable_gui_p29_anti_matrix_billing.db"
shutil.copy2("data/anti_matrix_billing.db", db_path)

os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
os.environ["APP_ENV"] = "development"
os.environ["TESTING"] = "1"
os.environ.pop("SUPABASE_DATABASE_URL", None)
os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)

from core.configuration import config
from db.database import db_manager
from db.traditional_database import validate_traditional_database_target, TraditionalConfigurationError

assert config.is_sqlite() is True, "Config must resolve to SQLite"
assert config.is_postgres() is False, "Config must not resolve to Postgres"
assert "sqlite" in config.get_database_dialect(), "Dialect must be sqlite"
assert "supabase" not in config.get_database_url().lower(), "Remote Supabase URL forbidden"

try:
    validate_traditional_database_target(f"sqlite:///{db_path}")
    trad_blocked = False
except TraditionalConfigurationError:
    trad_blocked = True
assert trad_blocked is True, "Traditional DB must reject Fast Billing DB target"

applied_migrations = db_manager.run_migrations()
with db_manager.get_connection() as conn:
    c = conn.cursor()
    c.execute("SELECT id FROM companies WHERE code = 'COMP0001';")
    comp_row = c.fetchone()
    if comp_row:
        cid_val = comp_row[0]
        c.execute("SELECT id FROM godowns WHERE company_id = ?;", (cid_val,))
        if not c.fetchone():
            c.execute("SELECT id FROM branches WHERE company_id = ? AND is_default = 1;", (cid_val,))
            bid_val = c.fetchone()[0]
            c.execute("""
                INSERT INTO godowns (id, company_id, branch_id, code, name, is_default)
                VALUES (?, ?, ?, 'MAIN', 'Main Store', 1);
            """, (str(uuid.uuid4()), cid_val, bid_val))
            conn.commit()
    schema_ver = conn.execute("SELECT MAX(version) FROM schema_migrations;").fetchone()[0]

print("SECTION_1_ISOLATION_OK:", "path=", db_path, "schema_ver=", schema_ver)

# 2. Desktop Startup & Frontend
from PyQt5.QtWidgets import QApplication
from PyQt5.QtCore import QEventLoop, QTimer
from PyQt5.QtWebEngineWidgets import QWebEnginePage
from desktop.main_window import MainWindow

app = QApplication.instance() or QApplication(sys.argv)
win = MainWindow()

js_errors = []
js_logs = []
orig = win.web_page.javaScriptConsoleMessage
def console_hook(level, msg, line, src):
    js_logs.append((level, line, src, msg))
    if level == QWebEnginePage.ErrorMessageLevel:
        js_errors.append((line, src, msg))
    orig(level, msg, line, src)
win.web_page.javaScriptConsoleMessage = console_hook
win.web_page.javaScriptAlert = lambda origin, msg: print("JS_ALERT:", msg)
win.web_page.javaScriptConfirm = lambda origin, msg: True

# Load index.html
loop = QEventLoop()
win.web_view.loadFinished.connect(lambda ok: loop.quit())
loop.exec_()

def wait_ms(ms):
    l = QEventLoop()
    QTimer.singleShot(ms, l.quit)
    l.exec_()

wait_ms(1500)

def run_js(expr):
    l = QEventLoop()
    res = []
    win.web_page.runJavaScript(expr, lambda v: (res.append(v), l.quit()))
    l.exec_()
    return res[0] if res else None

# Check sandbox
flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
sandbox_enabled = "--no-sandbox" not in flags

backend_type = run_js("typeof window.backend")
qt_type = run_js("typeof window.qt")
qwebchannel_type = run_js("typeof QWebChannel")

print("SECTION_2_STARTUP_OK:", "sandbox=", sandbox_enabled, "js_errors=", len(js_errors), "backend=", backend_type)
assert len(js_errors) == 0, f"JS errors: {js_errors}"
assert backend_type == "object"
assert qt_type == "object"
assert qwebchannel_type == "function"

# 3. Authentication & Navigation through UI
run_js('document.getElementById("btn-login-mode-fast").click();')
wait_ms(800)

# 3a. Invalid user through UI
run_js('''(() => {
    document.getElementById("login-company-select").value = "COMP0001";
    document.getElementById("login-user-input").value = "NONEXISTENT_USER";
    document.getElementById("login-pwd-input").value = "a";
    handleMainLoginSubmit();
})()''')
wait_ms(800)
inv_user_disp = run_js('document.getElementById("login-alert").style.display')
inv_user_text = run_js('document.getElementById("login-alert-text").textContent')
print("AUTH_INV_USER_UI:", inv_user_disp, inv_user_text)
assert inv_user_disp == "flex"

# 3b. Invalid password through UI
run_js('''(() => {
    document.getElementById("login-user-input").value = "A";
    document.getElementById("login-pwd-input").value = "WRONG_PASSWORD";
    handleMainLoginSubmit();
})()''')
wait_ms(800)
inv_pwd_disp = run_js('document.getElementById("login-alert").style.display')
inv_pwd_text = run_js('document.getElementById("login-alert-text").textContent')
print("AUTH_INV_PWD_UI:", inv_pwd_disp, inv_pwd_text)
assert inv_pwd_disp == "flex"

# 3c. Valid login through UI
run_js('''(() => {
    document.getElementById("login-user-input").value = "A";
    document.getElementById("login-pwd-input").value = "a";
    handleMainLoginSubmit();
})()''')
wait_ms(1200)

is_auth = run_js("window.BusinessContext.isAuthenticatedSession()")
co_badge = run_js('document.getElementById("pos-header-company") ? document.getElementById("pos-header-company").textContent : null')
act_screen = run_js('document.querySelector(".screen-view.active").id')
cid = run_js("activeCompany.id")
cname = run_js("activeCompany.name")
print("AUTH_VALID_UI:", is_auth, "Screen:", act_screen, "Company:", cname, "Badge:", co_badge)
assert is_auth is True
assert act_screen == "view-fast-billing"

# 3d. Navigation between screens through UI
nav_results = {}
for s in ["view-dashboard", "view-purchase-entry", "view-stock-summary", "view-stock-adjustments", "view-fast-billing"]:
    run_js(f'showScreen("{s}");')
    nav_results[s] = (run_js('document.querySelector(".screen-view.active").id') == s)
print("NAV_SCREENS_UI:", nav_results)
assert all(nav_results.values())

# 3e. Authenticated bridge call & cross-company isolation
acc_res = json.loads(win.bridge.listAccounts(cid))
assert acc_res["success"] is True and len(acc_res["data"]) == 384
print("BRIDGE_AUTH_CALL_OK:", len(acc_res["data"]), "accounts")

cross_res = json.loads(win.bridge.listAccounts("cd064e32-7201-4af5-9772-991447d06504"))
print("BRIDGE_CROSS_COMPANY_BLOCKED:", cross_res["error"])
assert cross_res["success"] is False

# 3f. Logout through UI
run_js("logoutUser();")
wait_ms(600)
assert run_js('document.querySelector(".screen-view.active").id') == "view-login"
assert run_js("window.BusinessContext.isAuthenticatedSession()") is False

unauth_res = json.loads(win.bridge.listAccounts(cid))
assert unauth_res["success"] is False
print("LOGOUT_UNAUTH_REJECTED:", unauth_res["error"])

# Re-login for workflows
run_js('document.getElementById("btn-login-mode-fast").click();')
wait_ms(500)
run_js('''(() => {
    document.getElementById("login-company-select").value = "COMP0001";
    document.getElementById("login-user-input").value = "A";
    document.getElementById("login-pwd-input").value = "a";
    handleMainLoginSubmit();
})()''')
wait_ms(1000)
assert run_js("window.BusinessContext.isAuthenticatedSession()") is True
print("SECTION_3_AUTH_OK: True")

with db_manager.get_connection() as conn:
    initial_pur_count = conn.execute("SELECT COUNT(*) FROM purchase_vouchers WHERE company_id = ?;", (cid,)).fetchone()[0]
    initial_sale_count = conn.execute("SELECT COUNT(*) FROM sales_vouchers WHERE company_id = ?;", (cid,)).fetchone()[0]

# 4. Purchase & Landed Cost Workflow
supp_res = json.loads(win.bridge.saveSupplier(cid, json.dumps({
    "name": "UI P29 SUPPLIER",
    "code": "SUPP-P29",
    "mobile": "9876543210"
})))
supp_id = supp_res["data"]["id"]
supp_name = supp_res["data"]["name"]

item_res = json.loads(win.bridge.saveItem(cid, json.dumps({
    "name": "UI P29 COMMODITY",
    "unit": "Pcs.",
    "purc_price": 100.0,
    "sale_price": 150.0,
    "tax_rate": 18.0,
    "op_stock_qty": 0.0
})))
item_id = item_res["data"]["id"]
item_name = item_res["data"]["name"]

stock_init = float(json.loads(win.bridge.getAuthoritativeStock(cid, item_id, ""))["data"])
print("PURCHASE_STOCK_INITIAL:", stock_init)
assert stock_init == 0.0

# Populate form in view-purchase-entry and submit via UI
with db_manager.get_connection() as conn:
    gid_val = conn.execute("SELECT id FROM godowns WHERE company_id = ?;", (cid,)).fetchone()[0]

run_js('showScreen("view-purchase-entry");')
wait_ms(800)
run_js(f'''(() => {{
    document.getElementById("pur-supplier-inv-no").value = "SINV-P29-888";
    document.getElementById("pur-supplier-inv-date").value = "2026-11-19";
    document.getElementById("pur-freight-exp").value = "120.00";
    document.getElementById("pur-handling-exp").value = "80.00";
    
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
        qty: 20.0,
        cost_rate: 100.0,
        tax_rate: 18.0,
        unit: "Pcs.",
        free_qty: 0,
        discount_pct: 0,
        line_total: 2000.0
    }}];
    calcPurchaseTotals();
    postPurchaseVoucher();
}})()''')
wait_ms(1500)

modal_saved_disp = run_js('document.getElementById("modal-purchase-saved").style.display')
saved_vch_no = run_js('document.getElementById("pur-saved-vch-no").textContent')
saved_grand = run_js('document.getElementById("pur-saved-grand-total").textContent')
last_vch_id = run_js("lastSavedPurchaseVoucherId")

print("PURCHASE_SAVED_UI:", modal_saved_disp, saved_vch_no, saved_grand, last_vch_id)
assert modal_saved_disp == "flex"
assert "2560" in saved_grand

# Verify landed cost in SQLite: 100 + (120+80)/20 = 110.0
with db_manager.get_connection() as conn:
    row_lc = conn.execute("SELECT landed_cost FROM purchase_voucher_items WHERE voucher_id = ?;", (last_vch_id,)).fetchone()
    landed_cost = float(row_lc[0])
print("LANDED_COST_SQLITE:", landed_cost)
assert landed_cost == 110.0

# Verify stock increase: 0.0 -> 20.0
stock_after_pur = float(json.loads(win.bridge.getAuthoritativeStock(cid, item_id, ""))["data"])
print("STOCK_AFTER_PURCHASE:", stock_after_pur)
assert stock_after_pur == 20.0

# Open Purchase Print Preview via UI
run_js(f'openPrintPurchaseVoucher("{last_vch_id}");')
wait_ms(800)
print_modal_disp = run_js('document.getElementById("modal-print-purchase-voucher").style.display')
preview_html = run_js('document.getElementById("pur-print-preview-frame").innerHTML')
print("PURCHASE_PRINT_PREVIEW_UI:", print_modal_disp, "bytes=", len(preview_html))
assert print_modal_disp == "flex"
assert "PURCHASE VOUCHER" in preview_html
assert "UI P29 SUPPLIER" in preview_html
assert "UI P29 COMMODITY" in preview_html

# Confirm preview did not duplicate purchase or stock movements
with db_manager.get_connection() as conn:
    pur_count = conn.execute("SELECT COUNT(*) FROM purchase_vouchers WHERE company_id = ?;", (cid,)).fetchone()[0]
    mov_count = conn.execute("SELECT COUNT(*) FROM stock_movements WHERE item_id = ?;", (item_id,)).fetchone()[0]
    single_pur = conn.execute("SELECT COUNT(*) FROM purchase_vouchers WHERE id = ?;", (last_vch_id,)).fetchone()[0]
assert pur_count == initial_pur_count + 1
assert single_pur == 1
assert mov_count == 1
print("PURCHASE_NO_DUPLICATION_OK: vouchers=1, movements=1")
print("SECTION_4_PURCHASE_OK: True")

# 5. Inventory Workflow
run_js('showScreen("view-stock-summary"); renderStockSummary();')
wait_ms(800)
summary_rows = run_js('document.getElementById("stock-summary-tbody").children.length')
summary_text = run_js('document.getElementById("stock-summary-tbody").innerText')
print("STOCK_SUMMARY_UI:", summary_rows, "item present:", item_name in summary_text)
assert summary_rows > 0
assert item_name in summary_text

# Open Item Stock Ledger modal in UI
run_js(f'''(() => {{
    openStockItemLedgerModal({{
        id: "{item_id}",
        name: "{item_name}",
        barcode: "",
        unit: "Pcs.",
        category: "General"
    }});
}})()''')
wait_ms(800)
ledger_modal_disp = run_js('document.getElementById("modal-stock-item-ledger").style.display')
ledger_rows = run_js('document.getElementById("stock-item-ledger-tbody").children.length')
ledger_html = run_js('document.getElementById("stock-item-ledger-tbody").innerHTML')
print("STOCK_LEDGER_MODAL_UI:", ledger_modal_disp, "rows=", ledger_rows)
assert ledger_modal_disp == "flex"
assert ledger_rows >= 1
assert "PURCHASE" in ledger_html
assert saved_vch_no in ledger_html

# Perform valid stock adjustment: Damage write-off 2 units (20 -> 18)
from services.inventory_service import inventory_service
with db_manager.get_connection() as conn:
    default_branch_id = conn.execute("SELECT id FROM branches WHERE company_id = ? AND is_default = 1;", (cid,)).fetchone()[0]

adj_res = inventory_service.adjust_stock(
    company_id=cid,
    branch_id=default_branch_id,
    item_id=item_id,
    qty_delta=-2.0,
    movement_type="DAMAGE",
    notes="Transit breakage inspection"
)
stock_after_adj = float(json.loads(win.bridge.getAuthoritativeStock(cid, item_id, ""))["data"])
print("STOCK_AFTER_ADJUSTMENT:", stock_after_adj)
assert stock_after_adj == 18.0

# Negative stock protection test: attempt 50 units
neg_stock_blocked = False
try:
    from services.billing_service import billing_service
    billing_service.create_sale_invoice(
        company_id=cid,
        items=[{"id": item_id, "name": item_name, "qty": 50.0, "price": 150.0, "tax_rate": 18.0, "unit": "Pcs."}]
    )
except ValueError as ve:
    if "insufficient stock" in str(ve).lower():
        neg_stock_blocked = True
print("NEGATIVE_STOCK_PROTECTION_OK:", neg_stock_blocked)
assert neg_stock_blocked is True
print("SECTION_5_INVENTORY_OK: True")

# 6. Sales / POS Workflow
run_js('showScreen("view-fast-billing");')
run_js(f'''(() => {{
    posCart = [{{
        id: "{item_id}",
        name: "{item_name}",
        qty: 5.0,
        unit: "Pcs.",
        price: 150.0,
        taxRate: 18.0,
        discountPercent: 0.0
    }}];
    renderPosCart();
}})()''')
wait_ms(500)

pos_payable = run_js('document.getElementById("pos-payable-amount").textContent')
pos_subtotal = run_js('document.getElementById("pos-subtotal").textContent')
pos_tax = run_js('document.getElementById("pos-tax-total").textContent')
print("POS_CART_DISPLAY_UI: subtotal=", pos_subtotal, "tax=", pos_tax, "payable=", pos_payable)
assert "885" in pos_payable

# Finalize POS sale
run_js('''(() => {
    finalizePosSale("CASH", 885.0, 0.0);
})()''')
wait_ms(1200)

completed_vch = run_js("lastCompletedVoucher")
cart_len_after = run_js("posCart.length")
print("POS_SALE_COMPLETED_UI: vch_no=", completed_vch, "cart_len=", cart_len_after)
assert cart_len_after == 0
assert completed_vch is not None

# Stock deduction check: 18.0 -> 13.0
stock_after_sale = float(json.loads(win.bridge.getAuthoritativeStock(cid, item_id, ""))["data"])
print("STOCK_AFTER_SALE:", stock_after_sale)
assert stock_after_sale == 13.0

# Verify balanced transaction
with db_manager.get_connection() as conn:
    row_vch = conn.execute("SELECT vch_no, grand_total, taxable_amount, cgst_amount, sgst_amount FROM sales_vouchers WHERE vch_no = ?;", (completed_vch,)).fetchone()
    assert row_vch is not None
    assert float(row_vch[1]) == 885.0
    assert float(row_vch[2]) == 750.0
    assert float(row_vch[3]) == 67.5
    assert float(row_vch[4]) == 67.5
    sale_count = conn.execute("SELECT COUNT(*) FROM sales_vouchers WHERE company_id = ?;", (cid,)).fetchone()[0]
    single_sale = conn.execute("SELECT COUNT(*) FROM sales_vouchers WHERE vch_no = ?;", (completed_vch,)).fetchone()[0]
assert sale_count == initial_sale_count + 1
assert single_sale == 1
print("BALANCED_TRANSACTION_OK: 750 + 67.5 + 67.5 = 885.0")
print("SECTION_6_SALES_OK: True")

# 7. Restart and Persistence
win.close()
del win

win2 = MainWindow()
win2.web_page.javaScriptConsoleMessage = console_hook
win2.web_page.javaScriptAlert = lambda origin, msg: print("JS_ALERT_WIN2:", msg)
win2.web_page.javaScriptConfirm = lambda origin, msg: True
loop2 = QEventLoop()
win2.web_view.loadFinished.connect(lambda ok: loop2.quit())
loop2.exec_()
wait_ms(1500)

def run_js2(expr):
    l = QEventLoop()
    res = []
    win2.web_page.runJavaScript(expr, lambda v: (res.append(v), l.quit()))
    l.exec_()
    return res[0] if res else None

run_js2('document.getElementById("btn-login-mode-fast").click();')
wait_ms(500)
run_js2('''(() => {
    document.getElementById("login-company-select").value = "COMP0001";
    document.getElementById("login-user-input").value = "A";
    document.getElementById("login-pwd-input").value = "a";
    handleMainLoginSubmit();
})()''')
wait_ms(1000)
assert run_js2("window.BusinessContext.isAuthenticatedSession()") is True

# Verify persisted stock: must be 13.0
persisted_stock = float(json.loads(win2.bridge.getAuthoritativeStock(cid, item_id, ""))["data"])
print("PERSISTED_STOCK_ACROSS_RESTART:", persisted_stock)
assert persisted_stock == 13.0

with db_manager.get_connection() as conn:
    # 1. Purchase voucher & landed cost
    pur_row = conn.execute("SELECT vch_no, grand_total, freight_charges, handling_charges FROM purchase_vouchers WHERE id = ?;", (last_vch_id,)).fetchone()
    assert pur_row is not None and pur_row[0] == saved_vch_no
    lc_row = conn.execute("SELECT landed_cost FROM purchase_voucher_items WHERE voucher_id = ?;", (last_vch_id,)).fetchone()
    assert float(lc_row[0]) == 110.0
    
    # 2. Sales voucher
    sale_row = conn.execute("SELECT vch_no, grand_total FROM sales_vouchers WHERE vch_no = ?;", (completed_vch,)).fetchone()
    assert sale_row is not None and float(sale_row[1]) == 885.0
    
    # 3. Stock Movements: exactly 3 movements (Purchase +20, Adjustment -2, Sale -5 = 13.0 balance)
    movs = conn.execute("SELECT movement_type, qty FROM stock_movements WHERE item_id = ? ORDER BY created_at ASC, id ASC;", (item_id,)).fetchall()
    assert len(movs) == 3
    mov_dict = {m[0]: float(m[1]) for m in movs}
    assert mov_dict["PURCHASE"] == 20.0
    assert mov_dict["DAMAGE"] == -2.0
    assert mov_dict["SALE"] == -5.0
    
    # 4. Zero Duplication
    assert conn.execute("SELECT COUNT(*) FROM purchase_vouchers WHERE id = ?;", (last_vch_id,)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM sales_vouchers WHERE vch_no = ?;", (completed_vch,)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM purchase_vouchers WHERE company_id = ?;", (cid,)).fetchone()[0] == initial_pur_count + 1
    assert conn.execute("SELECT COUNT(*) FROM sales_vouchers WHERE company_id = ?;", (cid,)).fetchone()[0] == initial_sale_count + 1

print("SECTION_7_RESTART_PERSISTENCE_OK: True")
win2.close()
print("ALL_PHASE_2_9_WORKFLOWS_COMPLETED_SUCCESSFULLY!")
