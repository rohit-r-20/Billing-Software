# Phase 1 — Incident Containment & Follow-Up Remediation Test Evidence

- **Date:** 2026-12-04
- **Condition:** All tests ran after the final follow-up code edit against disposable databases (`tmp_path`). Production DBs, forensic copy, and pristine backup remained untouched throughout.

---

## 1. New Follow-Up Remediation Suite (`tests/traditional/test_phase_1_followup_remediation.py`)

- **Command:** `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/traditional/test_phase_1_followup_remediation.py -v --tb=short`
- **Result:** **`7 passed in 2.64s`** (exit code `0`)
- **Tests Verified:**
  1. `test_gate1_fresh_db_init_and_idempotency_across_cwds` — Fresh SQLite DB initializes to `018_add_quotations` from project and external CWDs, and repeat `ensure_initialized()` passes cleanly.
  2. `test_gate1_existing_009_db_not_migrated_by_bridge_or_startup` — Verifies constructing `BackendBridge()`, calling `ensure_initialized()` (`TraditionalMigrationRequiredError`), and starting `app.py` (from both project and external CWDs) leave a disposable `009_merge_config_and_payments` copy byte-identical (`SHA-256` & revision unchanged).
  3. `test_gate1_controlled_cutover_requires_backup_and_backfill_then_succeeds` — Verifies missing confirmation, missing/corrupt/SHA-mismatched/unwritable backups, and `run_backfill=False` on legacy invoice `'001'` all fail closed (`TraditionalMigrationSafetyError`, DB unchanged), and a verified-backup cutover upgrades `009 -> 018` + runs `scripts/backfill_sales_invoice_items.py` (`sales_invoice_items >= 1`, `quarantined == 0`, `integrity=ok`, `fk=0`).
  4. `test_gate2_quotation_browser_title_and_pdf_generation` — Verifies quotation HTML preview, dynamic browser print `<title>${docTitle}</title>`, `traditional_printQuotationPdf()` creating non-empty `%PDF-` in Downloads containing quotation number/company/customer/item/totals, and Purchase Voucher print state non-leakage.
  5. `test_gate3_purchase_ui_nongst_row_refresh_and_fast_hiding` — Verifies JS/DOM switching `GST -> Non-GST -> GST` immediately refreshes `.pur-row-taxable`, `.pur-row-total`, and `.pur-row-tax-rate` alongside footer totals & payload, and Fast Billing hides & disables `#pur-purchase-type-group` / `#pur-purchase-type` and `.pur-pm-trad-only` options while routing strictly to Fast `createPurchaseVoucher`.
  6. `test_gate3_multirow_gst_and_nongst_wac_gl_payable_persistence` — Verifies multi-row `GST Purchase` (`CREDIT`, payable `460.00`) and `Non-GST` (`NEFT`, `0.00` GST) persist stock inward (`+7` and `+14` units), WAC, supplier payable, and balanced GL (`DR == CR`).
  7. `test_gate5_existing_dbs_forensic_and_pristine_unchanged_readonly` — Read-only (`mode=ro&immutable=1`) SHA-256, `integrity_check`, and `foreign_key_check` check across all 4 DB/backup files.

---

## 2. JavaScript Syntax & Node Unit Suites

- **Command:** `node --check app.js && for f in tests/*.js; do node "$f" >/dev/null && echo "PASS $f"; done`
- **Result:** `app.js` syntax OK (exit code `0`); **`8/8` Node test files passed** (exit code `0`).

---

## 3. Window Controls & Native Cocoa vs Offscreen Verification (Gate 4)

1. **Duplicate Window Controls (`offscreen`):**
   - **Command:** `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/test_remove_duplicate_window_controls.py -v --tb=short`
   - **Result:** **`5 passed in 1.62s`** (included cleanly inside root gate below).
2. **Maximized Window Suite (Native macOS Cocoa):**
   - **Command:** `./.venv/bin/pytest tests/test_enforce_maximized_window.py -v --tb=short`
   - **Result:** **`10 passed in 2.99s`** (exit code `0`, including `test_macos_traffic_lights_zoom_disabled`).
3. **Maximized Window Suite (`offscreen`):**
   - **Command:** `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/test_enforce_maximized_window.py -k "not test_macos_traffic_lights_zoom_disabled" -v --tb=short`
   - **Result:** **`8 passed, 1 failed, 1 deselected in 1.30s`** (`test_launch_opens_maximized_automatically` fails `assert 796 > 800` because Qt `offscreen` virtual display is `800x600`, `QRect(2, 2, 796, 596)`; deselected test calls `objc_msgSend` on offscreen `winId()`).
4. **Windows Runtime:** **`NOT TESTED`** (macOS `arm64` host only).

---

## 4. Root Desktop, Security, Fast Billing & Staging Suites (`offscreen`)

- **Command:** `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/test_purchase_module_complete.py tests/test_database_abstraction_and_connection.py tests/test_database_migrations.py tests/test_audit_ui_rectifications.py tests/test_sales_invoice_rebuild.py tests/test_sales_purchase_print.py tests/test_backup_restore.py tests/test_pdf_generation_authentication.py tests/test_separate_traditional_and_fast_billing.py tests/test_authentication_and_navigation.py tests/test_phase4_security_and_authorization.py tests/test_stage1_session_and_connection.py tests/test_remove_duplicate_window_controls.py tests/fast_billing/ tests/staging/ -q --tb=short`
- **Result:** **`127 passed, 1 failed, 6 errors in 12.28s`**
- **Breakdown:** All **`127`** non-staging/functional assertions (root desktop, Fast Billing, print, backup, security, migrations, window controls) passed; the **`1`** failure (`tests/staging/test_staging_lifecycle_and_smoke.py::test_production_database_remains_completely_untouched`) and **`6`** setup errors (`tests/staging/test_operator_validation.py::verify_production_integrity_session`) assert pre-incident `data/traditional_billing.db` hash `bd75b7ef...`, whereas post-incident `data/traditional_billing.db` sits untouched at `8d4ee9f2...` per Gate 0 preservation rules.

---

## 5. Full Traditional Billing Suite (`tests/traditional/`)

- **Command:** `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/traditional/ -q --tb=short`
- **Result:** **`771 passed, 25 failed in 222.68s`** (`796` collected: `779` baseline + `10` Phase 1 + `7` Follow-up)
- **Exact Failure Breakdown:**
  - **21** assertions checking pre-incident `data/traditional_billing.db` hash/revision `bd75b7ef...` / `009_merge_config_and_payments` (`test_b24_*` x4, `test_phase_1_remediation` x1, `test_phase_2f2b2` x1, `test_phase_2f2c4_8_*` x6, `test_phase_2f2c5_*` x5, `test_traditional_ar_remediation_mvp` x1, `test_traditional_purchase_mvp` x1, `test_traditional_quotations_mvp` x1, `test_traditional_sales_mvp` x1).
  - **4** pre-existing historical `DEF-27` legacy pre-Purchase/pre-010/013 stub failures (`test_traditional_dashboard.py::test_real_purchase_transactions_produce_correct_totals`, `test_traditional_e2e_integration_qa.py::test_purchase_module_contract_and_forward_compatibility`, `test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference`, `test_traditional_web_bridge_payments.py::test_web_bridge_supplier_payment_lifecycle`).
  - **0** functional failures anywhere else (all `771` functional tests passed cleanly).

---

## 6. Post-Work Read-Only DB, Forensic Copy & Pristine Backup Verification

Checked via `sqlite3` `mode=ro&immutable=1` after all edits and test runs:

| File | Size (bytes) | SHA-256 | `integrity_check` | `foreign_key_check` | Revision | State vs Gate 0 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `data/traditional_billing.db` | `1110016` | `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` | `[('ok',)]` | `0` | `018_add_quotations` | **Unchanged from post-incident Gate 0** |
| `backups/forensic_traditional_billing_20261204_090017.db` | `1110016` | `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` | `[('ok',)]` | `0` | `018_add_quotations` | **Exact forensic match, untouched** |
| `backups/pristine_traditional_billing.db` | `602112` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `[('ok',)]` | `0` | `009_merge_config_and_payments` | **Untouched** |
| `data/anti_matrix_billing.db` | `5066752` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `[('ok',)]` | `0` | `alembic_version=[]` | **Untouched** |
