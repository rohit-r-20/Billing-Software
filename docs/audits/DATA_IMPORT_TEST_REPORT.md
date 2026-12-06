# Anti-Matrix Billing V2 — Data Import & Migration Centre Test & Verification Report

**Date:** `2026-12-04`  
**Module:** Data Import & Migration Centre (`services/data_import_parsers.py`, `services/data_import_engine.py`, `desktop/web_bridge.py`, `js/migration_centre.js`, `js/navigation.js`, `index.html`, `app.js`, `styles.css`)  
**Scope Executed:** Sub-Milestones A through H on strictly isolated disposable SQLite databases (`tmp_path`) + static syntax checks + protected DB verification.

---

## 1. Summary of Test Results (Post-Final-Edit)

1. **Migration Centre + Core & Phase 1 Safety Regression Run (`node --check` + `pytest`, 47 tests total):**
   - Command:
     ```bash
     node --check js/migration_centre.js && node --check app.js && node --check js/navigation.js && \
     .venv/bin/python -m pytest \
       tests/test_data_import_migration_centre.py \
       tests/test_migration_service.py \
       tests/fast_billing/test_fast_billing_e2e_integration_qa.py \
       tests/test_separate_traditional_and_fast_billing.py \
       tests/traditional/test_phase_1_rejection_remediation.py \
       tests/traditional/test_phase_1_migration_safety_final.py -v
     ```
   - Outcome: **47 passed, 0 failed** in `5.85s` (`exit 0`).
   - Breakdown:
     - `tests/test_data_import_migration_centre.py`: **10 passed** (parsers/security, `Decimal` & tax-inclusive transforms, validation & cut-off guards, full Traditional Dry Run + Execute + Reconciliation, Fast Billing POS isolation & GL block, midpoint snapshot rollback & cleanup, `BackendBridge` RBAC & cross-company tenant isolation, multi-line invoices/purchases + Sales/Purchase Returns + Allocated Receipts + single-branch `BR01` constraint + CSV formula sanitization, closing-balance guard, protected DB hash check).
     - `tests/test_migration_service.py`: **1 passed** (legacy localStorage JSON migration preserved).
     - `tests/fast_billing/test_fast_billing_e2e_integration_qa.py`: **7 passed**.
     - `tests/test_separate_traditional_and_fast_billing.py`: **12 passed**.
     - `tests/traditional/test_phase_1_rejection_remediation.py`: **4 passed**.
     - `tests/traditional/test_phase_1_migration_safety_final.py`: **13 passed**.

2. **UI Navigation & Login Isolation Regression Run (Step 1 verification after UI edits; no UI edits occurred afterward):**
   - Command: `.venv/bin/python -m pytest tests/test_alpha_billing_ui.py tests/test_login_first_and_dashboard_isolation.py -v`
   - Outcome: **20 passed, 3 failed** in `2.71s`.
   - Passed checks confirming zero regressions: `test_administration_navigation_structure`, `test_index_html_alpha_shell_structure`, `test_fresh_startup_html_isolation`, `test_live_desktop_startup_zero_javascript_errors_and_zero_invalid_signals`, plus 16 additional UI/auth checks.
   - Pre-existing repository failures (unrelated to Migration Centre, pre-dating this task):
     - `test_transaction_navigation_exactly_thirteen_entries` (pre-existing 14th `"Quotation / Estimate"` entry in `js/navigation.js`)
     - `test_startup_app_js_routes_to_login` (pre-existing quotation initializer appended below `showScreen("view-login");` at EOF of `app.js`)
     - `test_dashboard_initializes_after_authentication` (pre-existing `DashboardManager.clockInterval` state)

3. **Protected Database Verification (`file:...?mode=ro&immutable=1` Read-Only):**
   - `data/traditional_billing.db`: SHA-256 `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` (`sha_match=True`, `integrity_check=ok`, `fk_violations=0`).
   - `backups/forensic_traditional_billing_20261204_090017.db`: SHA-256 `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` (`sha_match=True`, `integrity_check=ok`, `fk_violations=0`).
   - `backups/pristine_traditional_billing.db`: SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (`sha_match=True`, `integrity_check=ok`, `fk_violations=0`).
   - `data/anti_matrix_billing.db`: SHA-256 `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (`sha_match=True`, `integrity_check=ok`, `fk_violations=0`).

---

## 2. Explicit Scope Boundaries & Honest Limitations

- **Live BUSY / Tally / TallyPrime Export Samples:** No anonymised `.xml`, `.xlsx`, or `.csv` BUSY or TallyPrime export files are bundled in the repository. While CSV, `.xlsx`, generic XML, and Tally `<ENVELOPE>/<TALLYMESSAGE>` XML structures are verified, full vendor-specific schema certification requires anonymised sample exports from live BUSY/Tally installations.
- **Legacy Binary Formats:** `.xls` (pre-OOXML), macro `.xlsm`, Tally `.900`/`.TSF`, and BUSY `.bds`/`.mdb`/`.accdb` files fail closed with explicit user guidance to export `.xlsx`, `.csv`, or `.xml`.
- **Single-Branch Schema (`chk_branches_single_branch_br01`):** Traditional Billing enforces a single branch (`BR01`); multi-branch rows in source imports are safely consolidated/archived into `unsupported_records` (`SINGLE_BRANCH_BR01_CONSTRAINT`) rather than violating DB constraints.
- **Fast Billing POS Boundary:** Opening ledger balances, Chart of Accounts, Sales/Purchase vouchers, Returns, Receipts/Payments, and Journals targeting Fast Billing POS are explicitly archived as `UNSUPPORTED_IN_FAST_BILLING` while preserving Fast Billing customer, supplier, product catalogue, and opening stock isolation.
