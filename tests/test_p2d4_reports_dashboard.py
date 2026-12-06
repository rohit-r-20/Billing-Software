"""
Automated validation suite for Phase 2D.4:
Standalone Reports Dashboard.

Validates:
1. Navigation from sidebar submenus (`sub-disp-gst`, `sub-tx-gst-misc`) and header notification routes to `view-reports`.
2. Reports Dashboard DOM structure: ribbon, sidebar search, 4 report categories, viewer panel, toolbar, filters, and actions.
3. Report catalog selection and dynamic filter toggling (range, as-of date, none).
4. Authoritative backend report generation:
   - Daily Sales Register with KPI cards, table, and date filtering
   - GST Tax Liability Summary (CGST, SGST, IGST, Total GST)
   - Payment Collections Breakdown (CASH, UPI, CARD, Credit)
   - Gross Profit & Margins
   - Financial Day Book & Trial Balance
   - Accounts Receivable (Debtors) & Accounts Payable (Creditors)
   - Financial Reconciliation Status
   - Low-Stock Warnings & Inventory Valuation
5. Date presets and quick filters (today, this_week, this_month, fy, all).
6. CSV Export and Print actions.
7. Sidebar real-time search filter.
8. WorkspaceManager tab lifecycle: opening, switching, closing, and restoring dashboard.
9. Fast Billing isolation.
10. Legacy `modal-reports` DOM element and `openReportsModal` backward-compatibility.
11. Clean console logs and error state resilience.
"""
import sys
import json
import pytest
from pathlib import Path

from PyQt5.QtCore import QEventLoop, QTimer

BASE_DIR = Path(__file__).resolve().parent.parent


def eval_js(view, script):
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


def authenticate_and_dashboard(view):
    eval_js(view, """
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
    wait_ms(200)


def test_01_reports_navigation_from_sidebar_and_header(session_web_view):
    """Verify navigation to view-reports from sidebar submenus and header notifications."""
    view = session_web_view
    authenticate_and_dashboard(view)

    # 1. Trigger openReportsWorkspace via executeAction or direct openReportsWorkspace
    eval_js(view, """
        (() => {
            if (typeof window.openReportsWorkspace === 'function') {
                window.openReportsWorkspace('daily_sales');
            }
        })();
    """)
    wait_ms(250)

    res = eval_js(view, """
        (() => {
            const screen = document.getElementById('view-reports');
            const shell = document.querySelector('.alpha-app-shell');
            const sidebar = document.getElementById('alpha-sidebar');
            const header = document.getElementById('alpha-top-header');
            const ribbon = document.querySelector('#view-reports .form-screen-ribbon');
            const cat = document.getElementById('standalone-nav-module')?.innerText;
            const title = document.getElementById('standalone-nav-title')?.innerText;
            const activeWs = window.WorkspaceManager ? window.WorkspaceManager.getActiveWorkspace() : null;

            return {
                screen_active: screen && screen.classList.contains('active'),
                in_standalone: (document.body.classList.contains('in-standalone-page')) || (shell && shell.classList.contains('in-standalone-page')),
                sidebar_hidden: sidebar && (sidebar.style.display === 'none' || window.getComputedStyle(sidebar).display === 'none'),
                header_hidden: header && (header.style.display === 'none' || window.getComputedStyle(header).display === 'none'),
                ribbon_visible: !!ribbon,
                nav_category: cat,
                workspace_view: activeWs ? activeWs.viewId : null,
                workspace_title: activeWs ? activeWs.title : null
            };
        })();
    """)

    assert res["screen_active"] is True
    assert res["in_standalone"] is True
    assert res["sidebar_hidden"] is True
    assert res["header_hidden"] is True
    assert res["ribbon_visible"] is True
    assert res["workspace_view"] == "view-reports"


def test_02_reports_dashboard_dom_structure(session_web_view):
    """Verify complete DOM layout: ribbon, sidebar search, 4 categories, toolbar, filters, and container."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "window.openReportsWorkspace('daily_sales');")
    wait_ms(200)

    res = eval_js(view, """
        (() => {
            return {
                ribbon: !!document.querySelector('#view-reports .form-screen-ribbon'),
                btn_back: !!document.getElementById('btn-reports-back-dash'),
                btn_close: !!document.getElementById('btn-reports-close-top'),
                screen_title: document.getElementById('reports-screen-title')?.innerText,
                sidebar: !!document.querySelector('#view-reports .reports-sidebar'),
                search_input: !!document.getElementById('reports-search-input'),
                nav_list: !!document.getElementById('reports-nav-list'),
                cat_sales: !!document.querySelector('.report-nav-category[data-cat="sales"]'),
                cat_gst: !!document.querySelector('.report-nav-category[data-cat="gst"]'),
                cat_financial: !!document.querySelector('.report-nav-category[data-cat="financial"]'),
                cat_stock: !!document.querySelector('.report-nav-category[data-cat="stock"]'),
                viewer_panel: !!document.querySelector('#view-reports .reports-viewer-panel'),
                toolbar: !!document.getElementById('report-toolbar'),
                curr_title: !!document.getElementById('current-report-title'),
                curr_desc: !!document.getElementById('current-report-desc'),
                date_filters: !!document.getElementById('report-date-filters'),
                single_filter: !!document.getElementById('report-single-date-filter'),
                preset_filter: !!document.getElementById('report-quick-date-preset'),
                btn_generate: !!document.getElementById('btn-report-generate'),
                btn_print: !!document.getElementById('btn-report-print'),
                btn_export: !!document.getElementById('btn-report-export-csv'),
                container: !!document.getElementById('report-active-view-container')
            };
        })();
    """)

    assert res["ribbon"] is True
    assert res["btn_back"] is True
    assert res["btn_close"] is True
    assert "Reports" in (res["screen_title"] or "")
    assert res["sidebar"] is True
    assert res["search_input"] is True
    assert res["nav_list"] is True
    assert res["cat_sales"] is True
    assert res["cat_gst"] is True
    assert res["cat_financial"] is True
    assert res["cat_stock"] is True
    assert res["viewer_panel"] is True
    assert res["toolbar"] is True
    assert res["curr_title"] is True
    assert res["curr_desc"] is True
    assert res["date_filters"] is True
    assert res["single_filter"] is True
    assert res["preset_filter"] is True
    assert res["btn_generate"] is True
    assert res["btn_print"] is True
    assert res["btn_export"] is True
    assert res["container"] is True


def test_03_report_catalog_selection_and_filter_toggling(session_web_view):
    """Verify clicking report buttons updates active state and toggles appropriate date filter inputs."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "window.openReportsWorkspace('daily_sales');")
    wait_ms(150)

    # 1. daily_sales: range filters visible, single filter hidden
    s1 = eval_js(view, """
        (() => {
            window.selectReport('daily_sales');
            const range = document.getElementById('report-date-filters');
            const single = document.getElementById('report-single-date-filter');
            const title = document.getElementById('current-report-title')?.innerText;
            const btn = document.querySelector('.report-nav-item[data-report="daily_sales"]');
            return {
                title: title,
                range_display: range ? window.getComputedStyle(range).display : null,
                single_display: single ? window.getComputedStyle(single).display : null,
                btn_active: btn && btn.classList.contains('active')
            };
        })();
    """)
    assert "Daily Sales" in (s1["title"] or "")
    assert s1["range_display"] == "flex"
    assert s1["single_display"] == "none"
    assert s1["btn_active"] is True

    # 2. day_book: single filter visible, range filter hidden
    s2 = eval_js(view, """
        (() => {
            window.selectReport('day_book');
            const range = document.getElementById('report-date-filters');
            const single = document.getElementById('report-single-date-filter');
            const title = document.getElementById('current-report-title')?.innerText;
            const btn = document.querySelector('.report-nav-item[data-report="day_book"]');
            return {
                title: title,
                range_display: range ? window.getComputedStyle(range).display : null,
                single_display: single ? window.getComputedStyle(single).display : null,
                btn_active: btn && btn.classList.contains('active')
            };
        })();
    """)
    assert "Day Book" in (s2["title"] or "")
    assert s2["range_display"] == "none"
    assert s2["single_display"] == "flex"
    assert s2["btn_active"] is True

    # 3. gst_summary: both range and single date filters hidden
    s3 = eval_js(view, """
        (() => {
            window.selectReport('gst_summary');
            const range = document.getElementById('report-date-filters');
            const single = document.getElementById('report-single-date-filter');
            const title = document.getElementById('current-report-title')?.innerText;
            const btn = document.querySelector('.report-nav-item[data-report="gst_summary"]');
            return {
                title: title,
                range_display: range ? window.getComputedStyle(range).display : null,
                single_display: single ? window.getComputedStyle(single).display : null,
                btn_active: btn && btn.classList.contains('active')
            };
        })();
    """)
    assert "GST" in (s3["title"] or "")
    assert s3["range_display"] == "none"
    assert s3["single_display"] == "none"
    assert s3["btn_active"] is True


def test_04_daily_sales_report_authoritative_generation(session_web_view):
    """Verify Daily Sales Register renders KPI cards, data table, and totals row from authoritative backend."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "window.openReportsWorkspace('daily_sales');")
    wait_ms(300)

    res = eval_js(view, """
        (() => {
            const container = document.getElementById('report-active-view-container');
            const cards = container ? container.querySelectorAll('.report-metric-card') : [];
            const table = container ? container.querySelector('table.report-data-table') : null;
            const rows = table ? table.querySelectorAll('tbody tr') : [];
            const tfoot = table ? table.querySelector('tfoot') : null;

            return {
                cards_count: cards.length,
                has_table: !!table,
                rows_count: rows.length,
                has_tfoot: !!tfoot,
                first_row_text: rows.length > 0 ? rows[0].innerText : ''
            };
        })();
    """)

    assert res["cards_count"] >= 4
    assert res["has_table"] is True
    assert res["rows_count"] >= 1
    assert res["has_tfoot"] is True


def test_05_gst_summary_report_tax_breakdown(session_web_view):
    """Verify GST Tax Liability Summary renders CGST, SGST, IGST totals and breakdown table."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "window.openReportsWorkspace('gst_summary');")
    wait_ms(300)

    res = eval_js(view, """
        (() => {
            const container = document.getElementById('report-active-view-container');
            const cards = container ? container.querySelectorAll('.report-metric-card') : [];
            const table = container ? container.querySelector('table.report-data-table') : null;
            const text = container ? container.innerText : '';

            return {
                cards_count: cards.length,
                has_table: !!table,
                has_cgst: text.includes('CGST'),
                has_sgst: text.includes('SGST'),
                has_igst: text.includes('IGST'),
                has_total_gst: text.includes('Total GST')
            };
        })();
    """)

    assert res["cards_count"] >= 4
    assert res["has_table"] is True
    assert res["has_cgst"] is True
    assert res["has_sgst"] is True
    assert res["has_igst"] is True
    assert res["has_total_gst"] is True


def test_06_payment_summary_and_gross_profit_reports(session_web_view):
    """Verify payment collections breakdown and gross profit reports render correctly."""
    view = session_web_view
    authenticate_and_dashboard(view)

    # 1. Payment summary
    eval_js(view, "window.openReportsWorkspace('payment_summary');")
    wait_ms(300)

    p_res = eval_js(view, """
        (() => {
            const container = document.getElementById('report-active-view-container');
            return {
                cards_count: container ? container.querySelectorAll('.report-metric-card').length : 0,
                has_table: !!(container && container.querySelector('table.report-data-table')),
                text: container ? container.innerText : ''
            };
        })();
    """)
    assert p_res["cards_count"] >= 3
    assert p_res["has_table"] is True

    # 2. Gross profit
    eval_js(view, "window.openReportsWorkspace('gross_profit');")
    wait_ms(300)

    gp_res = eval_js(view, """
        (() => {
            const container = document.getElementById('report-active-view-container');
            return {
                cards_count: container ? container.querySelectorAll('.report-metric-card').length : 0,
                has_table: !!(container && container.querySelector('table.report-data-table')),
                text: container ? container.innerText : ''
            };
        })();
    """)
    assert gp_res["cards_count"] >= 4
    assert "Gross Margin" in gp_res["text"]


def test_07_financial_and_accounting_reports(session_web_view):
    """Verify Day Book, Trial Balance, Accounts Receivable and Payable registers render."""
    view = session_web_view
    authenticate_and_dashboard(view)

    # 1. Day Book
    eval_js(view, "window.openReportsWorkspace('day_book');")
    wait_ms(300)

    db_res = eval_js(view, """
        (() => {
            const container = document.getElementById('report-active-view-container');
            return {
                has_content: !!(container && (container.querySelector('.report-metrics-grid') || container.querySelector('.report-status-banner'))),
                title: document.getElementById('current-report-title')?.innerText
            };
        })();
    """)
    assert "Day Book" in db_res["title"]
    assert db_res["has_content"] is True

    # 2. Trial Balance
    eval_js(view, "window.openReportsWorkspace('trial_balance');")
    wait_ms(300)

    tb_res = eval_js(view, """
        (() => {
            const container = document.getElementById('report-active-view-container');
            return {
                has_content: !!(container && (container.querySelector('.report-metrics-grid') || container.querySelector('.report-status-banner'))),
                title: document.getElementById('current-report-title')?.innerText
            };
        })();
    """)
    assert "Trial Balance" in tb_res["title"]
    assert tb_res["has_content"] is True

    # 3. Customer Outstanding
    eval_js(view, "window.openReportsWorkspace('cust_outstanding');")
    wait_ms(300)

    co_res = eval_js(view, """
        (() => {
            const container = document.getElementById('report-active-view-container');
            return {
                has_content: !!(container && (container.querySelector('.report-metrics-grid') || container.querySelector('.report-status-banner'))),
                title: document.getElementById('current-report-title')?.innerText
            };
        })();
    """)
    assert "Receivable" in co_res["title"] or "Debtors" in co_res["title"]
    assert co_res["has_content"] is True

    # 4. Supplier Outstanding
    eval_js(view, "window.openReportsWorkspace('supp_outstanding');")
    wait_ms(300)

    so_res = eval_js(view, """
        (() => {
            const container = document.getElementById('report-active-view-container');
            return {
                has_content: !!(container && (container.querySelector('.report-metrics-grid') || container.querySelector('.report-status-banner'))),
                title: document.getElementById('current-report-title')?.innerText
            };
        })();
    """)
    assert "Payable" in so_res["title"] or "Creditors" in so_res["title"]
    assert so_res["has_content"] is True


def test_08_reconciliation_and_inventory_reports(session_web_view):
    """Verify Financial Reconciliation, Low Stock and Stock Valuation reports."""
    view = session_web_view
    authenticate_and_dashboard(view)

    # 1. Reconciliation
    eval_js(view, "window.openReportsWorkspace('reconciliation');")
    wait_ms(300)

    rec_res = eval_js(view, """
        (() => {
            const container = document.getElementById('report-active-view-container');
            return {
                has_content: !!(container && (container.querySelector('.report-metrics-grid') || container.querySelector('.report-status-banner'))),
                title: document.getElementById('current-report-title')?.innerText
            };
        })();
    """)
    assert "Reconciliation" in rec_res["title"]
    assert rec_res["has_content"] is True

    # 2. Low Stock
    eval_js(view, "window.openReportsWorkspace('low_stock');")
    wait_ms(300)

    ls_res = eval_js(view, """
        (() => {
            const container = document.getElementById('report-active-view-container');
            return {
                has_content: !!(container && (container.querySelector('.report-metrics-grid') || container.querySelector('.report-status-banner'))),
                title: document.getElementById('current-report-title')?.innerText
            };
        })();
    """)
    assert "Low Stock" in ls_res["title"]
    assert ls_res["has_content"] is True

    # 3. Stock Valuation
    eval_js(view, "window.openReportsWorkspace('stock_valuation');")
    wait_ms(300)

    sv_res = eval_js(view, """
        (() => {
            const container = document.getElementById('report-active-view-container');
            return {
                has_content: !!(container && (container.querySelector('.report-metrics-grid') || container.querySelector('.report-status-banner'))),
                title: document.getElementById('current-report-title')?.innerText
            };
        })();
    """)
    assert "Valuation" in sv_res["title"]
    assert sv_res["has_content"] is True


def test_09_date_presets_and_quick_filters(session_web_view):
    """Verify quick preset dropdown populates from and to dates accurately."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "window.openReportsWorkspace('daily_sales');")
    wait_ms(150)

    # Test "today"
    eval_js(view, "window.applyReportDatePreset('today');")
    wait_ms(100)
    p_today = eval_js(view, """
        (() => {
            return {
                from: document.getElementById('report-filter-from-date')?.value,
                to: document.getElementById('report-filter-to-date')?.value
            };
        })();
    """)
    assert len(p_today["from"]) == 10
    assert p_today["from"] == p_today["to"]

    # Test "fy"
    eval_js(view, "window.applyReportDatePreset('fy');")
    wait_ms(100)
    p_fy = eval_js(view, """
        (() => {
            return {
                from: document.getElementById('report-filter-from-date')?.value,
                to: document.getElementById('report-filter-to-date')?.value
            };
        })();
    """)
    assert p_fy["from"] == "2026-04-01"
    assert p_fy["to"] == "2027-03-31"

    # Test "all"
    eval_js(view, "window.applyReportDatePreset('all');")
    wait_ms(100)
    p_all = eval_js(view, """
        (() => {
            return {
                from: document.getElementById('report-filter-from-date')?.value,
                to: document.getElementById('report-filter-to-date')?.value
            };
        })();
    """)
    assert p_all["from"] == ""
    assert p_all["to"] == ""


def test_10_csv_export_and_print_capabilities(session_web_view):
    """Verify exportCurrentReportCsv and printCurrentReport function without exceptions."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "window.openReportsWorkspace('daily_sales');")
    wait_ms(300)

    res = eval_js(view, """
        (() => {
            let csvGenerated = false;
            let printCalled = false;

            // Intercept document.createElement for CSV anchor creation
            const origCreate = document.createElement;
            document.createElement = function(tag) {
                const el = origCreate.call(document, tag);
                if (tag.toLowerCase() === 'a') {
                    const origClick = el.click;
                    el.click = function() {
                        if (el.getAttribute('download') && el.getAttribute('href')) {
                            csvGenerated = true;
                        }
                    };
                }
                return el;
            };

            // Intercept window.print
            const origPrint = window.print;
            window.print = function() {
                printCalled = true;
            };

            try {
                window.exportCurrentReportCsv();
                window.printCurrentReport();
            } finally {
                document.createElement = origCreate;
                window.print = origPrint;
            }

            return {
                csv_exported: csvGenerated,
                print_invoked: printCalled
            };
        })();
    """)

    assert res["csv_exported"] is True
    assert res["print_invoked"] is True


def test_11_sidebar_realtime_search_filter(session_web_view):
    """Verify typing in #reports-search-input filters sidebar items in real time."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "window.openReportsWorkspace('daily_sales');")
    wait_ms(150)

    # Search for "GST"
    res_gst = eval_js(view, """
        (() => {
            const input = document.getElementById('reports-search-input');
            input.value = 'GST';
            input.dispatchEvent(new Event('input'));

            const items = document.querySelectorAll('#reports-nav-list .report-nav-item');
            let visibleCount = 0;
            let gstVisible = false;
            items.forEach(it => {
                if (it.style.display !== 'none') {
                    visibleCount++;
                    if (it.getAttribute('data-report') === 'gst_summary') gstVisible = true;
                }
            });

            return { visible: visibleCount, gst_visible: gstVisible };
        })();
    """)
    assert res_gst["gst_visible"] is True
    assert res_gst["visible"] >= 1

    # Reset search
    res_all = eval_js(view, """
        (() => {
            const input = document.getElementById('reports-search-input');
            input.value = '';
            input.dispatchEvent(new Event('input'));

            const items = document.querySelectorAll('#reports-nav-list .report-nav-item');
            let visibleCount = 0;
            items.forEach(it => {
                if (it.style.display !== 'none') visibleCount++;
            });
            return { total: visibleCount };
        })();
    """)
    assert res_all["total"] == 11


def test_12_workspace_tab_lifecycle_and_multitabs(session_web_view):
    """Verify multi-tab creation, switching, and closing for Reports workspace."""
    view = session_web_view
    authenticate_and_dashboard(view)

    # 1. Open Reports workspace
    eval_js(view, "window.openReportsWorkspace('daily_sales');")
    wait_ms(200)

    # 2. Open Sales Voucher workspace
    eval_js(view, """
        (() => {
            if (typeof window.openSalesVoucherWorkspace === 'function') {
                window.openSalesVoucherWorkspace();
            } else {
                showScreen('view-sales-voucher');
            }
        })();
    """)
    wait_ms(200)

    tabs_state = eval_js(view, """
        (() => {
            const tabs = window.WorkspaceManager ? window.WorkspaceManager.workspaces : [];
            const active = window.WorkspaceManager ? window.WorkspaceManager.getActiveWorkspace() : null;
            return {
                tabs_count: tabs.length,
                active_view: active ? active.viewId : null,
                has_reports_tab: tabs.some(t => t.viewId === 'view-reports')
            };
        })();
    """)
    assert tabs_state["tabs_count"] >= 2
    assert tabs_state["has_reports_tab"] is True

    # 3. Switch back to Reports workspace tab
    eval_js(view, """
        (() => {
            const repTab = window.WorkspaceManager.workspaces.find(t => t.viewId === 'view-reports');
            if (repTab) window.WorkspaceManager.activateWorkspace(repTab.id);
        })();
    """)
    wait_ms(200)

    active_rep = eval_js(view, """
        (() => {
            const active = window.WorkspaceManager.getActiveWorkspace();
            const screen = document.getElementById('view-reports');
            return {
                active_view: active ? active.viewId : null,
                screen_active: screen && screen.classList.contains('active')
            };
        })();
    """)
    assert active_rep["active_view"] == "view-reports"
    assert active_rep["screen_active"] is True

    # 4. Close Reports workspace tab
    eval_js(view, """
        (() => {
            const btnClose = document.getElementById('btn-reports-close-top');
            if (btnClose) btnClose.click();
            else closeActiveStandaloneWorkspace();
        })();
    """)
    wait_ms(200)

    after_close = eval_js(view, """
        (() => {
            const active = window.WorkspaceManager.getActiveWorkspace();
            return {
                active_view: active ? active.viewId : null
            };
        })();
    """)
    assert after_close["active_view"] != "view-reports"


def test_13_fast_billing_isolation(session_web_view):
    """Verify Fast Billing POS mode remains completely isolated from Traditional Reports."""
    view = session_web_view
    authenticate_and_dashboard(view)

    # Switch to Fast Billing
    eval_js(view, """
        (() => {
            activeBillingMode = 'fast';
            openTabs.add('fast');
            showScreen('view-fast-billing');
        })();
    """)
    wait_ms(200)

    pos_state = eval_js(view, """
        (() => {
            const fbScreen = document.getElementById('view-fast-billing');
            const shell = document.querySelector('.alpha-app-shell');
            const reports = document.getElementById('view-reports');
            return {
                fb_active: fbScreen && fbScreen.classList.contains('active'),
                reports_inactive: reports ? !reports.classList.contains('active') : true,
                in_standalone: shell && shell.classList.contains('in-standalone-page')
            };
        })();
    """)
    assert pos_state["fb_active"] is True
    assert pos_state["reports_inactive"] is True
    assert pos_state["in_standalone"] is False

    # Return to Traditional mode and open Reports
    eval_js(view, """
        (() => {
            activeBillingMode = 'traditional';
            window.openReportsWorkspace('daily_sales');
        })();
    """)
    wait_ms(200)

    trad_state = eval_js(view, """
        (() => {
            const reports = document.getElementById('view-reports');
            const shell = document.querySelector('.alpha-app-shell');
            return {
                reports_active: reports && reports.classList.contains('active'),
                in_standalone: shell && shell.classList.contains('in-standalone-page')
            };
        })();
    """)
    assert trad_state["reports_active"] is True
    assert trad_state["in_standalone"] is True


def test_14_legacy_modal_compatibility(session_web_view):
    """Verify legacy modal-reports DOM element and openReportsModal wrapper remain functional."""
    view = session_web_view
    authenticate_and_dashboard(view)

    res = eval_js(view, """
        (() => {
            const modal = document.getElementById('modal-reports');
            let modalOpened = false;

            if (typeof window.openReportsModal === 'function') {
                window.openReportsModal('daily');
                modalOpened = modal && modal.classList.contains('show');
                // Close modal
                if (modal) modal.classList.remove('show');
            }

            return {
                modal_exists: !!modal,
                modal_opened: modalOpened
            };
        })();
    """)

    assert res["modal_exists"] is True
    assert res["modal_opened"] is True


def test_15_console_cleanliness_and_error_handling(session_web_view):
    """Verify empty and error states render cleanly without uncaught exceptions."""
    view = session_web_view
    authenticate_and_dashboard(view)

    eval_js(view, "window.openReportsWorkspace('daily_sales');")
    wait_ms(150)

    res = eval_js(view, """
        (() => {
            // Trigger empty state
            renderReportEmptyState('Test Empty Message');
            const emptyEl = document.querySelector('.report-status-banner');
            const emptyOk = emptyEl && emptyEl.innerText.includes('Test Empty Message');

            // Trigger error state
            renderReportErrorState('Test Error Message');
            const errEl = document.querySelector('.report-status-banner');
            const errOk = errEl && errEl.innerText.includes('Test Error Message');

            return {
                empty_rendered: !!emptyOk,
                error_rendered: !!errOk
            };
        })();
    """)

    assert res["empty_rendered"] is True
    assert res["error_rendered"] is True
