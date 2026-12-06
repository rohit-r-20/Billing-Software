# Phase 1 — Rejection Remediation Test & Verification Evidence

**Date:** 2026-12-04  
**Status:** `READY FOR FINAL INDEPENDENT RE-AUDIT`

---

## 1. Protected Database Verification (Before & After Work — Read-Only)

Verified via `file:...?mode=ro&immutable=1` + raw SHA-256:

| Database File | Size (Bytes) | Pre-Work SHA-256 | Post-Test SHA-256 | Integrity / FK |
|---|---:|---|---|---|
| `data/traditional_billing.db` | `1,110,016` | `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` | `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` | `ok` / `0` |
| `backups/forensic_traditional_billing_20261204_090017.db` | `1,110,016` | `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` | `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` | `ok` / `0` |
| `backups/pristine_traditional_billing.db` | `602,112` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `ok` / `0` |
| `data/anti_matrix_billing.db` | `5,066,752` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `ok` / `0` |

---

## 2. Test Execution Summary (Post-Final-Edit, Strictly Disposable `tmp_path` DBs)

| Command | Exit Code | Passed | Failed | Skipped | Error | Classification & Notes |
|---|---:|---:|---:|---:|---:|---|
| `.venv/bin/pytest tests/traditional/test_phase_1_rejection_remediation.py tests/traditional/test_phase_1_migration_safety_final.py -v` | `0` | `17` | `0` | `0` | `0` | **All new Findings 1–3 tests (`4/4`) + Gate B safety matrix (`13/13`) passed** (3.32s). |
| `.venv/bin/pytest tests/fast_billing/test_fast_billing_e2e_integration_qa.py tests/test_separate_traditional_and_fast_billing.py -v` | `0` | `19` | `0` | `0` | `0` | **Fast Billing & physical/service isolation passed** (0.46s). |
| `.venv/bin/pytest tests/traditional/test_phase_2f2b2_migrations.py tests/traditional/test_phase_1_followup_remediation.py tests/test_database_migrations.py tests/test_backup_restore.py -v` | `1` | `19` | `1` | `0` | `0` | **1 Pre-incident DB hash-lock failure:** `test_production_database_isolation_check` (`8d4ee9f2... != bd75b7ef...`). All 17-fixture backfill, Gate 1/2/3/5 follow-up, migration & backup/restore tests passed (3.53s). |
| `.venv/bin/pytest tests/test_bill_layout_configuration.py tests/test_gst_tax_configuration.py -v` | `0` | `36` | `0` | `0` | `0` | **All config suites exercising `ensure_initialized()` passed** (0.34s). |
| `.venv/bin/pytest tests/traditional/test_traditional_sales_mvp.py tests/traditional/test_traditional_performance_mvp.py tests/traditional/test_phase_2f2c1_sales_line_persistence.py tests/traditional/test_phase_2f2c3_sales_gl_integration.py tests/traditional/test_phase_2f2c4_5_ar_ageing.py tests/traditional/test_phase_2f2c4_6_ar_controls.py tests/traditional/test_b24_account_classification_consistency.py tests/traditional/test_b24_payment_account_validation.py -v` | `1` | `115` | `3` | `0` | `0` | **3 Pre-incident DB hash-lock failures:** `test_web_bridge_traditional_sales_ipc_print_and_prod_isolation`, `test_classification_remediation_production_dbs_untouched`, `test_production_databases_unchanged_readonly` (`8d4ee9f2... != bd75b7ef...`). All 115 functional Sales/GL/AR/B24/Performance tests passed (37.38s). |

---

## 3. Finding-by-Finding Evidence Covered

- **Finding 1 (`test_finding1_live_save_sale_invoice_gst_igst_discounts_rounding_preserved`, `test_finding1_corrupted_live_tax_and_ambiguous_json_fail_closed`):**
  - Undiscounted `L/GST-18%`, discounted `L/GST-18%` (`discount_percent=10`), discounted `I/GST-18%` (`discount_amount=10.00`), multi-line fractional-quantity `L/GST-12%` (`qty=1.333 * 33.33` @ 5% discount + `40.00`), `Exempt` `0%`, and downstream `SaleReturnItem.invoice_line_id` FK all pass dry-run (`invoices_already_complete=5, parity_verified=True`), preflight `inspect_migration_state()`, and `run_controlled_cutover()` with `0` rows rewritten and exact UUID/`Decimal`/tax preservation.
  - Corrupted live `line_total=50.00` (with `taxable=100, cgst=9, sgst=9`) and non-numeric `"NOT_NUM"` fail closed without guessing.
- **Finding 2 (`test_finding2_company_scoped_item_resolution_and_cross_company_quarantine`):**
  - Verifies same-company active/inactive preservation (`[it_a_active, it_a_inactive, None, None]`), deleted item & omitted item `None` soft-links, Company B same-name item preservation (`it_b_dupname`), and quarantine (`CROSS_COMPANY_ITEM_ID`) with transaction rollback when Company B references Company A's `Item.id` sharing an identical product name.
- **Finding 3 (`test_finding3_startup_fails_closed_after_ddl_success_and_backfill_failure`):**
  - Simulates `009 -> 018` DDL upgrade followed by failed backfill -> confirms backfill DML rolls back (`sales_invoice_items == 0`), schema remains at `018_add_quotations`, `inspect_migration_state()` exposes `needs_upgrade=False, invoices_requiring_backfill >= 2, invoices_invalid_count >= 1`, `ensure_initialized()` raises `TraditionalMigrationRequiredError`, `app.py` subprocess exits non-zero without touching DB or backup SHA-256, and a clean backfilled `018` clone initializes cleanly.

**FINAL STATUS: `READY FOR FINAL INDEPENDENT RE-AUDIT`**
