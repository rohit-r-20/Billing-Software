# PHASE 2F.1 — REGRESSION VERIFICATION REPORT

**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** 2F.1 — Configuration, IPC, Field Mapping & Security Hardening  
**Date:** 2026-11-25  
**Closure Gate Verification Run:** 2026-11-25 (confirmed after session resumption)

---

## 1. JavaScript Syntax Check

- Command: `node --check app.js`
- Result: **Exited 0 (0 syntax errors)** *(verified live — closure gate run)*

---

## 2. Targeted Milestone 2F.1 & Related Regression Suites

- Command:
  `./.venv/bin/pytest -v tests/test_p2f1_ipc_purchase_reports_security_backup.py tests/test_backup_restore.py tests/test_p218_backup_integrity_repair.py tests/test_p2d2_configuration_navigation.py tests/test_p2d4_reports_dashboard.py tests/test_phase4_security_and_authorization.py tests/test_paper_configuration.py tests/test_bill_layout_configuration.py tests/test_gst_tax_configuration.py tests/test_inventory_configuration.py`
- Result: **126 passed, 0 failed, 77959 warnings (`DeprecationWarning`) in 32.39s** *(re-verified live — closure gate run)*
- New suite `tests/test_p2f1_ipc_purchase_reports_security_backup.py` coverage (12 tests):
  - `test_a1_no_live_backendBridge_or_fake_local_saves_in_app_js` (PASSED)
  - `test_a2_default_config_json_paths_use_data_dir` (PASSED)
  - `test_a3_all_four_config_modules_use_async_backend_and_persist` (PASSED — PyQt5 QWebChannel async roundtrip for Bill Layout, Voucher Numbering, GST & Tax, and Inventory)
  - `test_a4_missing_bridge_reports_error_instead_of_fake_local_save` (PASSED)
  - `test_b1_supplier_ledger_no_double_subtraction_and_tenant_isolation` (PASSED)
  - `test_b2_purchase_modify_preserves_credit_amount_paid_and_ui_fields` (PASSED)
  - `test_b3_purchase_register_and_supplier_ledger_ui_rendering` (PASSED)
  - `test_c1_date_normalization_across_reporting_accounting_and_purchase` (PASSED)
  - `test_c2_outstanding_reports_unwrap_without_empty_id_bug` (PASSED)
  - `test_d1_unauthenticated_blocked_across_all_config_and_backup_slots` (PASSED)
  - `test_d2_cashier_blocked_and_cross_tenant_blocked` (PASSED)
  - `test_e1_multi_asset_backup_preflight_restore_tamper_and_rollback` (PASSED)

---

## 3. Full Pytest Regression Gate

- Command: `./.venv/bin/pytest -q`
- Result: **869 passed, 15 skipped, 0 failed, 504374 warnings in 168.99s (0:02:48)** *(re-verified live — closure gate run, Exit 0)*
- Baseline comparison: Phase 2E.2 completed at **857 passed, 15 skipped**; Milestone 2F.1 adds 12 new passing tests with **0 regressions**.

---

## 4. Standalone Validation Scripts (All 5 Ignored by `pytest.ini`)

Executed individually after the final edit with `PYTHONPATH=. ./.venv/bin/python3 <script>`:

| Script | Result | Exit Code |
| --- | --- | --- |
| `tests/test_p210_isolation_audit.py` | PASSED | `0` |
| `tests/test_p215_desktop_startup_validation.py` | PASSED | `0` |
| `tests/test_p216_local_billing_workflow_validation.py` | PASSED | `0` |
| `tests/test_p29_gui_smoke.py` | PASSED | `0` |
| `tests/test_p29a_stock_ledger_ui.py` | PASSED | `0` |

*(All 5 re-verified live — closure gate run. Full section-by-section output confirmed: `ALL_PHASE_2_9_WORKFLOWS_COMPLETED_SUCCESSFULLY!`, `ALL PHASE 2.16 BUSINESS WORKFLOW VALIDATIONS COMPLETED SUCCESSFULLY!`, `TARGETED_STOCK_LEDGER_TEST_PASSED_COMPLETELY!`, `ALL_PHASE_2_15_RUNTIME_VALIDATION_CHECKS_PASSED_COMPLETELY!`, `ALL_DISPOSABLE_CONFIGURATION_TESTS_PASSED_SUCCESSFULLY!`)*

---

## 5. Production Database Integrity Verification

Verified via `shasum -a 256` after full pytest run and all 5 standalone scripts:

| Database File | Approved Baseline SHA-256 | Current Post-2F.1 SHA-256 | Match |
| --- | --- | --- | --- |
| `data/anti_matrix_billing.db` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | **EXACT MATCH** |
| `data/traditional_billing.db` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | **EXACT MATCH** |

*(SHA-256 hashes re-verified live via `shasum -a 256` — closure gate run. Zero mutations.)*

No Phase 2E.2 rounding logic was altered during Milestone 2F.1, and all Phase 2E.2 rounding tests (`tests/test_p2e2_financial_rounding_standardization.py`) passed within the full suite. Milestone 2F.1 is ready for review; Phase 2F.2 has not been started.

---

## 6. Closure Gate Summary (2026-11-25)

All verification checks were re-executed live after session resumption. No discrepancies found between prior-session results and closure-gate results.

| Check | Closure Gate Result |
| --- | --- |
| `node --check app.js` | Exit 0 — 0 JS syntax errors |
| Targeted 126-test suite | 126 passed, 0 failed in 32.39s |
| Full regression `pytest -q` | 869 passed, 15 skipped, 0 failed in 168.99s |
| All 5 standalone scripts | Exit 0 each |
| `anti_matrix_billing.db` SHA-256 | `bdd99c65...` EXACT MATCH |
| `traditional_billing.db` SHA-256 | `bd75b7ef...` EXACT MATCH |
| Phase 2F.2 commenced | **NO — Awaiting review approval** |
