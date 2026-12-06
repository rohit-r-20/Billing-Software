# Anti-Matrix Billing V2 — Data Import & Migration Centre Architecture & Implementation Plan

**Date:** `2026-12-04`  
**Git Baseline:** `main` @ `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` (preserving all existing uncommitted changes)  
**Scope:** End-to-end **DATA IMPORT & MIGRATION CENTRE** integrated into Anti-Matrix Billing V2 across UI, IPC, transformation/validation/reconciliation engine, and destination-isolated persistence.

---

## 1. Repository & Sample Export Audit Findings

1. **Missing BUSY & Tally/TallyPrime Live Sample Exports:**
   - A full scan of the repository found **zero** `.xlsx`, `.xls`, `.csv`, `.xml`, BUSY, or Tally/TallyPrime sample export files.
   - **Exact Sample Files Required From the Project Owner Before Live BUSY/Tally Certification:**
     1. **Tally / TallyPrime (`>= Tally.ERP 9 / TallyPrime 2.x–4.x`):**
        - Anonymised XML Master Export (`Gateway of Tally -> Display -> List of Accounts -> Alt+E Export -> XML`, covering Groups, Ledgers with Opening Balances, Stock Groups/Categories/Units/Items with HSN & GST & Opening Stock, Godowns).
        - Anonymised XML DayBook / Voucher Export (`Alt+E Export -> XML`, covering Sales, Purchase, Receipt, Payment, Journal, Contra, Debit Note, Credit Note).
        - Optional Excel/CSV Tally reports (Stock Summary, Ledger Balances, Outstanding Receivables/Payables) if used instead of XML.
     2. **BUSY (`BUSY 18 / 21`):**
        - Anonymised Excel (`.xlsx`) or CSV export of Account Master, Item Master, Opening Stock/Balances, Purchase Register, Sales Register, Payment/Receipt Registers, and Journal Registers, **including exact BUSY export header row layout and version number**.
   - **Strict Engineering Rule:** Per project guardrails, we **do not invent BUSY/Tally export schemas** and **do not claim live BUSY/Tally production certification** until anonymised sample files are provided and tested. The BUSY & Tally adapters implement transparent header/tag structure matching plus explicit `UNVERIFIED_SOURCE_STRUCTURE` fail-closed diagnostics when an unverified schema is uploaded.

2. **Installed Python Parser Libraries vs Hardened Zero-Dependency Design:**
   - Available in `.venv` (`3.11.15` & `3.14.3`): `csv`, `xml.etree.ElementTree`, `zipfile`, `sqlite3`, `json`, `decimal`.
   - Absent from `.venv`: `openpyxl`, `xlrd`, `pandas`, `defusedxml`, `lxml`.
   - **Architectural Solution:** Implement hardened pure-stdlib parsers inside `services/data_import_parsers.py`:
     - **CSV (`.csv`):** UTF-8-BOM/dialect sniffing, max-file & max-row guards.
     - **Excel (`.xlsx`):** Pure `zipfile` + hardened XML reader (`xl/workbook.xml`, `xl/_rels/workbook.xml.rels`, `xl/sharedStrings.xml`, `xl/styles.xml`, `xl/worksheets/sheet*.xml`) with ZIP-bomb size caps; explicit rejection of legacy binary `.xls` (`Save as .xlsx or .csv`).
     - **XML (`.xml`):** Hardened parser rejecting `<!DOCTYPE`, `<!ENTITY`, `SYSTEM`, and `PUBLIC` declarations (XXE/Billion-Laughs prevention), bounded element depth/size.

3. **Existing Navigation & Legacy Constraints Preserved:**
   - `tests/test_alpha_billing_ui.py:74–95` enforces `len(labels) == 11` in `administration` with exact entry label `"Data Export Import"`. Therefore `#sub-admin-data-export-import` keeps the label `"Data Export Import"` and navigates to `#view-data-migration-centre` (**DATA IMPORT & MIGRATION CENTRE**), with a button inside the dashboard opening the legacy JSON modal (`#modal-data-migration`).
   - `tests/test_login_first_and_dashboard_isolation.py:54` asserts `app.js` ends with `showScreen("view-login");`. Therefore all frontend controller code lives cleanly in `js/migration_centre.js`.

---

## 2. Engine Isolation & Storage Architecture

### Strict Dual-Destination Isolation

| Destination | DB Manager | Supported Categories | Prohibited Data (Blocked Fail-Closed) |
|---|---|---|---|
| **Traditional Billing** | `TraditionalDatabaseManager` (`data/traditional_billing.db` or disposable clone for Dry Run) | `company_config`, `branches_godowns`, `tax_config`, `chart_of_accounts`, `customers`, `suppliers`, `products`, `opening_balances`, `opening_stock`, `purchase_vouchers`, `sales_invoices`, `returns`, `receipts_payments`, `journals`, `quotations` | Never queries or writes to `DatabaseManager` / `anti_matrix_billing.db`. |
| **Fast Billing POS** | `DatabaseManager` (`data/anti_matrix_billing.db` or disposable clone for Dry Run) | `pos_config`, `customers`, `suppliers`, `products`, `opening_stock` | Explicitly blocks `chart_of_accounts`, `opening_balances`, `journals`, Traditional `receipts_payments`, `quotations`, GL vouchers. |

### Migration Staging, Persistence & Schema Safety
- **Zero Uncontrolled Schema Changes:** Traditional Alembic head (`018_add_quotations`) and Fast DB schema remain untouched.
- **Controlled Workspace Storage:** Uploaded temp files, parsed metadata, saved field-mapping templates, dry-run reports, and exportable error/reconciliation reports are stored inside `config.DATA_DIR / "migration_centre" / <engine> / <company_id>/` with safe filename sanitization, size bounds, and retention cleanup. Executed Traditional migrations also record immutable `AuditLog` entries (`MIGRATION_BATCH_EXECUTED`, `OPENING_JOURNAL_POSTED`, etc.).

---

## 3. Exact Files & Services to Create / Modify

1. **New Backend Modules:**
   - `services/data_import_parsers.py` — Hardened CSV, OOXML `.xlsx`, hardened `.xml`, plus BUSY/Tally adapter analyzers & file-security guards.
   - `services/data_import_engine.py` — 12-step Migration Centre orchestrator: batch creation, multi-file registration, column analysis, field mapping & templates, `Decimal`/date/tax transformation, validation, preview, isolated temporary-DB Dry Run, owner confirmation token/gate, dependency-ordered atomic execution (`idempotency_key` = `MIG:{batch_id}:{category}:{source_id}`), and full quantitative reconciliation + error/unsupported reports.
2. **Existing File Extensions:**
   - `desktop/web_bridge.py` — Lazy property + RBAC-guarded (`Administrator`, `Store Manager`, `Manager`) `@pyqtSlot` IPC endpoints for the Data Import & Migration Centre (`migration_*` slots).
   - `index.html` — Dedicated `#view-data-migration-centre` dashboard covering Overview KPIs, Source/Destination selection, 12-step interactive wizard (`1` Create -> `2` Upload -> `3` Analyze -> `4` Mapping -> `5` Transform/Validation -> `6` Preview/Dry-Run -> `7` Owner Confirmation -> `8` Execute -> `9` Reconciliation & Export), and previous migration history.
   - `js/navigation.js` — Route `#sub-admin-data-export-import` to `view-data-migration-centre`.
   - `js/migration_centre.js` — Self-contained frontend controller wired to `QWebChannel` `window.backend.migration_*` (and added to `index.html` `<script>` tags + `app.js` screen titles).
   - `app.js` — Register `view-data-migration-centre` screen title/breadcrumb/tab metadata cleanly (keeping final `showScreen("view-login");` line intact).
   - `styles.css` — Clean scoped styles for `#view-data-migration-centre` cards, step pills, mapping table, and reconciliation grid.
3. **Documentation & Tests:**
   - `DATA_IMPORT_MIGRATION_ARCHITECTURE.md` (this file), `DATA_IMPORT_SUPPORTED_FORMATS.md`, `DATA_IMPORT_FIELD_MAPPING.md`, `DATA_IMPORT_TEST_REPORT.md`, and `MVP_PROGRESS.md` append-only log.
   - `tests/test_data_import_migration_centre.py` — Comprehensive disposable-DB & synthetic-fixture suite testing parsers, mappings, transformations, validations, cut-off rules, dry-run zero-mutation, rollback, idempotent retries, cross-company/branch/engine isolation, RBAC, and reconciliation.

---

## 4. Sub-Milestone Execution Plan (A–H)

| Sub-Milestone | Scope | Verification Gate |
|---|---|---|
| **A. Dashboard & Navigation** | `#view-data-migration-centre` HTML, CSS, `js/migration_centre.js`, `js/navigation.js`, `app.js` screen registry, `web_bridge.py` RBAC skeleton | `node --check`, `test_alpha_billing_ui.py`, `test_login_first_and_dashboard_isolation.py` |
| **B. File Readers & Adapters** | `services/data_import_parsers.py` (CSV, `.xlsx` OOXML, hardened XML, BUSY/Tally structured adapter checks, security bounds) | Parser unit tests + malformed/XXE/ZIP-bomb tests |
| **C. Mapping & Transformation** | `services/data_import_engine.py` auto-mapper, manual override, template CRUD, `Decimal`/date/unit/GST/group conversions | Transformation & template unit tests |
| **D. Validation & Preview** | Separate blocking errors vs warnings, duplicates, GSTIN/HSN, reference checks, record-level fix/revalidate | Validation & preview unit tests |
| **E. Dry-Run Migration** | Isolated temporary SQLite clone (`shutil.copy2` or blank initialized disposable DB) executing full import without touching live DB | Zero live DB mutation & Dry-Run invariant assertions |
| **F. Controlled Import Execution** | Explicit owner confirmation gate, dependency order `1..17`, idempotency keys, atomic rollback, Traditional/Fast engine separation | Duplicate/retry/interrupted-batch/cross-tenant/cross-engine isolation tests |
| **G. Reconciliation & Audit Reports** | Source-vs-destination count/balance/stock/tax/AR/AP/GL reconciliation, unsupported record archive, exportable JSON/CSV error report | End-to-end migration + exact reconciliation parity tests |
| **H. Security & Regression Gate** | File size/type/XML/CSV-formula guards, HTML escaping check, RBAC enforcement, full relevant regression + protected DB hash verification | All new + existing regression suites & unchanged protected DB SHA-256 |
