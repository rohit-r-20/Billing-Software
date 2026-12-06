# Anti-Matrix Billing V2 — Phase 2.15: Local SQLite Desktop Startup and Runtime Validation Report

**Document**: `PHASE_2_15_LOCAL_SQLITE_DESKTOP_VALIDATION.md`  
**Execution Timestamp**: 2026-11-20T15:08:00+05:30  
**Phase**: Phase 2.15: Local SQLite Desktop Startup and Runtime Validation  
**Mode**: Disposable Local Runtime Validation  
**Verdict**: **`A: Desktop startup verified on disposable local SQLite copies`**

---

## 1. Executive Summary

Phase 2.15 executed an end-to-end desktop startup and runtime validation of the Anti-Matrix Billing V2 application operating entirely against isolated, disposable local SQLite database copies.

### Key Validation Outcomes:
1. **Startup Behavior Fully Characterized**: Confirmed that application startup is **not read-only**:
   - Traditional Billing executes Alembic DDL migrations (`traditional_db_manager.run_traditional_migrations()`).
   - Fast Billing runs `provision_initial_administrator()` (which ensures SQLite role/user tables and checks/creates `COMP0001 / A / a`).
2. **Disposable Runtime Isolation**: Tested inside an ephemeral directory outside the project data directory (`/var/folders/.../amb_p215_disposable_.../`). Both Fast and Traditional copies verified matching source hashes prior to execution.
3. **Desktop GUI & QWebChannel Initialized**:
   - PyQt5 application initialized cleanly.
   - QWebEngineView loaded `index.html` without render termination or Python startup exceptions.
   - Qt WebChannel connected: `typeof window.backend === 'object'`.
   - Zero JavaScript syntax errors observed.
   - Frontend persistence indicator verified: `● SQLite Persistence Active`.
4. **Legitimate Authentication Lifecycle Verified**:
   - Login executed via `win.bridge.authenticateUser("COMP0001", "A", "a")`.
   - Response: `{"success": True, "data": ...}`.
   - Session established: `company_code='COMP0001'`, `user='A'`, `role='Administrator'`.
   - Logout executed via `win.bridge.logout()`. Session cleared cleanly.
5. **Database Integrity & Foreign Key Verification**:
   - `PRAGMA integrity_check`: `ok` on both disposable databases.
   - `PRAGMA foreign_key_check`: 0 violations on both disposable databases.
6. **Zero Live Database Mutations**: Bit-for-bit identical SHA-256 hashes of original `data/anti_matrix_billing.db` and `data/traditional_billing.db` confirmed before and after testing.
7. **Zero Remote Network Access**: No connections were initiated to Supabase or remote PostgreSQL.

---

## 2. Startup Behavior and Database Operations Discovered

Analysis of `app.py`, `core/configuration.py`, `db/database.py`, `db/traditional_database.py`, and `services/company_service.py`:

```
                                 app.py:main()
                                       │
                    ┌──────────────────┴──────────────────┐
                    ▼                                     ▼
        Fast Billing Operations              Traditional Billing Operations
                    │                                     │
    1. config.validate_configuration()        1. config.validate_configuration()
       (Read-only directory & URL checks)        (Path collision guards)
                    │                                     │
    2. db_manager.check_health()              2. traditional_db_manager.run_traditional_migrations()
       (SELECT 1 / non-destructive ping)         [DDL EXECUTION: Alembic upgrade head
                    │                             applies table schema revisions]
    3. company_service.provision_initial_admin()          │
       [DDL & DML EXECUTION:                             ▼
        _ensure_sqlite_user_tables()          3. Desktop MainWindow() Initialization
        SELECT roles & users                     - Sets WebEngine profile & settings
        INSERT admin COMP0001/A/a if absent]     - QWebChannel registers "backend"
                    │                            - Loads index.html local URL
                    └──────────────────┬──────────────────┘
                                       ▼
                             Frontend Startup
                             - Renders login card (#view-login)
                             - Displays "● SQLite Persistence Active"
```

### Critical Finding:
Because startup performs schema synchronization on Traditional Billing and user table provisioning on Fast Billing, running startup directly against live databases without a disposable harness risks altering live data. The disposable harness safely isolated all startup DDL/DML.

---

## 3. Disposable Database Configuration

### 3.1 Temporary File Paths
- **Temporary Root Directory**: `/var/folders/3h/bp9x43yx7zj1kwg7s05znpyh0000gn/T/amb_p215_disposable_9bnp28wy/`
- **Disposable Fast Billing Database**: `.../disposable_anti_matrix_billing.db`
- **Disposable Traditional Billing Database**: `.../disposable_traditional_billing.db`

### 3.2 Runtime Environment Configuration
Configured in-process without altering `.env`:
```python
os.environ["APP_ENV"] = "development"
os.environ["DATABASE_ENV"] = "development"
os.environ["DATABASE_URL"] = "sqlite:////path/to/disposable_anti_matrix_billing.db"
os.environ["TRADITIONAL_DATABASE_URL"] = "sqlite:////path/to/disposable_traditional_billing.db"
os.environ["FAST_DATABASE_PATH"] = "/path/to/disposable_anti_matrix_billing.db"
os.environ["TRADITIONAL_DATABASE_PATH"] = "/path/to/disposable_traditional_billing.db"
os.environ["TESTING"] = "1"
```

### 3.3 Resolved Dialects & Target Distinction
- **Fast Billing Dialect**: `sqlite` (`is_sqlite=True`, `is_postgres=False`)
- **Traditional Billing Dialect**: `sqlite` (`is_sqlite=True`, `is_postgres=False`)
- **Distinct Targets**: `True` (`disposable_anti_matrix_billing.db` != `disposable_traditional_billing.db`)
- **Collision Guard**: `TraditionalConfigurationError` raised fail-closed if Traditional is aimed at Fast DB.

---

## 4. Desktop GUI Startup and QWebChannel Results

Validation performed through `tests/test_p215_desktop_startup_validation.py`:

| Verification Item | Observed Behavior | Status |
| :--- | :--- | :---: |
| **PyQt5 Application Init** | `QApplication` instance initialized with High-DPI scaling | **PASS** |
| **QWebEngineView Frontend Load** | `index.html` loaded via `loadFinished` event loop without crashes | **PASS** |
| **Qt WebChannel Bridge** | `typeof window.backend` evaluated to `'object'` | **PASS** |
| **JavaScript Syntax Errors** | 0 syntax errors captured across all scripts | **PASS** |
| **Python Startup Exceptions** | 0 unhandled exceptions during launch | **PASS** |
| **Frontend DB Status Indicator** | Evaluated text: `'● SQLite Persistence Active'` | **PASS** |
| **Login Screen Rendering** | `#view-login`, `#login-main-form`, user/pass inputs present in DOM | **PASS** |

---

## 5. Legitimate Authentication Lifecycle Verification

Using the credentials provisioned in the disposable database (`COMP0001 / A / a`):

1. **Authentication Dispatch**:
   - `win.bridge.authenticateUser("COMP0001", "A", "a")`
   - Result: `success=True`, `error=None`
2. **Session Verification**:
   - Session Object: `active_session["company_code"] == "COMP0001"`
   - User: `username="A"`, Role: `role="Administrator"`
   - Branch: `code="BR01"`, `is_default=True`
3. **Logout Dispatch**:
   - `win.bridge.logout()`
   - Result: `success=True`
   - Bridge session cleared: `win.bridge._authenticated_session is None`

---

## 6. Post-Test SQLite Integrity and Migration Versions

Executed against both disposable databases:

| Database | `PRAGMA integrity_check` | Foreign Key Errors | Active Migration Version |
| :--- | :---: | :---: | :--- |
| **Disposable Fast Billing** | `[('ok',)]` | 0 errors | Version `7` (SQLite sequential runner) |
| **Disposable Traditional Billing** | `[('ok',)]` | 0 errors | Revision `009_merge_config_and_payments` (Alembic) |

*All disposable databases and temporary folders were cleaned up and unlinked after testing.*

---

## 7. Business Data Protection & Checksums

SHA-256 cryptographic hashes of the original database files before and after all startup validation operations:

| Database File | Initial Baseline SHA-256 | Post-Validation SHA-256 | Mutation Result |
| :--- | :--- | :--- | :---: |
| `data/anti_matrix_billing.db` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | **100% MATCH (0 MUTATIONS)** |
| `data/traditional_billing.db` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | **100% MATCH (0 MUTATIONS)** |

*Zero original database files were modified, replaced, or connected to.*

---

## 8. Focused Regression Test Results

| Test Suite | Invocation Tool | Scope | Result | Execution Time |
| :--- | :--- | :--- | :---: | :---: |
| `tests/test_p215_desktop_startup_validation.py` | `./.venv/bin/python` | Disposable startup, QWebChannel, login/logout, integrity | **PASSED** | 3.12s |
| `tests/test_p211_database_safety.py` | `./.venv/bin/pytest` | 9 safety, resolution, and isolation tests | **9 / 9 PASSED** | 0.16s |
| `tests/test_p29a_stock_ledger_ui.py` | `./.venv/bin/python` | Desktop GUI modal, WebChannel contract, stock ledger | **PASSED** | 5.01s |

---

## 9. Current Git Status

```
 M .env.example
 M app.js
 M core/configuration.py
 M db/migrations/008_add_purchase_price_history_and_landed_cost.sql
 M desktop/web_bridge.py
 M services/company_service.py
 M services/purchase_service.py
 M tests/test_cross_module_stock_synchronisation.py
 M tests/test_permanent_party_masters.py
?? DEVELOPER_SETUP.md
?? PHASE_2_10_DATABASE_ISOLATION_AUDIT.md
?? PHASE_2_11_DEVELOPER_DATABASE_SAFETY.md
?? PHASE_2_12_FINAL_CONFIGURATION_REVIEW.md
?? PHASE_2_13_DEVELOPER_ROLLOUT_PLAN.md
?? PHASE_2_14_LOCAL_SQLITE_ACTIVATION.md
?? PHASE_2_15_LOCAL_SQLITE_DESKTOP_VALIDATION.md
?? PHASE_2_9A_STOCK_LEDGER_UI_REPAIR.md
?? PHASE_2_9_CHECKPOINT.md
?? tests/test_migration_008_and_godown_repair.py
?? tests/test_p210_isolation_audit.py
?? tests/test_p211_database_safety.py
?? tests/test_p215_desktop_startup_validation.py
?? tests/test_p29_gui_smoke.py
?? tests/test_p29a_stock_ledger_ui.py
?? tests/test_phase_2_8_defect_repairs.py
```
*Note: All pre-existing modifications are strictly preserved. No commits, branches, stashes, or resets were made.*

---

## 10. Final Verdict

### **Verdict: A: Desktop startup verified on disposable local SQLite copies**

- **Startup Execution**: Clean startup with zero exceptions, zero JavaScript syntax errors, and active `window.backend`.
- **Dual SQLite Engine**: Fast Billing and Traditional Billing operate independently on local SQLite with full schema integrity.
- **Authentication**: Legitimate login (`COMP0001 / A / a`) and logout verified against disposable local storage.
- **Data Protection**: Original databases verified 100% untouched.
