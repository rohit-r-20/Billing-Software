"""
Script to capture high-resolution visual verification screenshots for Phase 2A:
Dedicated Account Master and Item Master Workspaces.

Captures:
1. screenshot_acc_add.png - Account Add Workspace
2. screenshot_acc_modify.png - Account Modify Selection Workspace
3. screenshot_acc_list.png - Account List Workspace
4. screenshot_item_add.png - Item Add Workspace (Legacy layout inspired)
5. screenshot_item_modify.png - Item Modify Selection Workspace
6. screenshot_item_list.png - Products Catalogue Workspace
7. screenshot_multiple_workspaces.png - Multiple active/inactive workspace tabs with dirty indicators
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
tmp_dir = tempfile.mkdtemp(prefix="amb_p2a_screenshots_")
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
from PyQt5.QtCore import QEventLoop, QTimer, QUrl
from PyQt5.QtWebEngineWidgets import QWebEngineView
from PyQt5.QtWebChannel import QWebChannel

from desktop.web_bridge import BackendBridge


def capture_all():
    app = QApplication(sys.argv)
    view = QWebEngineView()
    view.resize(1366, 768)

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

    # Authenticate via legitimate Traditional Billing session
    eval_js("""
        new QWebChannel(qt.webChannelTransport, function(channel) {
            window.backend = channel.objects.backend;
        });
        const tradComp = { id: 'be193886-cce2-4755-a43f-c075cdb780cf', code: 'CORP01', name: 'Anti - Matrix', finYear: '2026-27' };
        window.BusinessContext.setAuthenticatedSession({
            user: { id: '9f02b4c4-6790-4594-8730-10db29b6b058', username: 'ADMIN', role: 'Administrator', displayName: 'System Administrator' },
            company: tradComp,
            branch: { id: '34d9bbea-61e7-42a0-a252-db036208b7a7', code: 'BR01', name: 'Main Branch' }
        });
        activeCompany = tradComp;
        activeBillingMode = 'traditional';
        openTabs.add('traditional');
        enterCompanyDashboard(tradComp);
    """)
    wait_ms(400)

    screenshots = {}

    # 1. Account Add Workspace
    eval_js("""
        window.openAddAccountMaster();
        if (document.getElementById("acc-name")) document.getElementById("acc-name").value = "Hindustan Unilever Ltd";
        if (document.getElementById("acc-mobile")) document.getElementById("acc-mobile").value = "9840123456";
        if (document.getElementById("acc-gstin")) document.getElementById("acc-gstin").value = "33AAACH1234F1Z5";
    """)
    wait_ms(300)
    pix = view.grab()
    pix.save(str(artifact_dir / "screenshot_acc_add.png"), "PNG")
    pix.save(str(docs_dir / "screenshot_acc_add.png"), "PNG")
    screenshots["acc_add"] = str(artifact_dir / "screenshot_acc_add.png")
    print("Captured: screenshot_acc_add.png")

    # 2. Account Modify Selection Workspace
    eval_js("window.openModifyAccountMaster();")
    wait_ms(300)
    pix = view.grab()
    pix.save(str(artifact_dir / "screenshot_acc_modify.png"), "PNG")
    pix.save(str(docs_dir / "screenshot_acc_modify.png"), "PNG")
    screenshots["acc_modify"] = str(artifact_dir / "screenshot_acc_modify.png")
    print("Captured: screenshot_acc_modify.png")

    # 3. Account List Workspace
    eval_js("window.openAccountMasterList();")
    wait_ms(300)
    pix = view.grab()
    pix.save(str(artifact_dir / "screenshot_acc_list.png"), "PNG")
    pix.save(str(docs_dir / "screenshot_acc_list.png"), "PNG")
    screenshots["acc_list"] = str(artifact_dir / "screenshot_acc_list.png")
    print("Captured: screenshot_acc_list.png")

    # 4. Item Add Workspace
    eval_js("""
        window.openAddProductMaster();
        if (document.getElementById("item-name")) document.getElementById("item-name").value = "Odonil Room Freshener 50g Block";
        if (document.getElementById("item-alias")) document.getElementById("item-alias").value = "8901234500123";
        if (document.getElementById("item-sales-price")) document.getElementById("item-sales-price").value = "75.00";
        if (document.getElementById("item-purc-price")) document.getElementById("item-purc-price").value = "58.00";
        if (document.getElementById("item-mrp")) document.getElementById("item-mrp").value = "80.00";
        if (document.getElementById("item-group")) document.getElementById("item-group").value = "FMCG";
        if (document.getElementById("item-op-qty")) document.getElementById("item-op-qty").value = "100.000";
        syncItemPrintName();
    """)
    wait_ms(300)
    pix = view.grab()
    pix.save(str(artifact_dir / "screenshot_item_add.png"), "PNG")
    pix.save(str(docs_dir / "screenshot_item_add.png"), "PNG")
    screenshots["item_add"] = str(artifact_dir / "screenshot_item_add.png")
    print("Captured: screenshot_item_add.png")

    # 5. Item Modify Selection Workspace
    eval_js("window.openModifyItemMaster();")
    wait_ms(300)
    pix = view.grab()
    pix.save(str(artifact_dir / "screenshot_item_modify.png"), "PNG")
    pix.save(str(docs_dir / "screenshot_item_modify.png"), "PNG")
    screenshots["item_modify"] = str(artifact_dir / "screenshot_item_modify.png")
    print("Captured: screenshot_item_modify.png")

    # 6. Item List Workspace
    eval_js("window.openProductsListView();")
    wait_ms(300)
    pix = view.grab()
    pix.save(str(artifact_dir / "screenshot_item_list.png"), "PNG")
    pix.save(str(docs_dir / "screenshot_item_list.png"), "PNG")
    screenshots["item_list"] = str(artifact_dir / "screenshot_item_list.png")
    print("Captured: screenshot_item_list.png")

    # 7. Multiple Open Workspaces with active highlighting and dirty dot
    eval_js("""
        window.loadProductForEditing({
            id: "prod-sample-01",
            name: "Maggi 2-Minute Noodles 70g",
            selling_price: 14.00,
            purc_price: 11.50,
            mrp: 14.00,
            unit: "Pcs.",
            item_group: "Grocery",
            barcodes: ["8901058852331"]
        });
        document.getElementById("item-sales-price").value = "15.00";
    """)
    wait_ms(300)
    pix = view.grab()
    pix.save(str(artifact_dir / "screenshot_multiple_workspaces.png"), "PNG")
    pix.save(str(docs_dir / "screenshot_multiple_workspaces.png"), "PNG")
    screenshots["multiple_workspaces"] = str(artifact_dir / "screenshot_multiple_workspaces.png")
    print("Captured: screenshot_multiple_workspaces.png")

    # Cleanup temp db
    shutil.rmtree(tmp_dir, ignore_errors=True)
    return screenshots


if __name__ == "__main__":
    capture_all()
    print("ALL_PHASE_2A_SCREENSHOTS_CAPTURED_SUCCESSFULLY")
