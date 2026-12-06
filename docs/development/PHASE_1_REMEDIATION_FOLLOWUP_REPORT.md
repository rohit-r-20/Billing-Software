# Phase 1 — Critical Migration Incident Containment & Follow-Up Remediation Report

- **Date:** 2026-12-04
- **Baseline:** Branch `main`, HEAD `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`
- **Status:** **`READY FOR INDEPENDENT RE-AUDIT`** (Do NOT start Phase 2; awaits independent re-audit & explicit user decision on restoring `data/traditional_billing.db` from `backups/pristine_traditional_billing.db`)
- **Overall Release Readiness:** **`NO-GO / HOLD`**

---

## Gate 0 — Incident Containment & Evidence Preservation

1. **Incident Root Cause (`2026-12-04 09:00:17`):**
   - During the read-only Phase 1 independent audit, instantiating `BackendBridge()` in standalone Python (outside `pytest` / `tests/conftest.py` isolation) invoked `BackendBridge.__init__() -> traditional_db_manager.ensure_initialized() -> command.upgrade(..., "head")` directly against `data/traditional_billing.db`.
   - `data/traditional_billing.db` was automatically migrated from `009_merge_config_and_payments` (`602112` bytes, SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3`) to `018_add_quotations` (`1110016` bytes, SHA-256 `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae`) without a pre-migration backup or `scripts/backfill_sales_invoice_items.py`.
2. **Pre-Edit Containment & Forensic Preservation:**
   - Confirmed zero open handles in `data/` via `lsof +D data/` and inspected active processes via `ps aux`.
   - Recorded pre-remediation DB hashes/integrity/revisions via read-only URI (`mode=ro&immutable=1`).
   - Created verified forensic copy at [backups/forensic_traditional_billing_20261204_090017.db](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/backups/forensic_traditional_billing_20261204_090017.db) (`1110016` bytes, SHA-256 `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae`, exact match).
   - Preserved `data/traditional_billing.db` (post-incident `8d4ee9f2...`), `backups/pristine_traditional_billing.db` (`bd75b7ef...`, `009_merge_config_and_payments`), and `data/anti_matrix_billing.db` (`bdd99c65...`) completely untouched throughout remediation and testing.

---

## Gate 1 — `DEF-03` Migration Safety & `BackendBridge` Containment

- **Files Changed:**
  - [desktop/web_bridge.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L115-L119): Removed `traditional_db_manager.ensure_initialized()` and its silent `try/except: logger.error(...)` wrapper from `BackendBridge.__init__()`. Constructing `BackendBridge()` can no longer trigger Alembic migrations or silently swallow migration errors.
  - [db/traditional_database.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_database.py#L22-L34): Added `TraditionalMigrationRequiredError` (fail-closed startup guard for existing behind-head databases) and `TraditionalMigrationSafetyError` (fail-closed cutover prerequisite guard).
  - [db/traditional_database.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_database.py#L265-L580):
    - Added `get_sqlite_file_path()`, `_build_alembic_config()` (resolving `traditional_alembic.ini`, `script_location`, `version_locations`, and `prepend_sys_path` from `config.BASE_DIR`), `get_head_revision()`, `verify_backup_file()`, and read-only `inspect_migration_state()` (distinguishing fresh/empty DBs vs existing at-head DBs vs existing behind-head DBs without creating or writing DB files).
    - Updated `ensure_initialized()` to: (a) initialize only fresh/empty SQLite databases (`is_fresh=True`), (b) pass with zero DDL writes when already at head, and (c) **fail closed with `TraditionalMigrationRequiredError`** on any existing behind-head database without mutating a single byte.
    - Added explicit `run_controlled_cutover(backup_path, confirm_upgrade=..., create_backup=..., run_backfill=...)` enforcing: explicit `confirm_upgrade=True`, verified non-empty backup passing `PRAGMA integrity_check`, `PRAGMA foreign_key_check`, and SHA-256 verification (or verified online SQLite backup creation), CWD-independent Alembic upgrade, mandatory `scripts/backfill_sales_invoice_items.py` execution when historical `sales_invoices` lack `sales_invoice_items`, post-cutover integrity/FK checks, and documented rollback recovery instructions.
  - [app.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.py#L89-L111): Preserved fail-closed startup (`logger.critical`, stderr fatal message, `QMessageBox.critical` outside `offscreen`, `sys.exit(1)`) against updated `ensure_initialized()`. Fast Billing `DatabaseManager` remains completely isolated.

---

## Gate 2 — `DEF-02` Quotation Browser Print Title & PDF Generation

- **Files Changed:**
  - [services/printing_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/printing_service.py#L1214-L1470): Added `PrintingService.generate_pdf_quotation()` (ReportLab A4/A5 generator using `xml.sax.saxutils.escape`, rendering quotation number, date, valid-until, status, company details, customer details, line items, discounts, CGST/SGST/IGST, round-off, grand total, and Indian Rupees amount in words — zero shared state with Purchase Voucher).
  - [desktop/web_bridge.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L4978-L5068): Added `@pyqtSlot(str, str, int, str, result=str) def traditional_printQuotationPdf(...)` authenticated via `self._require_traditional_session()`, loading Traditional Quotation + Company data, saving `Quotation_<number>.pdf` with collision avoidance to Downloads, verifying non-empty PDF output, and avoiding desktop viewer launch when `QT_QPA_PLATFORM == "offscreen"`.
  - [app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js):
    - Added `currentPrintQuotationId` & `currentPrintDocumentTitle` ([app.js:13377-13379](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L13377-L13379)).
    - `openPrintQuotation()` (`L23404`) clears `currentPrintVoucherId = null`, sets `currentPrintQuotationId = quotationId`, and updates modal title + `currentPrintDocumentTitle` (`Quotation <number>`).
    - `openPrintPurchaseVoucher()` (`L14504`) clears `currentPrintQuotationId = null` and restores Purchase title; modal close (`L16908`) clears both IDs.
    - `#btn-pur-print-browser` (`L16918`) sets dynamic `<title>${docTitle}</title>` instead of hardcoded `"Purchase Voucher Print"`.
    - `#btn-pur-print-pdf` (`L16944`) branches `currentPrintQuotationId` -> `traditional_printQuotationPdf` without touching `currentPrintVoucherId` or `printPurchaseVoucher`, leaving Purchase and Sales printing intact.

---

## Gate 3 — `DEF-12` Purchase UI Non-GST Row Refresh & Fast Purchase Isolation

- **Files Changed:**
  - [index.html](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/index.html#L2413-L2419): Tagged Purchase Type container with `id="pur-purchase-type-group"`.
  - [app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js):
    - `syncPurchaseEntryModeOptions()` (`L13419`): In Fast Billing mode, hides `#pur-purchase-type-group`, disables & resets `#pur-purchase-type` to `"GST Purchase"`, and hides/disables `.pur-pm-trad-only` (`UPI`, `CARD`, `NEFT`, `RTGS`, `CHEQUE`) payment options.
    - `calcPurchaseTotals()` (`L13833`): Computes `isNonGstPurchase` only in Traditional mode and immediately updates per-row DOM elements in `#pur-items-tbody` (`.pur-row-taxable`, `.pur-row-total`, and disables/sets `.pur-row-tax-rate` to `"0"` while preserving underlying `it.tax_rate` so repeated `GST <-> Non-GST` toggles restore item tax rates cleanly).
    - `postPurchaseVoucher()` (`L14084`) & `openModifyPurchaseVoucher()` (`L14296`): Enforce Traditional-only `Non-GST` gating and sync mode controls cleanly, never routing Fast Purchase through Traditional Purchase services.

---

## Gate 4 — Test Evidence Accuracy Correction

- Updated [PHASE_1_TEST_EVIDENCE.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_TEST_EVIDENCE.md#L28-L37) to accurately distinguish:
  - Native macOS Cocoa (`tests/test_enforce_maximized_window.py`): `10 passed in 2.99s`.
  - Headless `offscreen` (`tests/test_remove_duplicate_window_controls.py`): `5 passed in 1.62s`; (`tests/test_enforce_maximized_window.py -k "not test_macos_traffic_lights_zoom_disabled"`): `8 passed, 1 failed, 1 deselected in 1.30s` (`test_launch_opens_maximized_automatically` fails `796 > 800` on Qt's `800x600` virtual display).
  - Windows runtime: explicitly marked `NOT TESTED`.

---

## Gate 5 — Documented Controlled Cutover & Recovery Sequence (For User-Approved Execution Only)

> **Not executed on production DBs during Phase 1 follow-up.**

1. Close all application and database processes; verify `lsof +D data/` is empty.
2. **If restoring `data/traditional_billing.db` back to pre-incident `009` baseline first:** With user approval, replace `data/traditional_billing.db` from `backups/pristine_traditional_billing.db` (`bd75b7ef...`, removing stale `-wal`/`-shm` sidecars) and verify SHA-256.
3. **When performing an approved upgrade (`009 -> 018`):** Invoke `TraditionalDatabaseManager.run_controlled_cutover(backup_path=..., confirm_upgrade=True, create_backup=True, run_backfill=True)` (which verifies the pre-migration backup, runs `009 -> 018` via `config.BASE_DIR`, executes `scripts/backfill_sales_invoice_items.py` on legacy invoices such as `'001'`, and validates `PRAGMA integrity_check` & `PRAGMA foreign_key_check`).
4. **Recovery if cutover fails:** Stop processes, restore verified `backup_path` to `data/traditional_billing.db`, remove `-wal`/`-shm` sidecars, and confirm SHA-256 matches `backup["sha256"]`.

---

## Remaining Limitations & Untested Platforms

- Windows OS runtime (`win32` QPA, Win32 `ctypes` window hooks, `BackupService` `WinError 32` `DEF-10`, printing): **`NOT TESTED`**.
- Real 2 GB total system RAM hardware validation: **`NOT TESTED`** (`DEF-23` / `DEF-24`).
- Open Phases 2–7 defects (`DEF-06`–`DEF-11`, `DEF-13`–`DEF-33`) remain unaddressed; **do not start Phase 2 without explicit approval after independent re-audit**.
