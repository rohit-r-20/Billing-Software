# Phase 4 — Security & Release-Hardening Remediation Report

## Scope
Targeted remediation of `DEF-05`, `DEF-11`, `DEF-10`, `DEF-13`, and `Float vs Decimal` technical decision documentation, using disposable SQLite databases only with zero protected DB writes and zero schema migrations. *(Does not claim overall production readiness; Windows runtime/packaging and 2 GB RAM validation remain open release gates.)*

---

## 1. `DEF-05` — Authentication & Credential Hardening
- **Audit Findings:**
  - `core/security.py` `verify_password()` already enforced PBKDF2-HMAC-SHA256 (`100000` iterations, `salt$hash`) and failed closed on empty, missing, plaintext, or malformed hashes.
  - However, `hash_password("")` silently returned `""`, `CompanyService.create_company()` allowed empty administrator passwords (`""`), and there was no explicit migration method for legacy user rows with empty/plaintext `password_hash`.
- **Remediations:**
  - `core/security.py`: Updated `hash_password()` to raise `ValueError("Password cannot be empty.")` on empty/blank input, and added `is_legacy_or_unhashed_password()`.
  - `services/company_service.py`: Updated `create_company()` to require a non-empty administrator password; added `change_user_password()` (verifies old PBKDF2 hash, rejects weak/default passwords) and `migrate_legacy_user_password()` (explicit migration path for legacy unhashed/empty records without overwriting valid PBKDF2 hashes or accepting plaintext at login).

---

## 2. `DEF-11` — Fast Billing IPC Authorization Matrix
- **Remediations (`desktop/web_bridge.py`):**
  - `createCompany`: Enforces `_require_authorized_role("Administrator")` whenever at least one company already exists (preserving initial empty-DB onboarding while blocking post-onboarding unauthenticated/non-Admin creation).
  - `importLocalStoragePayload`: Enforces `_require_authorized_role("Administrator")`.
  - `setDailyDiscount`, `setCustomerCategoryDiscounts`, `saveSupplier`, `createPurchaseVoucher`, `modifyPurchaseVoucher`, `createPurchaseReturn`, `createSalesReturn`, `recordStockAdjustment`, `recordStockTransfer`: Enforce `_require_authorized_role("Administrator", "Manager", "Store Manager")` and return fail-closed `PermissionError` payloads (`authenticated: False`).
  - `createSaleInvoice`: Allows `("Administrator", "Manager", "Store Manager", "Cashier")` for POS billing.

---

## 3. `DEF-10` — Backup & Restore Pool Disposal
- **Audit Finding:** `BackupService.restore_from_file()` closed `self.traditional_db` before file replacement/rollback, but never disposed `self.db` (Fast Billing `DatabaseManager` SQLAlchemy pool), creating `[WinError 32]` file-lock risks on Windows. Similarly, `DatabaseManager.restore_database()` opened `self.get_connection()` without disposing the SQLAlchemy pool first.
- **Remediations:**
  - `db/database.py`: Updated `restore_database()` to call `self.dispose()` before opening direct `sqlite3` backup/restore connections.
  - `services/backup_service.py`: Updated `restore_from_file()` to call `self.db.dispose()` before `_cleanup_sqlite_sidecars()` / `_atomic_copy_file()` on `"fast_db"` and during rollback, ensuring both Fast and Traditional pools are released cleanly and reopen without error.

---

## 4. `DEF-13` — Fast Billing Sales Return Workspace Diagnosis
- **Root Cause Confirmed:** `tests/test_p2d3_sales_return_workspace.py:81` (`authenticate_and_dashboard()`) explicitly sets `activeBillingMode = 'traditional'; openTabs.add('traditional');` in its own test fixture, then invokes `submitSalesReturnWorkspace()` expecting Fast Billing `db_manager` writes. After Phase 2 fixed `app.js` to route `activeBillingMode === "traditional"` strictly to `traditional_createSalesReturn` (preventing cross-DB leaks), that stale fixture correctly failed to hit Fast Billing.
- **Verification:** Added `test_def13_genuine_fast_billing_sales_return_restores_stock` in `tests/test_phase_4_security_release_hardening.py` proving that in genuine Fast Billing mode, `createSalesReturn` restores `stock_balances` (`5.0 -> 8.0`) and `stock_movements` cleanly.

---

## 5. Technical Decision Note — Fast Billing `float` vs `Decimal` *(Owner Decision Pending)*
- **Current State:** Fast Billing stores monetary/qty columns as SQLite `REAL` (`float`) and computes taxes/totals in `services/tax_service.py` / `services/billing_service.py` using Python `float` + `round(..., 2)` + `1e-6` stock tolerances.
- **Risks:**
  1. Binary floating-point representation (`0.1 + 0.2 != 0.3`) can introduce 1-paisa rounding drift across multi-line GST splits or large-volume aggregations.
  2. SQLite `REAL` affinity does not guarantee exact fixed-point decimal serialization without explicit string/`INTEGER` (paise) storage.
- **Compatibility & Migration Impact:**
  - Converting Fast Billing in-place would alter `TaxService`, `BillingService`, `PurchaseService`, `InventoryService`, `ReportingService`, `VoucherPrintService`, and all existing Fast Billing test assertions expecting `float` / `REAL`.
  - Existing production `data/anti_matrix_billing.db` records (`sales_vouchers`, `sales_voucher_items`, `payments`) would require a deterministic backfill/reconciliation check if migrated to scaled integers or `NUMERIC`/text-Decimal columns.
- **Recommended Safe Transition Strategy:**
  1. Keep `float` + `round(..., 2)` for Fast Billing POS v2 stability now (no mid-phase rewrite).
  2. In a dedicated future milestone: introduce `Decimal` arithmetic inside `TaxService` / `BillingService` with explicit `float()` boundary serialization only at legacy UI/DB boundaries, then migrate storage to integer paise or `NUMERIC` with a verified Alembic/SQLite migration + reconciliation gate.
- **Status:** **OWNER DECISION PENDING** (keep `float` for v2 vs. schedule Decimal migration).

---

## 6. Verification Results (Post-Final-Edit)
- **Compilation:** `.venv/bin/python -m py_compile core/security.py services/company_service.py db/database.py services/backup_service.py desktop/web_bridge.py` passed.
- **Phase 4 Suite (`tests/test_phase_4_security_release_hardening.py`):** **5 passed, 0 failed** (`0.82s`).
- **7-Suite Security, Backup, Fast Billing & Migration Regression (`pytest`):** **58 passed, 0 failed** (`5.80s`) across `test_phase_4_security_release_hardening.py`, `test_phase4_security_and_authorization.py`, `test_backup_restore.py`, `test_phase_3_fast_billing_pos.py`, `test_fast_billing_e2e_integration_qa.py`, `test_separate_traditional_and_fast_billing.py`, and `test_data_import_migration_centre.py`.
- **Pre-existing UI Baseline Note:** `tests/test_login_first_and_dashboard_isolation.py` (run prior to `_seed_fast_env` update) had 2 pre-existing failures (`test_startup_app_js_routes_to_login` checking `app.js.endswith('showScreen("view-login");')` and `test_dashboard_initializes_after_authentication` `hasClock`).
- **Protected Databases (Read-Only):** All 4 protected DBs verified unchanged (`integrity_check=ok`, `fk_violations=0`).
