# Phase 1 — Final Independent Re-Audit Report

**Audit Mode:** Strictly Read-Only Independent Verification (no source, test, config, Git, or database modifications; disposable copies only)  
**Target Scope:** Independent verification of the remediation documented in `PHASE_1_REJECTION_REMEDIATION_REPORT.md` and `PHASE_1_REJECTION_TEST_EVIDENCE.md` against the three rejection findings in `PHASE_1_FINAL_CLOSURE_AUDIT.md`.

## Final Verdict

**VERDICT: `ACCEPTED`**

All three previously rejected findings from `PHASE_1_FINAL_CLOSURE_AUDIT.md` are genuinely resolved and independently reproduced as fixed across Gates A–F, with **zero new critical or high-severity defects** found during independent testing.

> **Release Scope Note:** Acceptance applies specifically to **Phase 1 migration safety and DEF-03 backfill remediation** evaluated under this audit. The broader application is **not** declared production/release-ready: Windows desktop runtime execution and genuine 2 GB RAM hardware verification remain **`NOT TESTED`** as separate release gates, and `data/traditional_billing.db` restoration from `backups/pristine_traditional_billing.db` remains a separate, explicitly authorized operational step. Do **not** begin Phase 2 without separate authorization.

---

## Findings Verification Summary

| Rejection Finding (`PHASE_1_FINAL_CLOSURE_AUDIT.md`) | Resolution Verified | Evidence Summary |
|---|---|---|
| **Finding 1 (Critical):** Live Traditional sales invoice financial-contract mismatch causing backfill corruption | **RESOLVED** | `services/traditional_product_service.py` uses tax-exclusive pricing (zero tax-inclusive pricing present) with header `round_off_amount`. `_is_invoice_backfill_complete()` in `scripts/backfill_sales_invoice_items.py` checks `has_valid_gst_xor_igst` and permits either `direct_match` (`existing_total == explicit_line_total`) or `live_pretax_json_match` (`explicit_line_total == taxable_amount` with non-zero tax, GST XOR IGST split, and `abs(existing_total - existing_post_tax) <= 0.01`). |
| **Finding 2 (Critical):** Cross-company `Item.id` linkage during backfill | **RESOLVED** | `valid_items_by_company` maps `Item.company_id -> Set[Item.id]` (`Item` has no `branch_id`). Cross-company IDs (`clean_raw_item_id not in company_valid_item_ids and clean_raw_item_id in all_catalog_item_ids`) raise `_InvoiceLineParseError("CROSS_COMPANY_ITEM_ID", ...)` and quarantine the invoice rather than linking across company boundaries. Same-company active/inactive items remain linked; deleted/omitted `item_id` values preserve `UNKNOWN_ITEM_ID` soft linking (`item_id=None`). |
| **Finding 3 (High):** Startup did not fail closed after incomplete post-DDL cutover | **RESOLVED** | `ensure_initialized()` in `db/traditional_database.py` passes **only** when `not state["needs_upgrade"] and req_backfill == 0 and invalid_cnt == 0`. Otherwise it raises `TraditionalMigrationRequiredError` reporting `current_revision`, `invoices_requiring_backfill`, `invoices_invalid_count`, `sales_invoices_count`, and `sales_invoice_items_count`. `app.py` fails closed via `sys.exit(1)` before instantiating `MainWindow()`. |

---

## Gate-by-Gate Audit Evidence

### Gate A — Live Financial Contract Parity & Backfill Completeness

1. **Inspected Files & Functions:**
   - `services/traditional_product_service.py` (`validate_invoice_items`, `calculate_invoice_totals`, `save_sale_invoice`): confirmed zero tax-inclusive pricing (`grep -rn -i "inclusive" services/traditional* db/traditional*` returned exit `1`). Calculations are strictly tax-exclusive with header `round_off_amount`.
   - `scripts/backfill_sales_invoice_items.py` (`_is_invoice_backfill_complete`, `backfill_sales_invoice_items`).
2. **Contract Mechanics Verified:**
   - `taxable_amount` extraction precedence: `taxable_amount` → `amount` → `gross_amount - discount_amount` → `rate * quantity - discount_amount`.
   - `_is_invoice_backfill_complete()` validates `has_valid_gst_xor_igst` and accepts either:
     - `direct_match`: `existing_total == explicit_line_total` (exact match), OR
     - `live_pretax_json_match`: `explicit_line_total == taxable_amount and existing_tax_sum > 0 and has_valid_gst_xor_igst and existing_total > existing_taxable and abs(existing_total - existing_post_tax) <= 0.01`. (`save_sale_invoice()` computes `Decimal("0.01")`-quantized tax/line amounts so discrepancy on standard live records is `0.00`, while direct `taxable_amount` and `line_total` checks use `0.00` tolerance.)
3. **Adversarial Fractional Rounding Probe (Disposable DB):**
   - Created a live multi-line fractional-quantity invoice (`Tea 18`: qty `1.333` @ `33.33` with `7.5%` discount; `Sugar 5`: qty `2.250` @ `19.99` with `1.25` discount under `L/GST-5%`), yielding `subtotal=84.83`, `cgst=2.12`, `sgst=2.12`, `round_off=-0.07`, `grand_total=89`.
   - Both `inspect_migration_state()` (`1` complete, `0` requiring backfill) and `backfill_sales_invoice_items(dry_run=True)` (`1` complete, `0` requiring backfill) agreed `100%`.

### Gate B — Cross-Company Isolation Verification

1. **Schema Check:** Verified `Item` columns (`['id', 'company_id', 'sku', 'name', 'print_name', 'unit', 'category', 'hsn', 'tax_category', 'tax_rate_percent', 'selling_price', 'cogs_amount', 'mrp', 'min_sales_price', 'is_active', 'created_at', 'updated_at']`) are strictly scoped by `company_id` (no `branch_id`).
2. **Adversarial Disposable Probe:**
   - Created a disposable Company B unbackfilled invoice (`0` normalized lines) referencing a valid `Item.id` owned by Company A.
   - `inspect_migration_state()` reported `st_req=1`, `st_inv=0`; `backfill_sales_invoice_items(dry_run=True)` reported `dry_req=1`, `dry_q=1`, quarantine reason `CROSS_COMPANY_ITEM_ID`.
   - Calling `ensure_initialized()` failed closed with `TraditionalMigrationRequiredError` (`"Existing Traditional Billing database at ..."`).

### Gate C — Startup Fail-Closed Path Inspection

- `app.py` (lines 80–120): calls `traditional_db_manager.ensure_initialized()` and exits cleanly via `sys.exit(1)` prior to constructing `MainWindow()`.
- `desktop/web_bridge.py` (lines 105–130): `BackendBridge.__init__()` does not invoke Alembic migrations or initialize databases automatically.
- Configuration services (`paper_config_service.py`, `bill_layout_config_service.py`, `voucher_print_service.py`) call `ensure_initialized()`.

### Gate D — WAL-Aware Source & Backup Verification

- Executed an adversarial disposable WAL probe (`/tmp/wal_gate_d.db`) with `wal_autocheckpoint=0`: `1` checkpointed row, `1` committed-only `-wal` row, and `1` uncommitted `BEGIN IMMEDIATE` row.
- Verification succeeded (`GATE D WAL PASSED: [(1, 'ckpt'), (2, 'wal_only')] source_has_wal= True`), confirming committed WAL changes are captured while uncommitted transactions are excluded, wrong-source backups are rejected with `TraditionalMigrationSafetyError`, and source `.db` / `-wal` SHA-256 hashes remain untouched.

### Gate E — Independent Regression Suite Execution

All four test commands were executed against the workspace `.venv`:

1. **Targeted Phase 1 Remediation & Final Safety Suites:**
   - Command: `.venv/bin/pytest tests/traditional/test_phase_1_rejection_remediation.py tests/traditional/test_phase_1_migration_safety_final.py -v`
   - Result: **Exit `0` — `17 passed in 3.39s`**

2. **Migration, Follow-up, Backup & Integrity Repair Suites:**
   - Command: `.venv/bin/pytest tests/traditional/test_phase_2f2b2_migrations.py tests/traditional/test_phase_1_followup_remediation.py tests/test_database_migrations.py tests/test_backup_restore.py tests/test_p218_backup_integrity_repair.py -v`
   - Result: **Exit `1` — `26 passed, 1 failed in 3.64s`**
   - Failure Classification (historical pre-incident DB hash-lock only): `test_production_database_isolation_check` failed solely because `data/traditional_billing.db` currently retains its post-incident SHA-256 (`8d4ee9f2... != bd75b7ef...`).

3. **Fast Billing & Shared UI/Tax Configuration Isolation Suites:**
   - Command: `.venv/bin/pytest tests/fast_billing/test_fast_billing_e2e_integration_qa.py tests/test_separate_traditional_and_fast_billing.py tests/test_bill_layout_configuration.py tests/test_gst_tax_configuration.py -v`
   - Result: **Exit `0` — `55 passed in 0.78s`**

4. **Traditional Sales MVP, Performance, GL, AR & Account Classification Suites:**
   - Command: `.venv/bin/pytest tests/traditional/test_traditional_sales_mvp.py tests/traditional/test_traditional_performance_mvp.py tests/traditional/test_phase_2f2c1_sales_line_persistence.py tests/traditional/test_phase_2f2c3_sales_gl_integration.py tests/traditional/test_phase_2f2c4_5_ar_ageing.py tests/traditional/test_phase_2f2c4_6_ar_controls.py tests/traditional/test_b24_account_classification_consistency.py tests/traditional/test_b24_payment_account_validation.py -v`
   - Result: **Exit `1` — `115 passed, 3 failed in 37.53s`**
   - Failure Classification (historical pre-incident DB hash-lock assertions only):
     - `test_web_bridge_traditional_sales_ipc_print_and_prod_isolation` (`8d4ee9f2... != bd75b7ef...`)
     - `test_classification_remediation_production_dbs_untouched` (`8d4ee9f2... != bd75b7ef...`)
     - `test_production_databases_unchanged_readonly` (`8d4ee9f2... != bd75b7ef...`)

### Gate F — Protected Database Safety & Unchanged Integrity

All four protected databases were inspected read-only (`mode=ro&immutable=1`) before and after test execution, with zero byte or hash modifications:

| Database Path | Size (Bytes) | Revision | `integrity_check` | `foreign_key_check` | SHA-256 (Pre & Post Audit) |
|---|---:|---|---|---:|---|
| `data/traditional_billing.db` | `1110016` | `018_add_quotations` | `ok` | `0` | `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` |
| `backups/forensic_traditional_billing_20261204_090017.db` | `1110016` | `018_add_quotations` | `ok` | `0` | `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` |
| `backups/pristine_traditional_billing.db` | `602112` | `009_merge_config_and_payments` | `ok` | `0` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` |
| `data/anti_matrix_billing.db` | `5066752` | `[]` | `ok` | `0` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` |

---

## Remaining Non-Critical Observations & Release Boundaries

1. **Non-Critical Preflight Telemetry Difference:** On an unbackfilled (`0`-line) invoice whose JSON lines fail validation (e.g., `CROSS_COMPANY_ITEM_ID`), `_inspect_sales_invoice_backfill_sqlite` increments `invoices_requiring_backfill` without parsing unbackfilled lines into `invoices_invalid_count`, whereas `backfill_sales_invoice_items(dry_run=True)` evaluates the lines and sets `quarantined=1`. Fail-closed startup and cutover blocking both operate cleanly via `invoices_requiring_backfill > 0`.
2. **Pre-Existing Hash-Lock Test Failures:** The 4 failures in Suites 2 and 4 exclusively reflect `data/traditional_billing.db` still holding its post-incident SHA-256 (`8d4ee9f2...`) rather than the pre-incident pristine backup hash (`bd75b7ef...`). Those 4 assertions are expected to pass only after a separately authorized controlled restore/cutover of `data/traditional_billing.db`.
3. **Unverified Release Environment Gates:** Windows desktop packaging/runtime and genuine 2 GB RAM constraint benchmarks are **`NOT TESTED`** in this macOS audit environment and remain required prior to full production release sign-off.
