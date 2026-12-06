# PHASE 2F.1 — BACKUP & RESTORE VERIFICATION REPORT

**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** 2F.1 — Extended Multi-Asset Backup & Safe Recovery (Workstream E)  
**Date:** 2026-11-25  
**Closure Gate:** 2026-11-25 — Backup/restore tests re-executed and confirmed (all 11 backup tests passed)

---

## 1. Covered System Assets

`services/backup_service.py` now creates versioned, checksum-verified system backup archives (`backup_bundle_<timestamp>.zip`) alongside compatible SQLite `.db` snapshots (`backup_anti_matrix_<timestamp>.db`):

| Asset Key | Source Target | Storage Kind |
| --- | --- | --- |
| `fast_db` | `data/anti_matrix_billing.db` (or active `DatabaseManager` target) | SQLite (`sqlite3` backup API) |
| `traditional_db` | `data/traditional_billing.db` (or active `TraditionalDatabaseManager` SQLite target) | SQLite (`sqlite3` online backup + `PRAGMA integrity_check`) |
| `fast_paper_config` | `data/fast_paper_configurations.json` | JSON configuration |
| `fast_bill_layout_config` | `data/fast_bill_layout_configurations.json` | JSON configuration |
| `fast_voucher_numbering_config` | `data/fast_voucher_numbering_configurations.json` | JSON configuration |
| `fast_gst_tax_config` | `data/fast_gst_tax_configurations.json` | JSON configuration |
| `fast_inventory_config` | `data/fast_inventory_configurations.json` | JSON configuration |
| `manifest.json` | Bundle metadata (`manifest_version: "2.0"`, `milestone: "2F.1"`, `app_version`, `backup_id`, `created_at`, per-asset `size_bytes` and `sha256`) | Archive manifest |

---

## 2. Preflight, Restore Staging, Validation & Rollback Lifecycle

1. **Bundle Self-Verification (`perform_backup`):**
   - Validates ZIP structure (`zipfile.testzip()`), path-safety, `manifest.json`, byte sizes, SHA-256 checksums, SQLite `PRAGMA integrity_check`, and JSON object parsing.
   - Mirrors both `.db` and `.zip` bundle to `external_dest` when available, enforcing `DRIVE_UNAVAILABLE` and `MIRROR_FAILED` statuses on failure.
2. **Non-Destructive Restore Preflight (`preflight_restore` & `BackendBridge.preflightBackup`):**
   - Rejects missing files, malformed ZIPs, traversal entries (`..`), missing/unsupported `manifest_version`, size mismatches, SHA-256 mismatches, failed SQLite integrity checks, invalid JSON, or non-writable target destinations **before modifying any live file**.
3. **Pre-Restore Safety Snapshot & Atomic Restore (`restore_from_file`):**
   - Captures a pre-restore safety snapshot of every live DB and JSON target into `pre_restore_safety/bundle_safety_<timestamp>_<id>` before mutating targets.
   - Closes active Traditional SQLAlchemy engines (`traditional_db_manager.close()`), cleans SQLite WAL/SHM sidecars, extracts and re-verifies checksums, and replaces each target atomically via temporary file + `os.replace`.
4. **Post-Restore Recovery Validation & Automatic Rollback:**
   - Re-validates SQLite integrity (`verify_database_integrity`) and JSON syntax on every restored target.
   - On any post-restore validation error, automatically rolls back all modified targets to the pre-restore safety snapshot.

---

## 3. UI & Authorization Hardening

- **`desktop/web_bridge.py`:** `performBackup`, `listBackups`, `preflightBackup`, and `restoreBackup` require `Administrator` / `Admin` / `System Administrator` / `Owner` role.
- **`app.js`:**
  - Fixed `btn-nav-backup` click handler (`#btn-nav-backup`) to invoke `openBackupModal()`.
  - Updated `refreshBackupList()` to render bundle type (`FULL (N assets)` vs `FAST DB`), run `preflightBackup` before prompting restore confirmation, and surface clear error messages.

---

## 4. Verification Results

Executed against **strictly isolated temporary SQLite databases and temporary `data/` directories** (production DBs untouched):
- `tests/test_backup_restore.py`: 3/3 passed (`test_backup_and_missing_external_drive`, `test_backup_and_successful_mirror`, `test_restore_workflow`).
- `tests/test_p218_backup_integrity_repair.py`: 7/7 passed (`test_01`..`test_07`, including simulated external mirror integrity failure -> `MIRROR_FAILED`).
- `tests/test_p2f1_ipc_purchase_reports_security_backup.py::test_e1_multi_asset_backup_preflight_restore_tamper_and_rollback`: PASSED — Verified full 7-asset backup bundle creation & mirroring, tamper/checksum rejection prior to write, post-restore rollback on simulated SQLite integrity failure, and full 7-asset recovery.
- **Production DB SHA-256 Check (Post-Suite):**
  - `data/anti_matrix_billing.db`: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (Unchanged)
  - `data/traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (Unchanged)
