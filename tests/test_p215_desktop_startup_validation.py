"""
Phase 2.15: Local SQLite Desktop Startup and Runtime Validation Script

Tests:
1. Disposable database creation and hash matching.
2. Startup behavior inspection (config validation, health check, traditional migrations, admin check).
3. Desktop startup smoke test (PyQt5, QWebEngineView, Qt WebChannel, window.backend, JS errors).
4. Login and logout flow with valid credentials (COMP0001 / A / a).
5. Post-startup SQLite integrity check and foreign-key check on disposable databases.
6. Verification that original live databases remain completely untouched.
"""

import sys
import os
import tempfile
import shutil
import hashlib
import json
import sqlite3
from pathlib import Path

# Ensure project root in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

FAST_ORIG = BASE_DIR / "data" / "anti_matrix_billing.db"
TRAD_ORIG = BASE_DIR / "data" / "traditional_billing.db"

assert FAST_ORIG.exists(), f"Missing original Fast DB: {FAST_ORIG}"
assert TRAD_ORIG.exists(), f"Missing original Traditional DB: {TRAD_ORIG}"

hash_fast_orig_pre = sha256_file(FAST_ORIG)
hash_trad_orig_pre = sha256_file(TRAD_ORIG)

print(f"ORIGINAL_FAST_DB_PRE_HASH: {hash_fast_orig_pre}")
print(f"ORIGINAL_TRAD_DB_PRE_HASH: {hash_trad_orig_pre}")

# 1. Create disposable database copies in a temporary directory outside data/
tmp_dir = Path(tempfile.mkdtemp(prefix="amb_p215_disposable_"))
disposable_fast = tmp_dir / "disposable_anti_matrix_billing.db"
disposable_trad = tmp_dir / "disposable_traditional_billing.db"

shutil.copy2(FAST_ORIG, disposable_fast)
shutil.copy2(TRAD_ORIG, disposable_trad)

hash_disp_fast_pre = sha256_file(disposable_fast)
hash_disp_trad_pre = sha256_file(disposable_trad)

assert hash_disp_fast_pre == hash_fast_orig_pre, "Disposable Fast DB does not match original hash!"
assert hash_disp_trad_pre == hash_trad_orig_pre, "Disposable Traditional DB does not match original hash!"

print(f"DISPOSABLE_FAST_DB_PATH: {disposable_fast} (Matches source: True)")
print(f"DISPOSABLE_TRAD_DB_PATH: {disposable_trad} (Matches source: True)")

# 2. Point environment explicitly to disposable databases
os.environ["APP_ENV"] = "development"
os.environ["DATABASE_ENV"] = "development"
os.environ["DATABASE_URL"] = f"sqlite:///{disposable_fast}"
os.environ["TRADITIONAL_DATABASE_URL"] = f"sqlite:///{disposable_trad}"
os.environ["FAST_DATABASE_PATH"] = str(disposable_fast)
os.environ["TRADITIONAL_DATABASE_PATH"] = str(disposable_trad)
os.environ["TESTING"] = "1"
os.environ.pop("SUPABASE_DATABASE_URL", None)
os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)

from core.configuration import config
from db.database import db_manager
from db.traditional_database import (
    traditional_db_manager,
    validate_traditional_database_target,
    TraditionalConfigurationError,
)

# 3. Verify configuration resolution on disposable runtime
assert config.is_sqlite() is True, "Expected Fast Billing SQLite"
assert config.is_postgres() is False, "Expected Fast Billing not PostgreSQL"
assert config.get_database_dialect() == "sqlite"
assert str(disposable_fast) in config.get_database_url()

assert traditional_db_manager.is_sqlite is True, "Expected Traditional Billing SQLite"
assert traditional_db_manager.is_postgres is False, "Expected Traditional Billing not PostgreSQL"
assert str(disposable_trad) in traditional_db_manager.database_url

assert config.get_database_url() != traditional_db_manager.database_url, "Targets must be distinct"

diag = config.validate_configuration()
assert diag["valid"] is True, f"Configuration validation failed: {diag['errors']}"
print("CONFIGURATION_RESOLUTION_VERIFIED: Both engines resolve to distinct disposable SQLite files")

# 4. Perform startup database operations against disposable databases
# 4a. Health check
health = db_manager.check_health()
assert health.get("healthy") is True, f"Fast DB health check failed: {health}"
print(f"HEALTH_CHECK_OK: dialect={health.get('dialect')}, latency={health.get('latency_ms')}ms")

# 4b. Traditional Billing schema initialization / migrations
trad_mig_result = traditional_db_manager.run_traditional_migrations()
print(f"TRADITIONAL_STARTUP_MIGRATION_OK: result={trad_mig_result}")

# 4c. Initial administrator verification / provisioning
from services.company_service import company_service
admin_info = company_service.provision_initial_administrator()
print(f"ADMIN_PROVISIONING_CHECK_OK: username={admin_info.get('username')}, created={admin_info.get('created')}")

# 5. Launch Desktop GUI Smoke Test
from PyQt5.QtWidgets import QApplication
from PyQt5.QtCore import QEventLoop, QTimer
from PyQt5.QtWebEngineWidgets import QWebEnginePage
from desktop.main_window import MainWindow

app = QApplication.instance() or QApplication(sys.argv)
win = MainWindow()

js_errors = []
js_logs = []
orig_console = win.web_page.javaScriptConsoleMessage

def console_hook(level, msg, line, src):
    js_logs.append((level, line, src, msg))
    if level == QWebEnginePage.ErrorMessageLevel:
        js_errors.append((line, src, msg))
        print(f"[JS_ERROR L{line}]: {msg}", file=sys.stderr)
    orig_console(level, msg, line, src)

win.web_page.javaScriptConsoleMessage = console_hook
win.web_page.javaScriptAlert = lambda origin, msg: print(f"[JS_ALERT]: {msg}")
win.web_page.javaScriptConfirm = lambda origin, msg: True

# Wait for frontend load
loop = QEventLoop()
win.web_view.loadFinished.connect(lambda ok: loop.quit())
win.show()
loop.exec_()

def wait_ms(ms):
    l = QEventLoop()
    QTimer.singleShot(ms, l.quit)
    l.exec_()

# Give QWebChannel time to initialize
wait_ms(1500)

def eval_js(expr):
    res_box = []
    l = QEventLoop()
    def cb(val):
        res_box.append(val)
        l.quit()
    win.web_page.runJavaScript(expr, cb)
    l.exec_()
    return res_box[0] if res_box else None

# Check Qt WebChannel and backend bridge
backend_type = eval_js("typeof window.backend")
print(f"WEBCHANNEL_BACKEND_AVAILABLE: typeof window.backend = '{backend_type}'")
assert backend_type == "object", f"Expected 'object', got {backend_type}"

# Check for JS syntax errors during page load
syntax_errors = [e for e in js_errors if "SyntaxError" in str(e[2])]
assert len(syntax_errors) == 0, f"Encountered JS syntax errors: {syntax_errors}"
print(f"JAVASCRIPT_SYNTAX_ERRORS: {len(syntax_errors)} errors")

# Verify login screen rendering
login_screen_visible = eval_js("""
    (function() {
        var viewLogin = document.getElementById('view-login');
        var form = document.getElementById('login-main-form');
        var userInp = document.getElementById('login-user-input');
        var pwdInp = document.getElementById('login-pwd-input');
        var submitBtn = document.getElementById('btn-login-submit');
        return (viewLogin !== null && form !== null && userInp !== null && pwdInp !== null && submitBtn !== null);
    })()
""")
print(f"LOGIN_SCREEN_RENDERED: {login_screen_visible}")
assert login_screen_visible is True, "Login screen elements not found in DOM"

db_status_text = eval_js("document.getElementById('login-db-status') ? document.getElementById('login-db-status').innerText : ''")
print(f"FRONTEND_DB_STATUS_INDICATOR: '{db_status_text}'")

# 6. Perform legitimate login & logout test against disposable database
login_res_json = win.bridge.authenticateUser("COMP0001", "A", "a")
login_res = json.loads(login_res_json)
print(f"LOGIN_TEST_RESULT: success={login_res.get('success')}, error={login_res.get('error')}")
assert login_res.get("success") is True, f"Login failed: {login_res}"

# Check active session on bridge
session_obj = win.bridge._authenticated_session
assert session_obj is not None, "Expected active session object on bridge"
active_comp = session_obj.get("company_code")
print(f"ACTIVE_SESSION_ESTABLISHED: company_code='{active_comp}', user='{session_obj.get('username')}', role='{session_obj.get('role')}'")
assert active_comp == "COMP0001", f"Expected active company COMP0001, got {active_comp}"

# Perform logout
logout_res_json = win.bridge.logout()
logout_res = json.loads(logout_res_json)
print(f"LOGOUT_TEST_RESULT: success={logout_res.get('success')}")
assert logout_res.get("success") is True
assert win.bridge._authenticated_session is None, "Session was not cleared after logout"
print("AUTHENTICATION_LIFECYCLE_VERIFIED: Login and logout succeeded cleanly")

win.close()
wait_ms(500)

# 7. Post-test SQLite integrity & foreign key checks on disposable databases
def check_sqlite(db_file: Path):
    conn = sqlite3.connect(db_file)
    cur = conn.cursor()
    cur.execute("PRAGMA integrity_check;")
    integrity = cur.fetchall()
    cur.execute("PRAGMA foreign_key_check;")
    fk_errors = cur.fetchall()
    conn.close()
    return integrity, fk_errors

disp_fast_integrity, disp_fast_fk = check_sqlite(disposable_fast)
disp_trad_integrity, disp_trad_fk = check_sqlite(disposable_trad)

print(f"DISPOSABLE_FAST_INTEGRITY: {disp_fast_integrity}")
assert disp_fast_integrity == [("ok",)], f"Fast DB integrity failed: {disp_fast_integrity}"
print(f"DISPOSABLE_FAST_FK_ERRORS: {len(disp_fast_fk)}")

print(f"DISPOSABLE_TRAD_INTEGRITY: {disp_trad_integrity}")
assert disp_trad_integrity == [("ok",)], f"Traditional DB integrity failed: {disp_trad_integrity}"
print(f"DISPOSABLE_TRAD_FK_ERRORS: {len(disp_trad_fk)}")

# Check migration versions
conn_fast = sqlite3.connect(disposable_fast)
cur_fast = conn_fast.cursor()
cur_fast.execute("SELECT MAX(version) FROM schema_migrations;")
fast_mig_ver = cur_fast.fetchone()[0]
conn_fast.close()

conn_trad = sqlite3.connect(disposable_trad)
cur_trad = conn_trad.cursor()
cur_trad.execute("SELECT version_num FROM traditional_alembic_version;")
trad_mig_ver = cur_trad.fetchone()[0]
conn_trad.close()

print(f"DISPOSABLE_FAST_MIGRATION_VERSION: {fast_mig_ver}")
print(f"DISPOSABLE_TRAD_MIGRATION_VERSION: {trad_mig_ver}")

# 8. Clean up disposable directory
shutil.rmtree(tmp_dir, ignore_errors=True)
print("DISPOSABLE_DATABASES_CLEANED_UP: Temporary directory removed")

# 9. Verify original database integrity
hash_fast_orig_post = sha256_file(FAST_ORIG)
hash_trad_orig_post = sha256_file(TRAD_ORIG)

assert hash_fast_orig_post == hash_fast_orig_pre, f"MUTATION DETECTED in original Fast DB! {hash_fast_orig_post} != {hash_fast_orig_pre}"
assert hash_trad_orig_post == hash_trad_orig_pre, f"MUTATION DETECTED in original Traditional DB! {hash_trad_orig_post} != {hash_trad_orig_pre}"

print(f"ORIGINAL_FAST_DB_POST_HASH: {hash_fast_orig_post} (MATCH)")
print(f"ORIGINAL_TRAD_DB_POST_HASH: {hash_trad_orig_post} (MATCH)")
print("\nALL_PHASE_2_15_RUNTIME_VALIDATION_CHECKS_PASSED_COMPLETELY!")
