"""
Comprehensive Dedicated Test Suite: Phase 2F.2C — C4.8 Gate B4
Collections Management & Receivables Follow-up — UI & WebChannel Integration

Executes inside a real PyQt5 QWebEngineView + QWebChannel + BackendBridge backed by
an isolated disposable SQLite database (upgraded to head via Alembic), verifying all 20
acceptance requirements from Gate B4 Section 7 without touching production databases.
"""

import json
import uuid
import hashlib
from decimal import Decimal
from pathlib import Path
import pytest
from alembic.config import Config
from alembic import command
from sqlalchemy import select, func, text, create_engine
from PyQt5.QtCore import QUrl, QEventLoop, QTimer

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Company,
    Branch,
    User,
    Account,
    SaleInvoice,
    CustomerReceipt,
    ReceiptAllocation,
    JournalEntry,
    StockMovement,
    CollectionActivity,
    PromiseToPay,
    PromiseToPayInvoice,
    PromiseStatusHistory,
    PromiseStatus,
)
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_ar_ageing_service import TraditionalARAgeingService
from services.traditional_customer_credit_service import TraditionalCustomerCreditService
from services.traditional_collections_service import TraditionalCollectionsService
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_user_service import TraditionalUserService
from services.traditional_auth_service import session_registry as trad_session_registry
from desktop.web_bridge import BackendBridge

BASE_DIR = Path(__file__).resolve().parent.parent.parent
INDEX_HTML_PATH = BASE_DIR / "index.html"

FAST_BILLING_DB_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRADITIONAL_DB_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
PRODUCTION_ALEMBIC_VERSION = "009_merge_config_and_payments"


def _eval_js(view, script):
    loop = QEventLoop()
    out = {"val": None}

    def _cb(res):
        out["val"] = res
        loop.quit()

    view.page().runJavaScript(script, _cb)
    loop.exec_()
    return out["val"]


def _wait_ms(ms=150):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec_()


def _wait_until(view, js_pred, timeout_ms=4000, step_ms=60):
    elapsed = 0
    while elapsed < timeout_ms:
        if _eval_js(view, js_pred):
            return True
        _wait_ms(step_ms)
        elapsed += step_ms
    return False


@pytest.fixture(scope="module")
def b4_ui_env(qt_app, tmp_path_factory):
    from PyQt5.QtWebChannel import QWebChannel
    from PyQt5.QtWebEngineWidgets import QWebEngineView

    db_dir = tmp_path_factory.mktemp("collections_b4_ui")
    db_file = db_dir / "collections_b4_ui.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = BASE_DIR / "traditional_alembic.ini"
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    mgr = TraditionalDatabaseManager(database_url=db_url)
    accounting_svc = TraditionalAccountingService(db_manager=mgr)
    payment_svc = TraditionalPaymentService(db_manager=mgr, accounting_service=accounting_svc)
    ar_ageing_svc = TraditionalARAgeingService(
        db_manager=mgr, accounting_service=accounting_svc, payment_service=payment_svc
    )
    customer_credit_svc = TraditionalCustomerCreditService(
        db_manager=mgr, payment_service=payment_svc, accounting_service=accounting_svc, ar_ageing_service=ar_ageing_svc
    )
    collections_svc = TraditionalCollectionsService(
        db_manager=mgr,
        payment_service=payment_svc,
        ar_ageing_service=ar_ageing_svc,
        customer_credit_service=customer_credit_svc,
        accounting_service=accounting_svc,
    )
    company_svc = TraditionalCompanyService(mgr)
    user_svc = TraditionalUserService(mgr, trad_session_registry)

    cid = str(uuid.uuid4())
    empty_cid = str(uuid.uuid4())
    bid = str(uuid.uuid4())
    empty_bid = str(uuid.uuid4())
    admin_uid = str(uuid.uuid4())
    manager_uid = str(uuid.uuid4())
    cashier_uid = str(uuid.uuid4())
    empty_admin_uid = str(uuid.uuid4())

    with mgr.session_scope() as sess:
        c1 = Company(id=cid, name="B4 Collections Corp", code="COLB4", fin_year="2026-2027")
        c2 = Company(id=empty_cid, name="Empty Corp", code="EMPTY4", fin_year="2026-2027")
        b1 = Branch(id=bid, company_id=cid, code="BR01", name="Main Branch")
        b2 = Branch(id=empty_bid, company_id=empty_cid, code="BR01", name="Empty Branch")
        u_admin = User(id=admin_uid, company_id=cid, username="ADMIN_B4", full_name="Admin Collector", role_name="Administrator", password_hash="hash")
        u_mgr = User(id=manager_uid, company_id=cid, username="MGR_B4", full_name="Senior Manager", role_name="Manager", password_hash="hash")
        u_cashier = User(id=cashier_uid, company_id=cid, username="CASHIER_B4", full_name="Counter Cashier", role_name="Cashier", password_hash="hash")
        u_empty = User(id=empty_admin_uid, company_id=empty_cid, username="EMPTY_ADM", full_name="Empty Admin", role_name="Administrator", password_hash="hash")
        sess.add_all([c1, c2, b1, b2, u_admin, u_mgr, u_cashier, u_empty])

    view = QWebEngineView()
    channel = QWebChannel(view)
    bridge = BackendBridge(parent=view)
    bridge._traditional_company_service = company_svc
    bridge._traditional_user_service = user_svc
    bridge._traditional_accounting_service = accounting_svc
    bridge._traditional_payment_service = payment_svc
    bridge._traditional_ar_ageing_service = ar_ageing_svc
    bridge._traditional_customer_credit_service = customer_credit_svc
    bridge._traditional_collections_service = collections_svc

    channel.registerObject("backend", bridge)
    view.page().setWebChannel(channel)
    view.resize(1280, 800)
    view.show()
    view.load(QUrl.fromLocalFile(str(INDEX_HTML_PATH)))

    load_loop = QEventLoop()
    view.loadFinished.connect(lambda _ok: load_loop.quit())
    load_loop.exec_()
    _wait_ms(400)

    admin_tok = trad_session_registry.create_session(
        user_id=admin_uid, company_id=cid, branch_id=bid, role_name="Administrator", username="ADMIN_B4"
    )
    cashier_tok = trad_session_registry.create_session(
        user_id=cashier_uid, company_id=cid, branch_id=bid, role_name="Cashier", username="CASHIER_B4"
    )
    empty_tok = trad_session_registry.create_session(
        user_id=empty_admin_uid, company_id=empty_cid, branch_id=empty_bid, role_name="Administrator", username="EMPTY_ADM"
    )

    env = {
        "view": view,
        "bridge": bridge,
        "mgr": mgr,
        "collections_svc": collections_svc,
        "cid": cid,
        "empty_cid": empty_cid,
        "bid": bid,
        "empty_bid": empty_bid,
        "admin_uid": admin_uid,
        "manager_uid": manager_uid,
        "cashier_uid": cashier_uid,
        "admin_tok": admin_tok,
        "cashier_tok": cashier_tok,
        "empty_tok": empty_tok,
    }
    yield env

    trad_session_registry.revoke_session(admin_tok)
    trad_session_registry.revoke_session(cashier_tok)
    trad_session_registry.revoke_session(empty_tok)
    view.close()


def _activate_ui_session(env, role_mode="admin"):
    view = env["view"]
    bridge = env["bridge"]
    if role_mode == "cashier":
        tok = env["cashier_tok"]
        uid = env["cashier_uid"]
        uname = "CASHIER_B4"
        role = "Cashier"
        cid, bid, cname = env["cid"], env["bid"], "B4 Collections Corp"
    elif role_mode == "empty":
        tok = env["empty_tok"]
        uid = env["empty_uid"] if "empty_uid" in env else trad_session_registry.get_session(env["empty_tok"]).user_id
        uname = "EMPTY_ADM"
        role = "Administrator"
        cid, bid, cname = env["empty_cid"], env["empty_bid"], "Empty Corp"
    else:
        tok = env["admin_tok"]
        uid = env["admin_uid"]
        uname = "ADMIN_B4"
        role = "Administrator"
        cid, bid, cname = env["cid"], env["bid"], "B4 Collections Corp"

    bridge._traditional_session = trad_session_registry.get_session(tok)
    _eval_js(view, f"""
        (() => {{
            window.confirm = () => true;
            window.alert = (m) => console.log('[UI ALERT]', m);
            if (window.WorkspaceManager) window.WorkspaceManager.reset();
            const comp = {{ id: '{cid}', code: 'COLB4', name: '{cname}', finYear: '2026-2027' }};
            window.BusinessContext.setAuthenticatedSession({{
                user: {{ id: '{uid}', username: '{uname}', role: '{role}', displayName: '{uname}' }},
                company: comp,
                branch: {{ id: '{bid}', code: 'BR01', name: 'Main Branch' }}
            }});
            activeCompany = comp;
            activeBillingMode = 'traditional';
            showScreen('view-dashboard');
        }})();
    """)
    _wait_ms(120)


def _seed_customer(mgr, cid, code, name):
    cust_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        sess.add(Account(id=cust_id, company_id=cid, code=code, name=name, account_type="Debtor"))
    return cust_id


def _seed_invoice(mgr, cid, bid, cust_id, vno, total, vdate="2026-10-01"):
    inv_id = str(uuid.uuid4())
    amt = Decimal(total)
    with mgr.session_scope() as sess:
        sess.add(SaleInvoice(
            id=inv_id, voucher_id=str(uuid.uuid4()), company_id=cid, branch_id=bid,
            financial_year="2026-2027", series="Main",
            sequence_number=int(uuid.uuid4().int % 1000000) + 1,
            voucher_number=vno, vch_date=vdate, party_name="Debtor Party",
            account_id=cust_id, sale_type="L/GST-18%", payment_method="CREDIT",
            subtotal=amt, taxable_amount=amt, grand_total=amt, total_amount=amt,
            items_json="[]", status="POSTED",
        ))
    return inv_id


# =============================================================================
# 1. NAVIGATION & WORKSPACE RENDERING
# =============================================================================
def test_01_collections_navigation_and_workspace_rendering(b4_ui_env):
    """Scenario 01: Sidebar navigation, AR screen button, standalone layout, ribbon, and tabs render."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]

    res = _eval_js(view, """
        (() => {
            const navItems = Array.isArray(PRIMARY_NAV_CONFIG) ? PRIMARY_NAV_CONFIG : [];
            const displaySec = navItems.find(s => s.id === 'display');
            const colNav = displaySec ? displaySec.submenus.find(m => m.id === 'sub-disp-collections') : null;
            if (window.SidebarNav && colNav) window.SidebarNav.executeAction(colNav);
            else showScreen('view-collections');

            const sec = document.getElementById('view-collections');
            const activeWs = window.WorkspaceManager ? window.WorkspaceManager.getActiveWorkspace() : null;
            return {
                has_nav: !!colNav,
                nav_target: colNav ? colNav.targetView : null,
                screen_active: !!(sec && sec.classList.contains('active')),
                standalone_class: document.body.classList.contains('in-standalone-page'),
                ws_view: activeWs ? activeWs.viewId : null,
                tabs_count: document.querySelectorAll('#view-collections [data-col-tab]').length,
                kpi_count: document.querySelectorAll('#col-kpi-strip .col-kpi-card').length,
                ar_btn_exists: !!document.getElementById('btn-cust-out-open-collections'),
            };
        })();
    """)
    assert res["has_nav"] is True
    assert res["nav_target"] == "view-collections"
    assert res["screen_active"] is True
    assert res["standalone_class"] is True
    assert res["ws_view"] == "view-collections"
    assert res["tabs_count"] == 4
    assert res["kpi_count"] == 5
    assert res["ar_btn_exists"] is True


# =============================================================================
# 2. WORKLIST LOADING & KPI CARDS
# =============================================================================
def test_02_worklist_loading_and_kpi_cards(b4_ui_env):
    """Scenario 02: Worklist and KPI cards populate strictly from authoritative backend data."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    mgr = b4_ui_env["mgr"]
    svc = b4_ui_env["collections_svc"]
    cid, bid, admin_uid = b4_ui_env["cid"], b4_ui_env["bid"], b4_ui_env["admin_uid"]

    cust_id = _seed_customer(mgr, cid, "COL-C01", "Omega Traders")
    inv_id = _seed_invoice(mgr, cid, bid, cust_id, "INV-B4-01", "15000.00", vdate="2026-10-05")
    svc.record_collection_activity(
        company_id=cid, customer_account_id=cust_id, invoice_id=inv_id,
        activity_type="CALL", contact_method="PHONE", outcome="CALL_BACK",
        activity_date="2026-11-28", next_followup_date="2026-11-28",
        notes="Initial reminder", assigned_user_id=admin_uid, recorded_by_user_id=admin_uid,
    )
    svc.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id, invoice_id=inv_id,
        promised_amount="15000.00", promise_date="2026-12-05",
        assigned_user_id=admin_uid, created_by_user_id=admin_uid,
    )

    _eval_js(view, """
        (() => {
            document.getElementById('col-as-of-date').value = '2026-11-28';
            document.getElementById('col-as-of-date').dispatchEvent(new Event('change'));
            showScreen('view-collections');
            window.CollectionsUI.switchTab('worklist');
        })();
    """)
    assert _wait_until(view, "document.querySelectorAll('#col-worklist-tbody tr').length >= 1 && !document.getElementById('col-worklist-tbody').innerText.includes('Loading')")

    res = _eval_js(view, """
        (() => ({
            tbody_text: document.getElementById('col-worklist-tbody').innerText,
            kpi_overdue: document.getElementById('col-kpi-overdue-amt').textContent,
            kpi_pending: document.getElementById('col-kpi-pending-ptp').textContent,
            kpi_fu_due: document.getElementById('col-kpi-fu-due').textContent,
        }))();
    """)
    assert "Omega Traders" in res["tbody_text"]
    assert "INV-B4-01" in res["tbody_text"]
    assert "15,000" in res["kpi_overdue"]
    assert "15,000" in res["kpi_pending"]
    assert int(res["kpi_fu_due"]) >= 1


# =============================================================================
# 3. QUEUE SWITCHING & FILTERING
# =============================================================================
def test_03_queue_switching_and_filtering(b4_ui_env):
    """Scenario 03: Clicking queue filter pills switches active backend filter cleanly."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    mgr = b4_ui_env["mgr"]
    svc = b4_ui_env["collections_svc"]
    cid, bid, admin_uid = b4_ui_env["cid"], b4_ui_env["bid"], b4_ui_env["admin_uid"]

    cust_brk = _seed_customer(mgr, cid, "COL-BRK", "Defaulted Debtor")
    _seed_invoice(mgr, cid, bid, cust_brk, "INV-B4-BRK", "9000.00", vdate="2026-09-15")
    svc.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_brk,
        promised_amount="9000.00", promise_date="2026-11-15",
        assigned_user_id=admin_uid, created_by_user_id=admin_uid,
    )

    _eval_js(view, """
        (() => {
            showScreen('view-collections');
            document.getElementById('col-as-of-date').value = '2026-11-28';
            document.getElementById('col-as-of-date').dispatchEvent(new Event('change'));
            document.querySelector('[data-col-filter="BROKEN_PROMISES"]').click();
        })();
    """)
    assert _wait_until(view, "document.getElementById('col-worklist-tbody').innerText.includes('Defaulted Debtor')")

    txt_broken = _eval_js(view, "document.getElementById('col-worklist-tbody').innerText")
    assert "Defaulted Debtor" in txt_broken
    assert "Omega Traders" not in txt_broken

    # Switch to MY_ASSIGNMENTS & search filter
    _eval_js(view, """
        (() => {
            document.querySelector('[data-col-filter="MY_ASSIGNMENTS"]').click();
            const s = document.getElementById('col-worklist-search');
            s.value = 'Omega';
            s.dispatchEvent(new Event('input'));
        })();
    """)
    assert _wait_until(view, "document.getElementById('col-worklist-tbody').innerText.includes('Omega Traders')")


# =============================================================================
# 4. PAGINATION
# =============================================================================
def test_04_worklist_pagination(b4_ui_env):
    """Scenario 04: Worklist enforces backend limit/offset pagination with Next/Previous controls."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    mgr = b4_ui_env["mgr"]
    cid, bid = b4_ui_env["cid"], b4_ui_env["bid"]

    for i in range(11):
        c = _seed_customer(mgr, cid, f"PAG-{i:02d}", f"Paged Customer {i:02d}")
        _seed_invoice(mgr, cid, bid, c, f"INV-PAG-{i:02d}", "1000.00", vdate="2026-10-01")

    _eval_js(view, """
        (() => {
            showScreen('view-collections');
            document.getElementById('col-worklist-search').value = '';
            document.getElementById('col-worklist-search').dispatchEvent(new Event('input'));
            document.querySelector('[data-col-filter="ALL"]').click();
            const ps = document.getElementById('col-page-size');
            ps.value = '10';
            ps.dispatchEvent(new Event('change'));
        })();
    """)
    assert _wait_until(view, "document.querySelectorAll('#col-worklist-tbody tr').length === 10 && document.getElementById('col-pagination-info').textContent.includes('1–10')")

    p1 = _eval_js(view, """
        (() => ({
            info: document.getElementById('col-pagination-info').textContent,
            prev_dis: document.getElementById('btn-col-prev-page').disabled,
            next_dis: document.getElementById('btn-col-next-page').disabled,
        }))();
    """)
    assert p1["prev_dis"] is True
    assert p1["next_dis"] is False

    _eval_js(view, "document.getElementById('btn-col-next-page').click();")
    assert _wait_until(view, "document.getElementById('col-pagination-info').textContent.includes('11–')")

    p2 = _eval_js(view, """
        (() => ({
            info: document.getElementById('col-pagination-info').textContent,
            prev_dis: document.getElementById('btn-col-prev-page').disabled,
            rows: document.querySelectorAll('#col-worklist-tbody tr').length,
        }))();
    """)
    assert p2["prev_dis"] is False
    assert p2["rows"] >= 2


# =============================================================================
# 5. CUSTOMER COLLECTIONS VIEW
# =============================================================================
def test_05_customer_collections_view(b4_ui_env):
    """Scenario 05: Clicking Manage opens Customer Collections View with AR, invoices, promises, and log."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]

    _eval_js(view, """
        (() => {
            showScreen('view-collections');
            document.querySelector('[data-col-filter="ALL"]').click();
            const s = document.getElementById('col-worklist-search');
            s.value = 'Omega Traders';
            s.dispatchEvent(new Event('input'));
        })();
    """)
    assert _wait_until(view, "document.querySelector('#col-worklist-tbody .col-btn-manage') !== null")

    _eval_js(view, "document.querySelector('#col-worklist-tbody .col-btn-manage').click();")
    assert _wait_until(
        view,
        "document.getElementById('col-cust-title').textContent.includes('Omega Traders') "
        "&& document.getElementById('col-cust-unpaid-inv').textContent.includes('15,000') "
        "&& document.querySelectorAll('#col-cust-invoices-tbody tr').length >= 1 "
        "&& !document.getElementById('col-cust-promises-tbody').innerText.includes('Loading') "
        "&& !document.getElementById('col-cust-activities-tbody').innerText.includes('Loading')"
    )

    res = _eval_js(view, """
        (() => ({
            unpaid_inv: document.getElementById('col-cust-unpaid-inv').textContent,
            inv_txt: document.getElementById('col-cust-invoices-tbody').innerText,
            ptp_txt: document.getElementById('col-cust-promises-tbody').innerText,
            act_txt: document.getElementById('col-cust-activities-tbody').innerText,
        }))();
    """)
    assert "15,000" in res["unpaid_inv"]
    assert "INV-B4-01" in res["inv_txt"]
    assert "PENDING" in res["ptp_txt"].upper() or "Pending" in res["ptp_txt"]
    assert "Initial reminder" in res["act_txt"]


# =============================================================================
# 6 & 7. ACTIVITY CREATION & DUPLICATE SUBMISSION PREVENTION
# =============================================================================
def test_06_activity_creation_through_ui(b4_ui_env):
    """Scenario 06: Record Collection Activity modal creates activity with session author attribution."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    mgr = b4_ui_env["mgr"]
    admin_uid = b4_ui_env["admin_uid"]
    with mgr.session_scope() as sess:
        cust = sess.scalar(select(Account).where((Account.company_id == b4_ui_env["cid"]) & (Account.code == "COL-C01")))
        cust_id = cust.id

    _eval_js(view, f"window.openCustomerCollectionsView('{cust_id}', 'Omega Traders');")
    assert _wait_until(view, "document.getElementById('col-cust-title').textContent.includes('Omega Traders')")

    _eval_js(view, "document.getElementById('btn-col-cust-log-activity').click();")
    assert _wait_until(view, "document.getElementById('modal-collection-activity').classList.contains('show')")

    _eval_js(view, """
        (() => {
            document.getElementById('col-act-type').value = 'VISIT';
            document.getElementById('col-act-method').value = 'VISIT';
            document.getElementById('col-act-outcome').value = 'CALL_BACK';
            document.getElementById('col-act-date').value = '2026-11-28';
            document.getElementById('col-act-followup-date').value = '2026-11-30';
            document.getElementById('col-act-notes').value = 'B4 UI logged site visit';
            document.getElementById('btn-col-act-submit').click();
        })();
    """)
    assert _wait_until(view, "!document.getElementById('modal-collection-activity').classList.contains('show') && document.getElementById('col-cust-activities-tbody').innerText.includes('B4 UI logged site visit')")

    with mgr.session_scope() as sess:
        act = sess.scalar(select(CollectionActivity).where(CollectionActivity.notes == "B4 UI logged site visit"))
        assert act is not None
        assert act.recorded_by_user_id == admin_uid
        assert act.activity_type == "VISIT"


def test_07_duplicate_submission_prevention(b4_ui_env):
    """Scenario 07: Rapid double-click on activity submit creates exactly one backend record."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    mgr = b4_ui_env["mgr"]
    with mgr.session_scope() as sess:
        cust = sess.scalar(select(Account).where((Account.company_id == b4_ui_env["cid"]) & (Account.code == "COL-C01")))
        cust_id = cust.id

    _eval_js(view, f"window.openCustomerCollectionsView('{cust_id}', 'Omega Traders');")
    assert _wait_until(view, "document.getElementById('col-cust-title').textContent.includes('Omega Traders')")

    unique_note = f"DupeGuard-{uuid.uuid4().hex[:8]}"
    _eval_js(view, f"""
        (() => {{
            document.getElementById('btn-col-cust-log-activity').click();
            document.getElementById('col-act-type').value = 'EMAIL';
            document.getElementById('col-act-method').value = 'EMAIL';
            document.getElementById('col-act-outcome').value = 'NO_ANSWER';
            document.getElementById('col-act-date').value = '2026-11-28';
            document.getElementById('col-act-notes').value = '{unique_note}';
            const btn = document.getElementById('btn-col-act-submit');
            btn.click();
            btn.click();
            return btn.disabled;
        }})();
    """)
    assert _wait_until(view, f"!document.getElementById('modal-collection-activity').classList.contains('show')")

    with mgr.session_scope() as sess:
        cnt = sess.scalar(select(func.count(CollectionActivity.id)).where(CollectionActivity.notes == unique_note))
        assert cnt == 1


# =============================================================================
# 8. PROMISE CREATION (SINGLE & MULTI-INVOICE VALIDATION)
# =============================================================================
def test_08_promise_creation_single_and_multi_invoice(b4_ui_env):
    """Scenario 08: Multi-invoice promise validates sum mismatch and persists normalized allocations."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    mgr = b4_ui_env["mgr"]
    cid, bid = b4_ui_env["cid"], b4_ui_env["bid"]

    cust_id = _seed_customer(mgr, cid, "COL-MULTI", "Multi Invoice Customer")
    _seed_invoice(mgr, cid, bid, cust_id, "INV-M1", "6000.00", vdate="2026-10-02")
    _seed_invoice(mgr, cid, bid, cust_id, "INV-M2", "4000.00", vdate="2026-10-03")

    _eval_js(view, f"window.openCustomerCollectionsView('{cust_id}', 'Multi Invoice Customer');")
    assert _wait_until(view, "document.querySelectorAll('#col-cust-invoices-tbody tr').length === 2")

    _eval_js(view, """
        (() => {
            document.getElementById('btn-col-cust-create-ptp').click();
            document.querySelector('input[name="col-ptp-mode"][value="multi"]').checked = true;
            document.querySelector('input[name="col-ptp-mode"][value="multi"]').dispatchEvent(new Event('change'));
        })();
    """)
    assert _wait_until(view, "document.querySelectorAll('#col-ptp-multi-tbody tr').length === 2")

    # 1. Trigger mismatch validation first (Promised 10000 vs Allocated 5000)
    err_txt = _eval_js(view, """
        (() => {
            document.getElementById('col-ptp-amount').value = '10000.00';
            document.getElementById('col-ptp-date').value = '2026-12-12';
            const chks = document.querySelectorAll('.col-ptp-alloc-chk');
            const amts = document.querySelectorAll('.col-ptp-alloc-amt');
            chks[0].checked = true; amts[0].value = '5000.00';
            document.getElementById('btn-col-ptp-submit').click();
            return document.getElementById('col-ptp-error-banner').textContent;
        })();
    """)
    assert "must equal Promised Amount" in err_txt

    # 2. Fix allocation sum (6000 + 4000 = 10000) and submit
    _eval_js(view, """
        (() => {
            const chks = document.querySelectorAll('.col-ptp-alloc-chk');
            const amts = document.querySelectorAll('.col-ptp-alloc-amt');
            chks[0].checked = true; amts[0].value = '6000.00';
            chks[1].checked = true; amts[1].value = '4000.00';
            document.getElementById('col-ptp-notes').value = 'Multi-invoice UI promise';
            document.getElementById('btn-col-ptp-submit').click();
        })();
    """)
    assert _wait_until(view, "!document.getElementById('modal-collection-promise').classList.contains('show') && document.getElementById('col-cust-promises-tbody').innerText.includes('2 invoices')")


# =============================================================================
# 9. PROMISE RESCHEDULING
# =============================================================================
def test_09_promise_rescheduling_preserves_chain(b4_ui_env):
    """Scenario 09: Rescheduling creates linked child PENDING promise without overwriting history."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    mgr = b4_ui_env["mgr"]
    with mgr.session_scope() as sess:
        cust = sess.scalar(select(Account).where((Account.company_id == b4_ui_env["cid"]) & (Account.code == "COL-MULTI")))
        cust_id = cust.id

    _eval_js(view, f"window.openCustomerCollectionsView('{cust_id}', 'Multi Invoice Customer');")
    assert _wait_until(view, "document.querySelector('#col-cust-promises-tbody .col-ptp-resched') !== null")

    _eval_js(view, "document.querySelector('#col-cust-promises-tbody .col-ptp-resched').click();")
    assert _wait_until(view, "document.getElementById('modal-collection-promise-detail').classList.contains('show')")

    _eval_js(view, """
        (() => {
            document.getElementById('col-resched-new-date').value = '2026-12-20';
            document.getElementById('col-resched-reason').value = 'Year-end bank clearing';
            document.getElementById('btn-col-resched-submit').click();
        })();
    """)
    assert _wait_until(view, "document.getElementById('col-pdet-date').textContent === '2026-12-20' && document.getElementById('col-pdet-resched-count').textContent === '1'")

    chain_txt = _eval_js(view, "document.getElementById('col-pdet-chain-links').innerText")
    assert "Original Commitment" in chain_txt
    _eval_js(view, "document.getElementById('btn-col-pdet-close').click();")


# =============================================================================
# 10. PROMISE CANCELLATION
# =============================================================================
def test_10_promise_cancellation_preserves_history(b4_ui_env):
    """Scenario 10: Cancelling active promise requires reason + confirmation and records CANCELLED status."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    mgr = b4_ui_env["mgr"]
    with mgr.session_scope() as sess:
        cust = sess.scalar(select(Account).where((Account.company_id == b4_ui_env["cid"]) & (Account.code == "COL-MULTI")))
        cust_id = cust.id

    _eval_js(view, f"window.openCustomerCollectionsView('{cust_id}', 'Multi Invoice Customer');")
    assert _wait_until(view, "document.querySelector('#col-cust-promises-tbody .col-ptp-cancel') !== null")

    _eval_js(view, "document.querySelector('#col-cust-promises-tbody .col-ptp-cancel').click();")
    assert _wait_until(view, "document.getElementById('modal-collection-promise-detail').classList.contains('show')")

    # Attempt without reason -> error
    err = _eval_js(view, """
        (() => {
            document.getElementById('btn-col-cancel-ptp-submit').click();
            return document.getElementById('col-pdet-error-banner').textContent;
        })();
    """)
    assert "mandatory" in err.lower()

    # Fill reason + confirm
    _eval_js(view, """
        (() => {
            document.getElementById('col-cancel-ptp-reason').value = 'Customer issued credit adjustment request';
            document.getElementById('col-cancel-ptp-confirm-chk').checked = true;
            document.getElementById('btn-col-cancel-ptp-submit').click();
        })();
    """)
    assert _wait_until(view, "document.getElementById('col-pdet-status').innerText.toUpperCase().includes('CANCELLED')")
    _eval_js(view, "document.getElementById('btn-col-pdet-close').click();")


# =============================================================================
# 11. BROKEN PROMISES DISPLAY & EVALUATION WORKFLOW
# =============================================================================
def test_11_broken_promise_display_and_evaluation(b4_ui_env):
    """Scenario 11: Broken Promises tab previews expired commitments and runs Evaluate & Mark Broken."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    mgr = b4_ui_env["mgr"]

    _eval_js(view, """
        (() => {
            showScreen('view-collections');
            document.getElementById('col-as-of-date').value = '2026-11-28';
            window.CollectionsUI.switchTab('promises');
        })();
    """)
    assert _wait_until(view, "document.getElementById('col-broken-preview-tbody').innerText.includes('Defaulted Debtor')")

    _eval_js(view, "document.getElementById('btn-col-evaluate-broken').click();")
    assert _wait_until(view, "document.getElementById('col-promises-status-banner').innerText.includes('transitioned to BROKEN')")

    with mgr.session_scope() as sess:
        broken_cnt = sess.scalar(select(func.count(PromiseToPay.id)).where(PromiseToPay.status == PromiseStatus.BROKEN))
        assert broken_cnt >= 1


# =============================================================================
# 12. RECEIPT RECONCILIATION (PARTIAL REJECTION + FULL MATCH)
# =============================================================================
def test_12_receipt_reconciliation_full_and_partial_rejection(b4_ui_env):
    """Scenario 12: UI shows posted receipts, rejects partial receipt reconciliation cleanly, and keeps full match."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    mgr = b4_ui_env["mgr"]
    svc = b4_ui_env["collections_svc"]
    cid, bid, admin_uid = b4_ui_env["cid"], b4_ui_env["bid"], b4_ui_env["admin_uid"]

    cust_id = _seed_customer(mgr, cid, "COL-REC", "Reconcile UI Customer")
    inv_id = _seed_invoice(mgr, cid, bid, cust_id, "INV-REC-UI", "12000.00", vdate="2026-10-10")
    ptp = svc.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id, invoice_id=inv_id,
        promised_amount="12000.00", promise_date="2026-12-05",
        assigned_user_id=admin_uid, created_by_user_id=admin_uid,
    )

    bank_id = str(uuid.uuid4())
    part_rcpt_id = str(uuid.uuid4())
    full_rcpt_id = str(uuid.uuid4())
    with mgr.session_scope() as sess:
        sess.add(Account(id=bank_id, company_id=cid, code="BNK-UI", name="Bank UI", account_type="Bank"))
        # Partial receipt (4000 < 12000)
        sess.add(CustomerReceipt(
            id=part_rcpt_id, company_id=cid, branch_id=bid, financial_year="2026-2027",
            voucher_number="RCT-PART-UI", receipt_date="2026-11-28",
            customer_account_id=cust_id, deposit_account_id=bank_id,
            total_amount=Decimal("4000.00"), allocated_amount=Decimal("4000.00"),
            unallocated_amount=Decimal("0.00"), status="POSTED", created_by=admin_uid,
        ))
        sess.add(ReceiptAllocation(id=str(uuid.uuid4()), receipt_id=part_rcpt_id, invoice_id=inv_id, allocated_amount=Decimal("4000.00")))
        # Full receipt (12000)
        sess.add(CustomerReceipt(
            id=full_rcpt_id, company_id=cid, branch_id=bid, financial_year="2026-2027",
            voucher_number="RCT-FULL-UI", receipt_date="2026-11-28",
            customer_account_id=cust_id, deposit_account_id=bank_id,
            total_amount=Decimal("12000.00"), allocated_amount=Decimal("12000.00"),
            unallocated_amount=Decimal("0.00"), status="POSTED", created_by=admin_uid,
        ))
        sess.add(ReceiptAllocation(id=str(uuid.uuid4()), receipt_id=full_rcpt_id, invoice_id=inv_id, allocated_amount=Decimal("12000.00")))

    _eval_js(view, f"window.openCustomerCollectionsView('{cust_id}', 'Reconcile UI Customer');")
    assert _wait_until(view, "document.querySelector('#col-cust-promises-tbody .col-ptp-recon') !== null")

    _eval_js(view, "document.querySelector('#col-cust-promises-tbody .col-ptp-recon').click();")
    assert _wait_until(view, "document.getElementById('col-rec-receipts-tbody').innerText.includes('RCT-PART-UI')")

    # 1. Select partial receipt -> must show backend rejection and keep promise PENDING
    _eval_js(view, f"""
        (() => {{
            document.querySelector('input[name="col-rec-receipt-radio"][value="{part_rcpt_id}"]').checked = true;
            document.getElementById('btn-col-rec-submit').click();
        }})();
    """)
    assert _wait_until(view, "document.getElementById('col-rec-error-banner').style.display === 'block'")
    err_msg = _eval_js(view, "document.getElementById('col-rec-error-banner').textContent")
    assert "partial" in err_msg.lower() or "less than" in err_msg.lower() or "12000" in err_msg

    # 2. Select full receipt -> succeeds and marks KEPT
    _eval_js(view, f"""
        (() => {{
            document.querySelector('input[name="col-rec-receipt-radio"][value="{full_rcpt_id}"]').checked = true;
            document.getElementById('btn-col-rec-submit').click();
        }})();
    """)
    assert _wait_until(view, "!document.getElementById('modal-collection-reconcile').classList.contains('show') && document.getElementById('col-cust-promises-tbody').innerText.toUpperCase().includes('KEPT')")


# =============================================================================
# 13. FOLLOW-UPS TAB (DUE TODAY & OVERDUE)
# =============================================================================
def test_13_followup_management_tab_due_and_overdue(b4_ui_env):
    """Scenario 13: Follow-ups Manager displays due today and overdue follow-ups with mine-only filter."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    mgr = b4_ui_env["mgr"]
    svc = b4_ui_env["collections_svc"]
    cid, admin_uid = b4_ui_env["cid"], b4_ui_env["admin_uid"]

    cust_id = _seed_customer(mgr, cid, "COL-FU-OD", "Overdue Followup Customer")
    svc.record_collection_activity(
        company_id=cid, customer_account_id=cust_id, activity_type="CALL",
        contact_method="PHONE", outcome="CALL_BACK",
        activity_date="2026-11-20", next_followup_date="2026-11-22",
        notes="Overdue callback item", assigned_user_id=admin_uid, recorded_by_user_id=admin_uid,
    )

    _eval_js(view, """
        (() => {
            showScreen('view-collections');
            document.getElementById('col-as-of-date').value = '2026-11-28';
            window.CollectionsUI.switchTab('followups');
        })();
    """)
    assert _wait_until(view, "document.getElementById('col-followups-tbody').innerText.includes('Omega Traders')")

    _eval_js(view, "document.querySelector('[data-col-fu-mode=\"OVERDUE\"]').click();")
    assert _wait_until(view, "document.getElementById('col-followups-tbody').innerText.includes('Overdue callback item')")


# =============================================================================
# 14. REASSIGN COLLECTION CASE
# =============================================================================
def test_14_case_reassignment_workflow(b4_ui_env):
    """Scenario 14: Authorized user reassigns collection case via Slot 87 using listed active staff."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    mgr = b4_ui_env["mgr"]
    svc = b4_ui_env["collections_svc"]
    cid, admin_uid, mgr_uid = b4_ui_env["cid"], b4_ui_env["admin_uid"], b4_ui_env["manager_uid"]

    cust_id = _seed_customer(mgr, cid, "COL-REAS", "Reassign UI Customer")
    svc.create_promise_to_pay(
        company_id=cid, customer_account_id=cust_id,
        promised_amount="5500.00", promise_date="2026-12-10",
        assigned_user_id=admin_uid, created_by_user_id=admin_uid,
    )

    _eval_js(view, f"window.openCustomerCollectionsView('{cust_id}', 'Reassign UI Customer');")
    assert _wait_until(view, "document.getElementById('col-cust-promises-tbody').innerText.includes('ADMIN_B4')")

    _eval_js(view, "document.getElementById('btn-col-cust-reassign').click();")
    assert _wait_until(view, f"document.querySelector('#col-reas-user-select option[value=\"{mgr_uid}\"]') !== null")

    _eval_js(view, f"""
        (() => {{
            document.getElementById('col-reas-user-select').value = '{mgr_uid}';
            document.getElementById('col-reas-reason').value = 'Shift to senior manager';
            document.getElementById('col-reas-confirm-chk').checked = true;
            document.getElementById('btn-col-reas-submit').click();
        }})();
    """)
    assert _wait_until(view, "!document.getElementById('modal-collection-reassign').classList.contains('show') && document.getElementById('col-cust-promises-tbody').innerText.includes('MGR_B4')")


# =============================================================================
# 15. AUTHORIZATION-BASED UI BEHAVIOR (CASHIER READ-ONLY)
# =============================================================================
def test_15_authorization_based_ui_behavior(b4_ui_env):
    """Scenario 15: Cashier role gets Read-Only mode, hidden mutation buttons, and working read views."""
    _activate_ui_session(b4_ui_env, "cashier")
    view = b4_ui_env["view"]

    _eval_js(view, "showScreen('view-collections'); window.CollectionsUI.switchTab('worklist');")
    assert _wait_until(view, "document.querySelectorAll('#col-worklist-tbody tr').length >= 1")

    res = _eval_js(view, """
        (() => {
            const banner = document.getElementById('col-readonly-role-banner');
            const logBtn = document.getElementById('btn-col-cust-log-activity');
            const evalBtn = document.getElementById('btn-col-evaluate-broken');
            const quickLogBtns = document.querySelectorAll('#col-worklist-tbody .col-btn-quick-log').length;
            return {
                banner_visible: banner && banner.style.display !== 'none',
                log_hidden_or_disabled: logBtn && (logBtn.style.display === 'none' || logBtn.disabled),
                eval_hidden_or_disabled: evalBtn && (evalBtn.style.display === 'none' || evalBtn.disabled),
                quick_log_count: quickLogBtns,
                manage_count: document.querySelectorAll('#col-worklist-tbody .col-btn-manage').length,
            };
        })();
    """)
    assert res["banner_visible"] is True
    assert res["log_hidden_or_disabled"] is True
    assert res["eval_hidden_or_disabled"] is True
    assert res["quick_log_count"] == 0
    assert res["manage_count"] >= 1


# =============================================================================
# 16. BACKEND ERROR HANDLING & CLIENT VALIDATION
# =============================================================================
def test_16_backend_error_and_validation_handling(b4_ui_env):
    """Scenario 16: Client validation and backend errors render cleanly without crashes."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    mgr = b4_ui_env["mgr"]
    with mgr.session_scope() as sess:
        cust = sess.scalar(select(Account).where((Account.company_id == b4_ui_env["cid"]) & (Account.code == "COL-C01")))
        cust_id = cust.id

    _eval_js(view, f"window.openCustomerCollectionsView('{cust_id}', 'Omega Traders');")
    assert _wait_until(view, "document.getElementById('col-cust-title').textContent.includes('Omega Traders')")

    _eval_js(view, """
        (() => {
            document.getElementById('btn-col-cust-log-activity').click();
            document.getElementById('col-act-date').value = '2026-11-28';
            document.getElementById('col-act-followup-date').value = '2026-11-20';
            document.getElementById('btn-col-act-submit').click();
        })();
    """)
    err = _eval_js(view, "document.getElementById('col-act-error-banner').textContent")
    assert "cannot precede" in err

    # Also verify backend error propagation cleanly into error banner
    _eval_js(view, """
        (() => {
            document.getElementById('col-act-followup-date').value = '';
            document.getElementById('col-act-customer-id').value = 'non-existent-customer-id';
            document.getElementById('btn-col-act-submit').click();
        })();
    """)
    assert _wait_until(view, "document.getElementById('col-act-error-banner').textContent.toLowerCase().includes('not found')")
    _eval_js(view, "document.getElementById('btn-col-act-cancel').click();")


# =============================================================================
# 17 & 18. EMPTY STATES & LOADING STATES
# =============================================================================
def test_17_empty_states(b4_ui_env):
    """Scenario 17: Clean company with zero collections data renders clear empty-state messages."""
    _activate_ui_session(b4_ui_env, "empty")
    view = b4_ui_env["view"]

    _eval_js(view, "showScreen('view-collections'); window.CollectionsUI.switchTab('worklist');")
    assert _wait_until(view, "document.getElementById('col-worklist-empty').style.display === 'block'")
    empty_wl = _eval_js(view, "document.getElementById('col-worklist-empty').textContent")
    assert "No customers found" in empty_wl

    _eval_js(view, "window.CollectionsUI.switchTab('followups');")
    assert _wait_until(view, "document.getElementById('col-followups-empty').style.display === 'block'")


def test_18_loading_states(b4_ui_env):
    """Scenario 18: Worklist renders explicit loading indicator before backend callback resolves."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]

    loading_txt = _eval_js(view, """
        (() => {
            const orig = window.backend.traditional_getCollectionsWorklist;
            window.backend.traditional_getCollectionsWorklist = function(...args) {
                // Defer callback intentionally to inspect synchronous loading UI
                setTimeout(() => orig.apply(window.backend, args), 80);
            };
            showScreen('view-collections');
            window.CollectionsUI.switchTab('worklist');
            const snap = document.getElementById('col-worklist-tbody').innerText;
            setTimeout(() => { window.backend.traditional_getCollectionsWorklist = orig; }, 120);
            return snap;
        })();
    """)
    assert "Loading collections worklist" in loading_txt
    _wait_ms(180)


# =============================================================================
# 19. LAYOUT & ZOOM CONTAINMENT
# =============================================================================
def test_19_layout_and_zoom_containment(b4_ui_env):
    """Scenario 19: Responsive grid & tables stay contained across supported widths and zoom scales."""
    _activate_ui_session(b4_ui_env, "admin")
    view = b4_ui_env["view"]
    _eval_js(view, "showScreen('view-collections'); window.CollectionsUI.switchTab('worklist');")
    assert _wait_until(view, "document.querySelectorAll('#col-worklist-tbody tr').length >= 1")

    for w, h, scale in [(1024, 700, 1.0), (1280, 800, 1.1)]:
        view.resize(w, h)
        _eval_js(view, f"document.documentElement.style.setProperty('--ui-scale', '{scale}');")
        _wait_ms(80)
        geom = _eval_js(view, """
            (() => {
                const sec = document.getElementById('view-collections');
                const rect = sec.getBoundingClientRect();
                return {
                    scroll_w: document.documentElement.scrollWidth,
                    client_w: document.documentElement.clientWidth,
                    sec_w: rect.width,
                    sec_h: rect.height,
                };
            })();
        """)
        assert geom["sec_w"] > 0 and geom["sec_h"] > 0
        assert geom["scroll_w"] <= geom["client_w"] + 2

    view.resize(1280, 800)
    _eval_js(view, "document.documentElement.style.setProperty('--ui-scale', '1');")


# =============================================================================
# 20. FINANCIAL ISOLATION & PRODUCTION DB INVARIANT CHECK
# =============================================================================
def test_20_financial_isolation_and_production_db_lock(b4_ui_env):
    """Scenario 20: Collections UI never mutates AR, GL, invoices, or stock; production DBs remain untouched."""
    mgr = b4_ui_env["mgr"]
    cid = b4_ui_env["cid"]

    with mgr.session_scope() as sess:
        inv = sess.scalar(select(SaleInvoice).where(
            (SaleInvoice.company_id == cid) & (SaleInvoice.voucher_number == "INV-B4-01")
        ))
        assert inv is not None
        assert Decimal(str(inv.grand_total)) == Decimal("15000.00")
        assert inv.status == "POSTED"
        je_count = sess.scalar(select(func.count(JournalEntry.id)).where(JournalEntry.company_id == cid))
        sm_count = sess.scalar(select(func.count(StockMovement.id)).where(StockMovement.company_id == cid))
        assert je_count == 0
        assert sm_count == 0

    fast_db = BASE_DIR / "data" / "anti_matrix_billing.db"
    trad_db = BASE_DIR / "data" / "traditional_billing.db"
    assert hashlib.sha256(fast_db.read_bytes()).hexdigest() == FAST_BILLING_DB_HASH
    assert hashlib.sha256(trad_db.read_bytes()).hexdigest() == TRADITIONAL_DB_HASH

    engine = create_engine(f"sqlite:///{trad_db}")
    with engine.connect() as conn:
        rev = conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar()
        assert rev == PRODUCTION_ALEMBIC_VERSION
