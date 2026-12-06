# Phase 1 — Independent Acceptance Audit

- **Audit Date:** 2026-12-04
- **Auditor Role:** Independent Principal Software Engineer & QA Auditor (Strictly Read-Only Audit)
- **Scope Audited:** Phase 1 Remediation (`DEF-01`, `DEF-02`, `DEF-03`, `DEF-04`, `DEF-05`, `DEF-12`), [PHASE_1_REMEDIATION_REPORT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_REMEDIATION_REPORT.md), [PHASE_1_TEST_EVIDENCE.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_TEST_EVIDENCE.md), [MVP_PROGRESS.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/MVP_PROGRESS.md), Git diffs across modified files, disposable DB verification, and production DB read-only integrity.
- **Overall Acceptance Decision:** **`REJECTED`** (Do NOT advance to Phase 2 until `DEF-03` uncontrolled auto-migration, `BackendBridge` migration swallowing/triggering, and `data/traditional_billing.db` restoration from `backups/pristine_traditional_billing.db` are approved and resolved; `DEF-02` and `DEF-12` partial UI items should also be reviewed.)

---

## Executive Summary Matrix

| Defect ID | Area | Verdict | Acceptance Justified? | Key Findings |
| :--- | :--- | :--- | :--- | :--- |
| **DEF-01** | Decimal IPC & UI Serialization | **PASS** | Yes | `_parse_decimal_json()` (`parse_float=Decimal`) applied to 12 Traditional JSON endpoints; `parse_decimal(float)` still raises `TypeError`; end-to-end DB persistence verified exact on disposable DB; Fast Billing untouched. |
| **DEF-02** | Quotation Printing | **PARTIAL** | Needs decision | `openPrintQuotation()` renders HTML cleanly into `#pur-print-preview-frame` (`<div>`), clears `currentPrintVoucherId = null`, and works with System Print dialog (`#btn-pur-print-browser`). However, clicking `"Generate & Save PDF"` (`#btn-pur-print-pdf`) alerts `"Cannot generate PDF: No active company or purchase voucher selected."`, and popup `<title>` is hardcoded `"Purchase Voucher Print"`. |
| **DEF-03** | Migration Path & Startup Safety | **FAIL** | **No** | `config.BASE_DIR` CWD/frozen path resolution passes, **but** both normal startup ([app.py:92-95](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.py#L92-L95)) and `BackendBridge.__init__()` ([desktop/web_bridge.py:118-121](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L118-L121)) **unconditionally auto-upgrade SQLite (`009 -> 018`) without backup, cutover guard, or `sales_invoice_items` backfill (`DEF-06`)**, and `BackendBridge.__init__()` still swallows migration exceptions. |
| **DEF-05** | Password Verification Security | **PASS** | Yes | `core/security.py` fails closed on `None`, empty hashes/passwords, plaintext strings, malformed salt/hash lengths, and `$2b$` hashes, using `hmac.compare_digest()`. Read-only DB audit confirms all Fast Billing `users` use PBKDF2-HMAC-SHA256 (`32` hex char salt `$` `64` hex char hash). |
| **DEF-12** | Traditional Purchase UI | **PARTIAL** | Needs minor UI follow-up | `barcodes[]`/`sku`/`alias` lookup, `Non-GST` zero-tax calculation/payload, `UPI`/`CARD`/`NEFT`/`RTGS`/`CHEQUE` modes, stock inward, and Fast mode payment-mode hiding work. However, toggling `#pur-purchase-type` to `Non-GST` updates footer summary totals without updating per-row `.pur-row-total` DOM cells in `#pur-items-tbody`, and `#pur-purchase-type` remains visible in Fast mode. |
| **DEF-04** | Native Window Controls Guard | **PASS** *(macOS)* / **NOT TESTED** *(Win32 runtime)* | Yes *(macOS)* | `_disable_native_maximize_button()` safely skips `libobjc`/`user32` when offscreen. Live native Cocoa suite passes `10/10`; offscreen WebEngine `test_remove_duplicate_window_controls.py` passes `5/5`. Note report inaccuracy in `PHASE_1_TEST_EVIDENCE.md`: under `offscreen`, `test_enforce_maximized_window.py` passes `8/9` (`test_launch_opens_maximized_automatically` fails `796 > 800` on Qt's `800x600` virtual display). |

---

## Detailed Defect-by-Defect Findings

### 1. `DEF-01` — Decimal IPC Correctness — **PASS**

- **Code & Diff Inspection:**
  - [desktop/web_bridge.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L60-L62): Added `_parse_decimal_json(raw)` using `json.loads(raw, parse_float=Decimal)`.
  - Verified applied across all 12 Traditional JSON payload endpoints: `traditional_saveProduct` (`L3124`), `traditional_saveCustomer` (`L3209`), `traditional_saveSaleInvoice` (`L3267`), `traditional_createCustomerReceipt` (`L3476`), `traditional_createSupplierPayment` (`L3603`), `traditional_setCustomerCreditProfile` (`L4077`), `traditional_recordCollectionActivity` (`L4216`), `traditional_createPromiseToPay` (`L4313`), `traditional_createPurchaseVoucher` (`L4630`), `traditional_saveSupplier` (`L4753`), `traditional_saveQuotation` (`L4791`), and `traditional_convertQuotationToSaleInvoice` (`L4926`).
  - `default=str` response serialization preserved cleanly on Traditional endpoints; `JSON.parse()` in [app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js) parses stringified Decimals without breaking UI contracts.
  - [app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L13390-L13400): `toExactDecimalStr(val, decimals)` serializes Sales (`L7998-8009`), Purchase (`L14090-14112`), and Quotation (`L23339-23346`) decimal fields as fixed-precision decimal strings (`3` decimals for quantities, `2` decimals for prices/discounts/charges).
  - Fast Billing JSON slots (`L648-2764`) still use plain `json.loads(...)` and remain untouched.
- **Independent Disposable-DB End-to-End Trace:**
  - Command executed against isolated `tmp_path` SQLite migrated to `018_add_quotations`:
    - `traditional_saveSaleInvoice` (`qty="1.250"`, `price=42.55` JSON float, `sale_type="L/GST-18%"`, `payment_method="BANK"`): persisted `SaleInvoice(subtotal='53.19', cgst_amount='4.79', sgst_amount='4.79', grand_total='63.00')`, `SaleInvoiceItem(line_total='62.77')`.
    - `traditional_createPurchaseVoucher` (`payment_type="UPI"`, `qty="2.375"`, `cost_rate="149.95"`, `discount_pct=5.5` JSON float, `freight_charges="45.75"`, `tax_rate="18.00"`): persisted `PurchaseVoucher(payment_type='UPI', freight_charges='45.75', taxable_amount='336.54', cgst_amount='30.29', sgst_amount='30.29', grand_total='443.00')`, `PurchaseVoucherItem(qty='2.375', purchase_rate='149.95', discount_percent='5.50', taxable_amount='336.54', line_total='397.12')`.
  - Verified `parse_decimal(float("42.50"), "Price")` still raises `TypeError` directly in Python (`test_1a` passes `4/4` parametrized cases: `42.50`, `0.10`, `999.99`, `123456.78`).
- **Remaining Minor Observations:**
  - Non-monetary Traditional config/user JSON endpoints (`traditional_initialSetup` `L2899`, `traditional_updateCompany` `L3013`, `traditional_createUser` `L3044`, `traditional_updateUser` `L3055`, `traditional_recoverCompanyAndAdmin` `L3412`) still use plain `json.loads(...)`.
  - Documentation mismatch: [PHASE_1_REMEDIATION_REPORT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_REMEDIATION_REPORT.md#L34) cites `test_1a_decimal_ipc_sales_purchase_quotation`, whereas the actual test function in [tests/traditional/test_phase_1_remediation.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_1_remediation.py#L181) is `test_1a_sales_and_quotation_accept_json_floats_and_decimal_strings_without_drift`.

---

### 2. `DEF-02` — Quotation Printing — **PARTIAL**

- **Code & Diff Inspection:**
  - Target element exists in [index.html](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/index.html#L7670-L7698) as `<div id="pur-print-preview-frame">` inside `#modal-print-purchase-voucher` (note: [PHASE_1_REMEDIATION_REPORT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_REMEDIATION_REPORT.md#L36-L42) calls it an iframe, though the DOM element is a `<div>`).
  - [app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L23365-L23384): `openPrintQuotation(quotationId)` clears `currentPrintVoucherId = null`, sets `#print-purchase-voucher-title` to `"Quotation / Estimate (A4 Preview)"`, shows `#modal-print-purchase-voucher`, invokes `traditional_getQuotationPrintHtml(quotationId, ...)`, and sets `frame.innerHTML = r.html`.
  - State Isolation: `openPrintPurchaseVoucher(voucherId)` (`L14496-14526`) explicitly sets `currentPrintVoucherId = voucherId` and resets title `"Purchase Voucher (A4 ERP Layout)"`, preventing state leakage between Purchase and Quotation previews. Sales printing does not share `#modal-print-purchase-voucher`.
  - Test verification: `test_1b_quotation_print_html_and_frontend_iframe_target` passes via IPC (`traditional_getQuotationPrintHtml`) and Node source assertions.
- **Confirmed Gaps:**
  1. Clicking `#btn-pur-print-browser` ([app.js:16910-16935](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L16910-L16935)) prints `frame.innerHTML` cleanly (with hardcoded `<title>Purchase Voucher Print</title>`), **but clicking `"Generate & Save PDF"` (`#btn-pur-print-pdf`, [app.js:16939-16944](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L16939-L16944)) while previewing a Quotation fails with alert `"Cannot generate PDF: No active company or purchase voucher selected."`** because `currentPrintVoucherId` is `null` and no Quotation PDF path exists in that handler.
  2. Live `QWebEngineView` DOM click/preview execution of `openPrintQuotation()` + print action was not run (only IPC HTML generation + static contract checks in `test_1b`).

---

### 3. `DEF-03` — Migration Safety — **FAIL**

- **Startup Path Audited:**
  - [app.py:47-111](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.py#L47-L111)
  - [core/configuration.py:13-65, 151-165](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/core/configuration.py#L13-L65)
  - [db/traditional_database.py:240-312](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_database.py#L240-L312)
  - [traditional_alembic.ini](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/traditional_alembic.ini) and [traditional_migrations/env.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/traditional_migrations/env.py)
  - [desktop/web_bridge.py:112-124](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L112-L124)
- **What Works (Path Resolution):**
  - Disposable-DB tests from both project root and external CWD (`tmp_path`) cleanly upgrade a copy of `009_merge_config_and_payments` -> `018_add_quotations` (`48` tables, `PRAGMA foreign_key_check = 0`), and dry-run `sys.frozen = True` + `_MEIPASS` locates `traditional_alembic.ini` and `traditional_migrations` via `config.BASE_DIR`.
  - When `traditional_db_manager.ensure_initialized()` raises inside `app.py:94`, `app.py:98-110` fails closed (`logger.critical`, stderr message, `QMessageBox.critical` outside `offscreen`, `sys.exit(1)`).
- **Critical Defects Blocking Acceptance:**
  1. **Normal Startup Automatically Upgrades the Traditional Production Database Without Backup or Backfill (`DEF-06` hazard):**
     - Unless `TRADITIONAL_DATABASE_URL`, `TRADITIONAL_DATABASE_PATH`, or `APP_ENV=staging|testing` is overridden, `config.get_traditional_database_path()` defaults to `data/traditional_billing.db` ([core/configuration.py:165](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/core/configuration.py#L165)).
     - Both [app.py:92-95](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.py#L92-L95) and [desktop/web_bridge.py:118-121](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L118-L121) unconditionally invoke `traditional_db_manager.ensure_initialized()` -> `command.upgrade(alembic_cfg, "head")` on local SQLite.
     - Verified on disposable clone of `009_merge_config_and_payments`: upgrading to `018_add_quotations` leaves `sales_invoice_items = 0` for pre-existing invoice `'001'` because `scripts/backfill_sales_invoice_items.py` is not integrated, and no pre-upgrade backup is created automatically (contrast PostgreSQL targets at [db/traditional_database.py:254-260](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_database.py#L254-L260), which refuse automatic upgrade).
  2. **Uncontrolled Production DB Upgrade Triggered by `BackendBridge()` During Audit Verification:**
     - During this read-only audit at `2026-12-04 09:00:13–09:00:17`, a standalone Python trace script (outside `pytest` / `tests/conftest.py`) instantiated `BackendBridge()` prior to assigning `_traditional_db`.
     - `BackendBridge.__init__()` ([desktop/web_bridge.py:118-119](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L118-L119)) immediately executed `traditional_db_manager.ensure_initialized()`, upgrading `data/traditional_billing.db` in place from `009_merge_config_and_payments` (`602112` bytes, SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3`) to `018_add_quotations` (`1110016` bytes, SHA-256 `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae`).
     - This proves that **even instantiating `BackendBridge()` without launching `app.py` automatically alters the production Traditional SQLite file** if env overrides are absent, and consequently caused **15 production-DB lock tests** in `tests/traditional/` to fail (`19 failed` vs `4` baseline).
  3. **`BackendBridge.__init__()` Still Fails Open on Migration Error:**
     - [desktop/web_bridge.py:118-121](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L118-L121) wraps `traditional_db_manager.ensure_initialized()` in `try/except Exception as e: logger.error(...)`, silently continuing if initialization fails.

---

### 4. `DEF-05` — Password Verification Security — **PASS**

- **Code & Caller Inspection:**
  - [core/security.py:20-45](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/core/security.py#L20-L45): `verify_password()` strictly enforces PBKDF2-HMAC-SHA256 `salt_hex$hash_hex`, requiring non-empty string hash and password, 2 `$`-separated parts, valid hex salt `>= 8` bytes, valid hex digest `== 32` bytes, and constant-time comparison via `hmac.compare_digest(dk, expected)`.
  - Verified all repository callers of `core.security.verify_password`: only `CompanyService.authenticate()` ([services/company_service.py:164](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/company_service.py#L164)), which hashes via `core.security.hash_password` (`L286, 364, 395`; also [services/migration_service.py:84](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/migration_service.py#L84)).
  - Traditional Billing uses [services/traditional_auth_service.py:31-72](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_auth_service.py#L31-L72) (`bcrypt` `$2b$` + legacy PBKDF2 fallback), NOT `core/security.py`.
- **Read-Only Stored Hash Inventory Across Accessible Databases (`mode=ro&immutable=1`):**
  - `data/anti_matrix_billing.db`: `users` (1 row) -> `SALT_HASH` (`32`-char hex salt `$` `64`-char hex hash, 100%); `companies` (2 rows) -> `1 SALT_HASH`, `1 NULL` (`CompanyService.authenticate` queries `users.password_hash`, not `companies.password_hash`).
  - `data/staging_anti_matrix_billing.db`: `users` (2 rows) -> `SALT_HASH` (`32`-char hex salt `$` `64`-char hex hash, 100%).
  - `data/traditional_billing.db`, `data/staging_traditional_billing.db`, `backups/pristine_traditional_billing.db`: `users` (1 row each) -> `BCRYPT:$2b$` (`len=60`), authenticated by `services/traditional_auth_service.py`, so zero legitimate accounts are locked out by `core/security.py`.
- **Log Hygiene & Disposable Verification:**
  - Confirmed no password or hash values logged by `core/security.py` or `services/company_service.py`.
  - Re-ran `test_1d_password_verification_fails_closed_on_invalid_and_legacy_plaintext` (including `""`, `None`, plaintext, malformed hex, short salt, 31-byte digest, `$2b$`, plus Fast DB `CompanyService.authenticate` checks): **PASSED**.
  - Minor non-blocking observation outside Phase 1 scope: `services/traditional_auth_service.py:66` uses `==` rather than `hmac.compare_digest` in its legacy PBKDF2 fallback branch.

---

### 5. `DEF-12` — Traditional Purchase UI — **PARTIAL**

- **Code & Backend Inspection:**
  - [app.js:13402-13415](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L13402-L13415): `matchesPurchaseProduct(p, needle, fuzzyName)` checks `barcode`, `primary_barcode`, `barcodes[]`, `sku`, `alias`, `code`, and `name`, wired into row barcode (`L13934`), row name (`L13947`), and barcode scanner input (`L16753-16754`).
  - [index.html:2413-2432](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/index.html#L2413-L2432): Added `#pur-purchase-type` (`GST Purchase`, `Non-GST`) and Traditional-only `#pur-payment-mode` options (`UPI`, `CARD`, `NEFT`, `RTGS`, `CHEQUE` tagged `class="pur-pm-trad-only"`).
  - [app.js:13417-13429](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L13417-L13429): `syncPurchaseEntryModeOptions()` hides and disables `.pur-pm-trad-only` options when `!isTraditionalPurchaseMode()`, preserving Fast Purchase `CREDIT`/`CASH`/`BANK` isolation.
  - [services/traditional_product_service.py:3483-4093](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_product_service.py#L3483-L4093): `save_purchase_voucher()` supports `CREDIT`, `CASH`, `BANK`, `UPI`, `CARD`, `NEFT`, `RTGS`, `CHEQUE`; zeros all taxes when `purchase_type` matches `non-gst`/`exempt`; updates `StockBalance` & Weighted Average Cost; posts balanced GL journal entries; and records supplier payables when `CREDIT`.
- **Confirmed Gaps:**
  1. When `#pur-purchase-type` changes to `"Non-GST"`, `calcPurchaseTotals()` ([app.js:13825-13876](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L13825-L13876)) zeros voucher summary totals (`#pur-cgst-val`, `#pur-sgst-val`, `#pur-igst-val`, `#pur-grand-total`) and updates internal `it.line_total`, **but never refreshes the rendered per-row `.pur-row-taxable` / `.pur-row-total` cells or `.pur-row-tax-rate` controls in `#pur-items-tbody`**, leaving stale GST-inclusive line totals visible in table rows until a line input changes.
  2. `#pur-purchase-type` is not hidden in Fast Billing mode (Fast `PurchaseService` accepts `"GST Purchase"` / `"Non-GST"`), though Fast payment-mode isolation is preserved.
  3. Full `#view-purchase-entry` -> Purchase Register DOM flow was verified via Node unit checks + IPC persistence (`test_1e`), not via live `QWebEngineView` DOM interaction.
  4. Note pre-existing Phase 2 blocker `DEF-09`: Creditor validation in `save_purchase_voucher()` line `3578` still rejects `"Sundry Creditors"` accounts until Phase 2.

---

### 6. `DEF-04` — Native Window Handling — **PASS (macOS) / NOT TESTED (Windows runtime)**

- **Code Inspection:**
  - [desktop/main_window.py:141-204](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/main_window.py#L141-L204): `_disable_native_maximize_button()` inspects `QApplication.instance().platformName().lower()`.
  - On `darwin`: executes Cocoa `libobjc` calls only when `platform_name == "cocoa"`, returning early otherwise (`offscreen`).
  - On `win32`: executes Win32 `GetSystemMenu`/`EnableMenuItem` only when `platform_name in ("windows", "direct2d")`.
  - Does not alter `showEvent`, `resize`, `setGeometry`, `changeEvent`, or `nativeEvent`.
- **Observed Results:**
  - Native macOS Cocoa (`./.venv/bin/pytest tests/test_enforce_maximized_window.py -v --tb=short`): **`10 passed in 3.01s`** (including `test_macos_traffic_lights_zoom_disabled`).
  - Offscreen duplicate controls (`QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/test_remove_duplicate_window_controls.py -v --tb=short`): **`5 passed in 1.62s`**.
  - Offscreen `test_1f` (`MainWindow(load_webengine=False)`): **PASSED**.
  - Offscreen `tests/test_enforce_maximized_window.py -k "not test_macos_traffic_lights_zoom_disabled"`: **`8 passed, 1 failed in 1.28s`** (`test_launch_opens_maximized_automatically` fails `assert 796 > 800` because Qt `offscreen` virtual display is `800x600`, yielding `QRect(2, 2, 796, 596)`; `test_macos_traffic_lights_zoom_disabled` directly calls `objc_msgSend` on offscreen `winId()`). *(Note: [PHASE_1_TEST_EVIDENCE.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_TEST_EVIDENCE.md#L35) inaccurately stated tests 1–7 pass under offscreen.)*
  - Windows runtime (`win32` / `windows` QPA): **NOT TESTED** on Windows hardware.

---

## Independent Test Re-Run Results (Read-Only, No Tests Modified)

| Check / Suite | Exact Command | Observed Result | Notes |
| :--- | :--- | :--- | :--- |
| **Phase 1 Remediation (initial run)** | `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/traditional/test_phase_1_remediation.py -v --tb=short` | `10 passed in 3.33s` | Executed at `08:58:38`, prior to `09:00:17` `BackendBridge()` audit run. |
| **Phase 1 Prod Lock (post-09:00:17)** | `./.venv/bin/pytest tests/traditional/test_phase_1_remediation.py::test_production_databases_unchanged_readonly -v --tb=short` | `1 failed in 0.13s` | Failed because `data/traditional_billing.db` changed from `bd75b7ef...` to `8d4ee9f2...` at `09:00:17`. |
| **Phase 1 Affected Gate** | `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/traditional/test_phase_1_remediation.py ... tests/fast_billing/ tests/staging/ -q --tb=short` | `101 passed in 26.77s` | Executed prior to `09:00:17`. |
| **Root Desktop/Migration/Print/Backup** | `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/test_purchase_module_complete.py ... tests/test_separate_traditional_and_fast_billing.py -q --tb=short` | `79 passed in 5.13s` | Clean pass. |
| **JavaScript Syntax & Node Tests** | `node --check app.js && for f in tests/*.js; do node "$f"; done` | `app.js` OK; `8/8` files passed (`49/49` assertions) | Clean pass. |
| **Window Controls (Offscreen)** | `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/test_remove_duplicate_window_controls.py -v --tb=short` | `5 passed in 1.62s` | Previously segfaulted. |
| **Maximized Window (Native Cocoa)** | `./.venv/bin/pytest tests/test_enforce_maximized_window.py -v --tb=short` | `10 passed in 3.01s` | All native Cocoa & zoom checks pass. |
| **Full Traditional Suite** | `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/traditional/ -q --tb=short` | `770 passed, 19 failed in 219.71s` | `4` exact baseline `DEF-27` historical failures (`test_traditional_dashboard`, `e2e_integration_qa`, `payment_models`, `web_bridge_payments`) + `15` production-DB hash/revision lock failures due to `data/traditional_billing.db` being auto-migrated to `018_add_quotations` at `09:00:17`. |

---

## Production Database Read-Only Safety Verification (`mode=ro&immutable=1`)

| Database | Size (bytes) | Expected SHA-256 | Observed SHA-256 | Integrity / FK | Observed Revision | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `data/anti_matrix_billing.db` | `5066752` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `ok` / `0` FK | `alembic_version=[]` | **UNCHANGED** |
| `backups/pristine_traditional_billing.db` | `602112` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `ok` / `0` FK | `009_merge_config_and_payments` | **UNCHANGED** |
| `data/traditional_billing.db` | `1110016` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` | `ok` / `0` FK | `018_add_quotations` | **ALTERED (`09:00:17`)** |

---

## Required Remediations Before Re-Audit / Acceptance

1. **Prevent Uncontrolled Auto-Migration (`DEF-03`):**
   - Stop `BackendBridge.__init__()` ([desktop/web_bridge.py:118-121](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L118-L121)) from running automatic `upgrade("head")` directly on `data/traditional_billing.db` (and do not swallow migration failures silently).
   - Establish an explicit, safe Traditional SQLite startup migration strategy in `app.py` / `TraditionalDatabaseManager` (e.g., automatic timestamped pre-migration backup before upgrading, running `scripts/backfill_sales_invoice_items.py` or explicit cutover gating when existing rows exist at revision `009`, rather than silently upgrading production SQLite on boot).
2. **Restore `data/traditional_billing.db` (With User Approval):**
   - Because `backups/pristine_traditional_billing.db` remains intact at `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (`009_merge_config_and_payments`), restore `data/traditional_billing.db` (and clear stale `-wal`/`-shm` sidecars) after explicit user approval so the repository's pre-cutover production DB state and the 15 production-lock tests return to baseline.
3. **Recommended Cleanups for `PARTIAL` UI Items (`DEF-02`, `DEF-12`) & Report Accuracy:**
   - Wire Quotation PDF generation or hide/adapt `#btn-pur-print-pdf` & popup `<title>` during Quotation preview (`DEF-02`).
   - Update rendered `.pur-row-taxable`/`.pur-row-total` cells inside `calcPurchaseTotals()` when switching `#pur-purchase-type` to `Non-GST` (`DEF-12`).
   - Correct minor documentation inaccuracies in [PHASE_1_REMEDIATION_REPORT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_REMEDIATION_REPORT.md) (test names, `<div id="pur-print-preview-frame">`) and [PHASE_1_TEST_EVIDENCE.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_TEST_EVIDENCE.md) (`test_enforce_maximized_window.py` offscreen result).
