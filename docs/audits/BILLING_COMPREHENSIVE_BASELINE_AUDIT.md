# Anti-Matrix Billing V2 — Comprehensive Release Readiness Baseline Audit

**Audit Date:** 2026-12-03  
**Audit Mode:** Strictly Read-Only (zero source edits, zero test edits, zero migrations, zero DB writes, zero commits; all DB & performance experiments executed on isolated `tempfile` copies and `mode=ro&immutable=1` handles)  
**Supporting Deliverables:**
- Defect Register (`33` confirmed defects): [BILLING_DEFECT_REGISTER.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_DEFECT_REGISTER.md)
- Release Acceptance Matrix: [BILLING_RELEASE_ACCEPTANCE_MATRIX.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_RELEASE_ACCEPTANCE_MATRIX.md)
- Prioritized Remediation Plan: [BILLING_REMEDIATION_PLAN.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_REMEDIATION_PLAN.md)

---

## 1. Executive Summary

Anti-Matrix Billing V2 has strong **backend core domain engines** in Traditional Billing—specifically `Decimal`-based Purchase inward/WAC math, Sales GL & stock posting, Separate Quotations with atomic single-transaction conversion (`018_add_quotations`), and the recently remediated B2.4 Customer AR/Receipts/Return-Credit/Reconciliation stack.

However, independent full-stack verification across code, IPC, UI, packaging, security, performance, and tests establishes that the application is **NOT ready for production release (`NO-GO / HOLD`)**. Major release blockers exist at the desktop UI/IPC integration layer, packaging layer, security/RBAC boundary, and unverified hardware/OS targets:

1. **Critical UI/IPC Blockers in Core MVP Flows:**
   - Submitting any fractional item price (e.g. `42.50`) from the Traditional Sales or Quotation desktop UI crashes with `TypeError: 'Line 1 Price' cannot be passed as float` (`DEF-01` — reproduced directly on disposable DB).
   - Clicking Print on a Quotation silently fails due to a nonexistent iframe ID `#print-purchase-voucher-frame` (`DEF-02`).
   - Purchase/Sales Modify & Return workspaces in Traditional mode remain either unimplemented in IPC/backend or misrouted to the Fast Billing DB (`DEF-08`), Purchase Entry lacks `purchase_type`/`barcodes[]`/`sku` wiring (`DEF-12`), and Supplier accounts created via Chart of Accounts (`"Sundry Creditors"`) are rejected by strict `"Creditor"`/`"Both"` checks (`DEF-09` — reproduced directly).
2. **Critical Packaging & Platform Blockers:**
   - `db/traditional_database.py:265` resolves `traditional_alembic.ini` relative to `os.getcwd()` rather than `config.BASE_DIR` (`DEF-03`).
   - `requirements.txt` omits `bcrypt` (`DEF-07`), `packaging/pyinstaller.spec` omits `css/`, root `qwebchannel.js`, `desktop/static/`, and `db/migrations/` (`DEF-07`), and `BackupService.restore_from_file()` omits `self.db.dispose()` (`DEF-10`, `WinError 32` risk).
   - Running `MainWindow` under `QT_QPA_PLATFORM=offscreen` on macOS segfaults in Objective-C `ctypes` (`desktop/main_window.py:160`, `DEF-04`), aborting 2 UI test suites (`15` tests).
3. **Security Blockers:** Empty/plaintext password fallback in `core/security.py` (`DEF-05`), unauthenticated `createCompany` + missing RBAC on ~20 Fast Billing IPC slots (`DEF-11`), and cross-mode session synthesis / headless setup token self-read (`DEF-14`).
4. **Hardware & OS Evidence Missing:** Host is macOS `26.7.1` (`16 GB` RAM). Real **2 GB total system RAM** hardware (`NOT TESTED`) and **Windows (`win32`)** interactive/printing/backup runtime (`NOT TESTED`) have zero empirical verification.

---

## 2. Architecture Overview

The application runs as a **PyQt5 + QtWebEngine** desktop container wrapping a dual-engine local billing backend over `QWebChannel` RPC (`backend` slot proxy):

- **Entry Point & Windowing:** `app.py` configures Chromium memory caps (`--js-flags=--max-old-space-size=192`, `--disk-cache-size=10485760`, `--media-cache-size=1048576`), verifies Fast Billing health (`db_manager.check_health()`), provisions default Fast admin, initializes Traditional Alembic (`traditional_db_manager.ensure_initialized()`), and opens `MainWindow` ([desktop/main_window.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/main_window.py)).
- **IPC Bridge (`4,976` lines):** [desktop/web_bridge.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py) exposes `@pyqtSlot(..., result=str)` methods returning JSON payloads for Fast Billing (`L463-2836`) and Traditional Billing (`L2845-4969`).
- **Two Physically Isolated Database Engines:**
  - **Fast Billing POS (`db/database.py`):** `data/anti_matrix_billing.db` (`sqlite3` raw connections + SQLAlchemy engine, `REAL`/float schemas, `db/migrations/001`–`008` `.sql`, plus `alembic.ini` for optional PostgreSQL).
  - **Traditional ERP (`db/traditional_database.py`):** `data/traditional_billing.db` (SQLAlchemy 2.1.8 ORM with separate `_write_engine` (`WAL` + `BEGIN IMMEDIATE` + `busy_timeout=30000`) and `_read_engine` (`PRAGMA query_only=ON`), `Numeric` + `qty_scaled`, Alembic `001`–`018` via `traditional_alembic.ini`).
- **Frontend SPA:** Single monolithic [index.html](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/index.html) (`8,268` lines, `32` screens, `44` modals) + [app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js) (`23,445` lines) + modular scripts under `js/` (`navigation.js`, `dashboard.js`, `business_context.js`, `header.js`, `collections.js`, `global_search.js`).

---

## 3. Current Git & Project Baseline

| Item | Verified Baseline Value |
|---|---|
| **Git Branch / HEAD** | `main` @ `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` |
| **Working Tree Status** | **308 uncommitted paths** (`66` modified tracked files `+22,214 / -4,155` lines; `242` untracked files including phase docs, `traditional_quotation_service.py`, `traditional_migrations/010`–`018`, new tests) |
| **Host OS & RAM** | macOS `26.7.1` (`Build 25G241`, `arm64`), Physical RAM `17,179,869,184` bytes (**16 GB**) |
| **Python Runtimes in `.venv`** | `.venv/bin/python -> python3.11` (`3.11.15`); `.venv/bin/pytest` runs `.venv/bin/python3.14` (`3.14.3` — dual-interpreter split `DEF-31`) |
| **Node Runtime** | `v26.12.1` (`/Users/dhvira/.nvm/versions/node/v26.12.1/bin/node`) |
| **Key Python Packages** | `PyQt5==5.15.11`, `PyQtWebEngine==5.15.7`, `SQLAlchemy==2.1.8`, `alembic==1.20.1`, `bcrypt==5.0.0` *(missing in `requirements.txt`)*, `reportlab==5.1.0`, `pillow==13.0.0`, `pytest==9.2.0`, `pyinstaller==6.22.3` *(3.14 only)* |
| **Services / Models** | `44` modules in `services/`; ORM models in `db/models.py` (Fast) & `db/traditional_models.py` (Traditional); NO `pyproject.toml`/`setup.py` |
| **Test Inventory** | `1,415` tests collected via `pytest.ini` (`5` files explicitly ignored) + `8` Node JS frontend unit test files (`49` assertions) |

---

## 4. Approved MVP Scope Assessment

| Scope Pillar | Overall Verdict | Verified Core Strengths | Verified Release Gaps |
|---|---|---|---|
| **A. Traditional Purchase** | **FAIL** | `Decimal` GST/IGST/landed-cost/WAC, stock inward, balanced GL, duplicate invoice + idempotency + rollback (`10/10` backend tests). | Rejects `"Sundry Creditors"` / lowercase `"creditor"` (`DEF-09`); Purchase Modify & Purchase Return missing in Traditional backend/IPC and misrouted to Fast DB (`DEF-08`); UI grid checks `p.barcode`/`p.code` & omits `purchase_type` (`DEF-12`). |
| **B. Traditional Sales** | **FAIL** | Backend `Decimal`, single-time stock/AR/GL, immediate `CASH`/`BANK` fix (`B2.4`), canonical Debtor receipts & reconciliations (`152/152`). | UI fractional prices crash with `parse_decimal` `TypeError` (`DEF-01`); `get_sale_invoice` & audit ignore returns/credits (`DEF-16`); Sales Modify/Return/Cancel misrouted/unexposed in IPC (`DEF-08`); header-only GST + `UPI`/`CARD` selector omitted in UI (`DEF-15`, `DEF-18`). |
| **C. Quotation & Sales Conversion** | **FAIL** | Isolated `quotations`/`quotation_items` (`018`), zero pre-conversion stock/GL/AR effects, snapshot freeze, atomic SQLite lock conversion (`6/6` backend). | UI fractional prices crash (`DEF-01`); Print fails via wrong iframe ID `#print-purchase-voucher-frame` (`DEF-02`); `traditional_acceptQuotation` skips `valid_until` expiry (`DEF-17`). |
| **D. Performance, 2 GB RAM, Win/macOS** | **NOT TESTED** *(real HW)* / **FAIL** *(packaging & N+1)* | Lazy loading for 12 Traditional services, SQLite `cache_size=-4000`, Chromium 192 MB JS heap cap, Purchase list batching (`4` queries). | `298.6 MB` offscreen idle excl. Windows OS (`1.5–1.8 GB`); N+1 hotspots (`277q` AR recon for `25` rows, `DEF-23`); CWD migration bug (`DEF-03`); missing `bcrypt`/`css`/`js` in PyInstaller (`DEF-07`); Win32 & 2 GB RAM hardware untested. |

---

## 5. Module-by-Module Functionality Assessment

- **Purchase (`services/traditional_product_service.py:3435-4287`, `index.html:2357-2545`, `app.js:13886-14375`):** Entry, line math, apportioned freight/handling, WAC updates, `VoucherSequence(PUR_<series>)`, duplicate `(supplier_id, supplier_invoice_no)` rejection, idempotency replay, and AP GL integration work solidly in `tests/traditional/test_traditional_purchase_mvp.py`. **Blockers:** `DEF-08`, `DEF-09`, `DEF-12`, plus `list_purchase_vouchers(status=...)` dropping `.limit()` (`L4138-4139`).
- **Sales (`services/traditional_product_service.py:849-1950`, `desktop/web_bridge.py:3261`, `app.js:7860-8275`):** Backend CASH/BANK/UPI/CARD/CREDIT routing, stock deduction, immediate-paid AR fix, and GL balancing pass backend tests. **Blockers:** `DEF-01` (JSON float crash on UI submit), `DEF-08` (Modify/Sales Return UI calls Fast DB), `DEF-15` (header-only GST rate & independent CGST/SGST rounding), `DEF-16` (`get_sale_invoice` misses returns/credit notes), `DEF-18` (UI `#vch-payment-method` limited to 3 options).
- **Receipts, Return Credits & AR Reconciliation (`services/traditional_payment_service.py`, `traditional_ar_ageing_service.py`, `traditional_financial_reconciliation_service.py`):** **Verified PASS.** All previously remediated B2.4 defects (immediate `CASH`/`BANK` AR parity, unapplied return credits, walk-in return filtering, read-only `PRAGMA query_only` reports, canonical `DEBTOR_ACCOUNT_TYPES` across reports, reconcilers, and `_validate_customer_account`) hold under `30/30` and `152/152` verification runs. Remaining gap: asymmetric supplier validation (`DEF-09`) and N+1 loops (`DEF-23`).
- **Quotations (`services/traditional_quotation_service.py:1-1026`, `app.js:23090-23445`):** Backend lifecycle (`DRAFT`->`SENT`->`ACCEPTED`->`CONVERTED`, conditional update concurrency guard, `uq_quotations_conv_inv`, immutable acceptance snapshot) is robust and executes inside one transaction. **Blockers:** `DEF-01` (fractional rate float crash), `DEF-02` (broken iframe Print), `DEF-17` (expiry bypass via omitted `acceptance_date`, company-wide manual number scope, UI missing Expire button).

---

## 6. Database and Migration Assessment

### Production Database Status (`mode=ro&immutable=1` Read-Only Verified)

| Database | Size (Bytes) | SHA-256 (vs. Historical Baseline) | Tables | Revision | Integrity & FK Check |
|---|---|---|---|---|---|
| `data/anti_matrix_billing.db` | `5,066,752` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` **(MATCH)** | `40` | `alembic_version = []` *(Fast SQL schema)* | `ok`, `0` FK errors |
| `data/traditional_billing.db` | `602,112` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` **(MATCH)** | `31` | `009_merge_config_and_payments` **(MATCH)** | `ok`, `0` FK errors, no `-wal`/`-shm` |
| `backups/pristine_traditional_billing.db` | `602,112` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` **(MATCH)** | `31` | `009_merge_config_and_payments` | `ok`, `0` FK errors |

### Disposable Migration Tests Executed
- **Clean `base -> head (018_add_quotations)`:** Created `48` tables, `PRAGMA integrity_check = [('ok',)]`, `0` FK errors.
- **Full symmetric `018 -> base`:** Completed cleanly without error, leaving only `['traditional_alembic_version']` *(data-destructive by design)*.
- **Disposable Clone `data/traditional_billing.db` (`009 -> 018` + idempotent re-run):** Upgraded twice idempotently with zero row loss across all `31` base tables and `0` FK errors; verified `DEF-06` (`sales_invoices: 1` -> `sales_invoice_items: 0`, confirming offline `scripts/backfill_sales_invoice_items.py` is mandatory at cutover).
- **Schema/ORM Findings (`DEF-22`):** `chk_jlines_one_side_nonzero` uses SQLite `==` instead of SQL `=` (blocks PostgreSQL); `Account.opening_balance` misses `Decimal` import; `PaymentAllocation.purchase_voucher_id` ORM lacks FK declared in `013`; missing DB indexes on `sales_invoices.account_id` and several ORM `index=True` columns; `db/models.py` drifts from `db/migrations/001`–`008`.

---

## 7. Financial Correctness Assessment

- **Decimal Arithmetic:** Core Traditional transaction services (`traditional_product_service`, `payment_service`, `accounting_service`, `quotation_service`, `inventory_service`) contain **0** `float(` calls and quantize via `ROUND_HALF_UP`. *(Analytics/dashboard files use `float` only at serialization/UI display; frontend `app.js` uses JS `parseFloat` causing `DEF-01`).*
- **GL & Subledger Parity:** `post_journal_entry` strictly checks `SUM(debit) == SUM(credit)`. Quotations emit **0** stock/GL/AR/payment entries prior to conversion and delegate conversion atomically inside `session_scope()`.
- **Discrepancies Found:**
  1. `DEF-09`: Supplier accounts with `"Sundry Creditors"` / lowercase `"creditor"` fail Purchase & Supplier Payment validation and are excluded from `get_payables_report()` / `reconcile_supplier_ap()`.
  2. `DEF-15`: Sales GST ignores item tax rate; CGST & SGST round independently instead of `sgst = tax - cgst`.
  3. `DEF-16`: `get_sale_invoice()` and `audit_sales_invoices_payment_status()` ignore `SaleReturn` & `CreditNoteAllocation`.
  4. `DEF-21`: `TraditionalDashboardService` skips `branch_id` filter and does not exclude `CANCELLED` invoices.
  5. Note `"Both"` party accounts appear in both `get_receivables_report()` and `get_payables_report()` (`AccountGroupMapping` defaults `"ASSET"` / `GRP_SUNDRY_DEBTORS` — intended dual-party design, requires careful AP reporting clarity).

---

## 8. Test Suite Assessment

| Test Command / Scope | Collected | Passed | Failed | Skipped | Crashed / Ignored | Key Finding |
|---|---|---|---|---|---|---|
| `tests/traditional/` (`./.venv/bin/pytest tests/traditional/ -q --tb=short`) | `779` | `775` | `4` | `0` | `0` | All 4 failures are `DEF-27` historical pre-Purchase/pre-010/013 stub contracts. Includes `30/30` payment validation & `152/152` AR/accounting. |
| `tests/fast_billing/` (`./.venv/bin/pytest tests/fast_billing/ -v`) | `7` | `7` | `0` | `0` | `0` | Clean pass (`0.47s`, 24 sqlite3 Python 3.14 timestamp deprecation warnings). |
| `tests/staging/` (`./.venv/bin/pytest tests/staging/ -v --tb=short`) | `17` | `17` | `0` | `0` | `0` | Clean pass (`7.89s`). |
| Root `tests/` excluding 2 segfault files (`QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/ --ignore=tests/traditional --ignore=tests/fast_billing --ignore=tests/staging --ignore=tests/test_enforce_maximized_window.py --ignore=tests/test_remove_duplicate_window_controls.py -q --tb=short`) | `597` | `577` | `5` | `15` | `0` *(490,561 warnings)* | `3` stale UI tests (`DEF-28`) + `2` live Fast-mode UI failures in `test_p2d3` & `test_p2f1` (`DEF-13`). `15` skips = unreachable Postgres + superseded Phase 3 menus. |
| `test_enforce_maximized_window.py` + `test_remove_duplicate_window_controls.py` (`QT_QPA_PLATFORM=offscreen`) | `15` | `0` | `0` | `0` | **`15` (`SIGSEGV` 139)** | **Crashes** at `desktop/main_window.py:160` (`DEF-04`) under `offscreen` QPA. |
| **Pytest Totals (`pytest.ini`)** | **`1,415`** | **`1,376`** | **`9`** | **`15`** | **`15` crashed** | Plus **`5` files ignored by `pytest.ini`**: `test_p29*`, `test_p210*`, `test_p215*`, `test_p216*` (`NOT TESTED`). |
| Node JS Frontend Suites (`for f in tests/*.js; do node "$f"; done`) + `node --check` | `8` files (`49` checks) | `8` files (`49/49`) | `0` | `0` | `0` | All JS unit suites and syntax checks pass on Node `v26.12.1`. |

---

## 9. Performance Assessment

Measured on disposable `tempfile` migrated `018` SQLite DB (`60` vouchers seeded per module, `QT_QPA_PLATFORM=offscreen`, macOS 16 GB host):

| Benchmark Metric | Observed Result | Assessment |
|---|---|---|
| **Import & Init (`BackendBridge`)** | Import `200.0 ms`, Cold `142.7 ms`, Warm `0.0 ms`, Python RSS `143.5 MB` | Good warm init (`_migrated_urls` cache works); **38 services imported eagerly** at module top (`web_bridge.py:31-96`). |
| **Cold `MainWindow(load_webengine=True)`** | Qt+Bridge import `199.4 ms`, Window + DOM `loadFinished` `269.4 ms` | Fast local load; GPU OpenGL bypassed (`offscreen`). |
| **Settled Idle Footprint (2.5s)** | Python RSS `194.9 MB` (Peak `195.1 MB`) + `QtWebEngineProcess` `103.7 MB` = **`~298.6 MB`**, CPU `0.0%` | Tight vs 192 MB JS heap & 2 GB RAM OS budget; `index.html` mounts 32 screens / 44 modals concurrently. |
| **50 Repeated Sales RSS Growth** | `98.9 MB -> 108.5 MB` (`+9.6 MB` backend RSS) | Moderate growth over 50 transactions (`DEF-24`: soak test >200 tx needed). |
| **Optimized List Queries (60 rows seeded)** | `list_purchase_vouchers`: `3.27 ms` (`4q`); `list_sale_invoices`: `1.37 ms` (`1q`); `list_quotations`: `1.74 ms` (`3q`); `list_customers`: `0.56 ms` (`1q`); `list_products`: `0.81 ms` (`2q`) | Clean (`DEF-23` note: `list_purchase_vouchers(status=...)` drops SQL `.limit()` at `L4138-4139`). |
| **N+1 Scaling Hotspots (25 rows seeded)** | `list_customer_receipts(25)`: **`53q`**; `get_supplier_bills_for_payment(25)`: **`28q`**; `get_receivables_report(25)`: **`101q`**; `reconcile_customer_ar(25)`: **`277q`** | **Severe N+1 scaling** (`DEF-23`), compounding with unbounded `.all()` queries in AR control & collections. |

---

## 10. 2 GB RAM Compatibility Assessment

- **Validation Status:** **`NOT TESTED`** — Physical host is a **16 GB RAM** macOS machine, and `offscreen` QPA omits GPU backing textures (`This plugin does not support createPlatformOpenGLContext!`).
- **Engineering Risk Analysis:**
  - Windows 10/11 typically consumes **1.2–1.6+ GB** of OS RAM at idle before launching any application. With `~298.6 MB` base RSS (rising under GPU compositing, live N+1 report queries, `app.js` global arrays, and ReportLab PDF generation), remaining headroom inside `2,048 MB` is razor-thin (`< 100–250 MB` margin).
  - Do **not** claim 2 GB compatibility until tested on a constrained `2,048 MB` RAM VM following the soak plan in `BILLING_REMEDIATION_PLAN.md` Phase 6.

---

## 11. Windows & macOS Compatibility Assessment

- **macOS (`darwin`) — `PARTIAL / FAIL`:** Logic & tests execute cleanly in headless service tests, **but** `offscreen` QPA segfaults in `MainWindow._disable_native_maximize_button()` (`DEF-04`), packaged `.app` CWD breaks `traditional_alembic.ini` (`DEF-03`), `packaging/pyinstaller.spec` lacks `BUNDLE` + assets (`DEF-07`), and interactive frozen `.app` launch is `NOT TESTED`.
- **Windows (`win32`) — `NOT TESTED`:** Zero Windows runtime tests executed on this macOS host. Static code audit identified concrete Windows risks: `BackupService.restore_from_file()` omitting `self.db.dispose()` (`WinError 32` risk, `DEF-10`), raw `file:{path}?mode=ro` URI without `.as_uri()` (`DEF-25`), CWD-relative `traditional_alembic.ini` (`DEF-03`), missing Windows `.bat`/PyInstaller spec completeness (`DEF-07`), and untested `nativeEvent` / `user32` maximize blocking + printing.

---

## 12. Security & Operational Assessment

- **Critical / High Security Risks:** `DEF-05` (`core/security.py` empty-hash `("", "a", "admin")` & plaintext fallback), `DEF-11` (unauthenticated `createCompany` & ~20 Cashier-accessible Fast Billing slots), `DEF-14` (cross-mode Fast->Traditional session synthesis & headless token self-read in `traditional_initialSetup`), and `DEF-19` (unvalidated file path in `exportVoucherPdf` & unescaped HTML/ReportLab XML).
- **Medium / Low Operational Risks:** `DEF-25` (plaintext scanner token in logs), `DEF-30` (`export_import_cli` dumps `password_hash`; unbounded `FileHandler` log growth; setup token missing Windows `icacls`), `DEF-29` (`MainWindow.closeEvent` omits explicit DB pool `.close()`), and SQLite-only SQL in `TraditionalDashboardService` (`DEF-21`).
- **Working Controls:** Traditional Auth uses `bcrypt` rounds=12 + 8h idle / 24h shift timeout; Traditional slots enforce `_require_traditional_session()` / `_require_traditional_role()`; AST scan shows parameterized SQL (no SQL injection found); `.gitignore` & `mask_database_url` protect credentials.

---

## 13. Discovered Defects Summary

All **33** defects (`5` Critical, `9` High, `12` Medium, `7` Low) are cataloged with exact reproduction steps, line numbers, root causes, and narrow fixes in [BILLING_DEFECT_REGISTER.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_DEFECT_REGISTER.md).

---

## 14. Historical Failures vs. Newly Discovered Failures

- **Confirmed Historical (`DEF-27`):** The `4` failures in `tests/traditional/` (`test_traditional_dashboard`, `test_traditional_e2e_integration_qa`, `test_traditional_payment_models`, `test_traditional_web_bridge_payments`) match prior baselines cleanly and are verified to be obsolete pre-Purchase / pre-Migration-010/013 assertions.
- **Newly Surfaced / Uncovered in Full-Repo & Empirical Audit:**
  1. `DEF-01`: UI JSON float `parse_decimal` `TypeError` in Traditional Sales & Quotations (missed because Python backend tests passed strings/Decimals directly).
  2. `DEF-02`: Broken Quotation print iframe ID `#print-purchase-voucher-frame` (missed in headless service tests).
  3. `DEF-03` & `DEF-07`: CWD-relative `traditional_alembic.ini` + `bcrypt`/asset omissions in `requirements.txt` & `packaging/pyinstaller.spec`.
  4. `DEF-04`, `DEF-13`, `DEF-28`: Full root test execution surfaced `2` `offscreen` segfaults (`15` tests), `3` stale UI assertions, and `2` failing live WebView tests (`test_p2d3_05`, `test_p2f1_b3`).
  5. `DEF-05`, `DEF-11`, `DEF-14`: Deep security/auth scan exposed `core/security.py` fallback, bridge Fast RBAC gaps, and cross-mode synthesis.
  6. `DEF-09`, `DEF-15`, `DEF-16`, `DEF-22`, `DEF-23`: Creditor validation asymmetry (`Sundry Creditors`), Sales GST/return gaps, PostgreSQL `==` check constraint, `Account.opening_balance` `Decimal` bug, and quantified N+1 query counts (`277q` AR recon for 25 rows).

---

## 15. Missing Validation Evidence

1. **Real `2,048 MB` (2 GB) Physical RAM / Constrained VM soak & OOM testing** (`NOT TESTED`).
2. **Windows (`win32`) installation, startup, UI, printing, maximize lock, and backup/restore execution** (`NOT TESTED`).
3. **macOS interactive `.app` frozen PyInstaller bundle launch & thermal/PDF physical print verification** (`NOT TESTED`).
4. **PostgreSQL runtime compatibility** (deferred; skipped in tests; blocked by `DEF-22` & `DEF-21`).
5. **The `5` test files excluded in `pytest.ini`** (`test_p29_gui_smoke.py`, `test_p29a_stock_ledger_ui.py`, `test_p210_isolation_audit.py`, `test_p215_desktop_startup_validation.py`, `test_p216_local_billing_workflow_validation.py`).

---

## 16. Risk Classification

| Risk Area | Rating | Summary Rationale |
|---|---|---|
| **UI -> Backend Sales & Quotation Persistence** | **CRITICAL** | Any fractional rate (`42.50`) fails from UI (`DEF-01`), and Quotation print silently fails (`DEF-02`). |
| **Packaged Distribution & Startup Reliability** | **CRITICAL** | Missing `bcrypt` & static assets (`DEF-07`), CWD Alembic bug (`DEF-03`), `offscreen` segfault (`DEF-04`). |
| **Authentication & Bridge Authorization** | **CRITICAL / HIGH** | Empty-hash auth bypass (`DEF-05`), unauthenticated `createCompany` & Fast RBAC gaps (`DEF-11`), cross-mode synthesis (`DEF-14`). |
| **Traditional Workflow Completeness & AP Parity** | **HIGH** | Return/Modify UI misrouted to Fast DB (`DEF-08`), Creditor `"Sundry Creditors"` rejection (`DEF-09`), Purchase grid bugs (`DEF-12`). |
| **2 GB RAM Scalability & Multi-Month Usage** | **HIGH** | Untested 2 GB hardware + N+1 AR/receipt hotspots (`DEF-23`) + 32-screen DOM inside 192 MB V8 cap (`DEF-24`). |
| **Windows File Locking & Backup Restore** | **HIGH** | Untested Windows + `BackupService` omits `self.db.dispose()` (`DEF-10`). |

---

## 17. Release Blockers

The following confirmed defects **MUST** be resolved before release:
- **Runtime / MVP:** `DEF-01` (UI float crash), `DEF-02` (Quotation Print), `DEF-03` (CWD migration path), `DEF-04` (offscreen segfault), `DEF-08` (Modify/Return misrouting/exposure), `DEF-09` (Supplier `"Sundry Creditors"`/`creditor` parity), `DEF-12` (Purchase grid `barcodes`/`sku`/`purchase_type`), `DEF-13` (failing `test_p2d3` / `test_p2f1` Fast UI state).
- **Security:** `DEF-05` (`core/security.py` bypass), `DEF-11` (`createCompany` + Fast RBAC slots), `DEF-14` (cross-mode synthesis & headless setup token).
- **Packaging, Cutover & Platforms:** `DEF-06` (Prod DB `009 -> 018` + `backfill_sales_invoice_items.py` cutover runbook), `DEF-07` (`requirements.txt` + `pyinstaller.spec`), `DEF-10` (Windows backup DB handle disposal), `DEF-33` (clean committed release build), plus passing **Gate G11 (2 GB RAM VM)** & **Gate G13 (Windows validation)**.

---

## 18. Recommended Remediation Sequence

A 7-phase, dependency-ordered execution plan separating product fixes, test hygiene, N+1 performance optimization, constrained 2 GB/Windows/macOS validation, and packaging/cutover is documented in full in [BILLING_REMEDIATION_PLAN.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_REMEDIATION_PLAN.md):

1. **Phase 1 *(Exact Next Phase)*:** Fix Critical runtime crashes & MVP UI/IPC blockers (`DEF-01`, `DEF-02`, `DEF-03`, `DEF-04`, `DEF-12`).
2. **Phase 2:** Fix AP Creditor parity, Traditional Return/Modify boundaries, GST/invoice/Quotation logic & print sanitization (`DEF-08`, `DEF-09`, `DEF-15`..`DEF-22`).
3. **Phase 3:** Harden Fast/Traditional Auth, WebBridge RBAC & operational logging security (`DEF-05`, `DEF-11`, `DEF-14`, `DEF-25`, `DEF-30`, `DEF-32`).
4. **Phase 4:** Unify `.venv` Python 3.11 interpreter and resolve the `9` pytest failures (`DEF-13`, `DEF-27`, `DEF-28`, `DEF-31`) + audit ignored scripts.
5. **Phase 5:** Eliminate receipt/AR/reconciliation N+1 & unbounded queries (`DEF-23`) and lazy-load Fast services (`DEF-24`).
6. **Phase 6:** Fix Windows backup/URI (`DEF-10`, `DEF-25`) and execute physical/VM **2 GB RAM**, **Windows 10/11**, and **macOS `.app`** validation.
7. **Phase 7:** Finalize packaging specs (`DEF-07`), execute verified `009 -> 018` + backfill cutover (`DEF-06`), and tag clean release (`DEF-33`).
