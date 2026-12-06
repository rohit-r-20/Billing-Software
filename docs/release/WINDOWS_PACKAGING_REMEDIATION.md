# Phase 6A — Windows Packaging Remediation (`DEF-07`)

**Date:** `2026-12-06`  
**Supported Production Build Entry Point:** `packaging/pyinstaller.spec` (per `packaging/README.md`)  
**Deprecated Legacy Spec:** `anti_matrix_billing.spec` (marked deprecated in header; do not use)

---

## 1. Packaging & Dependency Audit

### Resolved Omissions
1. **`db/migrations` (Fast Billing SQLite migrations):** Added `(os.path.join(PROJ_ROOT, 'db', 'migrations'), os.path.join('db', 'migrations'))` to `packaging/pyinstaller.spec` `datas`. Previously missing, which would break fresh Fast Billing DB provisioning on Windows.
2. **`bcrypt==5.0.0`:** Added to `requirements.txt` and `packaging/pyinstaller.spec` `hiddenimports`. Directly imported at top level by `services/traditional_auth_service.py:16`.
3. **`core.security` & All `services.*` Modules:** Added `core.security`, `services.data_import_engine`, `services.data_import_parsers`, and all remaining `services.traditional_*` and Fast Billing `services.*` modules to `packaging/pyinstaller.spec` `hiddenimports`.
4. **AST Dependency Clarification (`openpyxl` & `pypdf`):**
   - `openpyxl` is **NOT** required at runtime: `services/data_import_parsers.py` (`L7`, `L263`) implements `.xlsx` parsing using Python stdlib `zipfile` + `xml.etree.ElementTree`.
   - `pypdf` is an optional `try/except` import in `services/ocr_service.py:47` and is not required for core billing, printing, or Data Import.

### Verified Bundle Resources (`packaging/pyinstaller.spec`)
- **Frontend:** `index.html`, `styles.css`, `app.js`, `js/`, `desktop/qwebchannel.js`
- **Migrations:** `traditional_alembic.ini`, `traditional_migrations/`, `alembic.ini`, `alembic/`, `db/migrations/`
- **Icons / Assets:** `assets/app_icon.ico`, `assets/app_icon.icns`, `assets/app_icon.png`

---

## 2. Reproducible Windows Build Procedure (To Execute on Windows 10/11 x64)

```powershell
# 1. Create & activate clean Python 3.11 virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install runtime dependencies + PyInstaller
pip install --upgrade pip
pip install -r requirements.txt
pip install pyinstaller

# 3. Build standalone bundle using the supported spec
pyinstaller packaging/pyinstaller.spec --distpath dist --workpath build --clean

# 4. Verify bundle output directory exists
Test-Path .\dist\AntiMatrixBilling\AntiMatrixBilling.exe
```

---

## 3. Windows Runtime & Smoke-Test Checklist *(NOT YET EXECUTED ON WINDOWS)*

Run from a **non-repository working directory** (e.g., `C:\Users\Test\Desktop\`) with a fresh `%APPDATA%\AntiMatrixBilling` directory:

- [ ] **Startup & DB Initialization:** Launch `AntiMatrixBilling.exe`; confirm `%APPDATA%\AntiMatrixBilling\data\anti_matrix_billing.db` and `traditional_billing.db` initialize cleanly (`db/migrations` + `traditional_migrations` head `018_add_quotations`).
- [ ] **Login & Auth:** Complete initial onboarding (with strong password) and verify login in both Traditional Billing and Fast Billing modes (`bcrypt` + PBKDF2).
- [ ] **Traditional Billing Smoke:** Create customer, supplier, product, sales invoice, sales return, purchase voucher, purchase return, and verify PDF/thermal preview.
- [ ] **Fast Billing POS Smoke:** Scan/search product, checkout `CASH` + `UPI` split invoice, verify stock deduction, and verify thermal/A4 print preview.
- [ ] **Backup & Restore (`DEF-10`):** Create `.zip` full bundle backup, mutate a test record, restore from bundle, and verify zero `WinError 32` file-lock errors.
- [ ] **Data Import Startup:** Open Data Import Centre and analyze a sample `.csv`, `.xlsx`, and `.xml` file cleanly.
- [ ] **2 GB RAM Validation:** Measure cold startup (`<= 12s`), idle RSS (`<= 350 MB`), peak RSS (`<= 900 MB`), and POS scan-to-cart latency (`<= 250 ms`) on genuine 2 GB RAM Windows hardware/VM.

---

## 4. Verification Results (Verified on macOS / `.venv`)
- **Command:** `.venv/bin/pytest tests/test_packaging_spec_validation.py -v --tb=short --show-capture=no --disable-warnings`
- **Result:** **6 passed, 0 failed** in `1.39s`:
  - `test_packaging_spec_assets_and_migrations_exist` — PASSED
  - `test_packaging_spec_covers_all_services_and_dependencies` — PASSED
  - `test_packaging_hidden_imports_resolve_cleanly` — PASSED
  - `test_frozen_non_repo_cwd_resolves_migrations_cleanly` — PASSED
  - `test_root_legacy_spec_is_marked_deprecated` — PASSED
  - `test_protected_databases_sha256_invariant` — PASSED
- **External Scope Status:** Windows `.exe` build, Windows runtime execution, and genuine 2 GB RAM validation remain **UNVERIFIED / PENDING** until executed on target Windows hardware.

---

## 5. Phase 6B — Windows Build & Runtime Verification Status (`2026-12-06`)

- **Verdict:** **BLOCKED — `DEF-07 OPEN`** (Windows execution environment unavailable).
- **Observed Host Environment:** `Darwin arm64` (macOS `26.7.1`), which cannot natively build or execute `AntiMatrixBilling.exe` or validate Windows `WinError 32` / `%APPDATA%` / Visual C++ Redistributable runtime behavior.
- **Required External Environment to Close `DEF-07`:**
  1. **OS:** Windows 10 (64-bit, 21H2+) or Windows 11 (64-bit) — physical machine or VM.
  2. **Toolchain:** Python 3.11 (64-bit), `pip`, `pyinstaller`, Microsoft Visual C++ Redistributable 2015–2022 (`x64`), and repository `requirements.txt`.
  3. **Execution:** Run `pyinstaller packaging/pyinstaller.spec --distpath dist --workpath build --clean`, launch `.\dist\AntiMatrixBilling\AntiMatrixBilling.exe` from a clean non-repository directory (e.g. `C:\Users\Test\Desktop\`) with disposable `APP_DATA_DIR`, execute all 11 Phase 6B checks (startup, login, Traditional & Fast DB init/isolation, 1 disposable sale in each mode, print, Data Import CSV+XLSX, backup/restore pool disposal), and capture build/runtime logs.
