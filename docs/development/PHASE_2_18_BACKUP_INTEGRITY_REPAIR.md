# Anti-Matrix Billing V2 — Phase 2.18: Backup Database Integrity Verification Repair Report

**Date**: 2026-11-20  
**Target Subsystem**: `DatabaseManager` & `BackupService`  
**Execution Context**: Local SQLite (`APP_ENV=development`), Python 3.14.3, Pytest 9.2.0  
**Overall Verdict**: **`A — PASS: Repair and all focused tests pass`**  

---

## 1. Root Cause Analysis

During Phase 2.17 regression testing, `tests/test_backup_restore.py::test_backup_and_successful_mirror` and `tests/test_database_migrations.py::test_backup_and_restore` failed with:
```
AttributeError: 'DatabaseManager' object has no attribute 'verify_database_integrity'
```

### Discovery & Code Audit:
1. In `services/backup_service.py` (lines 64–68), after creating a local backup and copying it to the external destination, the service invoked:
   ```python
   self.db.verify_database_integrity(ext_target)
   ```
2. In `tests/test_database_migrations.py` (line 53), the test asserted:
   ```python
   assert manager.verify_database_integrity(backup_file) is True
   ```
3. In `db/database.py`, `DatabaseManager` implemented `backup_database` and `restore_database`, but the corresponding `verify_database_integrity` method had never been implemented on the class, causing an immediate `AttributeError` whenever backup mirroring or migration integrity checks were executed.
4. Additionally, in `BackupService.perform_backup()`, the return value of `verify_database_integrity` was unassigned and unvalidated—if the method merely returned `False` without raising an exception, the service would have erroneously proceeded to mark `external_status = "SUCCESS"`.

---

## 2. Existing Contract Discovered

Traced across callers and consumers:
- **Parameter signature**: Accepts an optional database file target `target_path: Optional[Union[str, Path]] = None`. When omitted, defaults to `self.db_path` (the managed active database file).
- **Return signature**: Returns `bool` (`True` if the database is intact and passes all checks; `False` if corruption, missing file, or foreign key violation is detected).
- **Optional error propagation**: `raise_on_error: bool = False` allows callers to either receive a boolean result or have explicit exceptions (`sqlite3.DatabaseError`, `sqlite3.IntegrityError`, `FileNotFoundError`) raised.
- **Fail-closed backup guard**: In `BackupService.perform_backup()` and `restore_from_file()`, `if not self.db.verify_database_integrity(target):` raises a `RuntimeError`, triggering the outer exception handler to set `external_status = "MIRROR_FAILED"` and preventing corrupted backups from being reported as successful.

---

## 3. Files Modified

1. **`db/database.py`**:
   - Implemented `DatabaseManager.verify_database_integrity()`.
   - SQLite path:
     - Connects in strict read-only mode (`file:<path>?mode=ro`, `uri=True`) to guarantee the database is never mutated during verification.
     - Executes native `PRAGMA integrity_check;` and verifies the result is strictly `[('ok',)]`.
     - Executes `PRAGMA foreign_key_check;` when `check_foreign_keys=True` and confirms zero foreign key violations.
     - Explicitly handles missing files, database corruptions, and operational errors without silent success.
   - PostgreSQL path:
     - Non-destructive execution of `SELECT 1 AS alive;` without executing SQLite-specific `PRAGMA` statements.
2. **`services/backup_service.py`**:
   - Line 65: Enforced `if not self.db.verify_database_integrity(ext_target): raise RuntimeError(...)` to guarantee that failed verification sets `external_status = "MIRROR_FAILED"`.
   - Line 114: Added pre-restore integrity check in `restore_from_file()`.
3. **`tests/test_p218_backup_integrity_repair.py`** (new focused test suite):
   - Added 7 comprehensive test scenarios verifying valid SQLite databases, corrupt database failure, foreign key detection, error propagation, backup mirroring integration, failed verification safety, and PostgreSQL PRAGMA isolation.

---

## 4. Implementation Details

```python
def verify_database_integrity(
    self,
    target_path: Optional[Union[str, Path]] = None,
    check_foreign_keys: bool = True,
    raise_on_error: bool = False
) -> bool:
    """
    Verifies database physical and relational integrity.
    For SQLite: executes native PRAGMA integrity_check and PRAGMA foreign_key_check.
    For PostgreSQL: executes non-destructive connectivity/read validation.
    Returns True if database passes all integrity checks, False if check fails.
    If raise_on_error is True, raises appropriate exception on failure.
    """
    if self.is_postgres:
        try:
            with self.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT 1 AS alive;")
                row = cursor.fetchone()
                if not row or row[0] != 1:
                    if raise_on_error:
                        raise RuntimeError("PostgreSQL health check failed.")
                    return False
            return True
        except Exception as e:
            logger.error(f"PostgreSQL integrity verification failed: {e}")
            if raise_on_error:
                raise
            return False

    # SQLite Verification
    db_file = Path(target_path) if target_path else self.db_path
    if not db_file or not db_file.exists():
        err_msg = f"Database file does not exist: {db_file}"
        logger.error(err_msg)
        if raise_on_error:
            raise FileNotFoundError(err_msg)
        return False

    conn = None
    try:
        conn = sqlite3.connect(
            f"file:{db_file.resolve()}?mode=ro",
            uri=True,
            timeout=10.0
        )
        cursor = conn.cursor()

        # 1. PRAGMA integrity_check
        cursor.execute("PRAGMA integrity_check;")
        integrity_rows = cursor.fetchall()
        is_intact = len(integrity_rows) == 1 and integrity_rows[0][0] == "ok"
        if not is_intact:
            err_msg = f"SQLite integrity_check failed for {db_file}: {integrity_rows}"
            logger.error(err_msg)
            if raise_on_error:
                raise sqlite3.DatabaseError(err_msg)
            return False

        # 2. PRAGMA foreign_key_check
        if check_foreign_keys:
            cursor.execute("PRAGMA foreign_key_check;")
            fk_violations = cursor.fetchall()
            if fk_violations:
                err_msg = f"SQLite foreign_key_check failed for {db_file}: {len(fk_violations)} violations found."
                logger.error(err_msg)
                if raise_on_error:
                    raise sqlite3.IntegrityError(err_msg)
                return False

        logger.info(f"Database integrity verified successfully for {db_file.name}")
        return True
    except Exception as e:
        logger.error(f"Integrity check failed for {db_file}: {e}")
        if raise_on_error:
            raise
        return False
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass
```

---

## 5. Focused Test Results

### 5.1 New Focused Test Suite (`tests/test_p218_backup_integrity_repair.py`)
```bash
./.venv/bin/pytest tests/test_p218_backup_integrity_repair.py -v
```
- `test_01_valid_sqlite_database_returns_successful_integrity`: **PASSED** (Valid DB returns `True`)
- `test_02_corrupted_sqlite_database_fails_safely`: **PASSED** (Garbage byte corruption returns `False` or raises `sqlite3.DatabaseError`)
- `test_03_foreign_key_violations_detected`: **PASSED** (Orphan foreign key detected, returns `False` or raises `sqlite3.IntegrityError`)
- `test_04_database_errors_propagate_or_return_failure`: **PASSED** (Missing file returns `False` or raises `FileNotFoundError`)
- `test_05_backup_service_successful_mirror_and_integrity_path`: **PASSED** (Atomic local + external mirror succeeds with `external_status == 'SUCCESS'`)
- `test_06_failed_verification_prevents_successful_backup`: **PASSED** (Failed integrity check sets `external_status = 'MIRROR_FAILED'`)
- `test_07_postgresql_mode_does_not_execute_sqlite_pragmas`: **PASSED** (Postgres mode executes non-destructive query, never calling PRAGMAs)

### 5.2 Previously Failing Backup Tests
```bash
./.venv/bin/pytest tests/test_backup_restore.py tests/test_database_migrations.py::test_backup_and_restore
```
- `test_backup_and_missing_external_drive`: **PASSED**
- `test_backup_and_successful_mirror`: **PASSED** (Resolved)
- `test_restore_workflow`: **PASSED**
- `test_database_migrations.py::test_backup_and_restore`: **PASSED** (Resolved)

**Total Backup Tests**: **11 passed in 0.22s (100% pass rate)**.

### 5.3 Database Isolation & Safety Verification
```bash
./.venv/bin/pytest tests/test_p211_database_safety.py tests/traditional/test_traditional_db_isolation.py tests/test_separate_traditional_and_fast_billing.py
```
- **24 passed in 0.63s (100% pass rate)**.

---

## 6. Live Database Protection (Zero Byte Modifications)

| Database | Target Path | Baseline SHA-256 | Post-Repair SHA-256 | Status |
| :--- | :--- | :--- | :--- | :---: |
| **Fast Billing** | `data/anti_matrix_billing.db` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | **MATCH (Untouched)** |
| **Traditional Billing** | `data/traditional_billing.db` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | **MATCH (Untouched)** |

---

## 7. Final Git Status

```
Changes not staged for commit:
	modified:   .env.example
	modified:   app.js
	modified:   core/configuration.py
	modified:   db/database.py
	modified:   db/migrations/008_add_purchase_price_history_and_landed_cost.sql
	modified:   desktop/web_bridge.py
	modified:   services/backup_service.py
	modified:   services/company_service.py
	modified:   services/purchase_service.py
	modified:   tests/test_cross_module_stock_synchronisation.py
	modified:   tests/test_permanent_party_masters.py

Untracked files:
	DEVELOPER_SETUP.md
	PHASE_2_10_DATABASE_ISOLATION_AUDIT.md
	PHASE_2_11_DEVELOPER_DATABASE_SAFETY.md
	PHASE_2_12_FINAL_CONFIGURATION_REVIEW.md
	PHASE_2_13_DEVELOPER_ROLLOUT_PLAN.md
	PHASE_2_14_LOCAL_SQLITE_ACTIVATION.md
	PHASE_2_15_LOCAL_SQLITE_DESKTOP_VALIDATION.md
	PHASE_2_16_LOCAL_BILLING_WORKFLOW_VALIDATION.md
	PHASE_2_17_FULL_LOCAL_SQLITE_REGRESSION_GATE.md
	PHASE_2_18_BACKUP_INTEGRITY_REPAIR.md
	PHASE_2_9A_STOCK_LEDGER_UI_REPAIR.md
	PHASE_2_9_CHECKPOINT.md
	tests/test_migration_008_and_godown_repair.py
	tests/test_p210_isolation_audit.py
	tests/test_p211_database_safety.py
	tests/test_p215_desktop_startup_validation.py
	tests/test_p216_local_billing_workflow_validation.py
	tests/test_p218_backup_integrity_repair.py
	tests/test_p29_gui_smoke.py
	tests/test_p29a_stock_ledger_ui.py
	tests/test_phase_2_8_defect_repairs.py
```

No commits, pushes, pulls, branch changes, or resets were performed. All existing uncommitted changes remain preserved.

---

## 8. Remaining Limitations

1. **Pre-Phase 2.6 Test Fixtures**: As identified in Phase 2.17, legacy test fixtures that call protected bridge methods or invoke UI navigation without logging in continue to be blocked by RouteGuard. These will be updated in dedicated test fixture hygiene phases.
2. **PostgreSQL Automated Restores**: In PostgreSQL mode, backup generates a public schema table snapshot; full restores require standard pg_restore/psql tools as documented.

---

## 9. Final Verdict

### **VERDICT: A — PASS: Repair and all focused tests pass**

The missing `DatabaseManager.verify_database_integrity()` method has been implemented with read-only SQLite PRAGMA integrity and foreign key checks, PostgreSQL non-destructive fallback, and fail-closed error handling in `BackupService`. All 11 focused and existing backup tests pass cleanly with zero modifications to live databases.
