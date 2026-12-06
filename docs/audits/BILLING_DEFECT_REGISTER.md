# Anti-Matrix Billing V2 — Comprehensive Defect Register

**Audit Date:** 2026-12-03  
**Baseline:** Branch `main`, HEAD `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` (`66` modified tracked files, `242` untracked files; strictly Audit-Only)  
**Methodology:** Independent static inspection, disposable-DB reproduction, read-only DB inspection (`mode=ro&immutable=1`), and full test execution across `tests/traditional/`, `tests/fast_billing/`, `tests/staging/`, root `tests/`, and `tests/*.js`.

---

## Summary by Severity & Release Impact

| Severity | Count | Release-Blocking |
|---|---|---|
| **Critical** | 5 (`DEF-01`..`DEF-05`) | 4 Traditional/Platform MVP blockers; 1 Fast Billing Auth security blocker |
| **High** | 9 (`DEF-06`..`DEF-14`) | 6 Traditional/Packaging/Backup blockers; 3 Fast Billing RBAC blockers |
| **Medium** | 12 (`DEF-15`..`DEF-26`) | Mixed (GST precision, status drift, SQL/HTML/PDF safety, Perf N+1, Windows path URI) |
| **Low** | 7 (`DEF-27`..`DEF-33`) | Non-blocking hygiene, stale tests, logging/tooling ergonomics |
| **Total** | **33** | — |

---

## Confirmed Product, Schema, Security & Performance Defects

### `DEF-01` — Fractional Price `float` Crash in Sales & Quotation Creation from UI
- **Module:** Traditional Sales, Quotation & IPC (`app.js`, `desktop/web_bridge.py`, `services/traditional_product_service.py`)
- **Severity:** **Critical**
- **Release-Blocking:** **YES**
- **Description:** Submitting any non-integer item price (e.g. `42.50`, `99.95`) from the Sales Invoice or Quotation UI fails with `TypeError: 'Line 1 Price' cannot be passed as float to prevent precision drift; pass string or Decimal.`
- **Reproduction Evidence:**
  - `app.js:7885, 8002` (Sales) and `app.js:23425, 23283` (Quotation) coerce price using `parseFloat(...)` and serialize JS numbers into JSON (`42.5`).
  - `desktop/web_bridge.py:3261` (`traditional_saveSaleInvoice`) and `L4785` (`traditional_saveQuotation`) call `json.loads(...)` without `parse_float=Decimal`.
  - Reproduced directly on disposable DB: `SALE_FRAC_FLOAT: TypeError: 'Line 1 Price' cannot be passed as float...` and `QTN_FRAC_FLOAT: TypeError: 'Line 1 Price' cannot be passed as float...` (`services/traditional_product_service.py:197-198, 849`).
- **Financial / Operational Impact:** Blocks all non-integer item rates in Traditional Sales and Quotation desktop UI.
- **Root Cause:** JSON float deserialization mismatch against `parse_decimal()`'s strict no-float guard.
- **Recommended Narrow Fix:** Pass `parse_float=Decimal` in Traditional `web_bridge.py` JSON parsing (or string-format prices in `app.js` payload serialization while converting floats safely via `str` at the bridge edge only if validated). Best: serialize Decimal strings cleanly in JS (`toFixed(2)`) AND parse JSON floats as `Decimal` (`json.loads(s, parse_float=Decimal)`) in `web_bridge.py`.
- **Required Regression Tests:** IPC tests calling `traditional_saveSaleInvoice` and `traditional_saveQuotation` via JSON strings containing fractional prices (`42.50`, `99.95`) and verifying exact `Decimal` invoice totals, GL entries, and quotation snapshots.

### `DEF-02` — Quotation Print Preview Silent Failure (`iframe` ID Mismatch)
- **Module:** Quotation UI / Printing (`app.js`, `index.html`)
- **Severity:** **Critical**
- **Release-Blocking:** **YES**
- **Description:** Clicking print on a Quotation silently does nothing because `openPrintQuotation` looks up a nonexistent iframe ID.
- **Reproduction Evidence:** `app.js:23305-23306` queries `document.getElementById("print-purchase-voucher-frame")`, whereas `index.html:7683` defines `<iframe id="pur-print-preview-frame">`.
- **Financial / Operational Impact:** Customers cannot print or save Quotes/Estimates from the UI.
- **Root Cause:** Wrong hardcoded DOM element ID in `openPrintQuotation`.
- **Recommended Narrow Fix:** Reuse `#pur-print-preview-frame` (or dedicated quotation preview frame) consistently in `openPrintQuotation`.
- **Required Regression Tests:** WebView / DOM test invoking `openPrintQuotation` and asserting iframe `srcdoc` is populated with `Quotation` HTML.

### `DEF-03` — Traditional Alembic Fails in Packaged / Non-Root Working Directory (`CWD`-Relative Path)
- **Module:** Database Initialization & Packaging (`db/traditional_database.py`, `app.py`)
- **Severity:** **Critical**
- **Release-Blocking:** **YES**
- **Description:** `run_traditional_migrations()` resolves `traditional_alembic.ini` from the OS current working directory rather than `config.BASE_DIR`. If launched via Finder (`.app`), Windows Start Menu shortcut, or another folder, migration fails and `app.py:94-99` catches/swallows the exception, booting the app against an unmigrated DB.
- **Reproduction Evidence:** `db/traditional_database.py:265` executes `Path("traditional_alembic.ini").resolve()` (contrast `db/database.py:432` using `config.BASE_DIR / "alembic.ini"`). `app.py:94-99` logs and continues on exception.
- **Financial / Operational Impact:** Packaged desktop installs fail to create or upgrade Traditional schema tables (`quotations`, `purchase_vouchers`, etc.) when launched outside repo root.
- **Root Cause:** Relative `Path("traditional_alembic.ini")` instead of `config.BASE_DIR / "traditional_alembic.ini"`.
- **Recommended Narrow Fix:** Resolve `config.BASE_DIR / "traditional_alembic.ini"` in `db/traditional_database.py:265` and fail-closed cleanly on fatal migration failure before opening login/app.
- **Required Regression Tests:** Subprocess startup test launching `ensure_initialized()` with `cwd=tmp_path` confirming migration reaches `018_add_quotations`.

### `DEF-04` — macOS Headless/Offscreen Segmentation Fault in `MainWindow._disable_native_maximize_button`
- **Module:** Desktop Windowing (`desktop/main_window.py`)
- **Severity:** **Critical**
- **Release-Blocking:** **YES** *(blocks automated GUI CI on macOS; potential crash if non-Cocoa QPA plugin active)*
- **Description:** Under `QT_QPA_PLATFORM=offscreen` on macOS, showing `MainWindow` invokes raw `objc_msgSend(view_id, sel_registerName(b"window"))` on an offscreen `winId()` pointer that is not a Cocoa `NSView*`, causing an unrecoverable C segmentation fault (`exit 139`).
- **Reproduction Evidence:** Reproduced in `tests/test_enforce_maximized_window.py:45` and `tests/test_remove_duplicate_window_controls.py:52` crashing in `desktop/main_window.py:160` (`showEvent` -> `_disable_native_maximize_button`).
- **Financial / Operational Impact:** Aborts the process with `SIGSEGV`; blocks offscreen GUI CI validation.
- **Root Cause:** Calling raw Objective-C `objc_msgSend` without checking `QApplication.platformName() == "cocoa"`.
- **Recommended Narrow Fix:** Guard macOS Cocoa calls with `if sys.platform == "darwin" and QGuiApplication.platformName() == "cocoa":` (and similarly verify `QGuiApplication.platformName() == "windows"` for Win32).
- **Required Regression Tests:** Run `test_enforce_maximized_window.py` and `test_remove_duplicate_window_controls.py` cleanly under `QT_QPA_PLATFORM=offscreen` without crash (skipping native Cocoa/Win32 assertion cleanly when offscreen).

### `DEF-05` — Fast Billing Empty/Plaintext Legacy Password Authentication Bypass (`core/security.py`)
- **Module:** Fast Billing Authentication / Security (`core/security.py`)
- **Severity:** **Critical** *(Security — outside Traditional Billing core, inside shipped desktop app)*
- **Release-Blocking:** **YES** *(for full app release including Fast Billing)*
- **Description:** `core/security.verify_password()` authenticates `""`, `"a"`, or `"admin"` whenever `stored_hash` is empty/null, falls back to plaintext equality when `"$"` is absent, and compares PBKDF2 digests with non-constant-time `==`.
- **Reproduction Evidence:** Verified directly at `core/security.py:19-35` (`if not stored_hash: return provided_password in ("", "a", "admin")`).
- **Financial / Operational Impact:** Any Fast Billing account missing a hash allows unauthorized login; plaintext passwords are accepted without hash upgrade; timing side-channel on digest check.
- **Root Cause:** Development shortcut left in production security helper.
- **Recommended Narrow Fix:** Remove empty-hash default credentials if legacy bootstrap is not intentionally relying on it (or strictly isolate to test seed helpers only), enforce constant-time `hmac.compare_digest()`, and verify all production/test company records store valid hashed passwords. *(Requires checking `test_authentication_and_navigation.py` & seeded Fast DB records carefully).*
- **Required Regression Tests:** Security regression verifying empty/null `password_hash` always returns `False` in `verify_password()`.

---

### `DEF-06` — Production Traditional DB Stuck at Pre-MVP Revision `009` with Unbackfilled Invoice `001`
- **Module:** Production Data & Cutover (`data/traditional_billing.db`, `traditional_migrations/versions/011_add_sales_invoice_items.py`)
- **Severity:** **High**
- **Release-Blocking:** **YES** *(at release deployment)*
- **Description:** `data/traditional_billing.db` sits at `009_merge_config_and_payments` (`31` tables), lacking tables `010`–`018` (`purchase_vouchers`, `sales_invoice_items`, `sales_returns`, `quotations`, etc.). Additionally, `data/traditional_billing.db` contains 1 existing `sales_invoices` row (`voucher_number='001'`, `Milk`, `42.00`), and Migration `011` creates `sales_invoice_items` with zero automatic backfill — verified via disposable clone upgrade `009 -> 018` leaving `sales_invoice_items = 0`.
- **Reproduction Evidence:** Read-only check confirmed `traditional_alembic_version = [('009_merge_config_and_payments',)]`, `sales_invoices = 1`; clone upgrade `009 -> 018` produced `48` tables and `sales_invoice_items: 0`.
- **Financial / Operational Impact:** Pre-upgrade invoices lack `sales_invoice_items` rows for line-level return attribution (`016` FK) unless `scripts/backfill_sales_invoice_items.py` is run.
- **Root Cause:** Intentional prod DB preservation during dev + externalized backfill script.
- **Recommended Narrow Fix:** Document & execute verified cutover runbook: backup -> `alembic upgrade head` -> `scripts/backfill_sales_invoice_items.py` -> verification on backup clone first.
- **Required Regression Tests:** Disposable clone test (`data/traditional_billing.db` -> `upgrade head` -> `backfill_sales_invoice_items.py` -> `PRAGMA foreign_key_check` & return-on-`001` check).

### `DEF-07` — Missing `bcrypt` in `requirements.txt` & Broken `packaging/pyinstaller.spec`
- **Module:** Packaging & Distribution (`requirements.txt`, `packaging/pyinstaller.spec`, `anti_matrix_billing.spec`)
- **Severity:** **High**
- **Release-Blocking:** **YES**
- **Description:** `requirements.txt` omits `bcrypt` (required by `services/traditional_auth_service.py:16`). `packaging/pyinstaller.spec:25-36` omits `bcrypt` from `hiddenimports` and omits `css/`, root `qwebchannel.js`, `desktop/static/`, and `db/migrations/` from `datas`. Root `anti_matrix_billing.spec` is severely outdated.
- **Reproduction Evidence:** Direct inspection of `requirements.txt:1-24`, `packaging/pyinstaller.spec:25-97`, `index.html:8256-8257`, `styles.css:1-5`, `db/database.py:454`. Also `.venv` has split interpreters (`python -> 3.11.15`, `pytest -> 3.14.3` where `pyinstaller`/`requests` live).
- **Financial / Operational Impact:** Packaged Windows/macOS installers or fresh virtualenv installs fail on launch (`ModuleNotFoundError: bcrypt`, missing CSS/QWebChannel JS/Fast migrations).
- **Root Cause:** Packaging specs not updated after V2 refactoring and CSS/JS/bcrypt additions.
- **Recommended Narrow Fix:** Pin `bcrypt==5.0.0` in `requirements.txt`, add missing `datas`/`hiddenimports` in `packaging/pyinstaller.spec` (or unify specs), and standardize a single Python 3.11 `.venv` build manifest.
- **Required Regression Tests:** Clean virtualenv install verification + PyInstaller frozen smoke launch test on macOS & Windows.

### `DEF-08` — Traditional Modify & Return (Purchase Return, Sales Return, Modify Purchase/Sales, Cancel Sales) Missing/Misrouted in IPC & UI
- **Module:** Traditional Purchase & Sales Workflows (`desktop/web_bridge.py`, `app.js`, `services/traditional_product_service.py`, `services/voucher_print_service.py`)
- **Severity:** **High**
- **Release-Blocking:** **YES** *(for Purchase Modify/Return & Sales Modify/Return/Cancel completeness; Entry/Register/Print exist)*
- **Description:**
  - `TraditionalProductService` lacks `modify_purchase_voucher`, `create_purchase_return`, `modify_sale_invoice`.
  - Backend already implements `create_sales_return` & `cancel_sale_invoice` (`services/traditional_product_service.py:2213, 2838`), yet `desktop/web_bridge.py` exposes zero `traditional_*` slots for Sales Return, Credit Note Allocation, Customer Refund, or Invoice Cancel.
  - UI routes `#view-sales-return` (`app.js:15369, 15730`), `#view-purchase-return` (`app.js:16016, 16384`), Purchase Modify modal (`app.js:14171-14294`), Sales Modify (`app.js:7960, 8111-8230`), and `voucher_print_service.py:286-576` directly to **Fast Billing** (`purchase_service` / `billing_service` / `anti_matrix_billing.db`) even when in Traditional mode.
- **Reproduction Evidence:** Code & IPC inspection across `desktop/web_bridge.py`, `app.js`, `services/voucher_print_service.py`.
- **Financial / Operational Impact:** Users clicking Return or Modify in Traditional mode either get blocked, fail with missing voucher errors, or read/write the wrong (Fast Billing) database.
- **Root Cause:** Stages 0–2 delivered Purchase Entry/Register, Sales Entry/Register, and Quotations MVP while leaving Modify/Return UI routing on legacy Fast Billing slots.
- **Recommended Narrow Fix:** Either wire dedicated `traditional_*` slots/UI cleanly or hide/disable unimplemented Modify/Return entrypoints strictly in Traditional mode while wiring `traditional_createSalesReturn` / `cancelSaleInvoice` if in scope; fix `voucher_print_service.py` mode routing or keep `Traditional` using `PrintingService`.
- **Required Regression Tests:** Traditional IPC & UI tests verifying Return/Cancel buttons do not touch `anti_matrix_billing.db`.

### `DEF-09` — Case-Sensitive Supplier Account Validation & AP Reporting Parity Gap (`"Creditor"`, `"Both"`, `"Sundry Creditors"`)
- **Module:** Traditional Purchase & AP (`services/traditional_product_service.py`, `services/traditional_payment_service.py`, `services/traditional_accounting_service.py`, `services/traditional_financial_reconciliation_service.py`)
- **Severity:** **High**
- **Release-Blocking:** **YES**
- **Description:** Customer AR was standardized to `DEBTOR_ACCOUNT_TYPES` across reports, reconciliation, and `_validate_customer_account()`, **but** supplier validation still checks strict `"Creditor"` / `"Both"` in `save_purchase_voucher()` (`L3578`), `_validate_supplier_account()` (`L1485-1486`), `get_payables_report()` (`L2931`), `reconcile_supplier_ap()` (`L326`), and `list_customers(..., account_type="CREDITOR")` (`traditional_customer_service.py:188`). Creating a supplier via `create_account(..., group_code="GRP_SUNDRY_CREDITORS")` defaults `account_type = "Sundry Creditors"` and gets rejected.
- **Reproduction Evidence:** Reproduced on disposable DB: `PUR_SUNDRY_CREDITORS: PurchaseValidationError: Account 'Sundry Cred Party' (Sundry Creditors) is not a supplier (Creditor/Both) account.`
- **Financial / Operational Impact:** Suppliers created via Chart of Accounts (`GRP_SUNDRY_CREDITORS`) or legacy lowercase `"creditor"` cannot record purchases or settle AP payments, and drop out of AP reconciliation.
- **Root Cause:** Supplier Creditor validation was left out when Debtor classification was canonicalized in B2.4.
- **Recommended Narrow Fix:** Mirror `CREDITOR_ACCOUNT_TYPES = ("CREDITOR", "BOTH", "SUNDRY CREDITORS", "SUPPLIER")`, `is_creditor_account_type()`, and `creditor_account_filter()` across Purchase, Supplier Payment, Payables Report, and AP Reconciliation.
- **Required Regression Tests:** Parameterized disposable-DB suite covering `"Creditor"`, `"Both"`, `"CREDITOR"`, `"Sundry Creditors"`, `"Supplier"` across Purchase, `get_supplier_outstanding()`, `create_supplier_payment()`, and `reconcile_supplier_ap()`.

### `DEF-10` — `BackupService.restore_from_file()` Fails to Dispose Fast Billing DB Pool (`WinError 32` Risk on Windows)
- **Module:** Backup & Restore / Windows Compatibility (`services/backup_service.py`)
- **Severity:** **High**
- **Release-Blocking:** **YES** *(on Windows)*
- **Description:** `restore_from_file()` (`L576-584`) calls `self.traditional_db.close()` before `os.replace()` on database files, **but never disposes Fast Billing's `self.db` SQLAlchemy engine** (or tracks/closes `sqlite3` handles). On Windows, open file handles make `os.replace()` fail with `PermissionError: [WinError 32]`.
- **Reproduction Evidence:** Inspected `services/backup_service.py:576-584` and `db/database.py:298-353`.
- **Financial / Operational Impact:** Restoring Fast Billing backups on Windows can fail mid-restore.
- **Root Cause:** Cleanup only disposed `traditional_db`, omitting `self.db.dispose()`.
- **Recommended Narrow Fix:** Add `self.db.dispose()` + `gc.collect()` (and clear WAL `-wal`/`-shm` sidecars carefully before atomic swap) before replacing SQLite files on restore.
- **Required Regression Tests:** Restore verification under simulated locked/active Fast+Traditional connections and Windows restore verification.

### `DEF-11` — Unauthenticated `createCompany` & Missing Role Checks Across ~20 Fast Billing IPC Slots (`desktop/web_bridge.py`)
- **Module:** Desktop IPC Authorization / Security (`desktop/web_bridge.py`)
- **Severity:** **High** *(Security)*
- **Release-Blocking:** **YES**
- **Description:**
  - `createCompany()` (`L640-646`) requires zero authentication or role check.
  - ~20 Fast Billing mutating slots (`saveAccount`, `deleteAccount`, `toggleAccountActive`, `saveItem`, `modifySaleInvoice`, `saveSupplier`, `createPurchaseVoucher`, `modifyPurchaseVoucher`, `createPurchaseReturn`, `createSalesReturn`, `recordStockAdjustment`, `recordStockTransfer`, `importLocalStoragePayload`, etc.) omit `_require_authorized_role(...)`, allowing any `Cashier` session to execute Manager/Admin operations.
  - Sensitive read slots (`getStockSummary`, `getInventoryDashboard`, `getReportFiltered` `gross_profit`/`low_stock`) omit Cashier restrictions enforced by `getLowStockNotifications` (`L1565-1579`).
  - Also `openFileDialog` (`L2723-2751`) lacks `_require_authenticated()`.
- **Reproduction Evidence:** Direct inspection of `desktop/web_bridge.py:640-1691, 2698-2836`.
- **Financial / Operational Impact:** Privilege escalation (`Cashier` modifying stock, masters, purchases, invoices) and unauthenticated company creation via JS/WebChannel.
- **Root Cause:** RBAC decorators/checks added systematically to `traditional_*` slots and backup/config slots were not retrofitted to all legacy Fast Billing slots.
- **Recommended Narrow Fix:** Enforce `_require_authorized_role(["Administrator", "Manager"])` / `_require_authenticated()` cleanly per Fast Billing role matrix.
- **Required Regression Tests:** IPC authorization matrix tests verifying unauthenticated and `Cashier` calls fail-closed on Admin/Manager Fast Billing slots.

### `DEF-12` — Purchase Entry Grid Product Selection Bugs & Missing `purchase_type` / Granular Payment Modes in UI
- **Module:** Traditional Purchase UI (`index.html`, `app.js`)
- **Severity:** **High**
- **Release-Blocking:** **YES** *(for Non-GST voucher header / barcode-list item selection in UI)*
- **Description:**
  1. `app.js:13886, 13899` checks `p.barcode` (scalar) rather than `p.barcodes` array and reads `p.code` instead of `p.sku` returned by `traditional_listProducts()`.
  2. `#view-purchase-entry` (`index.html:2357-2545`, `app.js:14026-14057`) lacks a `purchase_type` selector (always omits `purchase_type`, defaulting backend to `"GST Purchase"`, even though per-row `0%` tax exists) and `#pur-payment-mode` (`index.html:2415-2419`) lacks `UPI`/`CARD`/`NEFT`/`RTGS`/`CHEQUE`.
- **Reproduction Evidence:** Direct inspection of `index.html:2357-2545`, `app.js:13886-14057`, `services/traditional_product_service.py:3484, 3675`.
- **Financial / Operational Impact:** Barcode array items fail to auto-select or display SKU cleanly in Purchase grid; UI users cannot select explicit Non-GST/Exempt header type or UPI payment mode on Purchase.
- **Root Cause:** UI grid fields written prior to final `traditional_listProducts()` payload schema alignment.
- **Recommended Narrow Fix:** Match `(p.barcodes || []).includes(term)` + `p.sku || p.code`, expose `purchase_type` (`GST Purchase`, `Non-GST`, `Exempt`), and expose supported payment modes cleanly.
- **Required Regression Tests:** Frontend JS unit tests verifying barcode-array product selection, `p.sku` mapping, `Non-GST` payload serialization, and payment mode options.

### `DEF-13` — Fast-Mode UI Tests Failing Due to Misrouted / Stale Global State (`test_p2d3` & `test_p2f1`)
- **Module:** Frontend Dashboard / Purchase Register / Purchase Return State (`app.js`, `js/dashboard.js`, `tests/conftest.py`)
- **Severity:** **High**
- **Release-Blocking:** **YES** *(needs diagnosis/fix before release)*
- **Description:** Two live `QWebEngineView` Fast Billing tests fail consistently even when run standalone (`task-42590`):
  - `tests/test_p2d3_purchase_return_workspace.py::test_05_financial_post_purchase_return_deducts_stock_and_creates_journal` (`stock stayed 5138.0`)
  - `tests/test_p2f1_ipc_purchase_reports_security_backup.py::test_b3_purchase_register_and_supplier_ledger_ui_rendering` (`reg_html == ''`, `stderr: Failed to load traditional dashboard data: Company '3a743bcd...' not found or inactive`).
- **Reproduction Evidence:** Verified standalone command exit 1 (`tests/test_p2d3_purchase_return_workspace.py:370`, `tests/test_p2f1_ipc_purchase_reports_security_backup.py:457`). Look at `js/dashboard.js:5`: DashboardManager calls `traditional_getDashboardMetrics` even during a Fast Billing session, and `test_b3` evaluates `activeBillingMode = "fast_billing"` outside `app.js` closure / calls `renderPurchaseRegister()` on hidden screen where `innerText` is empty. Also investigate why `submitPurchaseReturnWorkspace()` failed to deduct stock in `test_05`.
- **Financial / Operational Impact:** Potential mode confusion between Traditional & Fast modes when using shared global variables/dashboard loader in `app.js` / `js/dashboard.js`.
- **Root Cause:** `let activeBillingMode` inside `app.js` / unconditional `traditional_getDashboardMetrics` fetch in `DashboardManager` + mode/display-state interactions in `session_web_view`.
- **Recommended Narrow Fix:** Ensure Fast Billing mode never hits Traditional Dashboard RPC, expose/sync `activeBillingMode` properly via `BusinessContext` or `window`, and fix `test_05` return submission path vs Fast mode state.
- **Required Regression Tests:** Re-run `test_p2d3_purchase_return_workspace.py` and `test_p2f1_ipc_purchase_reports_security_backup.py` cleanly until 20/20 pass without modifying test assertions.

### `DEF-14` — Cross-Mode Session Synthesis & Headless Token Self-Read in `desktop/web_bridge.py`
- **Module:** Authentication & Security (`desktop/web_bridge.py`)
- **Severity:** **High** *(Security)*
- **Release-Blocking:** **YES**
- **Description:**
  1. `traditional_initialSetup` (`L2884-2886`): When `self.parent_window` is falsy (headless/scripted invocation), the bridge reads the token file directly and validates it against itself (`entered_token = token_path.read_text().strip()`), bypassing interactive confirmation.
  2. `_require_traditional_session()` (`L287-315`): Synthesizes a `TraditionalSession` using `self._authenticated_session` (Fast Billing login) and copies its `role` without verifying the user/company in Traditional DB.
  3. `_authenticated_session` (`L347-355`): Enforces no idle timeout and swallows malformed `authenticated_at` (`except (ValueError, TypeError): pass`).
- **Reproduction Evidence:** Direct inspection of `desktop/web_bridge.py:287-355, 2884-2886`.
- **Financial / Operational Impact:** Weakens setup authorization if bridge runs headless and allows cross-engine privilege carryover without DB validation.
- **Root Cause:** Convenience compatibility fallback in `BackendBridge`.
- **Recommended Narrow Fix:** Require explicit `setupToken` argument (or strict test flag only) in `traditional_initialSetup`, require genuine Traditional authentication for `_require_traditional_session()`, and enforce fail-closed timestamp + idle timeout on `_authenticated_session`.
- **Required Regression Tests:** Unit tests verifying setup rejects missing token headless, cross-mode synthesized session is rejected, and corrupt timestamps invalidate session.

---

### `DEF-15` — Sales Invoice GST Ignores Item Tax Rates & Header/Line CGST-SGST 1-Paisa Drift
- **Module:** Traditional Sales (`services/traditional_product_service.py`)
- **Severity:** **Medium**
- **Release-Blocking:** **No** *(if single-rate voucher header GST is documented MVP rule, but causes invoice/item mismatch if multi-rate items billed)*
- **Description:** `calculate_invoice_totals()` (`L932-990`) calculates GST purely from the header `sale_type` string (ignoring `Item.tax_rate_percent` on individual items). Furthermore, header `cgst` and `sgst` quantize independently (`L969-970`) instead of `sgst = total_tax - cgst`, and `SaleInvoiceItem` rows (`L1525-1565`) quantize per line independently from the header, allowing 1-paisa line-sum vs header drift.
- **Reproduction Evidence:** Direct inspection of `services/traditional_product_service.py:932-990, 1510-1565` (contrast Purchase at `L3696` which uses `l_sgst = line_tax - l_cgst`).
- **Financial / Operational Impact:** Multi-rate GST items on a single Sales invoice are taxed at header rate only; odd paise split may differ by ₹0.01 between line sum and invoice header.
- **Root Cause:** Legacy header-rate sales calculator predating normalized `SaleInvoiceItem` lines (`011`).
- **Recommended Narrow Fix:** Align `sgst = total_tax - cgst` and aggregate/reconcile line taxes cleanly when `gst_rate` per line or item tax is active, matching Purchase precision.
- **Required Regression Tests:** Odd-paisa GST split test + multi-rate line item sales test + line sum == header total assertion.

### `DEF-16` — `get_sale_invoice()` & `audit_sales_invoices_payment_status()` Omit Sales Returns & Credit Note Allocations
- **Module:** Traditional Sales / AR Reconciliation (`services/traditional_product_service.py`, `services/traditional_financial_reconciliation_service.py`, `services/voucher_print_service.py`)
- **Severity:** **Medium**
- **Release-Blocking:** **No** *(payment/AR services use `get_customer_invoice_outstanding()`, which IS correct)*
- **Description:** `get_sale_invoice()` (`traditional_product_service.py:1830-1865`), `audit_sales_invoices_payment_status()` (`traditional_financial_reconciliation_service.py:1095-1145`), and `voucher_print_service._get_sales_invoice_record()` (`L259-260`) compute invoice `amount_paid` / `outstanding` from `ReceiptAllocation` alone, omitting `SaleReturn` and `CreditNoteAllocation` deductions. Also `get_sale_invoice` mutates/ignores partial-return settlement status in Sales Register view.
- **Reproduction Evidence:** Code inspection comparing `traditional_payment_service.py:557-601` (subtracts `total_returned` and `total_credit_allocated`) vs `traditional_product_service.py:1830-1865` & `traditional_financial_reconciliation_service.py:1095-1145`.
- **Financial / Operational Impact:** Sales Register & invoice audit utility show inflated outstanding/false mismatch if a customer settled part of a CREDIT invoice via Sales Return or Credit Note.
- **Root Cause:** Duplicate invoice-outstanding math not delegating to `payment_service.get_customer_invoice_outstanding()`.
- **Recommended Narrow Fix:** Delegate `get_sale_invoice()` and `audit_sales_invoices_payment_status()` outstanding/status computation cleanly to `payment_service.get_customer_invoice_outstanding()`.
- **Required Regression Tests:** Test verifying Sales Register `list_sale_invoices`/`get_sale_invoice` & `audit_sales_invoices_payment_status` report `PAID` / reduced outstanding after return or credit-note application.

### `DEF-17` — Quotation Acceptance Bypasses `valid_until` Expiry via UI IPC (`web_bridge.py:4867`) & Scopes Number Uniquely Per Company Only
- **Module:** Traditional Quotation (`desktop/web_bridge.py`, `services/traditional_quotation_service.py`)
- **Severity:** **Medium**
- **Release-Blocking:** **No** *(expiry button/API works if `acceptance_date` passed explicitly)*
- **Description:**
  1. `traditional_acceptQuotation()` (`web_bridge.py:4867`) calls `accept_quotation(cid, quotation_id, user_id=...)` without passing today's `acceptance_date`, so `if acceptance_date and q.valid_until:` (`traditional_quotation_service.py:683`) is skipped and expired quotations can be accepted in UI.
  2. `save_quotation` (`L488-494`) checks manual `quotation_number` uniqueness globally across `(company_id, quotation_number)` rather than `(company_id, branch_id, financial_year, series, quotation_number)` like the DB constraint.
  3. UI `#qtn-payment-terms` (`index.html:2679`) omits `UPI`/`CARD`, and `renderQuotationList` (`app.js:23353`) omits an Expire action button.
- **Reproduction Evidence:** Direct inspection of `desktop/web_bridge.py:4867`, `services/traditional_quotation_service.py:488-494, 683`, `index.html:2679`, `app.js:23353`.
- **Financial / Operational Impact:** Past-due quotations can be accidentally accepted from the UI; multi-branch/FY quotation numbering cannot reuse numbers across FYs/branches.
- **Root Cause:** Omitted default current date on acceptance & overly broad software duplicate query.
- **Recommended Narrow Fix:** Default `acceptance_date` to today in `accept_quotation` when `None`, scope manual number check to `(company_id, branch_id, financial_year, series, quotation_number)`, and expose Expire action / payment terms in Quotation UI.
- **Required Regression Tests:** IPC test verifying accepting an expired quotation (`valid_until < today`) via `traditional_acceptQuotation` raises `QuotationStateError`.

### `DEF-18` — Sales UI Exposes Only 3 Payment Options (`CASH`, `BANK`, `CREDIT`) & No Explicit Bank/UPI Ledger Selector
- **Module:** Traditional Sales UI (`index.html`, `app.js`)
- **Severity:** **Medium**
- **Release-Blocking:** **No** *(Backend supports `UPI`/`CARD`/`NEFT`/`RTGS`/`CHEQUE`, and `BANK` routes cleanly to default Bank GL)*
- **Description:** `#vch-payment-method` (`index.html:1404-1408`) provides only `CASH`, `BANK` ("Bank / UPI / Card"), and `CREDIT`. Users cannot tag separate `UPI`/`CARD` methods or pick a specific Bank ledger (e.g., HDFC vs SBI) at billing time without backend fallback to default Bank.
- **Reproduction Evidence:** `index.html:1404-1408`, `app.js:7862`, vs `services/traditional_product_service.py:1268-1273`.
- **Financial / Operational Impact:** All UPI/Card/Bank collections aggregate onto the default `BANK` ledger as `payment_method="BANK"`.
- **Root Cause:** Simplified 3-option MVP selector.
- **Recommended Narrow Fix:** Add explicit `UPI`/`CARD`/`CHEQUE` options mapped cleanly + optional deposit bank selector when multi-bank accounts exist.
- **Required Regression Tests:** UI/IPC payload test verifying `UPI` and `BANK` route to Bank GL cleanly.

### `DEF-19` — ReportLab Type1 `Helvetica` Lacks `₹` Glyph & Unescaped HTML/XML Strings in Printing Services
- **Module:** Printing & PDF Export (`services/printing_service.py`, `services/bill_layout_config_service.py`, `services/paper_config_service.py`, `desktop/web_bridge.py`, `services/voucher_print_service.py`)
- **Severity:** **Medium**
- **Release-Blocking:** **No** *(HTML browser print works; PDF output corrupts ₹ glyph and fails on `&`/`<`)*
- **Description:**
  1. ReportLab PDF generators use built-in Type1 `Helvetica` while formatting `₹` (`U+20B9`), rendering tofu/missing glyph boxes on macOS and Windows.
  2. `format_purchase_voucher_html` (`printing_service.py:549-637`) and ReportLab `Paragraph(...)` builders (`printing_service.py:187-196, 1024-1082`, `bill_layout_config_service.py:810-890`) omit `html.escape()` on company/party/item/narration strings, causing `<`, `>`, `&` to corrupt HTML or crash ReportLab's XML parser.
  3. `exportVoucherPdf` (`web_bridge.py:1903-1928` -> `voucher_print_service.py:664-683`) writes arbitrary JS-supplied `target_path` without restricting to `DATA_DIR`/user-selected file dialog.
- **Reproduction Evidence:** Direct code inspection of all cited lines.
- **Financial / Operational Impact:** Invoices/receipts for parties named e.g. `"A & B Enterprises"` crash ReportLab PDF generation; currency `₹` renders poorly in generated PDFs; unvalidated export path poses local file overwrite risk.
- **Root Cause:** Missing Unicode TTF registration, inconsistent `html.escape()` usage, and missing path whitelist on `exportVoucherPdf`.
- **Recommended Narrow Fix:** Bundle/register a lightweight Unicode font (e.g. `DejaVuSans.ttf` or fallback `"Rs."` when absent), apply `html.escape()` consistently across all HTML/ReportLab template fields, and enforce safe `.pdf` path validation/dialog on `exportVoucherPdf`.
- **Required Regression Tests:** PDF + HTML print tests with party/item `"A & B <Test>"` and `₹` verifying valid non-crashing PDF/HTML output.

### `DEF-20` — `voucher_print_service.py` Queries Fast DB on Purchase/Returns & Opens Write Session for Reads
- **Module:** Voucher Print Service (`services/voucher_print_service.py`)
- **Severity:** **Medium**
- **Release-Blocking:** **No** *(Traditional Purchase/Sales/Quotation UI uses `PrintingService` directly)*
- **Description:** `_get_sales_return_record`, `_get_purchase_invoice_record`, `_get_purchase_return_record` (`L286-576`) query the Fast Billing SQLite DB even when `Traditional` mode calls them, and `get_voucher_record` (`L162`) opens a `session_scope()` (write lock) just to read print data.
- **Reproduction Evidence:** Verified at `services/voucher_print_service.py:162, 286-576`.
- **Financial / Operational Impact:** Any caller invoking `VoucherPrintService` for Traditional purchase or return vouchers reads/fails on Fast DB or holds `BEGIN IMMEDIATE` write locks during read-only printing.
- **Root Cause:** Service not migrated to read-only Traditional models during Stages 0–2.
- **Recommended Narrow Fix:** Switch `get_voucher_record` to `read_session_scope()` and implement Traditional queries cleanly for purchase/returns (matching `traditional_models`).
- **Required Regression Tests:** Unit test verifying `VoucherPrintService` prints Traditional Purchase & Sales Return under `read_session_scope()` without touching `anti_matrix_billing.db`.

### `DEF-21` — `TraditionalDashboardService` Omits `branch_id` Filter, Includes `CANCELLED` Invoices, & Uses SQLite-Only SQL
- **Module:** Traditional Dashboard (`services/traditional_dashboard_service.py`)
- **Severity:** **Medium**
- **Release-Blocking:** **No**
- **Description:** Dashboard metrics (`L93-246`) ignore `branch_id` on sales/purchases/payments/expenses, fail to exclude `SaleInvoice.status == 'CANCELLED'`, hardcode `receivables`/`payables`/`grossMargin` to `None`/`"Not available"`, and use SQLite-only `sqlite_master`, `PRAGMA table_info`, `strftime`, and `DATE('now', '-6 days')`.
- **Reproduction Evidence:** Direct inspection of `services/traditional_dashboard_service.py:93, 114, 123-246, 271`.
- **Financial / Operational Impact:** Multi-branch or cancelled-invoice companies see inaccurate dashboard KPIs; PostgreSQL target would fail cleanly on SQLite SQL.
- **Root Cause:** Raw SQLite summary queries written before multi-branch & PostgreSQL parity.
- **Recommended Narrow Fix:** Scope queries by `branch_id` (when provided), exclude `CANCELLED`/`REVERSED` rows, and replace SQLite-only pragmas/date functions with ORM/portable SQL.
- **Required Regression Tests:** Dashboard accuracy test verifying branch filtering & exclusion of `CANCELLED` invoices on disposable DB.

### `DEF-22` — PostgreSQL Check Constraint Syntax Error (`==`), `Account.opening_balance` `NameError`, & ORM/Migration Drift
- **Module:** Schema & ORM Integrity (`db/traditional_models.py`, `traditional_migrations/versions/005_traditional_accounting_foundation.py`, `db/models.py`, `db/migrations/`)
- **Severity:** **Medium**
- **Release-Blocking:** **No** *(SQLite accepts `==`; breaks if PostgreSQL is targeted or `Account.opening_balance` accessed on unmapped account)*
- **Description:**
  1. `chk_jlines_one_side_nonzero` (`005_traditional_accounting_foundation.py:143`, `db/traditional_models.py:887`) uses `credit == 0` / `debit == 0` instead of ANSI SQL `=`.
  2. `Account.opening_balance` property (`db/traditional_models.py:228`) references `Decimal("0.00")` without importing `Decimal` in `db/traditional_models.py`, causing `NameError` if `self.group_mapping` is `None`.
  3. `PaymentAllocation.purchase_voucher_id` (`db/traditional_models.py:1084`) lacks `ForeignKey("purchase_vouchers.id")` present in Migration `013`. Several ORM `index=True` columns on `sales_invoices` (notably `account_id`), `stock_movements`, `journal_entries`, `journal_entry_lines`, `customer_receipts`, and `supplier_payments` were omitted in historical migrations.
  4. Fast Billing `db/models.py` diverges from `db/migrations/001`–`008` on `PurchaseVoucher` unique key (`supplier_name` vs `supplier_id`), `SalesReturn`, `PurchaseReturn`, and `LowStockAlert` columns.
- **Reproduction Evidence:** Direct inspection of `db/traditional_models.py:16-35, 228, 887, 1084`, migrations `003`, `005`, `013`, and `db/migrations/001`–`008` vs `db/models.py`.
- **Financial / Operational Impact:** Crashes `Account.opening_balance` on unmapped accounts; blocks PostgreSQL DDL creation; omits helpful indexes on high-row invoice/ledger lookups.
- **Root Cause:** Historical schema evolution across SQL migrations and ORM files.
- **Recommended Narrow Fix:** Import `Decimal` in `db/traditional_models.py`, sync `PaymentAllocation` FK in ORM, and address `==` / missing `sales_invoices.account_id` index in next planned schema migration.
- **Required Regression Tests:** ORM property test for `Account.opening_balance` on unmapped account + migration index check.

### `DEF-23` — Unbounded Queries & Severe N+1 Scaling Hotspots in Receipts, Payables, AR Reports & Collections
- **Module:** Performance / Query Efficiency (`services/traditional_product_service.py`, `services/traditional_payment_service.py`, `services/traditional_accounting_service.py`, `services/traditional_financial_reconciliation_service.py`, `services/traditional_ar_ageing_service.py`, `services/traditional_collections_service.py`, `services/traditional_ar_control_service.py`)
- **Severity:** **Medium**
- **Release-Blocking:** **No** *(for <50 records)* / **High risk on 2 GB RAM with real multi-month production volume (>200–500 parties/vouchers)**
- **Description:** Empirical benchmark with just **25 parties/vouchers** on disposable DB measured:
  - `list_customer_receipts(25)`: **53 queries** (`~2N + 3`)
  - `get_supplier_bills_for_payment(25)`: **28 queries** (`N + 3`)
  - `get_receivables_report(25)`: **101 queries** (`4N + 1`)
  - `reconcile_customer_ar(25)`: **277 queries** (`~11N + 2`)
  Additionally, `list_purchase_vouchers` (`traditional_product_service.py:4138-4139`) drops SQL `.limit()` whenever `status` filter is passed, and `list_customer_refunds`, `get_invoice_wise_ageing`, `traditional_ar_control_service`, and `traditional_collections_service` load unbounded `.all()` sets with N+1 queries.
- **Reproduction Evidence:** Observed in benchmark (`N_PLUS_1_25ROWS`) + line citations in performance audit.
- **Financial / Operational Impact:** Severe UI lag and Python object memory spikes on 2 GB RAM machines once a company reaches 200+ customers or 500+ vouchers.
- **Root Cause:** Iterative service methods calling per-record GL / invoice-outstanding queries instead of batch SQL `GROUP BY` / `IN` aggregations.
- **Recommended Narrow Fix:** Keep `.limit()` active in `list_purchase_vouchers(status=...)` via subquery/SQL filter or controlled batch scan, batch `list_customer_receipts`, `get_supplier_bills_for_payment`, `get_receivables_report`, and `reconcile_customer_ar` aggregations.
- **Required Regression Tests:** Query-count ceiling assertions (`<= 10` queries regardless of row count `N=50`) on receipt list, supplier bills, receivables report, and customer AR reconciliation.

### `DEF-24` — Heavy Single-Page DOM (`8,268` Lines / 32 Screens / 44 Modals) & Eager 38-Service Import Inside 192 MB V8 Heap Cap
- **Module:** Low-Memory Performance / Frontend & Bridge (`index.html`, `app.js`, `desktop/web_bridge.py`, `desktop/main_window.py`)
- **Severity:** **Medium**
- **Release-Blocking:** **No** *(if 2 GB hardware target passes VM verification)* / **Potentially High on 2 GB RAM under heavy usage**
- **Description:**
  - Offscreen macOS cold startup reaches **~298.6 MB combined RSS** (`194.9 MB` Python + `103.7 MB` `QtWebEngineProcess`), peaking `195.1 MB` Python RSS cleanly at idle; repeated 50 sales added `+9.6 MB` RSS in backend process.
  - However, `index.html` (`536 KB`, `8,268` lines) keeps **32 screen sections and 44 modal overlays** permanently mounted in Chromium's DOM, `app.js` (`971 KB`, `23,445` lines) maintains global item/account arrays + 727 listener/timer bindings inside `--js-flags=--max-old-space-size=192`, and importing `desktop/web_bridge.py` still eagerly imports **23 Fast Billing + 15 Traditional Python modules** (`200 ms`, `143.5 MB` RSS before QtWebEngine even launches!).
  - Furthermore, `traditional_listCustomers` & `traditional_listProducts` silently truncate at `500` items with zero UI pagination.
- **Reproduction Evidence:** Observed file sizes (`index.html`, `app.js`), imports (`web_bridge.py:31-96`), and benchmark (`BRIDGE_BENCH`, `WEBENGINE_BENCH`, `RSS_OPS`).
- **Financial / Operational Impact:** Narrow safety margin on 2 GB RAM Windows laptops (~1.5–1.8 GB consumed by OS before opening app); >500 items/customers silently unreachable in autocomplete/list dropdowns without search.
- **Root Cause:** Single-HTML SPA architecture and module-top service imports in `web_bridge.py`.
- **Recommended Narrow Fix:** Lazy-import Fast Billing services inside `@property` accessors (mirroring Traditional), clear unused DOM caches on screen switch, and add server-side search/pagination indicator when count == 500.
- **Required Regression Tests:** Repeated navigation/billing soak test under constrained 2 GB RAM VM verifying no monotonic RSS/V8 crash over 200 vouchers.

### `DEF-25` — Security: Plaintext Mobile Scanner Token in Logs & Windows Read-Only SQLite URI Formatting
- **Module:** Logging Security & Windows Compatibility (`services/mobile_scanner_service.py`, `db/database.py`)
- **Severity:** **Medium**
- **Release-Blocking:** **No**
- **Description:**
  1. `mobile_scanner_service.py:533, 593` logs the live pairing bearer `self.current_token` in plaintext to `application.log`.
  2. `db/database.py:595` builds `f"file:{db_file.resolve()}?mode=ro"` without `.as_uri()`, risking Windows backslash/space parsing errors in SQLite URI mode.
- **Reproduction Evidence:** Direct code inspection (`mobile_scanner_service.py:533, 593`, `db/database.py:595`).
- **Financial / Operational Impact:** Local log files expose active scanner auth tokens; Windows read-only DB inspection in `db/database.py` can fail on paths with spaces.
- **Root Cause:** Unmasked debug logging and POSIX-assumed path string interpolation.
- **Recommended Narrow Fix:** Mask scanner token in logs (`***{token[-4:]}`) and switch to `db_file.resolve().as_uri() + "?mode=ro"`.
- **Required Regression Tests:** Log output check ensuring scanner token never appears in logs; cross-platform URI unit test with space-containing path.

### `DEF-26` — Fast Billing SQLAlchemy Engine Missing WAL/FK PRAGMAs & Unbounded Read/N+1 on Today Sales
- **Module:** Fast Billing DB & Services (`db/database.py`, `services/billing_service.py`)
- **Severity:** **Medium** *(Fast Billing scope)*
- **Release-Blocking:** **No** *(Traditional MVP scope)*
- **Description:** `DatabaseManager`'s SQLAlchemy engine (`db/database.py:298`) attaches no SQLite `PRAGMA foreign_keys = ON` / `WAL` / `busy_timeout` listeners (`get_connection()` sets them per raw sqlite3 connection, and omits `cache_size`/`mmap_size`). `billing_service.create_sale_invoice` lacks `idempotency_key` replay protection, `get_today_sales_history` executes N+1 `get_connection()` calls, and raw `sqlite3` `TIMESTAMP` column converters emit **490k+ Python 3.14 `DeprecationWarning`s** during tests.
- **Reproduction Evidence:** Observed `490,561 warnings` in root pytest run (`task-42563`) + direct code inspection (`db/database.py:298-353`, `billing_service.py:100-185, 1729-1744`).
- **Financial / Operational Impact:** Risk of duplicate Fast Billing checkout on double-click/timeout and massive test/log noise on Python >= 3.12.
- **Root Cause:** Raw `sqlite3` connection lifecycle predates SQLAlchemy ORM conventions used in Traditional Billing.
- **Recommended Narrow Fix:** Isolate Fast Billing fixes cleanly if touching Fast Billing, or standardize timestamp adapter when migrating off Python 3.11.
- **Required Regression Tests:** Fast Billing checkout idempotency + concurrency tests.

---

### `DEF-27` — 4 Pre-Existing Legacy Failures in `tests/traditional/` (`test_traditional_dashboard`, `e2e_integration_qa`, `payment_models`, `web_bridge_payments`)
- **Module:** Test Suite Maintenance (`tests/traditional/`)
- **Severity:** **Low** *(all 4 tests test superseded pre-Purchase / pre-Migration-010/013 stub contracts)*
- **Release-Blocking:** **No** *(product code works cleanly)*
- **Description:** Exact 4 tests fail consistently across every run (`775 passed, 4 failed`):
  1. `test_traditional_dashboard.py::test_real_purchase_transactions_produce_correct_totals`: runs raw `CREATE TABLE purchase_vouchers (...)` which collides with Migration `010`.
  2. `test_traditional_e2e_integration_qa.py::test_purchase_module_contract_and_forward_compatibility`: expects pre-Purchase `"purchase_vouchers not yet created"`.
  3. `test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference`: inserts bogus `purchase_voucher_id` violating Migration `013` FK.
  4. `test_traditional_web_bridge_payments.py::test_web_bridge_supplier_payment_lifecycle`: asserts legacy `"pending" in bills_res["data"]["message"]` on `get_supplier_bills_for_payment()` stub replaced in Stage 0.
- **Reproduction Evidence:** Reproduced in `task-42493` (`775 passed, 4 failed`).
- **Financial / Operational Impact:** Zero runtime impact; creates persistent CI red exit code `1`.
- **Root Cause:** Historical tests written prior to Purchase MVP (`010`–`013` & Stage 0).
- **Recommended Narrow Fix:** Update/re-target those 4 legacy test assertions cleanly to validate the live `018` schema & live `get_supplier_bills_for_payment()` contract (strictly after user approval).
- **Required Regression Tests:** Full `tests/traditional/` passes with 0 failures (`779/779`).

### `DEF-28` — 3 Stale Frontend Test Failures in Root `tests/` (`test_alpha_billing_ui`, `test_login_first_and_dashboard_isolation` x2)
- **Module:** Test Suite Maintenance (`tests/test_alpha_billing_ui.py`, `tests/test_login_first_and_dashboard_isolation.py`, `js/dashboard.js`)
- **Severity:** **Low** *(Product works in Chromium; Node mock DOM / count assertions stale)*
- **Release-Blocking:** **No** *(Note: check `container.dataset` optional chaining `container.dataset?.rendered` in `js/dashboard.js:637`)*
- **Description:**
  1. `test_alpha_billing_ui.py:146`: asserts `len(labels) == 13`, gets `14` after Stage 2 added `"Quotation / Estimate"`.
  2. `test_login_first_and_dashboard_isolation.py:54`: asserts `app.js.strip().endswith('showScreen("view-login");')`, fails because Quotation search debouncer was appended to `app.js`.
  3. `test_login_first_and_dashboard_isolation.py:261`: fails `hasClock is True` because Stage 3 added `container.dataset.rendered` at `js/dashboard.js:637`, throwing `TypeError` in that test's lightweight Node mock DOM (which lacked `.dataset`).
- **Reproduction Evidence:** Reproduced directly in `task-42563` & command output (`js/dashboard.js:637`).
- **Financial / Operational Impact:** Zero browser impact (`dataset` always exists on real DOM elements), breaks test harness.
- **Root Cause:** MVP features & perf optimization updated `navigation.js`, `app.js`, and `dashboard.js` without syncing those 3 older structural tests (plus `js/dashboard.js:637` missing safe optional chaining `?.`).
- **Recommended Narrow Fix:** Use `container.dataset?.rendered` in `js/dashboard.js:637` and update the 2 structural count/EOF assertions in tests cleanly after approval.
- **Required Regression Tests:** `test_alpha_billing_ui.py` & `test_login_first_and_dashboard_isolation.py` 100% green.

### `DEF-29` — Audit & Print Session / `inspect()` Hygiene (`traditional_product_service.py`, `main_window.py`)
- **Module:** Lifecycle & Connection Cleanup (`services/traditional_product_service.py`, `desktop/main_window.py`, `services/traditional_financial_reconciliation_service.py`)
- **Severity:** **Low**
- **Release-Blocking:** **No**
- **Description:**
  1. `MainWindow.closeEvent()` does not explicitly call `.close()` / `.dispose()` on `traditional_db_manager` and `db_manager` on app shutdown.
  2. Minor unused legacy helper `TraditionalFinancialReconciliationService` / `test_b24` edge: `get_customer_outstanding()` filters `CustomerReceipt` advances unconditionally rather than `as_of_date` (`B24_REMEDIATION_ACCEPTANCE_AUDIT.md:68`).
  3. `004_paper_configuration.py:4` docstring inaccurately states `Revises: 003_sales_voucher_sequences` while `down_revision = '006_financial_year_closing_and_opening_balances'`.
- **Reproduction Evidence:** Verified via code inspection (`desktop/main_window.py`, `traditional_payment_service.py:687`, `004_paper_configuration.py:4,15`).
- **Financial / Operational Impact:** Minor hygiene / historical as-of-date accuracy on customer advance readout.
- **Root Cause:** Incremental development.
- **Recommended Narrow Fix:** Dispose DB managers cleanly on `MainWindow.closeEvent()`, apply `norm_as_of` filter on advance query in `get_customer_outstanding()`, fix docstring typo.
- **Required Regression Tests:** Existing AR + closeEvent lifecycle tests.

### `DEF-30` — Unescaped `app.js` `console` Error / Silent Mode Assumptions (`export`, `cli`, logging rotation, token ACLs)
- **Module:** Operational Tooling (`core/export_import_cli.py`, `core/logging_config.py`, `services/traditional_setup_token.py`)
- **Severity:** **Low** *(Security/Ops)*
- **Release-Blocking:** **No**
- **Description:**
  1. `core/export_import_cli.py:43,63` exports `companies` rows including `password_hash` via `SELECT *`.
  2. `core/logging_config.py:17-20` ignores `APP_LOG_LEVEL` from `.env` and uses an unbounded `FileHandler` without log rotation (`RotatingFileHandler`), which risks disk growth on long-running installs.
  3. `services/traditional_setup_token.py:69,80` applies `os.chmod(0o600)` without Windows `icacls` (unlike `traditional_recovery_token.py:80-105`).
- **Reproduction Evidence:** Direct inspection of cited files.
- **Financial / Operational Impact:** Unbounded log growth over months; minor security hygiene on CLI export / Windows setup token permissions.
- **Root Cause:** Early utilities not hardened with `RotatingFileHandler` or Windows ACL parity.
- **Recommended Narrow Fix:** Strip `password_hash` in CLI export, use `RotatingFileHandler(maxBytes=5*1024*1024, backupCount=3)` honoring `APP_LOG_LEVEL`, and apply `icacls` helper on Windows setup tokens.
- **Required Regression Tests:** Logger config test & CLI export redaction test.

### `DEF-31` — Traditional `.venv` Dual-Python Interpreter Split (`3.11.15` vs `3.14.3`)
- **Module:** Developer & Build Environment (`.venv/bin/`)
- **Severity:** **Low**
- **Release-Blocking:** **No** *(for `.venv` usage with `pytest`, **Yes** if CI/packaging uses `python -m pytest`)*
- **Description:** `.venv/bin/python` symlinks to Homebrew `Python 3.11.15`, whereas `.venv/bin/pytest` has shebang `.venv/bin/python3.14` (`Python 3.14.3`). Packages like `pyinstaller`, `requests`, `PyYAML`, and `detect-secrets` are only installed in `python3.14` and missing from `python3.11`.
- **Reproduction Evidence:** Observed `ls -la .venv/bin/python*` (`python -> python3.11`, `python3.14 -> /Library/Frameworks/...`) and `head -n 5 .venv/bin/pytest`.
- **Financial / Operational Impact:** Confusing dependency resolution and missing `pytest`/`pyinstaller` if someone runs `./.venv/bin/python -m ...`.
- **Root Cause:** Secondary Python 3.14 packages installed into `.venv` after initial 3.11 venv creation.
- **Recommended Narrow Fix:** Recreate clean single-interpreter Python 3.11 `.venv` from updated `requirements.txt`.
- **Required Regression Tests:** Run full pytest and PyInstaller build from a clean single-interpreter Python 3.11 `.venv`.

### `DEF-32` — `services/traditional_payment_service.py:95` & `B24`: Legacy PBKDF2 Non-Constant-Time `==` Fallback + `getCompanyConfig` Cross-Mode Crash
- **Module:** Auth / Bridge (`services/traditional_auth_service.py`, `desktop/web_bridge.py`)
- **Severity:** **Low**
- **Release-Blocking:** **No**
- **Description:** `traditional_auth_service.py:66` uses `==` instead of `hmac.compare_digest` on legacy PBKDF2 fallback; `web_bridge.py:649-653` (`getCompanyConfig`) indexes `self._authenticated_session["company_code"]`, crashing with `TypeError` if authenticated solely via Traditional session.
- **Reproduction Evidence:** Direct inspection of `traditional_auth_service.py:66` and `web_bridge.py:649-653`.
- **Financial / Operational Impact:** Minor timing fallback edge and cross-mode crash if Traditional session calls `getCompanyConfig`.
- **Root Cause:** Direct dict indexing without `None` check; simple string equality.
- **Recommended Narrow Fix:** Use `hmac.compare_digest` and resolve company code from either active session cleanly.
- **Required Regression Tests:** Auth unit test + bridge `getCompanyConfig` under Traditional session.

### `DEF-33` — `BackupService` ZIP Member Windows Drive-Letter Guard & Untracked Dirty Working Tree (`66 M`, `242 ??`)
- **Module:** Operations & Release Engineering (`services/backup_service.py`, Git working tree)
- **Severity:** **Low** *(Ops)* / **High Release Hygiene Gate**
- **Release-Blocking:** **Yes** *(for clean tagged release build — 66 modified files + 242 untracked files uncommitted on `main`)*
- **Description:**
  1. `backup_service.py:152-159` validates `/` and `\` and `..` in ZIP paths, omitting Windows drive prefixes (`C:file`) or post-resolve `is_relative_to()` verification.
  2. Working tree has **308 uncommitted entries** (`66` modified tracked files, `242` untracked files including new service `traditional_quotation_service.py` and migrations `010`–`018`).
- **Reproduction Evidence:** Verified `git status --short | awk ...` (`M 66`, `?? 242`) and `backup_service.py:152-159`.
- **Financial / Operational Impact:** Risk of building an untagged/unreproducible release artifact before committing verified code.
- **Root Cause:** Audit-only workflow kept changes uncommitted until final release cut.
- **Recommended Narrow Fix:** Add `PureWindowsPath(member).drive` / `resolved.is_relative_to(dest_dir)` check in `backup_service.py`, and commit clean release changes on a release branch only after remediations & gates pass.
- **Required Regression Tests:** ZIP drive-prefix traversal rejection test + clean tagged archive build.

---

## Phase 1 Incident Containment & Follow-Up Status Update (2026-12-04 — Historical Baseline Preserved Above)

- **`DEF-01` — REMEDIATED & VERIFIED (`PASS`):** `_parse_decimal_json()` (`json.loads(..., parse_float=Decimal)`) added in [desktop/web_bridge.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L60-L62) across Traditional JSON slots + `toExactDecimalStr()` in [app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L13390-L13400); Fast Billing untouched.
- **`DEF-02` — REMEDIATED & VERIFIED IN FOLLOW-UP (Pending Independent Re-Audit):** Fixed `openPrintQuotation()` target `#pur-print-preview-frame` ([app.js:23404](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L23404)), dynamic quotation browser print `<title>${docTitle}</title>`, modal close state cleanup, `PrintingService.generate_pdf_quotation()` ([services/printing_service.py:1214](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/printing_service.py#L1214)), and `BackendBridge.traditional_printQuotationPdf()` ([desktop/web_bridge.py:4978](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L4978)).
- **`DEF-03` — REMEDIATED IN FOLLOW-UP AFTER AUDIT REJECTION (Pending Independent Re-Audit):**
  - *Incident Note:* Prior to follow-up containment, instantiating `BackendBridge()` outside `pytest` at `2026-12-04 09:00:17` triggered `ensure_initialized()` directly against `data/traditional_billing.db`, auto-upgrading it from `009_merge_config_and_payments` (`bd75b7ef...`) to `018_add_quotations` (`8d4ee9f2...`) without backup or invoice-item backfill (`forensic copy`: `backups/forensic_traditional_billing_20261204_090017.db`; `backups/pristine_traditional_billing.db` intact at `bd75b7ef...`).
  - *Follow-up Fix:* Removed `ensure_initialized()` from `BackendBridge.__init__()` ([desktop/web_bridge.py:115-119](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L115-L119)); updated `TraditionalDatabaseManager` ([db/traditional_database.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_database.py)) so `ensure_initialized()` distinguishes fresh DBs (`is_fresh=True`), at-head DBs (no-op), and behind-head existing DBs (fails closed with `TraditionalMigrationRequiredError`); added `run_controlled_cutover()` requiring `confirm_upgrade=True`, verified backup integrity/SHA-256, and mandatory `scripts/backfill_sales_invoice_items.py` execution when legacy invoices exist without normalized lines; preserved `config.BASE_DIR` CWD/frozen path resolution and `app.py` fail-closed `sys.exit(1)`.
- **`DEF-04` — REMEDIATED & VERIFIED ON MACOS (`PASS` on Cocoa/Offscreen; Windows `NOT TESTED`):** Platform-guarded `_disable_native_maximize_button()` in [desktop/main_window.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/main_window.py#L141-L204); `PHASE_1_TEST_EVIDENCE.md` corrected to report native Cocoa (`10/10`) vs offscreen (`8/9`, expected `796 > 800` virtual display assertion failure in `test_launch_opens_maximized_automatically`).
- **`DEF-05` — REMEDIATED & VERIFIED (`PASS`):** Hardened `verify_password()` in [core/security.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/core/security.py#L20-L45) with fail-closed validation and `hmac.compare_digest()`; read-only DB inspection verified zero legitimate Fast Billing lockouts.
- **`DEF-12` — REMEDIATED IN FOLLOW-UP (Pending Independent Re-Audit):** Added `matchesPurchaseProduct()` (`barcodes[]`/`sku`/`alias`), `#pur-purchase-type-group`, `#pur-purchase-type` (`GST Purchase`, `Non-GST`), Traditional-only `.pur-pm-trad-only` payment options, immediate DOM refresh of `.pur-row-taxable`/`.pur-row-total`/`.pur-row-tax-rate` on `Non-GST` toggle in `calcPurchaseTotals()` ([app.js:13833](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L13833)), and full hiding/disabling of `#pur-purchase-type-group` + `#pur-purchase-type` in Fast Purchase mode ([app.js:13419](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L13419)).
- **Open Blocking Phases (`DEF-06`..`DEF-11`, `DEF-13`..`DEF-33`):** Unchanged; overall release decision remains **`NO-GO / HOLD`**.

---

## Phase 1 Final Migration Safety Remediation Delta (2026-12-04 — Pending Final Independent Re-Audit)

- **Gate B Defect 1 (Partial Invoice-Item Backfill Detection — `db/traditional_database.py`, `scripts/backfill_sales_invoice_items.py`):** **FIXED — READY FOR FINAL INDEPENDENT RE-AUDIT.** Replaced the global `existing_lines == 0` guard in `run_controlled_cutover()` with per-invoice completeness analysis across `_inspect_sales_invoice_backfill_sqlite()`, `inspect_migration_state()`, and `backfill_sales_invoice_items()`. Distinguishes empty, unbackfilled, partial, structurally mismatched, live GST/IGST-complete, malformed/incomplete-source, and pre-016 schema states; preserves `SaleInvoiceItem.id` and `sales_return_items.invoice_line_id` FKs on already-complete rows; fails closed when partial rows are return-FK-referenced; rolls back inside `session_scope()` on any quarantine/failure; verified by `tests/traditional/test_phase_1_migration_safety_final.py`.
- **Gate B Defect 2 (WAL-Aware Backup Creation & Verification — `db/traditional_database.py`):** **FIXED — READY FOR FINAL INDEPENDENT RE-AUDIT.** Replaced raw file-only comparison in `verify_backup_file()` (which skipped SHA-256 when source `-wal` was non-empty) and `create_backup=True` (`expected_source_path=None`) with online SQLite backup snapshots (`pages=-1`, standalone `PRAGMA journal_mode=DELETE`), read-only WAL visibility without spawning quiescent sidecars, bounded lock acquisition (`BEGIN DEFERRED; SELECT COUNT(*) FROM sqlite_master;`), rejection of non-self-contained WAL-dependent backups, deterministic canonical `_compute_logical_snapshot_sha256()`, and full source invariance on both success and failure.
- **Historical DB Incident Note (`DEF-03`):** Protected DBs (`data/traditional_billing.db` @ `8d4ee9f2...`, forensic copy @ `8d4ee9f2...`, pristine backup @ `bd75b7ef...`, Fast DB @ `bdd99c65...`) remain untouched pending independent audit acceptance and explicit restoration authorization.

---

## Phase 1 Closure Audit Rejection Remediation Delta (`DEF-03` / Findings 1–3 — Pending Independent Re-Audit)

- **Closure Audit Finding 1 (Live `save_sale_invoice()` Financial Contract — `scripts/backfill_sales_invoice_items.py`, `db/traditional_database.py`):** **FIXED — RESOLVED & ACCEPTED (2026-12-04).** Fixed post-discount `taxable_amount` precedence (`taxable_amount` -> `amount` -> `gross_amount - discount_amount`) and supported live pre-tax `items_json.line_total == taxable_amount` vs post-tax `SaleInvoiceItem.line_total` arithmetic while preserving strict rejection of corrupted `line_total` rows (`0.00` / `50.00`), existing UUIDs, tax splits, and return FKs.
- **Closure Audit Finding 2 (Cross-Company `Item.id` Linkage — `scripts/backfill_sales_invoice_items.py`, `db/traditional_database.py`):** **FIXED — RESOLVED & ACCEPTED (2026-12-04).** Scoped `valid_items_by_company` to `Item.company_id == inv.company_id`; cross-company references quarantine cleanly as `CROSS_COMPANY_ITEM_ID` without linking or relinking by duplicate name, while preserving same-company active/inactive items and deleted/`UNKNOWN_ITEM_ID` soft-links.
- **Closure Audit Finding 3 (Half-Cutover `018` Fail-Closed Startup — `db/traditional_database.py`):** **FIXED — RESOLVED & ACCEPTED (2026-12-04).** Hardened `ensure_initialized()` to raise `TraditionalMigrationRequiredError` when `invoices_requiring_backfill > 0` or `invoices_invalid_count > 0` even at `head_revision`, with zero automatic backfill/restore (`17/17` targeted + `55/55` Fast/config + `115/115` functional Traditional regression passes).

---

## Phase 1 Formal Closure Status Update (`ACCEPTED` — 2026-12-04)

- **Audit Reference:** [PHASE_1_FINAL_INDEPENDENT_REAUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FINAL_INDEPENDENT_REAUDIT.md) — Verdict: **`ACCEPTED`** | Closure Record: [PHASE_1_FORMAL_CLOSURE.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FORMAL_CLOSURE.md)
- **Resolved Phase 1 Scope:** `DEF-01`, `DEF-02`, `DEF-03` (including Closure Audit Findings 1, 2, and 3), `DEF-04` (macOS Cocoa/offscreen verified; Windows `NOT TESTED`), `DEF-05`, and `DEF-12` are formally closed/accepted for Phase 1. All original defect descriptions, reproduction evidence, and historical remediation records above are preserved intact.
- **Non-Critical Follow-Up Recorded (Invalid-JSON Diagnostic Telemetry Limitation):** On unbackfilled (`0`-line) invoices whose JSON lines fail validation (e.g., `CROSS_COMPANY_ITEM_ID`), `_inspect_sales_invoice_backfill_sqlite()` increments `invoices_requiring_backfill` without populating `invoices_invalid_count` (`0` until `backfill_sales_invoice_items(dry_run=True)` evaluates lines and reports `quarantined=1`). Startup (`ensure_initialized()`) and cutover still fail closed via `invoices_requiring_backfill > 0`.
- **Known Historical Baseline Hash-Lock Mismatches:** Regression tests `test_production_database_isolation_check`, `test_web_bridge_traditional_sales_ipc_print_and_prod_isolation`, `test_classification_remediation_production_dbs_untouched`, and `test_production_databases_unchanged_readonly` continue to fail (`4` failures) solely due to the pre-incident vs post-incident SHA-256 baseline mismatch (`8d4ee9f2... != bd75b7ef...`) on `data/traditional_billing.db` and are recorded as known historical baseline mismatches, not newly passing tests.
- **Open Defects, Restoration & Release Gates:** `DEF-06`–`DEF-11` and `DEF-13`–`DEF-33` remain open (`NO-GO / HOLD` for full product release). Restoring `data/traditional_billing.db` from `backups/pristine_traditional_billing.db` remains unauthorized and separate from Phase 1 acceptance. Windows runtime/packaging (`G9`, `G13`) and genuine 2 GB RAM hardware validation (`G11`) remain open release gates (`NOT TESTED`).
