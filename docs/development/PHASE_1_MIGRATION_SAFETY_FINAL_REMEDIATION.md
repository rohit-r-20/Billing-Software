# Phase 1 — Final Migration Safety Remediation Report

**Date:** 2026-12-04  
**Status:** `READY FOR FINAL INDEPENDENT RE-AUDIT` *(Phase 1 NOT self-accepted; Phase 2 NOT started; production DBs untouched)*  

---

## 1. Original Gate B Defects & Root Causes

Following `PHASE_1_FINAL_INDEPENDENT_REAUDIT.md` (which classified Phase 1 as `CONDITIONALLY ACCEPTED` across Gates A, C, D, E/F with Gate B conditional), two defects remained:

1. **Defect 1 — Global Backfill Skip Condition (`db/traditional_database.py`, `scripts/backfill_sales_invoice_items.py`):**
   - **Root Cause:** `run_controlled_cutover()` gated backfill execution on `legacy_inv_present and existing_lines == 0`. Whenever a database contained at least one `sales_invoice_items` row (e.g., mixed post-migration + legacy unbackfilled invoices, or a partially populated invoice with fewer lines than `items_json`), cutover skipped `backfill_sales_invoice_items()` completely and returned `backfill_report=None`.
   - **Secondary Root Cause in Backfill Script:** `backfill_sales_invoice_items()` unconditionally executed `DELETE FROM sales_invoice_items WHERE invoice_id = ...` and re-inserted rows on every run (risking unnecessary UUID churn and `ON DELETE SET NULL` severance of `sales_return_items.invoice_line_id` on live-created or already-normalized invoices), and `quantize_2`/`quantize_3` silently coerced invalid strings/negative quantities rather than failing closed.
   - **Locking Edge Case Discovered During Remediation:** `run_controlled_cutover()` ran inside a transaction with `_sqlite_begin_immediate` (`BEGIN IMMEDIATE` on write engine), where calling `sa_inspect(session.get_bind())` checked out a second pool connection and self-deadlocked (`sqlite3.OperationalError: database is locked`). Inspecting `sa_inspect(session.connection())` reuses the active connection safely.

2. **Defect 2 — WAL-Blind Backup Verification (`db/traditional_database.py`):**
   - **Root Cause:** `verify_backup_file()` skipped source SHA-256 verification whenever `src-wal` was non-empty (`if src.exists() and (not src_wal.exists() or src_wal.stat().st_size == 0):`), allowing stale, wrong-source, or incomplete backups to pass if WAL frames existed. Additionally, `run_controlled_cutover(..., create_backup=True)` passed `expected_source_path=None`, skipping source identity comparison on self-created backups, and SQLite's C `Connection.backup()` loops indefinitely on `SQLITE_BUSY` unless lock acquisition is probed beforehand within a bounded `busy_timeout`.

---

## 2. Files Changed & Interrupted Edit Audit

The pre-existing uncommitted edit to `scripts/backfill_sales_invoice_items.py` from the interrupted execution was audited line-by-line before extending and verifying it:

1. [`scripts/backfill_sales_invoice_items.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/scripts/backfill_sales_invoice_items.py)
   - Audited & strengthened strict numeric/required field validation (`_parse_decimal_strict`, `_extract_expected_line_specs`: rejects missing/malformed JSON, non-list JSON, non-dict items, missing `name`, missing/non-positive `qty`, invalid numeric strings, negative `line_total` instead of silently coercing `"bad"` to `0` or `-1` to `1`).
   - Added deterministic duplicate-line-aware structural completeness check (`_is_invoice_backfill_complete`) compatible with **both** historical `items_json` backfills and live-created post-migration intra-state GST / inter-state IGST invoices (where `items_json` omits per-line tax rate / IGST split held on `SaleInvoiceItem`).
   - Added schema-aware FK reference check `_get_referenced_invoice_line_ids(session)` using `sa_inspect(session.connection())` checking table `sales_return_items` and column `invoice_line_id` existence (safe at Migration `011` and Migration `016+`). Already-complete invoices skip mutation (preserving existing `SaleInvoiceItem.id` and `sales_return_items.invoice_line_id` FKs); partial invoices whose rows are referenced by `sales_return_items` fail closed (`PARTIAL_BACKFILL_RETURN_FK_CONFLICT`).
   - Preserves all legacy report keys (`total_invoices`, `processed`, `succeeded`, `quarantined`, `lines_inserted`, `exceptions`, `discrepancies`) while adding granular per-invoice status keys (`invoices_examined`, `invoices_already_complete`, `invoices_requiring_backfill`, `invoices_backfilled`, `rows_created`, `incomplete_invoices`, `invalid_invoices`, `skipped_invoices`, `failures`, `parity_verified`).

2. [`db/traditional_database.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_database.py)
   - Added `_has_nonempty_wal()`, `_is_wal_header()`, `_connect_sqlite_readonly()`, `_canonical_cell_key()`, `_encode_canonical_cell()`, `_compute_logical_snapshot_sha256()`, `_snapshot_source_logical_state()`, and `_inspect_sales_invoice_backfill_sqlite()`.
   - Updated `inspect_migration_state()` to report per-invoice backfill completeness metrics (`invoices_complete_count`, `invoices_requiring_backfill`, `invoices_invalid_count`) read-only without spawning WAL/SHM sidecars on quiescent WAL DBs.
   - Updated `verify_backup_file()` to reject non-self-contained backups with non-empty `-wal` sidecars, enforce SQLite `integrity_check`, `foreign_key_check`, schema/revision readout, and canonical logical snapshot SHA-256 verification against a WAL-consistent read-only point-in-time snapshot of `expected_source_path` (preserving `"SHA-256"` in mismatch error messages).
   - Updated `run_controlled_cutover()` to create standalone `DELETE`-mode online backups via `src_conn.backup(dst_conn, pages=-1)` + `PRAGMA journal_mode=DELETE;`, always verify against `expected_source_path=db_path`, check per-invoice backfill requirements via `dry_run=True`, execute backfill and quarantine/failure validation **inside** `session_scope()` prior to commit so any failure triggers full rollback, and perform independent post-backfill `parity_verified`, Alembic revision, `integrity_check`, and `foreign_key_check` validation before returning.

3. [`tests/traditional/test_phase_1_migration_safety_final.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_1_migration_safety_final.py)
   - New isolated disposable-DB test suite (`10` comprehensive test functions covering all Backfill/Cutover and WAL/Backup requirements).

4. Documentation updates: [`MVP_PROGRESS.md`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/MVP_PROGRESS.md), [`BILLING_DEFECT_REGISTER.md`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_DEFECT_REGISTER.md), [`BILLING_RELEASE_ACCEPTANCE_MATRIX.md`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_RELEASE_ACCEPTANCE_MATRIX.md), plus this report and [`PHASE_1_MIGRATION_SAFETY_TEST_EVIDENCE.md`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_MIGRATION_SAFETY_TEST_EVIDENCE.md).

---

## 3. Technical Design Guarantees

### Backfill Completeness & Live Invoice Compatibility
- **Adversarial Finding Remediated:** During independent re-audit, an equal-count invoice with explicit `line_total = 118.00` in `items_json` and corrupted `line_total = 0.00` in `sales_invoice_items` (matching `taxable_amount = 100.00`) or detached `item_id = None` (when the product existed in `items`) was falsely accepted as complete under the earlier `taxable_amount OR line_total` rule.
- **Corrected Deterministic Completeness Contract** (`_extract_expected_line_specs()`, `_is_invoice_backfill_complete()`, synchronized with `_inspect_sales_invoice_backfill_sqlite()`):
  - Equal row count (`len(existing_rows) == len(expected_specs)`) and strict deterministic 1-to-1 matching sorted by `(sn, item_name, item_id, quantity, rate, taxable_amount, line_total)` — never matching a single normalized row to multiple source lines.
  - Required scalar parity on every paired row: `quantity` (`0.001`), `item_name`, `rate` (`0.01`, checked unconditionally), and `taxable_amount` (`0.01`).
  - **When source explicitly provides `line_total` (`has_explicit_line_total=True`):** normalized `existing.line_total` MUST match `explicit_line_total` (never falls back to `taxable_amount` equality alone; catches `118.00` vs `0.00` immediately).
  - **When source omits `line_total` (`has_explicit_line_total=False`, e.g., live GST/IGST invoices):** never recomputes voucher-level GST/IGST from partial JSON; validates `taxable_amount` + `rate` parity plus internal normalized row arithmetic (`line_total >= taxable_amount` and `abs(line_total - (taxable_amount + cgst + sgst + igst)) <= 0.01`, plus matching `tax_rate` when explicitly present in JSON).
- **`UNKNOWN_ITEM_ID` & `item_id=None` Semantics:**
  - When `items_json` omits `item_id` OR references a deleted product (`UNKNOWN_ITEM_ID` absent from `items` catalog), `resolved_item_id=None` and normalized `existing.item_id=None` is valid historical behavior and preserved untouched without rewriting UUIDs.
  - When `items_json` references an existing active catalog product (`resolved_item_id is not None`), `existing.item_id` MUST match `resolved_item_id`; a detached `existing.item_id=None` or wrong UUID is classified incomplete (`LINE_ITEM_ID_MISMATCH`) and repaired cleanly.

### Return Foreign-Key, Transaction & Cutover Recovery Semantics
- All lines in an invoice's `items_json` are validated and built **before** deleting any partial rows or inserting normalized lines for that invoice.
- Any partial invoice containing a `SaleInvoiceItem.id` referenced by `sales_return_items.invoice_line_id` fails closed (`PARTIAL_BACKFILL_RETURN_FK_CONFLICT`) instead of triggering `ON DELETE SET NULL`.
- In `run_controlled_cutover()`, both `backfill_sales_invoice_items(session, dry_run=False)` and the `if quarantined > 0 or failures: raise TraditionalMigrationSafetyError(...)` guard run inside a single `session_scope()`, rolling back all earlier invoice writes cleanly if any invoice in the batch fails.
- **Cutover DDL-vs-DML Recovery Limitation (Verified):** `run_traditional_migrations()` commits Alembic DDL (`009 -> 018`) before `session_scope()` runs backfill. If DDL succeeds and backfill later fails, backfill DML rolls back atomically (0 half-backfilled rows committed), while schema remains at `018_add_quotations`; `ensure_initialized()` reports `needs_upgrade=False` while `inspect_migration_state()` reports `invoices_requiring_backfill > 0` / `invoices_invalid_count > 0`. There are **zero** automatic restoration or destructive cleanup paths — operators must keep the application stopped and explicitly restore the verified pre-cutover standalone backup `bkp` per `recovery_steps` (retaining exact pre-cutover revision/data).

### WAL Snapshot, Lock Probe & Hash Semantics
- **Committed vs Uncommitted WAL Transactions:** Read-only snapshots use `?mode=ro` when `-wal` or `-shm` exists (seeing all committed WAL frames while excluding uncommitted write transactions) and `?mode=ro&immutable=1` only when a WAL-mode database header has zero sidecars on disk (preventing quiescent read-only checks from spawning 0-byte `-wal`/`-shm` files). Rollback-journal databases (`DELETE`/`TRUNCATE`/`PERSIST`) always open with `?mode=ro` (no `immutable=1`) so rollback journals and `BEGIN EXCLUSIVE` locks are strictly respected.
- **WAL Lock-Probe Distinction:** `BEGIN DEFERRED; SELECT COUNT(*) FROM sqlite_master;` is strictly a bounded preflight lock check (avoiding infinite CPython `Connection.backup()` spin when an exclusive lock is already held) and is NOT treated as proof that another writer cannot touch the database afterward; SQLite's online `Connection.backup(..., pages=-1)` itself establishes the consistent point-in-time snapshot across committed WAL frames (with a narrow micro-window if an exclusive lock begins strictly between preflight and `backup()`).
- **Hash Definitions Returned by `verify_backup_file()`:**
  - `sha256`: Raw file SHA-256 of the standalone single-file backup `.db`.
  - `source_main_sha256`: Raw file SHA-256 of the source `.db` main file (excludes uncheckpointed `-wal` frames when `source_has_wal=True`).
  - `logical_sha256` / `source_logical_sha256`: Deterministic canonical SHA-256 over `PRAGMA user_version`, ordered `sqlite_master` DDL objects, and deterministically sorted typed cell encodings (`NULL`/`int`/`IEEE-754 float`/`UTF-8 str`/`bytes`) of every user table row across the consistent point-in-time snapshot.
  - `source_has_wal`: Boolean indicating non-empty source `-wal` at snapshot time.
  - `revision`: Alembic `traditional_alembic_version` stored in the backup (expected pre-cutover revision prior to upgrade, whereas post-cutover verification checks `head_revision`).

---

## 4. Cutover, Startup & Fast Billing Isolation

- `BackendBridge.__init__()` does **not** invoke `ensure_initialized()` or trigger migrations.
- `ensure_initialized()` still initializes fresh DBs, no-ops at `head`, and fails closed with `TraditionalMigrationRequiredError` on behind-head customer DBs.
- Fast Billing (`data/anti_matrix_billing.db`) schema, services, and data remain untouched and isolated (`19/19` Fast Billing & isolation tests pass).

---

## 5. Remaining Limitations & Audit Handoff

- `data/traditional_billing.db` remains intentionally preserved in its post-incident state (`8d4ee9f2...`, `018_add_quotations`) alongside forensic copy `backups/forensic_traditional_billing_20261204_090017.db` (`8d4ee9f2...`) and pristine backup `backups/pristine_traditional_billing.db` (`bd75b7ef...`, `009_merge_config_and_payments`). Historical tests with hardcoded pre-incident `bd75b7ef...` assertions continue to report that exact hash mismatch until explicit restoration is authorized after audit sign-off.
- Windows runtime execution and real 2 GB RAM hardware validation remain outside this macOS remediation scope.

**FINAL STATUS: `READY FOR FINAL INDEPENDENT RE-AUDIT`**
