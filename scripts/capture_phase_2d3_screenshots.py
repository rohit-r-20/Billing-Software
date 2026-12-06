"""
Script to capture high-resolution visual verification screenshots for Phase 2D.3:
Transaction Returns to Standalone Workspaces.

Captures:
1. screenshot_p2d3_sales_return_workspace.png - Standalone Sales Return (Credit Note) workspace
2. screenshot_p2d3_purchase_return_workspace.png - Standalone Purchase Return (Debit Note) workspace
3. screenshot_p2d3_returns_multitabs.png - Multiple standalone return tabs open simultaneously
"""
import sys
import os
import tempfile
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Strict database isolation with disposable temporary copies
tmp_dir = tempfile.mkdtemp(prefix="amb_p2d3_screenshots_")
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
from PIL import Image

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

    artifact_dir = Path("/Users/dhvira/.gemini/antigravity/brain/09ba5738-f0ba-4bec-b71a-8b9e46f5c762")
    docs_dir = PROJECT_ROOT / "docs/screenshots"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)

    def wait_ms(ms):
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec_()
        app.processEvents()

    def eval_js(script):
        loop = QEventLoop()
        result = {"val": None}
        def callback(res):
            result["val"] = res
            loop.quit()
        view.page().runJavaScript(script, callback)
        loop.exec_()
        return result["val"]

    def snap(filename):
        view.repaint()
        app.processEvents()
        wait_ms(500)
        pix = view.grab()
        target_docs = str(docs_dir / filename)
        target_art = str(artifact_dir / filename)
        pix.save(target_docs, "PNG")
        pix.save(target_art, "PNG")
        im = Image.open(target_docs)
        colors = len(set(im.getdata()))
        print(f"[Captured] {filename} ({im.size[0]}x{im.size[1]}, {colors} colors)")

    # Load UI
    index_url = QUrl.fromLocalFile(str(PROJECT_ROOT / "index.html"))
    view.load(index_url)

    load_loop = QEventLoop()
    view.loadFinished.connect(lambda ok: load_loop.quit())
    load_loop.exec_()
    wait_ms(600)

    # Authenticate session
    eval_js("""
        new QWebChannel(qt.webChannelTransport, function(channel) {
            window.backend = channel.objects.backend;
        });
        window.confirm = () => true;
        window.alert = (m) => console.log('[ALERT]:', m);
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
    """)
    wait_ms(500)

    # 1. Open Sales Return Workspace
    eval_js("""
        (() => {
            showScreen('view-sales-return');
            if (window.salesReturnItemsData && window.salesReturnItemsData.length > 0) {
                window.salesReturnItemsData[0].name = 'Laptop Pro X1 - 16GB';
                window.salesReturnItemsData[0].qty = 2;
                window.salesReturnItemsData[0].rate = 65000;
                window.salesReturnItemsData[0].tax_rate = 18;
                window.salesReturnItemsData[0].restock_condition = 'SALEABLE';
            }
            const cust = document.getElementById('sr-ws-customer-name');
            if (cust) cust.value = 'Apex Retailers Pvt Ltd';
            const inv = document.getElementById('sr-ws-orig-inv');
            if (inv) inv.value = 'INV-2026-0891';
            const reason = document.getElementById('sr-ws-reason');
            if (reason) reason.value = 'Overstock returned in sealed boxes';
            renderSalesReturnGridRows();
            calcSalesReturnTotals();
        })();
    """)
    wait_ms(600)
    snap("screenshot_p2d3_sales_return_workspace.png")

    # 2. Open Purchase Return Workspace
    eval_js("""
        (() => {
            showScreen('view-purchase-return');
            if (window.purchaseReturnItemsData && window.purchaseReturnItemsData.length > 0) {
                window.purchaseReturnItemsData[0].name = 'Raw Aluminium Alloy Ingot A7';
                window.purchaseReturnItemsData[0].qty = 5;
                window.purchaseReturnItemsData[0].rate = 14200;
                window.purchaseReturnItemsData[0].tax_rate = 18;
            }
            const bill = document.getElementById('pr-ws-orig-bill');
            if (bill) bill.value = 'SUP/ALU/2026/044';
            const reason = document.getElementById('pr-ws-reason');
            if (reason) reason.value = 'Quality rejected: Surface oxidation flaw';
            renderPurchaseReturnGridRows();
            calcPurchaseReturnTotals();
        })();
    """)
    wait_ms(600)
    snap("screenshot_p2d3_purchase_return_workspace.png")

    # 3. Multi-return tabs open
    eval_js("""
        (() => {
            if (window.WorkspaceManager) {
                window.WorkspaceManager.renderTabs();
            }
        })();
    """)
    wait_ms(500)
    snap("screenshot_p2d3_returns_multitabs.png")

    # Cleanup temp dir
    shutil.rmtree(tmp_dir, ignore_errors=True)
    print("Visual capture complete.")


if __name__ == "__main__":
    capture_all()
