# Phase 1 Critical Defect Remediation Report

- **Date:** 2026-12-03
- **Scope:** Phase 1 Critical Runtime, Financial-Input, Security & Traditional Purchase Defects (`DEF-01`, `DEF-02`, `DEF-03`, `DEF-04`, `DEF-05`, `DEF-12`)
- **Status:** Phase 1 Complete (Pending Independent Audit)
- **Overall Release Readiness:** **NOT RELEASE READY (`NO-GO / HOLD`)** — Phases 2–7 remain open.

---

## Executive Summary

Phase 1 resolves the six immediate critical blockers identified in [BILLING_COMPREHENSIVE_BASELINE_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_COMPREHENSIVE_BASELINE_AUDIT.md) and [BILLING_DEFECT_REGISTER.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_DEFECT_REGISTER.md) without weakening existing tests, modifying production databases, breaking Fast Billing isolation, or altering accepted Phase 2F/2C-5 accounting/AR semantics:

1. **DEF-01 (Decimal Financial Input Contract):** Eliminated IEEE-754 binary `float` parsing in Traditional IPC JSON boundaries and UI item/charge serialization while keeping `parse_decimal()` strict against Python `float` values.
2. **DEF-02 (Quotation Print Preview):** Fixed `openPrintQuotation()` in [app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js) so quotation HTML renders into the active preview iframe (`#pur-print-preview-frame`).
3. **DEF-03 (External-CWD Migration Failure & Silent Startup):** Resolved `traditional_alembic.ini` and migration script paths from `config.BASE_DIR` instead of `os.getcwd()` and made [app.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.py) fail closed on Traditional migration errors.
4. **DEF-05 (Authentication Bypass / Empty Hash Fallbacks):** Hardened `verify_password()` in [core/security.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/core/security.py) to reject empty/corrupt/plaintext/unsupported hashes and use `hmac.compare_digest()`.
5. **DEF-12 (Traditional Purchase Barcode Lookup, Non-GST Header & Payment Modes):** Enabled `barcodes[]`/`sku`/`alias` product matching, `Non-GST` purchase mode, and Traditional-supported `UPI`/`CARD`/`NEFT`/`RTGS`/`CHEQUE` payment modes while preserving Fast Billing (`CASH`/`BANK`/`CREDIT`) isolation.
6. **DEF-04 (Headless Offscreen Qt Crash on Native Window Handles):** Guarded `_disable_native_maximize_button()` in [desktop/main_window.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/main_window.py) by active QPA `platformName()` (`cocoa`, `windows`, `direct2d`).

---

## Defect-by-Defect Technical Summary

### 1A. `DEF-01` — Decimal IPC & Frontend Numeric Serialization

- **Original Evidence & Root Cause:**
  - Frontend JavaScript constructed numeric JSON values (e.g., `qty`, `rate`, `discount_percent`, `gst_percent`, `freight_charges`), causing `json.loads()` in [desktop/web_bridge.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py) to materialize Python `float` instances. Strict `parse_decimal()` then rejected payloads with `TypeError` on decimal values such as `42.50` or `999.99`.
- **Changes Made:**
  - [desktop/web_bridge.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L9): Imported `Decimal`.
  - [desktop/web_bridge.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L59-L61): Added `_parse_decimal_json(raw)` using `json.loads(raw, parse_float=Decimal)`.
  - Replaced raw `json.loads` across Traditional JSON endpoints (`traditional_saveProduct`, `traditional_saveCustomer`, `traditional_saveSaleInvoice`, `traditional_createCustomerReceipt`, `traditional_createSupplierPayment`, `traditional_setCustomerCreditProfile`, `traditional_recordCollectionActivity`, `traditional_createPromiseToPay`, `traditional_createPurchaseVoucher`, `traditional_saveSupplier`, `traditional_saveQuotation`, `traditional_convertQuotationToSaleInvoice`) and added `default=str` serialization on `traditional_saveProduct`, `traditional_saveCustomer`, and `traditional_saveSaleInvoice` responses.
  - [app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L13389-L13426): Added `toExactDecimalStr()` helper and serialized decimal item/charge fields cleanly across Traditional Sales ([app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L7990-L8013)), Purchase ([app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L14053-L14102)), and Quotation ([app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L23339-L23349)).
- **Regression Coverage:** `test_1a_decimal_ipc_sales_purchase_quotation` in [tests/traditional/test_phase_1_remediation.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_1_remediation.py) (`42.50`, `0.10`, `999.99`, `123456.78`).

### 1B. `DEF-02` — Quotation Print Preview Iframe Mismatch

- **Original Evidence & Root Cause:**
  - `openPrintQuotation()` targeted a non-existent preview frame ID instead of `#pur-print-preview-frame` defined in [index.html](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/index.html), failing to load quotation HTML for preview/printing.
- **Changes Made:**
  - [app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L23365-L23375): Updated `openPrintQuotation()` to render into `#pur-print-preview-frame`, reset `currentPrintVoucherId = null`, and update `#print-purchase-voucher-title`.
- **Regression Coverage:** `test_1b_open_print_quotation_targets_valid_preview_frame` in [tests/traditional/test_phase_1_remediation.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_1_remediation.py).

### 1C. `DEF-03` — CWD-Dependent Traditional Alembic Migration Path & Silent Failure

- **Original Evidence & Root Cause:**
  - `run_traditional_migrations()` resolved `traditional_alembic.ini` relative to `os.getcwd()`, causing failures when launched outside the repository directory (e.g., `/tmp` or packaged app bundles). In [app.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.py), exceptions were caught and logged without halting startup.
- **Changes Made:**
  - [db/traditional_database.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_database.py#L265-L279): Resolved `(config.BASE_DIR / "traditional_alembic.ini").resolve()` and explicitly configured `script_location`, `version_locations`, and `prepend_sys_path` from `config.BASE_DIR`.
  - [app.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.py#L89-L111): Changed Traditional migration failure handling to fail closed (`logger.critical`, `QMessageBox.critical` when not `offscreen`, and `sys.exit(1)`).
- **Regression Coverage:** `test_1c_migrations_resolve_from_external_cwd` and `test_1c_startup_fails_closed_on_migration_error` in [tests/traditional/test_phase_1_remediation.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_1_remediation.py).

### 1D. `DEF-05` — Fail-Closed Password Verification

- **Original Evidence & Root Cause:**
  - `verify_password()` in [core/security.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/core/security.py) accepted legacy/empty hashes and plaintext fallbacks and did not strictly validate PBKDF2 hash structure.
- **Changes Made:**
  - [core/security.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/core/security.py#L1-L42): Rewrote `verify_password()` using `hmac.compare_digest()` and failing closed (`return False`) on `None`/empty `stored_hash`, empty `provided_password`, plaintext strings without `"$"`, malformed part counts, non-hex/short salts (`< 8` bytes), non-32-byte digests, and unsupported hash formats (e.g., `$2b$`).
- **Regression Coverage:** `test_1d_verify_password_fail_closed` in [tests/traditional/test_phase_1_remediation.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_1_remediation.py) plus `CompanyService` auth checks on a disposable DB.

### 1E. `DEF-12` — Traditional Purchase Lookup, Non-GST Mode & Payment Modes

- **Original Evidence & Root Cause:**
  - Purchase product lookup omitted Traditional `barcodes[]` arrays and `sku`/`alias` fields; Purchase UI lacked `Non-GST` selection and Traditional payment modes (`UPI`, `CARD`, `NEFT`, `RTGS`, `CHEQUE`) supported by backend purchase/accounting workflows.
- **Changes Made:**
  - [index.html](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/index.html#L2413-L2429): Added `#pur-purchase-type` (`GST Purchase`, `Non-GST`) and Traditional-only `#pur-payment-mode` options (`UPI`, `CARD`, `NEFT`, `RTGS`, `CHEQUE` tagged with `class="pur-pm-trad-only"`).
  - [app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L13389-L13426): Added `matchesPurchaseProduct` (`barcodes[]`, `sku`, `alias`) and `syncPurchaseEntryModeOptions` so Traditional payment options and `Non-GST` mode are enabled only in Traditional mode, preserving Fast Purchase (`CASH`, `BANK`, `CREDIT`) isolation and zeroing taxes cleanly in `Non-GST` mode ([app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L14053-L14102)).
- **Regression Coverage:** `test_1e_purchase_ui_fast_isolation_and_traditional_modes` and `test_1e_traditional_nongst_card_purchase_persists` in [tests/traditional/test_phase_1_remediation.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_1_remediation.py).

### 1F. `DEF-04` — Offscreen Qt Platform Guard on Native Window Controls

- **Original Evidence & Root Cause:**
  - `_disable_native_maximize_button()` in [desktop/main_window.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/main_window.py) invoked Cocoa/Win32 `ctypes` calls unconditionally on `self.winId()`, crashing with SIGSEGV under `QT_QPA_PLATFORM=offscreen`.
- **Changes Made:**
  - [desktop/main_window.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/main_window.py#L141-L203): Checked `QApplication.instance().platformName().lower()`, running macOS Cocoa `libobjc` zoom disablement only when platform is `"cocoa"`, Win32 calls only on `("windows", "direct2d")`, and returning early on `"offscreen"`.
- **Regression Coverage:** `test_1f_main_window_offscreen_safe` in [tests/traditional/test_phase_1_remediation.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_1_remediation.py), `tests/test_remove_duplicate_window_controls.py` (`5 passed` under `offscreen`), and `tests/test_enforce_maximized_window.py` (`10 passed` under native `cocoa`).

---

## Remaining Open Risks (Phases 2–7)

Phase 1 fixes do **not** establish overall release readiness. Key remaining risks documented in [BILLING_DEFECT_REGISTER.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_DEFECT_REGISTER.md) and [BILLING_REMEDIATION_PLAN.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_REMEDIATION_PLAN.md) include:
- Security/RBAC gaps in Fast Billing IPC (`DEF-11`, `DEF-14`).
- Traditional Creditor parity & supplier AP reconciliation gaps (`DEF-09`).
- Traditional Modify / Sales Return routing & UI workflow gaps (`DEF-08`, pre-existing 4 historical failures in `tests/traditional/`).
- Performance & 2 GB RAM optimization (`DEF-23`, N+1 queries).
- Packaging specs and platform packaging verification (`DEF-07`) and real Windows + 2 GB RAM hardware validation.
