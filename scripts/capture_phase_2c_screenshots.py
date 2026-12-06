"""
Script to capture high-resolution visual verification screenshots for Phase 2C:
Convert ERP Workspaces into Standalone Full-Page Experiences.

Captures:
1. screenshot_standalone_acc_add.png - Standalone Account Master Add page (full viewport, standalone navbar, no sidebar/header)
2. screenshot_standalone_item_add.png - Standalone Item Master Add page
3. screenshot_standalone_sales_modify.png - Standalone transaction Modify selection page
4. screenshot_standalone_returned_dashboard.png - Returning to the original dashboard (sidebar & header restored)
5. screenshot_standalone_multiple_tabs.png - Multiple standalone operations open with standalone tab strip
"""
import sys
import os
import tempfile
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Strict database isolation with disposable temporary copies
tmp_dir = tempfile.mkdtemp(prefix="amb_p2c_screenshots_")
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

    index_path = (PROJECT_ROOT / "index.html").resolve()
    view.setUrl(QUrl.fromLocalFile(str(index_path)))

    load_loop = QEventLoop()
    view.loadFinished.connect(lambda ok: load_loop.quit())
    load_loop.exec_()
    wait_ms(500)

    # Authenticate session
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
    wait_ms(400)

    def snap(filename):
        wait_ms(250)
        pix = view.grab()
        target_docs = str(docs_dir / filename)
        target_art = str(artifact_dir / filename)
        pix.save(target_docs, "PNG")
        pix.save(target_art, "PNG")
        im = Image.open(target_docs)
        colors = len(set(im.getdata()))
        print(f"[Captured] {filename} ({im.size[0]}x{im.size[1]}, {colors} colors)")

    # 1. Standalone Account Master Add page
    eval_js("""
        window.openAddAccountMaster();
        if (document.getElementById("acc-name")) document.getElementById("acc-name").value = "Hindustan Unilever Ltd";
        if (document.getElementById("acc-mobile")) document.getElementById("acc-mobile").value = "9840123456";
        if (document.getElementById("acc-gstin")) document.getElementById("acc-gstin").value = "33AAACH1234F1Z5";
    """)
    snap("screenshot_standalone_acc_add.png")

    # 2. Standalone Item Master Add page
    eval_js("""
        window.openAddProductMaster();
        if (document.getElementById("item-name")) document.getElementById("item-name").value = "Basmati Rice Super Royale 5kg";
        if (document.getElementById("item-sales-price")) document.getElementById("item-sales-price").value = "450.00";
    """)
    snap("screenshot_standalone_item_add.png")

    # 3. Standalone Transaction Modify Selection page
    eval_js("window.openModifySalesWorkspace();")
    snap("screenshot_standalone_sales_modify.png")

    # 4. Multiple Standalone Operation Tabs open in the standalone navigation bar
    eval_js("""
        window.openModifyPurchaseWorkspace();
        window.openAccountMasterList();
    """)
    snap("screenshot_standalone_multiple_tabs.png")

    # 5. Return to the original Dashboard (Sidebar & Header restored)
    eval_js("window.showScreen('view-dashboard');")
    snap("screenshot_standalone_returned_dashboard.png")

    print("[SUCCESS] All Phase 2C screenshots captured successfully!")
    shutil.rmtree(tmp_dir, ignore_errors=True)
    sys.exit(0)


if __name__ == "__main__":
    capture_all()
