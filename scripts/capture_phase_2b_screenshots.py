"""
Script to capture high-resolution visual verification screenshots for Phase 2B:
Transaction Voucher Modify Selection Workspaces.

Captures:
1. screenshot_sales_modify_selection.png - Sales Modify Selection Workspace (Two-row ERP card)
2. screenshot_purchase_modify_selection.png - Purchase Modify Selection Workspace
3. screenshot_receipt_modify_selection.png - Customer Receipt Modify Selection Workspace
4. screenshot_payment_modify_selection.png - Supplier Payment Modify Selection Workspace
5. screenshot_date_results_vouchers.png - Transaction Date Results Workspace with records
6. screenshot_date_results_empty.png - Transaction Date Results Workspace empty state
7. screenshot_opened_voucher_tab.png - Exact voucher opened in its dedicated tab
8. screenshot_multiple_transaction_tabs.png - Multiple transaction tabs open simultaneously
"""
import sys
import os
import tempfile
import shutil
from pathlib import Path

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Strict database isolation with disposable copies
tmp_dir = tempfile.mkdtemp(prefix="amb_p2b_screenshots_")
db_fast = Path(tmp_dir) / "disposable_anti_matrix_billing.db"
db_trad = Path(tmp_dir) / "disposable_traditional_billing.db"
shutil.copy2(PROJECT_ROOT / "data/anti_matrix_billing.db", db_fast)
shutil.copy2(PROJECT_ROOT / "data/traditional_billing.db", db_trad)

os.environ["DATABASE_URL"] = f"sqlite:///{db_fast}"
os.environ["TRADITIONAL_DATABASE_URL"] = f"sqlite:///{db_trad}"
os.environ["APP_ENV"] = "development"
os.environ["TESTING"] = "1"
os.environ.pop("SUPABASE_DATABASE_URL", None)
os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)

from PyQt5.QtWidgets import QApplication
from PyQt5.QtCore import Qt, QEventLoop, QTimer, QUrl
from PyQt5.QtWebEngineWidgets import QWebEngineView
from PyQt5.QtWebChannel import QWebChannel

from desktop.web_bridge import BackendBridge


def capture_all():
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
    app = QApplication(sys.argv)
    view = QWebEngineView()
    view.resize(1366, 768)
    view.show()

    channel = QWebChannel(view)
    bridge = BackendBridge(parent=view)
    bridge.authenticateUser("COMP0001", "A", "a")
    channel.registerObject("backend", bridge)
    view.page().setWebChannel(channel)

    # Output directories
    artifact_dir = Path("/Users/dhvira/.gemini/antigravity/brain/09ba5738-f0ba-4bec-b71a-8b9e46f5c762")
    docs_dir = PROJECT_ROOT / "docs/screenshots"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)

    def eval_js(script):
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

    # Load application HTML
    index_path = (PROJECT_ROOT / "index.html").resolve()
    view.setUrl(QUrl.fromLocalFile(str(index_path)))

    # Wait for page load
    load_loop = QEventLoop()
    view.loadFinished.connect(lambda ok: load_loop.quit())
    load_loop.exec_()
    wait_ms(500)

    # Authenticate via legitimate session
    eval_js("""
        new QWebChannel(qt.webChannelTransport, function(channel) {
            window.backend = channel.objects.backend;
        });
        const comp = { id: '3a743bcd-8f9a-4154-a316-509cba3de99a', code: 'COMP0001', name: 'ANTI MATRIX', finYear: '2026-27' };
        window.BusinessContext.setAuthenticatedSession({
            user: { id: '9f02b4c4-6790-4594-8730-10db29b6b058', username: 'ADMIN', role: 'Administrator', displayName: 'System Administrator' },
            company: comp,
            branch: { id: '34d9bbea-61e7-42a0-a252-db036208b7a7', code: 'BR01', name: 'Main Branch' }
        });
        activeCompany = comp;
        activeBillingMode = 'traditional';
        openTabs.add('traditional');
        enterCompanyDashboard(comp);
    """)
    wait_ms(500)

    def snap(filename):
        view.grab().save(str(docs_dir / filename), "PNG")
        view.grab().save(str(artifact_dir / filename), "PNG")
        print(f"[Captured] {filename}")

    # 1. Sales Modify Selection Screen
    eval_js("window.openModifySalesWorkspace();")
    wait_ms(300)
    snap("screenshot_sales_modify_selection.png")

    # 2. Purchase Modify Selection Screen
    eval_js("window.openModifyPurchaseWorkspace();")
    wait_ms(300)
    snap("screenshot_purchase_modify_selection.png")

    # 3. Customer Receipt Modify Selection Screen
    eval_js("window.openModifyCustomerReceipt();")
    wait_ms(300)
    snap("screenshot_receipt_modify_selection.png")

    # 4. Supplier Payment Modify Selection Screen
    eval_js("window.openModifySupplierPayment();")
    wait_ms(300)
    snap("screenshot_payment_modify_selection.png")

    # 5. Date Results Workspace with matching vouchers (Purchase 2026-11-01)
    eval_js('window.lookupDatePurchaseVouchers("2026-11-01");')
    wait_ms(350)
    snap("screenshot_date_results_vouchers.png")

    # 6. Date Results Workspace Empty State (2099-01-01)
    eval_js('window.lookupDatePurchaseVouchers("2099-01-01");')
    wait_ms(350)
    snap("screenshot_date_results_empty.png")

    # 7. Opened voucher in its dedicated tab (PUR-000001)
    eval_js('window.lookupExactPurchaseVoucher("PUR-000001");')
    wait_ms(400)
    snap("screenshot_opened_voucher_tab.png")

    # 8. Multiple simultaneously open transaction tabs in tab strip
    eval_js("""
        (() => {
            window.openModifySalesWorkspace();
            window.openModifyPurchaseWorkspace();
            window.openModifyCustomerReceipt();
            window.openModifySupplierPayment();
            window.lookupExactSalesInvoice("001");
        })()
    """)
    wait_ms(500)
    snap("screenshot_multiple_transaction_tabs.png")

    print("[SUCCESS] All Phase 2B screenshots captured successfully!")
    shutil.rmtree(tmp_dir, ignore_errors=True)
    sys.exit(0)


if __name__ == "__main__":
    capture_all()
