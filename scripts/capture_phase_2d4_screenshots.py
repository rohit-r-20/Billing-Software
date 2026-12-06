"""
Script to capture high-resolution visual verification screenshots for Phase 2D.4:
Standalone Reports Dashboard.

Captures:
1. screenshot_p2d4_reports_dashboard.png - Full-page Reports Dashboard with 4 categories & split layout
2. screenshot_p2d4_report_daily_sales.png - Generated Daily Sales report with KPI cards and table
3. screenshot_p2d4_report_gst_summary.png - Generated GST Summary report with tax liability breakdown
"""
import sys
import os
import tempfile
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Strict database isolation with disposable temporary copies
tmp_dir = tempfile.mkdtemp(prefix="amb_p2d4_screenshots_")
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
    view.resize(1366, 800)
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

    # Load page
    index_path = PROJECT_ROOT / "index.html"
    view.setUrl(QUrl.fromLocalFile(str(index_path)))

    load_loop = QEventLoop()
    view.loadFinished.connect(lambda ok: load_loop.quit())
    load_loop.exec_()
    wait_ms(1500)

    # Authenticate and set traditional mode
    eval_js("""
        (() => {
            const comp = { id: '3a743bcd-8f9a-4154-a316-509cba3de99a', code: 'COMP0001', name: 'ANTI MATRIX', finYear: '2026-27' };
            window.BusinessContext.setAuthenticatedSession({
                user: { id: '9f02b4c4-6790-4594-8730-10db29b6b058', username: 'ADMIN', role: 'Administrator', displayName: 'System Administrator' },
                company: comp,
                branch: { id: '34d9bbea-61e7-42a0-a252-db036208b7a7', code: 'BR01', name: 'Main Branch' }
            });
            activeCompany = comp;
            activeBillingMode = 'traditional';
            openTabs.add('traditional');
            showScreen('view-dashboard');
        })();
    """)
    wait_ms(500)

    def save_pixmap(name):
        wait_ms(400)
        pix = view.grab()
        p1 = docs_dir / name
        p2 = artifact_dir / name
        pix.save(str(p1), "PNG")
        pix.save(str(p2), "PNG")
        print(f"Captured: {p1}")

    # 1. Reports Dashboard Overview
    eval_js("window.openReportsWorkspace('daily_sales');")
    wait_ms(700)
    save_pixmap("screenshot_p2d4_reports_dashboard.png")

    # 2. Daily Sales Register
    eval_js("window.selectReport('daily_sales');")
    wait_ms(800)
    save_pixmap("screenshot_p2d4_report_daily_sales.png")

    # 3. GST Tax Liability Summary
    eval_js("window.selectReport('gst_summary');")
    wait_ms(800)
    save_pixmap("screenshot_p2d4_report_gst_summary.png")

    # Clean up temp DBs
    shutil.rmtree(tmp_dir, ignore_errors=True)
    print("All Phase 2D.4 visual screenshots captured successfully.")


if __name__ == "__main__":
    capture_all()
