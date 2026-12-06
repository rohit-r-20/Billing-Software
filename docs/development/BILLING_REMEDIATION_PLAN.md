# Anti-Matrix Billing V2 — Prioritized Remediation Plan

**Audit Baseline:** `main` @ `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` (+ Audit-Only findings from 2026-12-03)  
**Target State:** Release-ready Traditional Purchase, Traditional Sales, Quotation + Atomic Conversion, verified Security/RBAC, clean macOS & Windows packaging, and validated operation on **2 GB total system RAM**.  
**Rule:** Execute strictly in phase order; verify each phase on disposable databases and via automated regression before moving to the next phase.

---

## Workstream Separation Summary

1. **Confirmed Product Defects (Phases 1–3)** — Runtime crashes (`DEF-01`..`DEF-04`), Purchase/Sales/Quotation logic & routing (`DEF-08`, `DEF-09`, `DEF-12`, `DEF-15`..`DEF-19`, `DEF-20`, `DEF-21`, `DEF-22`), and Security/RBAC (`DEF-05`, `DEF-11`, `DEF-14`, `DEF-25`, `DEF-30`, `DEF-32`).
2. **Test & Environment Problems (Phase 4)** — 4 historical legacy stub failures (`DEF-27`), 3 stale frontend tests (`DEF-28`), Python 3.11 vs 3.14 `.venv` interpreter split (`DEF-31`), and `pytest.ini`-ignored scripts.
3. **Performance & Low-Memory Work (Phase 5)** — Eliminating severe N+1 / unbounded queries (`DEF-23`) and reducing idle/DOM/service RSS headroom (`DEF-24`).
4. **Missing Platform & 2 GB RAM Validation (Phase 6)** — Reproducible Windows 10/11 & macOS validation + real 2 GB RAM constrained VM stress plan (`DEF-04`, `DEF-10`, `DEF-25`, Gate G11–G13).
5. **Release, Cutover & Packaging Work (Phase 7)** — Fixing `requirements.txt` + `packaging/pyinstaller.spec` (`DEF-07`), CWD-independent migrations (`DEF-03`), controlled prod cutover `009 -> 018` + `backfill_sales_invoice_items.py` (`DEF-06`), and clean Git release branch/tag (`DEF-33`).

---

## Detailed Execution Phases

### Phase 1 — Critical MVP Runtime & Crash Fixes *(Exact Next Implementation Phase)*
**Dependencies:** None — immediate entry blockers in Traditional Sales, Quotation, Purchase, and Desktop Windowing.
1. **`DEF-01` (UI/IPC Float Crash):** Update `desktop/web_bridge.py` JSON parsing in Traditional slots (`traditional_saveSaleInvoice`, `traditional_saveQuotation`, `traditional_savePurchaseVoucher`, etc.) to pass `parse_float=Decimal` AND format line rates/quantities as clean numeric strings in `app.js` Sales & Quotation payload builders.
2. **`DEF-02` (Broken Quotation Print):** Update `app.js:23305-23306` (`openPrintQuotation`) to target the actual preview iframe ID (`#pur-print-preview-frame` or dedicated frame) so Quotation print works identically to Purchase/Sales.
3. **`DEF-03` (CWD-Independent Migrations):** Change `db/traditional_database.py:265` from `Path("traditional_alembic.ini").resolve()` to `config.BASE_DIR / "traditional_alembic.ini"` and fail-closed cleanly in `app.py` if DB initialization fails.
4. **`DEF-04` (Offscreen Segfault Guard):** Guard macOS/Windows native window handle `ctypes` calls in `desktop/main_window.py` (`_disable_native_maximize_button`) by checking `QGuiApplication.platformName() == "cocoa"` / `"windows"`.
5. **`DEF-12` (Purchase Grid Selection & Options):** Fix `app.js:13886, 13899` to search `p.barcodes` array and map `p.sku`, expose `purchase_type` (`GST Purchase`, `Non-GST`, `Exempt`), and expose supported payment modes (`CASH`, `BANK`, `UPI`, `CREDIT`, etc.).
- **Verification Gate 1:** New IPC fractional-price tests (`42.50`), Quotation print DOM test, `cwd=tmp_path` migration test, and non-crashing `QT_QPA_PLATFORM=offscreen` run of `test_enforce_maximized_window.py` + `test_remove_duplicate_window_controls.py`.

### Phase 2 — Accounting Parity, Quotation Guard & Workflow Routing Fixes
**Dependencies:** Phase 1 complete.
1. **`DEF-09` (Canonical Supplier Creditor Classification):** Introduce `CREDITOR_ACCOUNT_TYPES = ("CREDITOR", "BOTH", "SUNDRY CREDITORS", "SUPPLIER")`, `is_creditor_account_type()`, and `creditor_account_filter()` in `traditional_accounting_service.py` and apply uniformly across `save_purchase_voucher()`, `_validate_supplier_account()`, `get_payables_report()`, `reconcile_supplier_ap()`, and `list_customers(..., account_type="CREDITOR")`.
2. **`DEF-08` & `DEF-20` (Traditional Modify / Cancel / Return Boundary):** Decide explicit MVP scope:
   - Either wire `traditional_cancelSaleInvoice`, `traditional_createSalesReturn`, `traditional_getSaleInvoiceForReturn`, and read-only `VoucherPrintService` Traditional support + disable/hide unimplemented Traditional Purchase Modify / Purchase Return routes so Traditional mode **never** hits Fast Billing DB (`anti_matrix_billing.db`), **or** implement Traditional Purchase Modify & Purchase Return backends cleanly before enabling those UI views.
3. **`DEF-15`, `DEF-16`, `DEF-17`, `DEF-18`, `DEF-21`, `DEF-22` (Financial & Schema Precision):**
   - Delegate `get_sale_invoice()` and `audit_sales_invoices_payment_status()` to `payment_service.get_customer_invoice_outstanding()`.
   - Align `sgst = total_tax - cgst` + line/header tax rate alignment in Sales `calculate_invoice_totals()`.
   - Default `acceptance_date` in `accept_quotation()` (`valid_until` enforced via IPC) and scope manual `quotation_number` check to `(company_id, branch_id, financial_year, series, quotation_number)`.
   - Fix `Account.opening_balance` missing `Decimal` import and `PaymentAllocation.purchase_voucher_id` ORM FK declaration in `db/traditional_models.py`; schedule `chk_jlines_one_side_nonzero` (`=` instead of `==`) and missing `sales_invoices.account_id` index into Migration `019` if schema edit approved.
   - Add `branch_id` scoping and exclude `CANCELLED` invoices in `TraditionalDashboardService`.
   - Fix `format_purchase_voucher_html` & ReportLab XML `html.escape()` + bundled `DejaVuSans` / safe currency fallback (`DEF-19`).
- **Verification Gate 2:** Parameterized Creditor settlement tests, Sales/Quotation fractional + GST + expiry tests, cross-DB zero-touch audit, and full `tests/traditional/` regression.

### Phase 3 — Security & Authorization Hardening
**Dependencies:** Phase 2 complete (or parallel security PR).
1. **`DEF-05` (Fast Billing Password Fallback):** Remove empty-hash `("", "a", "admin")` fallback and plaintext equality fallback in `core/security.py:19-35` once bootstrap seed integrity is verified; switch PBKDF2 checks to `hmac.compare_digest` in both `core/security.py` and `services/traditional_auth_service.py`.
2. **`DEF-11` & `DEF-14` (WebBridge RBAC & Session Boundary):**
   - Protect `createCompany` and `openFileDialog` with proper authentication/authorization guards.
   - Add explicit `_require_authorized_role(...)` to Fast Billing mutating & sensitive read slots (`saveAccount`, `saveItem`, `modifySaleInvoice`, `recordStockAdjustment`, etc.).
   - Remove `_authenticated_session` cross-engine synthesis in `_require_traditional_session()`, enforce idle timeout + fail-closed timestamp parsing, and remove headless self-read in `traditional_initialSetup` (`L2884-2886`).
3. **`DEF-19`, `DEF-25`, `DEF-30`, `DEF-32` (Operational Security Hygiene):** Whitelist/dialog-validate `exportVoucherPdf` path, mask mobile scanner tokens in logs, strip `password_hash` from `export_import_cli.py`, add `RotatingFileHandler` honoring `APP_LOG_LEVEL`, fix `getCompanyConfig` cross-mode crash, and add Windows `icacls` to `traditional_setup_token.py`.
- **Verification Gate 3:** Comprehensive IPC auth matrix & `test_phase4_security_and_authorization.py` + `tests/staging/` passing 100%.

### Phase 4 — Test Suite & Environment Hygiene
**Dependencies:** Phases 1–3 complete.
1. **`DEF-31` (Unified Python 3.11 `.venv`):** Rebuild clean single-interpreter Python 3.11 `.venv` from updated `requirements.txt` (including `bcrypt`, `pyinstaller`, `pytest`).
2. **`DEF-13` & `DEF-28` (Root Frontend/WebView Fixes):** Fix `container.dataset?.rendered` in `js/dashboard.js:637`, ensure `DashboardManager` skips Traditional dashboard calls in Fast mode, fix `test_05` (`test_p2d3_purchase_return_workspace.py`) / `test_b3` (`test_p2f1`), and update stale `13->14` nav count (`test_alpha_billing_ui.py`) and `app.js` EOF check (`test_login_first_and_dashboard_isolation.py`).
3. **`DEF-27` (4 Legacy Stub Tests):** Update those 4 historical pre-Purchase/pre-010/013 tests in `tests/traditional/` to test live `018` schema & live `get_supplier_bills_for_payment()` without weakening coverage.
4. Inspect & run the 5 `pytest.ini`-ignored scripts (`test_p29*`, `test_p210*`, `test_p215*`, `test_p216*`) safely against disposable DBs.
- **Verification Gate 4:** Full `tests/` run (`traditional/`, `fast_billing/`, `staging/`, root `tests/`, and `tests/*.js`) **0 failures, 0 segfaults**.

### Phase 5 — Performance & Low-Memory Optimization (N+1 Elimination & DOM/Service Trim)
**Dependencies:** Phase 2 & Phase 4 complete.
1. **`DEF-23` (Batch Aggregations):** Replace N+1 loops with batched SQL queries in:
   - `list_customer_receipts` & `list_supplier_payments` (join/batch allocations + account names)
   - `list_purchase_vouchers(status=...)` (keep SQL `LIMIT`/`OFFSET` active via subquery)
   - `get_supplier_bills_for_payment`, `get_customer_outstanding`, `get_receivables_report`, `get_payables_report`, `reconcile_customer_ar`, `reconcile_supplier_ap`, and `list_customer_refunds`.
2. **`DEF-24` (Bridge Lazy Imports & Headroom):** Move top-level Fast Billing service imports (`web_bridge.py:31-60`, e.g., `ocr_service`, `barcode_service`, `purchase_service`) into lazy `@property` getters matching Traditional services; strip duplicate Chromium flag block (`app.py` vs `main_window.py`); clear large DOM caches cleanly on logout/company switch and enforce pagination/search notice at `500` items/customers.
- **Verification Gate 5:** Assert query-count ceilings (`<= 10` queries for `N=50` records) and lower cold startup RSS below `<= 250 MB` combined offscreen before VM soak tests.

### Phase 6 — Real 2 GB RAM, Windows (`win32`) & macOS Platform Validation
**Dependencies:** Phases 1–5 complete (`DEF-10` fixed: `self.db.dispose()` in `BackupService.restore_from_file()`, `db/database.py:595` `.as_uri()`).
1. **Reproducible 2 GB RAM & Windows 10/11 VM Test Plan (to be executed on actual constrained VM / hardware):**
   - Provision a clean **Windows 10/11 (x64) VM capped strictly to `2048 MB` physical RAM** (default pagefile, no extra RAM ballooning) and a macOS non-dev test machine (or constrained environment).
   - Measure Windows OS baseline RSS (`~1.2–1.6 GB`), available free physical RAM, then launch packaged `.exe` / `.app`:
     - Measure cold launch time, settled idle working set / private bytes (`Python + QtWebEngineProcess`), and peak working set across: Login -> Setup -> 50 Purchases -> 50 Sales -> 20 Quotations + Conversions -> Customer Receipt Settlement -> ReportLab PDF & HTML Print -> Backup & Restore -> Logout -> Relogin.
     - Verify zero OOM kills, zero swap thrashing (>5s UI freeze), zero `QtWebEngineProcess` renderer crashes (`renderProcessTerminated`), clean Windows `WinError 32`-free Backup Restore (`DEF-10`), `ctypes` maximize/minimize lock (`nativeEvent`), and actual PDF/thermal printer output (`₹` glyph verified).
   - Pass Criteria: Combined Private Working Set `<= 320 MB` idle / `<= 450 MB` peak; zero OOM/renderer crashes over 200 sequential transactions; zero `WinError 32` on backup restore.

### Phase 7 — Packaging, Production Cutover & Release Tagging
**Dependencies:** Phases 1–6 PASS.
1. **`DEF-07` & `DEF-06` (Packaging & Cutover):**
   - Finalize `requirements.txt` (`bcrypt==5.0.0`, single Python `3.11` baseline) and `packaging/pyinstaller.spec` (include `css/`, `qwebchannel.js`, `desktop/static/`, `db/migrations/`, `traditional_migrations/`, `bcrypt`), retire/sync stale `anti_matrix_billing.spec`.
   - Build & smoke-test frozen `.app` (macOS) and `.exe` (Windows) outside source directory (`cwd=$HOME`).
   - Execute controlled production cutover on backup copy first: `data/traditional_billing.db` backup -> `alembic -c traditional_alembic.ini upgrade head` -> `scripts/backfill_sales_invoice_items.py` -> `PRAGMA integrity_check` & `PRAGMA foreign_key_check`.
2. **`DEF-33` (Clean Git Release):** Review diff, commit validated code, tests, migrations, and specs cleanly on a release branch and tag.
