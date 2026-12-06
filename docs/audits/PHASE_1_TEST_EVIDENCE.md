# Phase 1 Test & Verification Evidence

- **Date:** 2026-12-03
- **Condition:** All runs executed after the final Phase 1 edit, using disposable databases only.

---

## 1. Targeted Phase 1, Sales/Purchase/Quotation, Security & Fast Billing Regression Gate

- **Command:**
  `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/traditional/test_phase_1_remediation.py tests/traditional/test_traditional_sales_mvp.py tests/traditional/test_traditional_purchase_mvp.py tests/traditional/test_traditional_quotations_mvp.py tests/traditional/test_traditional_performance_mvp.py tests/traditional/test_phase_2f2c4_receipt_accounting_integration.py tests/test_authentication_and_navigation.py tests/test_phase4_security_and_authorization.py tests/test_stage1_session_and_connection.py tests/fast_billing/ tests/staging/ -q --tb=short`
- **Result:** `101 passed in 25.09s` (exit code `0`)
- **Notes:** Includes all 10 new tests in [tests/traditional/test_phase_1_remediation.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_1_remediation.py) (`10 passed in 3.29s` standalone).

---

## 2. JavaScript Syntax & Node Unit Suites

- **Commands:**
  - `node --check app.js`
  - `for f in tests/*.js; do node "$f" >/dev/null && echo "PASS $f"; done`
- **Result:** `app.js` syntax OK (exit code `0`); all `8/8` JS suites passed (`49/49` assertions).

---

## 3. Window Controls & Offscreen vs Native Cocoa Qt Verification (`DEF-04`)

1. **Duplicate Window Controls (Offscreen):**
   - **Command:** `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/test_remove_duplicate_window_controls.py -v --tb=short`
   - **Result:** `5 passed in 1.62s` (exit code `0`; previously segfaulted).
2. **Maximized Window & Native macOS Zoom Button (Native macOS Cocoa):**
   - **Command:** `./.venv/bin/pytest tests/test_enforce_maximized_window.py -v --tb=short`
   - **Result:** `10 passed in 3.01s` (exit code `0`, including `test_macos_traffic_lights_zoom_disabled`).
3. **Maximized Window Suite (Headless `offscreen`):**
   - **Command:** `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/test_enforce_maximized_window.py -k "not test_macos_traffic_lights_zoom_disabled" -v --tb=short`
   - **Result:** `8 passed, 1 failed, 1 deselected in 1.28s` (`MainWindow` platform guard prevents any `SIGSEGV`; `test_launch_opens_maximized_automatically` fails `assert 796 > 800` because Qt `offscreen` defaults to an `800x600` virtual display, returning `QRect(2, 2, 796, 596)`; deselected `test_macos_traffic_lights_zoom_disabled` directly calls `objc_msgSend` on an offscreen `winId()`). Per test safeguards (`Never weaken or delete tests`), [tests/test_enforce_maximized_window.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/test_enforce_maximized_window.py) remains unmodified and is verified in native macOS Cocoa mode (`10/10` pass).
4. **Windows Runtime:** `NOT TESTED` on Windows hardware.

---

## 4. Full Traditional Suite (`tests/traditional/`)

- **Command:** `./.venv/bin/pytest tests/traditional/ -q --tb=short`
- **Result:** `785 passed, 4 failed in 217.04s` (`789` collected; `+10` new Phase 1 tests passing over the `775 passed, 4 failed` baseline).
- **Exact 4 Pre-Existing Failures (Unrelated to Phase 1, Historical Pre-Purchase/Pre-010/013 Contract Tests):**
  1. `test_traditional_dashboard.py::test_real_purchase_transactions_produce_correct_totals`
  2. `test_traditional_e2e_integration_qa.py::test_purchase_module_contract_and_forward_compatibility`
  3. `test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference`
  4. `test_traditional_web_bridge_payments.py::test_web_bridge_supplier_payment_lifecycle`

---

## 5. Root Desktop, Migration, Print & Backup Regression Suites

- **Command:**
  `QT_QPA_PLATFORM=offscreen ./.venv/bin/pytest tests/test_purchase_module_complete.py tests/test_database_abstraction_and_connection.py tests/test_database_migrations.py tests/test_audit_ui_rectifications.py tests/test_sales_invoice_rebuild.py tests/test_sales_purchase_print.py tests/test_backup_restore.py tests/test_pdf_generation_authentication.py tests/test_separate_traditional_and_fast_billing.py -q --tb=short`
- **Result:** `79 passed in 5.09s` (exit code `0`).

---

## 6. Production Database Read-Only Integrity & SHA-256 Verification

Checked via read-only immutable SQLite URI (`mode=ro&immutable=1`) after all edits and test runs:

| Database File | Size (bytes) | SHA-256 | `PRAGMA integrity_check` | `PRAGMA foreign_key_check` | Alembic Version |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `data/anti_matrix_billing.db` | `5066752` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `[('ok',)]` | `0` | `{'alembic_version': []}` |
| `data/traditional_billing.db` | `602112` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `[('ok',)]` | `0` | `{'traditional_alembic_version': [('009_merge_config_and_payments',)]}` |
| `backups/pristine_traditional_billing.db` | `602112` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `[('ok',)]` | `0` | `{'traditional_alembic_version': [('009_merge_config_and_payments',)]}` |
