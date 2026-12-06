# ALPHA BILLING V2 — CONFIGURATION COMPLETION REGISTER

**Document:** Workstream 4 Deliverable (Product Ownership & Completion Initiative)  
**Audit Mode:** Strictly Read-Only Code & Test Inspection  
**Baseline HEAD Commit:** `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`  
**Audit Date:** 2026-11-25  

---

## 1. Executive Architectural Overview

Three cross-cutting root causes affect Configuration modules across Alpha Billing V2:
1. **Broken QWebChannel IPC in 4 of 5 `view-configuration` Panes (`app.js`):**
   - `desktop/main_window.py` registers `BackendBridge` as `"backend"` (`window.backend`), while `window.backendBridge` is **never defined**.
   - `desktop/qwebchannel.js` (`unwrapMethods`) dispatches bridge methods asynchronously via trailing callbacks and returns `undefined` synchronously.
   - Consequently:
     - `BillLayoutConfigModule` checks only `window.backendBridge` -> completely non-functional in desktop runtime.
     - `VoucherNumberingConfigModule`, `GstTaxConfigModule`, and `InventoryConfigModule` invoke bridge slots synchronously without callbacks -> always receive `undefined`, hydrate hardcoded defaults, and fall back to `"saved locally"`.
     - Only `PaperConfigModule` (`app.js:19417-19805`) calls `window.backend` with callbacks properly.
2. **Dual Storage & Relative Path Bugs:**
   - Traditional Billing persists configs in SQL tables (`paper_configurations`, `bill_layout_configurations`, `voucher_numbering_configurations`, `gst_tax_configurations`, `inventory_configurations`).
   - Fast Billing persists Phase 1–6 configs to JSON files (`data/fast_*.json`), while `company_configs` in SQLite holds legacy operational toggles (`allow_negative_stock`, `vch_*`, `default_tax`, `auto_round`).
   - `gst_tax_config_service.py:118` and `inventory_config_service.py:78` use relative `Path("data/fast_*.json")` instead of `config.DATA_DIR`.
3. **Weak Auth/Role Enforcement & Non-Applied Settings:** Several configuration & backup bridge endpoints have zero auth/role guards, and many persisted settings (GST mode/rounding, inventory valuation/batch/warehouse defaults, hardware printer commands) are never read at runtime.

---

## 2. Classification Matrix (All 12 Configuration Areas)

| # | Configuration Area | Status | Persistence (UI -> DB) | Reload on Restart | Runtime Enforcement | Priority |
| :-: | :--- | :--- | :---: | :---: | :---: | :---: |
| 1 | Company Configuration | `PARTIALLY COMPLETE` | Partial (Create DB; Edit `localStorage`) | Create Yes; Edit No | Company context Yes; `default_tax`/`auto_round` ignored | **P0** |
| 2 | GST Configuration | `BROKEN` | Broken in UI (sync IPC bug) | Broken in UI (DB works in Python) | **Not enforced** by Billing / Purchase / Traditional Sales | **P0** |
| 3 | Voucher Numbering | `BROKEN` | Broken in UI (sync IPC bug) | Broken in UI | Traditional Sales Yes; Purchase save bypasses completely; Fast hardcodes FY/Branch | **P0** |
| 4 | Financial Year | `PARTIALLY COMPLETE` | Backend SQLite/PG only (no UI) | Yes (DB `fin_year` & periods) | Traditional journals enforce period lock; Fast hardcodes `"2026-2027"` | **P1** |
| 5 | Invoice & Paper Config | `PARTIALLY COMPLETE` | Paper Yes; Bill Layout Broken (`backendBridge`) | Paper Yes; Layout No | Consumed by `VoucherPrintService` (legacy `printInvoice` bypasses) | **P0** |
| 6 | Printer Settings | `PARTIALLY COMPLETE` | Yes (inside Paper Config) | Yes (`openPrintScreen` doesn't preselect) | Generates PDF/text + audit log only (no raw OS hardware spool) | **P1** |
| 7 | Barcode Configuration | `PARTIALLY COMPLETE` | Barcodes Yes (`item_barcodes`); global settings Missing | Barcodes Yes | Lookup/uniqueness/checksums Yes (`AB` Fast vs `AM` Traditional) | **P2** |
| 8 | User & Role Configuration | `MISSING` | Placeholder UI; fake in-memory pwd change | Traditional backend Yes; no Fast CRUD bridge | Auth works; UI user admin completely missing | **P0** |
| 9 | Permissions / Authorization | `PARTIALLY COMPLETE` | Traditional backend roles Yes; `user_permissions` dead | Yes | UI `RouteGuard` lacks role check; Paper/BillLayout/Backup slots unguarded | **P0** |
| 10 | Branch & Warehouse Defaults | `PARTIALLY COMPLETE` | Single `BR01` lock; no Branch/Godown UI | Yes (`BR01` & `godowns`) | `inventory_config` default warehouse ignored; Traditional forbids negative stock | **P1** |
| 11 | Backup & Restore | `BROKEN` | Fast SQLite DB only | N/A | Traditional DB (`traditional_billing.db`) & Fast JSON configs omitted; Cashier allowed | **P0** |
| 12 | Application Settings | `PARTIALLY COMPLETE` | `.env` + Qt `localStorage` | Yes | Backend DB resolution strict; UI status banner hardcodes `"SQLite Active"` | **P1** |

---

## 3. Detailed Register by Area

### 3.1 Company Configuration (`PARTIALLY COMPLETE` — **P0**)
- **Current Implementation:** Company creation (`createCompany` / `traditional_initialSetup`) persists cleanly. Company edit (`modal-edit-company`) writes only to `localStorage` (`BusinessContext.updateCompanyDetails`); `modal-configuration` writes voucher/tax settings to `localStorage` (while persisting category discounts via `setCustomerCategoryDiscounts`).
- **Source Files & Functions:** `index.html:5524-5615, 5699`, `app.js:416-451, 3329-3399, 11163, 16969, 17067`, `js/business_context.js:244`, `js/navigation.js:771`, `desktop/web_bridge.py:294, 471-493, 2539-2603, 2679-2705, 2969-2980`, `services/company_service.py`, `services/traditional_company_service.py`.
- **DB Tables & Dependencies:** Fast DB `companies`, `company_configs`; Traditional DB `companies`.
- **Existing Tests:** `tests/traditional/test_traditional_company_service.py`, `tests/traditional/test_traditional_setup_token.py`, `tests/traditional/test_traditional_recovery.py`, `tests/test_phase4_security_and_authorization.py`.
- **Missing Functionality & Defects:**
  1. `modal-edit-company` (`app.js:16969`) edits vanish on restart across machines/clears because backend `traditional_updateCompany` is never invoked and Fast DB has no `updateCompany` bridge slot.
  2. `companies` lacks `address`, `phone`, `email`, `website` columns expected by `#edit-comp-address` and `BillLayoutConfigService.get_company_details` (`577`).
  3. `createCompany` (`web_bridge.py:471`) lacks auth check; `saveCompanyConfig` lacks role check; `company_configs.default_tax`/`auto_round`/`receipt_width` are ignored by `BillingService`.
- **Business Decisions Required:** Lock down Fast Billing company creation (Admin/setup token vs open multi-company)? Extend `companies` schema for company address/contact/logo?
- **Acceptance Criteria:** Editing company details updates DB (`traditional_updateCompany` / `updateCompany`), survives restart, and reflects immediately on headers and printed invoices.

### 3.2 GST Configuration (`BROKEN` — **P0**)
- **Current Implementation:** `GstTaxConfigModule` (`app.js:21310-21565`) paired with `GstTaxConfigService` (`services/gst_tax_config_service.py`) and `TaxService`.
- **DB Tables & Dependencies:** Traditional `gst_tax_configurations` (`traditional_migrations/versions/007_gst_tax_configuration.py`); Fast `Path("data/fast_gst_tax_configurations.json")`.
- **Existing Tests:** `tests/test_gst_tax_configuration.py`.
- **Missing Functionality & Defects:**
  1. All UI bridge calls use synchronous invocation without callbacks -> return `undefined` -> UI always shows hardcoded defaults and `"saved locally"` without DB write. References undefined `currentCompany`.
  2. Runtime services (`billing_service.py`, `traditional_product_service.py`, `purchase_service.py`, `catalogue_service.py`) never read `gst_tax_config_service` (`default_tax_mode`, `tax_rounding_rule`, registration type, HSN rules).
  3. Relative `Path("data/fast_gst_tax_configurations.json")` ignores `config.DATA_DIR`.
- **Business Decisions Required:** Confirm tax-inclusive/exclusive precedence between item master, GST config default, and transaction screen; confirm Composition / Unregistered bill rules.
- **Acceptance Criteria:** `GstTaxConfigModule` persists and reloads cleanly across restarts in both modes, stores Fast JSON under `config.DATA_DIR`, and billing/purchase transactions obey saved GST mode and rounding rule.

### 3.3 Voucher Numbering (`BROKEN` — **P0**)
- **Current Implementation:** `VoucherNumberingConfigModule` (`app.js:20960-21180`) + `VoucherNumberingService` (`services/voucher_numbering_service.py`) backing `sales_invoice`, `sales_return`, `purchase_invoice`, `purchase_return`.
- **DB Tables & Dependencies:** Traditional `voucher_numbering_configurations`, `voucher_sequences`; Fast `voucher_sequences`, `config.DATA_DIR / "fast_voucher_numbering_configurations.json"`.
- **Existing Tests:** `tests/test_voucher_numbering_configuration.py`, `tests/traditional/test_traditional_voucher_numbering.py`.
- **Missing Functionality & Defects:**
  1. UI bridge calls omit QWebChannel callbacks -> returns `undefined` -> never persists from UI.
  2. `_allocate_purchase_voucher_number` (`purchase_service.py:214-293`) ignores `voucher_numbering_service` and always writes `PUR-xxxxxx` (mismatching preview `get_next_purchase_voucher_number`!).
  3. Fast Billing (`billing_service.py:94, 324, 1267`) and `purchase_service.py:199, 1914` hardcode `financial_year="2026-2027"` and `branch_code="BR01"`.
  4. Customer Receipts & Supplier Payments use separate numbering outside `VoucherNumberingService`.
- **Business Decisions Required:** Include Receipts & Payments in unified Voucher Numbering Config? Confirm restart-reset behavior per Financial Year.
- **Acceptance Criteria:** UI loads/saves/previews custom formats cleanly; both Purchase and Sales preview and final allocated voucher numbers match 1:1 with dynamic FY and branch code.

### 3.4 Financial Year (`PARTIALLY COMPLETE` — **P1**)
- **Current Implementation:** Backend `TraditionalAccountingService` supports accounting periods, FY closing (`close_financial_year`), reopening, and carry-forward (`carry_forward_to_next_financial_year`); sidebar item `sub-admin-change-fin-year` is a placeholder.
- **DB Tables & Dependencies:** Traditional `accounting_periods`, `financial_year_closings`, `companies.fin_year`.
- **Existing Tests:** `tests/traditional/test_traditional_closing_and_opening.py`.
- **Missing Functionality & Defects:** Zero bridge slots or UI screens exist to switch active FY, lock/unlock accounting periods, or trigger year-end close; Fast Billing hardcodes `"2026-2027"`.
- **Business Decisions Required:** Specify user workflow for Change Financial Year, closed-period lock exceptions, and Fast Billing FY handling.
- **Acceptance Criteria:** Admin can manage periods, perform year-end closing/opening carry-forward, and switch FY via UI without hardcoding `"2026-2027"`.

### 3.5 Invoice & Paper Configuration (`PARTIALLY COMPLETE` — **P0**)
- **Current Implementation:** `PaperConfigModule` works end-to-end with `PaperConfigService`; `BillLayoutConfigModule` is wired in code to non-existent `window.backendBridge`; `VoucherPrintService` & `BillLayoutConfigService` render A4/A5/Thermal outputs.
- **DB Tables & Dependencies:** Traditional `paper_configurations`, `bill_layout_configurations`; Fast `config.DATA_DIR / "fast_*.json"`.
- **Existing Tests:** `tests/test_paper_configuration.py`, `tests/test_bill_layout_configuration.py`, `tests/test_invoice_alignment_and_print_layout.py`, `tests/test_p2d2_configuration_navigation.py`.
- **Missing Functionality & Defects:**
  1. `BillLayoutConfigModule` (`app.js:20147` et al.) fails completely in desktop Qt runtime due to `window.backendBridge`.
  2. Paper & BillLayout bridge slots (`desktop/web_bridge.py:1875-2124`) have zero authentication/role checks and fall back to `Company.first()` unauthenticated.
  3. `js/navigation.js` `sub-print-settings` references non-existent `modal-thermal-preview`; `app.js:16902` toggles `.active` instead of `.show` on `#modal-receipt-preview`; legacy `printInvoice` bypasses Phase 1/2 configs.
- **Acceptance Criteria:** `BillLayoutConfigModule` uses `window.backend` + callbacks cleanly; all Paper/Layout bridge slots enforce authentication & Admin/Manager write authorization.

### 3.6 Printer Settings (`PARTIALLY COMPLETE` — **P1**)
- **Current Implementation:** OS printer enumeration (`getAvailablePrintersWithCapabilities`), per-paper-type default printer, `auto_cut`, `print_density`, and `print_scaling` persist inside Paper Config.
- **Missing Functionality & Defects:** `print_voucher` / `generate_test_print` only generate PDF files or text strings + audit logs (`QPrinter`/raw CUPS/Windows/USB ESC-POS driver spooling is unimplemented); `#pos-printer-select` doesn't pre-select saved `default_printer`; printer bridge slots unauthenticated; dummy fallback printer names injected when `QPrinterInfo` is empty.
- **Business Decisions Required:** Confirm whether physical direct raw ESC/POS & `QPrinter` spooling is needed for V2 or PDF/Qt print dialog suffices.
- **Acceptance Criteria:** Selected default printer pre-populates `#pos-printer-select`, and test/invoice print dispatches cleanly to the configured target.

### 3.7 Barcode Configuration (`PARTIALLY COMPLETE` — **P2**)
- **Current Implementation:** Item barcode generation (`AB` Fast sequential vs `AM` Traditional random 10-char reservation), EAN/UPC/Code128 validation, SVG & label HTML generation (`BarcodeService`).
- **Missing Functionality & Defects:** No global barcode settings pane (prefix, default format, default thermal label dimensions); `sub-print-barcode` is a placeholder.
- **Business Decisions Required:** Decide whether to unify `AB`/`AM` prefixes and persist global barcode/label defaults.
- **Acceptance Criteria:** Global barcode preferences (if in scope) persist per company and apply automatically to generation & label printing.

### 3.8 User & Role Configuration (`MISSING` — **P0**)
- **Current Implementation:** Traditional backend (`TraditionalUserService`, `TraditionalAuthService`) implements bcrypt users, 4 system roles, Store Manager barrier, Last Admin protection, and session revocation, with 7 unused `traditional_*User*` bridge slots. Fast DB has `users`/`roles`/`user_permissions` with no CRUD bridge slots. Frontend `sub-admin-users` is a placeholder (`modal-feature-placeholder`), and `menuChangePassword` (`app.js:11177`) mutates JS memory only!
- **Existing Tests:** `tests/traditional/test_traditional_auth.py`, `tests/test_phase4_security_and_authorization.py`.
- **Missing Functionality & Defects:** Complete absence of User Management UI, self-service persistent password change, and Fast DB user/role bridge slots; `core/security.py:24-25` legacy PBKDF2 quirk (`empty hash` accepts `a`/`admin`/`""` & plaintext fallback).
- **Business Decisions Required:** Unify RBAC across Traditional and Fast modes; decide strict bcrypt migration policy for legacy empty/plaintext password hashes.
- **Acceptance Criteria:** Admin can create/edit/deactivate users, reset passwords, and assign roles in UI with full DB persistence; current user password change updates DB hash and invalidates stale sessions.

### 3.9 Permissions / Authorization (`PARTIALLY COMPLETE` — **P0**)
- **Current Implementation:** Backend decorators/helpers (`_require_authenticated`, `_require_traditional_session`, `_require_authorized_role`) protect core accounting/payment/some config endpoints; UI `RouteGuard` (`app.js:840-848`) checks login state only.
- **Missing Functionality & Defects:** UI `RouteGuard` has zero role enforcement; Paper, BillLayout, Printer, Backup/Restore, `createCompany`, and `saveCompanyConfig` lack proper role/auth checks; inconsistent role lists across config vs user/company endpoints; cross-mode session bridging mutates `_authenticated_session`; Fast `user_permissions` table unused.
- **Business Decisions Required:** Define authoritative permission matrix per role (`Administrator`, `Store Manager`, `Manager`, `Accountant`, `Cashier`).
- **Acceptance Criteria:** Both UI `RouteGuard` and all `BackendBridge` write/sensitive-read slots enforce the unified role matrix fail-closed with zero unauthenticated `Company.first()` fallbacks.

### 3.10 Branch & Warehouse (Godown) Defaults (`PARTIALLY COMPLETE` — **P1**)
- **Current Implementation:** Login locks active session to single branch `BR01` (`traditional_models.py` enforces `CHECK(code='BR01')`); Fast DB seeds default `MAIN` godown; `inventory_config_service` persists `allow_negative_stock` (enforced in Fast DB) and `default_material_centre`.
- **Missing Functionality & Defects:** Zero Branch/Godown CRUD UI; `app.js` passes static `"GODOWN-MAIN"` string; `inventory_config` default warehouse ignored; Traditional `StockBalance` has `CHECK(current_qty_scaled >= 0)` contradicting `allow_negative_stock=True` config; `app.js:21857` DOM ID typo `cfg-inv-low-stock-alert_enabled`; relative JSON path in `inventory_config_service.py:78`.
- **Business Decisions Required:** Confirm single-branch (`BR01`) vs multi-branch scope; resolve Traditional `allow_negative_stock` vs DB constraint; decide whether Godown CRUD is needed for V2.
- **Acceptance Criteria:** Active `godowns` & `inventory_config` settings load cleanly via async callbacks, store JSON under `config.DATA_DIR`, and enforce aligned negative-stock/default-godown rules.

### 3.11 Backup & Restore (`BROKEN` — **P0**)
- **Current Implementation:** `BackupService` snapshots, integrity-checks (`PRAGMA integrity_check` + `foreign_key_check`), and restores Fast DB `anti_matrix_billing.db` (`desktop/web_bridge.py:2367-2392`).
- **Existing Tests:** `tests/test_backup_restore.py`, `tests/test_p218_backup_integrity_repair.py`, `tests/test_database_migrations.py`.
- **Missing Functionality & Defects:**
  1. `traditional_billing.db` and `data/fast_*.json` config files are **never backed up or restored** — severe data loss risk for Traditional mode!
  2. Any logged-in `Cashier` can execute `performBackup`/`restoreBackup` (no Admin role guard).
  3. No PostgreSQL backup mechanism (`pg_dump` or explicit block).
  4. `app.js:16897` (`btn-nav-backup`) toggles `.active` instead of calling `openBackupModal()`.
- **Business Decisions Required:** Confirm ZIP bundle backup (Fast DB + Traditional DB + fast JSON configs) vs separate snapshots and PostgreSQL backup workflow.
- **Acceptance Criteria:** Admin-only Backup creates a verified snapshot covering both Fast & Traditional SQLite DBs plus JSON configs; Restore verifies integrity of all components before atomic swap.

### 3.12 Application Settings (`PARTIALLY COMPLETE` — **P1**)
- **Current Implementation:** `core/configuration.py` enforces environment isolation (SQLite default in development, explicit `DATABASE_URL` required for PostgreSQL/Supabase); `ZoomController` and POS table font size persist cleanly in `localStorage`.
- **Existing Tests:** `tests/test_postgresql_and_supabase_config.py`, `tests/test_global_zoom_controller.py`, `tests/test_enforce_maximized_window.py`, `tests/test_p211_database_safety.py`.
- **Missing Functionality & Defects:** `#login-db-status` (`index.html:328`) and `#mode-db-status` (`index.html:419`) hardcode `"● SQLite Active"` instead of querying live backend environment/dialect; `js/header.js:10-14` uses hardcoded dummy notifications; no Application Settings UI screen; live `.env` in working tree contains remote credential URL.
- **Business Decisions Required:** Confirm runtime diagnostics / environment screen scope and `DATA_DIR` configurability.
- **Acceptance Criteria:** UI status indicators reflect actual backend database engine & environment cleanly via `getRuntimeEnvironmentInfo`, and `.env` hygiene is maintained.
