"""
Pytest configuration for Alpha Billing V2.
Enforces strict test database isolation:
- Tests default to isolated SQLite (in-memory or tmp file).
- Neutralizes remote database URLs from .env to prevent accidental hits to production.
- Allows local PostgreSQL only when TEST_DATABASE_URL is explicitly set to localhost/127.0.0.1.
"""
import os
import sys
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlparse
import pytest

# 1. Environment configuration established at the very top of conftest.py BEFORE any application imports
_test_db_url = os.environ.get("TEST_DATABASE_URL", "").strip()
if not _test_db_url:
    source_db = Path(__file__).resolve().parent.parent / "data" / "anti_matrix_billing.db"
    if source_db.exists():
        temp_dir = tempfile.mkdtemp(prefix="amb_test_")
        temp_db = Path(temp_dir) / "anti_matrix_billing_disposable.db"
        shutil.copy2(source_db, temp_db)
        os.environ["DATABASE_URL"] = f"sqlite:///{temp_db}"
        from db.database import DatabaseManager
        _disposable_mgr = DatabaseManager(os.environ["DATABASE_URL"])
        _disposable_mgr.run_migrations()
        with _disposable_mgr.get_connection() as _conn:
            _cur = _conn.cursor()
            _cur.execute("SELECT id FROM companies WHERE code = 'COMP0001' LIMIT 1;")
            if not _cur.fetchone():
                _cid = "3a743bcd-8f9a-4154-a316-509cba3de99a"
                _cur.execute("""
                    INSERT OR REPLACE INTO companies (id, code, name, fin_year, gstin, state)
                    VALUES (?, 'COMP0001', 'ANTI MATRIX', '2026-2027 (1 Yr)', '33AAAPL1234F1Z1', 'Tamilnadu');
                """, (_cid,))
                _cur.execute("""
                    INSERT OR REPLACE INTO branches (id, company_id, code, name, is_default)
                    VALUES ('br-default-comp1', ?, 'BR01', 'Main Branch', 1);
                """, (_cid,))
                from core.security import hash_password
                _cur.execute("""
                    INSERT OR REPLACE INTO users (id, company_id, username, password_hash, full_name, role_name, is_active)
                    VALUES ('usr-admin-comp1', ?, 'A', ?, 'Administrator', 'Administrator', 1);
                """, (_cid, hash_password("a")))
                _cur.execute("""
                    INSERT OR REPLACE INTO company_configs (company_id, vch_start, vch_digits, vch_prefix, allow_negative_stock)
                    VALUES (?, 1, 4, 'INV-', 1);
                """, (_cid,))
                _cur.execute("""
                    INSERT OR REPLACE INTO items (id, company_id, name, alias, print_name, sales_price, purc_price, op_stock_qty, unit, is_active)
                    VALUES ('item-spoon-001', ?, 'STAINLESS STEEL SPOON', 'SPOON', 'STAINLESS STEEL SPOON', 50.0, 30.0, 100.0, 'Pcs', 1);
                """, (_cid,))
                _cur.execute("""
                    INSERT OR REPLACE INTO stock_balances (id, company_id, branch_id, item_id, current_qty)
                    VALUES ('sb-spoon-001', ?, 'br-default-comp1', 'item-spoon-001', 100.0);
                """, (_cid,))
                _conn.commit()
    else:
        os.environ["DATABASE_URL"] = "sqlite:///:memory:"

    source_trad_db = Path(__file__).resolve().parent.parent / "data" / "traditional_billing.db"
    _trad_url = os.environ.get("TRADITIONAL_DATABASE_URL", "").strip()
    _is_live_trad = "data/traditional_billing.db" in _trad_url or not _trad_url
    if source_trad_db.exists() and _is_live_trad:
        temp_trad_dir = tempfile.mkdtemp(prefix="amb_trad_test_")
        temp_trad_db = Path(temp_trad_dir) / "traditional_billing_disposable.db"
        shutil.copy2(source_trad_db, temp_trad_db)
        os.environ["TRADITIONAL_DATABASE_URL"] = f"sqlite:///{temp_trad_db}"
        from db.traditional_database import traditional_db_manager
        from db.traditional_models import TraditionalBase
        traditional_db_manager.run_traditional_migrations()
        TraditionalBase.metadata.create_all(bind=traditional_db_manager.engine)
    os.environ["TESTING"] = "1"
    # Neutralize secondary database URLs that core.configuration checks if DATABASE_URL was absent
    os.environ.pop("SUPABASE_DATABASE_URL", None)
    os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)
else:
    _parsed = urlparse(_test_db_url)
    _scheme = _parsed.scheme.lower()
    _hostname = (_parsed.hostname or "").lower()
    _is_sqlite = _scheme.startswith("sqlite")
    _is_localhost = _hostname in ("localhost", "127.0.0.1", "::1")
    if not (_is_sqlite or _is_localhost):
        raise RuntimeError(
            f"SAFETY VIOLATION: TEST_DATABASE_URL ({_test_db_url}) points to unauthorized host '{_hostname}'. "
            f"Automated tests are prohibited from targeting remote databases!"
        )
    os.environ["DATABASE_URL"] = _test_db_url
    os.environ["TESTING"] = "1"
    os.environ.pop("SUPABASE_DATABASE_URL", None)
    os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)

INDEX_HTML_PATH = Path(__file__).resolve().parent.parent / "index.html"


@pytest.fixture(scope="session", autouse=True)
def assert_safe_test_environment():
    """Verify that tests are executing strictly against local/sqlite databases."""
    active_url = os.environ.get("DATABASE_URL", "")
    assert not any(remote in active_url.lower() for remote in ["supabase.co", "pooler.supabase.com", "aws", "azure"]), \
        f"SAFETY VIOLATION: Test running against remote database URL: {active_url}"
    yield


@pytest.fixture(scope="session")
def qt_app():
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QApplication
    import PyQt5.QtWebEngineWidgets
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture(scope="session")
def session_web_view(qt_app):
    from PyQt5.QtWebChannel import QWebChannel
    from PyQt5.QtWebEngineWidgets import QWebEngineView
    from PyQt5.QtCore import QUrl, QEventLoop, QTimer
    from desktop.web_bridge import BackendBridge

    view = QWebEngineView()
    channel = QWebChannel(view)
    bridge = BackendBridge(parent=view)
    channel.registerObject("backend", bridge)
    view.page().setWebChannel(channel)

    view.resize(1280, 800)
    view.show()
    view.load(QUrl.fromLocalFile(str(INDEX_HTML_PATH)))

    loop = QEventLoop()
    view.loadFinished.connect(lambda ok: loop.quit())
    loop.exec_()

    loop = QEventLoop()
    QTimer.singleShot(1000, loop.quit)
    loop.exec_()

    # Authenticate default test session in session_web_view for RouteGuard access
    def _eval(expr):
        l = QEventLoop()
        res = []
        view.page().runJavaScript(expr, lambda r: (res.append(r), l.quit()))
        l.exec_()
        return res[0] if res else None

    def _wait(ms):
        l = QEventLoop()
        QTimer.singleShot(ms, l.quit)
        l.exec_()

    _eval('if (document.getElementById("btn-login-mode-fast")) document.getElementById("btn-login-mode-fast").click();')
    _wait(500)

    _eval('''(() => {
        const comp = document.getElementById("login-company-select");
        if (comp) comp.value = "COMP0001";
        const u = document.getElementById("login-user-input");
        if (u) u.value = "A";
        const p = document.getElementById("login-pwd-input");
        if (p) p.value = "a";
        if (typeof handleMainLoginSubmit === "function") {
            handleMainLoginSubmit();
        }
    })()''')
    _wait(1500)

    yield view
    view.close()


@pytest.fixture(autouse=True)
def clean_in_memory_caches():
    """Ensure in-memory caches (alerts, company resolution) are cleanly reset between tests."""
    try:
        from services.inventory_service import invalidate_alerts_cache
        invalidate_alerts_cache()
    except Exception:
        pass
    try:
        from services.company_service import invalidate_company_cache
        invalidate_company_cache()
    except Exception:
        pass
    yield
    try:
        from services.inventory_service import invalidate_alerts_cache
        invalidate_alerts_cache()
    except Exception:
        pass
    try:
        from services.company_service import invalidate_company_cache
        invalidate_company_cache()
    except Exception:
        pass


@pytest.fixture
def auth_bridge():
    """Provides a BackendBridge authenticated as COMP0001 / A / a with clean teardown."""
    from desktop.web_bridge import BackendBridge
    bridge = BackendBridge()
    bridge.authenticateUser("COMP0001", "A", "a")
    yield bridge
    bridge.logout()
