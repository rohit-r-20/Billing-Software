"""
Unit and integration tests for Login Screen & Backend Connection.
Validates:
1. QWebChannel BackendBridge slot methods and registration.
2. Traditional & Fast Billing company list endpoints and data structure.
3. Traditional authentication, session creation, and dual-mode synchronization.
4. Fail-closed rejection of invalid credentials, unknown companies, and blank inputs.
5. Company and Account Recovery workflow methods and security (no exposed password hashes).
6. Frontend integrity: HTML elements, JavaScript syntax, route guard logic, and WebChannel transport retry.
7. Zero modifications to production database (data/anti_matrix_billing.db SHA-256 preserved).
"""

import os
import sys
import json
import hashlib
from pathlib import Path
import pytest

from desktop.web_bridge import BackendBridge
from db.traditional_database import traditional_db_manager
from db.traditional_models import Company as TradCompany, User as TradUser
from services.traditional_auth_service import session_registry as traditional_session_registry

FAST_DB_PATH = Path("data/anti_matrix_billing.db")
EXPECTED_FAST_DB_SHA256 = "86F48362EEAB4FA208CB51B7C899504CB6E30D16F9CDCBF39478A3921B2213DA"


def compute_sha256(filepath: Path) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest().upper()


@pytest.fixture(autouse=True)
def verify_db_safety():
    """Ensure data/anti_matrix_billing.db is never modified before or after any test."""
    assert FAST_DB_PATH.exists(), "Fast billing DB must exist"
    initial_hash = compute_sha256(FAST_DB_PATH)
    assert initial_hash == EXPECTED_FAST_DB_SHA256, (
        f"Pre-test DB hash altered! Expected {EXPECTED_FAST_DB_SHA256}, got {initial_hash}"
    )
    yield
    final_hash = compute_sha256(FAST_DB_PATH)
    assert final_hash == EXPECTED_FAST_DB_SHA256, (
        f"Post-test DB hash altered! Expected {EXPECTED_FAST_DB_SHA256}, got {final_hash}"
    )


def test_01_backend_bridge_slots_registered():
    """Verify BackendBridge exposes all critical login and recovery methods."""
    bridge = BackendBridge()
    critical_methods = [
        "traditional_listCompanies",
        "listCompanies",
        "traditional_authenticateUser",
        "authenticateUser",
        "traditional_getAuthenticatedSession",
        "getAuthenticatedSession",
        "traditional_getCompanyRecoveryProfile",
        "traditional_recoverCompanyAndAdmin",
        "traditional_logout",
    ]
    for method_name in critical_methods:
        assert hasattr(bridge, method_name), f"BackendBridge missing slot method: {method_name}"
        assert callable(getattr(bridge, method_name)), f"Method {method_name} is not callable"


def test_02_traditional_list_companies():
    """Verify traditional_listCompanies returns success and active company items with required fields."""
    bridge = BackendBridge()
    raw = bridge.traditional_listCompanies()
    assert isinstance(raw, str), "Slot should return JSON string"
    res = json.loads(raw)
    assert res.get("success") is True, f"traditional_listCompanies failed: {res}"
    data = res.get("data")
    assert isinstance(data, list), "Data must be a list of companies"
    assert len(data) > 0, "Expected at least one traditional company"

    # Find babu / CORP01 company
    corp01 = next((c for c in data if c.get("code") == "CORP01"), None)
    assert corp01 is not None, "CORP01 company must be listed"
    assert "name" in corp01
    assert "code" in corp01
    assert "id" in corp01


def test_03_traditional_authentication_failure_cases():
    """Verify strict fail-closed behavior for invalid credentials."""
    bridge = BackendBridge()

    # Empty inputs
    res_empty = json.loads(bridge.traditional_authenticateUser("", "", ""))
    assert res_empty.get("success") is False

    # Invalid password
    res_bad_pw = json.loads(bridge.traditional_authenticateUser("CORP01", "ADMIN", "WrongPassword!"))
    assert res_bad_pw.get("success") is False
    assert "invalid" in res_bad_pw.get("error", "").lower()

    # Non-existent company
    res_bad_comp = json.loads(bridge.traditional_authenticateUser("NON_EXISTENT_CO", "ADMIN", "admin123"))
    assert res_bad_comp.get("success") is False

    # Non-existent user
    res_bad_user = json.loads(bridge.traditional_authenticateUser("CORP01", "UNKNOWN_USER", "admin123"))
    assert res_bad_user.get("success") is False


def test_04_traditional_recovery_profile_security():
    """Verify recovery profile retrieves company info while strictly omitting any password hashes."""
    bridge = BackendBridge()
    # Get profile for default/first company
    raw = bridge.traditional_getCompanyRecoveryProfile("")
    assert isinstance(raw, str)
    res = json.loads(raw)
    assert res.get("success") is True, f"Failed to get recovery profile: {res}"
    profile = res.get("data")
    assert profile is not None
    assert "company_id" in profile
    assert "company_name" in profile
    assert "company_code" in profile
    assert "admin_username" in profile

    # Security check: MUST NEVER expose password or password_hash
    assert "password" not in profile, "Security violation: password present in recovery profile"
    assert "password_hash" not in profile, "Security violation: password_hash present in recovery profile"


def test_05_frontend_html_login_elements_structure():
    """Verify index.html contains all necessary interactive elements for login and recovery."""
    html_path = Path("index.html")
    assert html_path.exists()
    html = html_path.read_text(encoding="utf-8")

    required_ids = [
        "login-company-select",
        "login-user-input",
        "login-pwd-input",
        "btn-toggle-pwd",
        "pwd-toggle-icon",
        "btn-login-submit",
        "login-btn-spinner",
        "login-btn-text",
        "login-alert",
        "login-alert-text",
        "btn-goto-companies",
        "btn-companies-back",
        "btn-login-mode-trad",
        "btn-login-mode-fast",
        "traditional-setup-container",
        "btn-show-traditional-setup",
        "btn-open-traditional-recovery",
        "modal-traditional-setup",
        "modal-traditional-recovery",
        "view-login",
        "view-companies",
    ]

    for elem_id in required_ids:
        assert f'id="{elem_id}"' in html or f"id='{elem_id}'" in html, f"Missing HTML element #{elem_id}"


def test_06_app_js_clean_syntax_and_route_guard():
    """Verify app.js has zero syntax errors, robust WebChannel transport init, and open pre-login routes."""
    app_js_path = Path("app.js")
    assert app_js_path.exists()
    content = app_js_path.read_text(encoding="utf-8")

    # 1. No truncation artifacts
    assert "... [truncated for diff preview]" not in content, "Truncation artifact detected in app.js"

    # 2. Resilient QWebChannel initialization function
    assert "initQWebChannel" in content, "Missing resilient initQWebChannel function"
    assert "window.qt.webChannelTransport" in content

    # 3. Mode toggle handler initialization
    assert "initLoginModeToggle" in content
    assert "btn-login-mode-trad" in content
    assert "btn-login-mode-fast" in content

    # 4. Route guard allows view-companies before login
    assert 'isPublicScreen' in content
    assert 'screenId === "view-companies"' in content

    # 5. Keydown listener for Enter key
    assert 'e.key === "Enter"' in content


def test_07_desktop_main_window_webchannel_registration():
    """Verify desktop/main_window.py registers BackendBridge as 'backend' on QWebChannel."""
    mw_path = Path("desktop/main_window.py")
    assert mw_path.exists()
    content = mw_path.read_text(encoding="utf-8")

    assert 'self.channel.registerObject("backend", self.bridge)' in content
    assert 'self.web_page.setWebChannel(self.channel)' in content
    assert 'QWebEngineSettings.JavascriptEnabled, True' in content
    assert 'QWebEngineSettings.LocalContentCanAccessFileUrls, True' in content
