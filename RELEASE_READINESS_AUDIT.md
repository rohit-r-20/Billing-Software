# Anti-Matrix Billing V2 — Consolidated Release-Readiness Audit

**Audit Date:** `2026-12-05`  
**Audit Mode:** Read-Only Consolidated Audit (zero production DB writes, zero schema migrations, zero source/test modifications)

---

## Overall Verdict: **CONDITIONAL GO (Staging / Controlled Pilot) — NO-GO for General Production Release**

Core Traditional Billing, Fast Billing POS, Data Import Centre, and Phase 4 security/backup hardening pass all automated backend, IPC, RBAC, financial reconciliation, and cross-engine isolation tests on macOS disposable SQLite databases (**89 passed, 0 failed** in the consolidated 9-suite audit run; **263 passed, 7 historical hash-lock failures** in the Phase 2 16-suite Traditional regression).  
**Production release remains blocked** by unexecuted external environment gates (Windows packaging/runtime, genuine 2 GB RAM validation, real BUSY/Tally sample certification) and unresolved owner policy decisions.

---

## 1. Architecture & Isolation
- **Engine & DB Separation:** Verified strict separation between Traditional Billing (`db/traditional_database.py` / SQLAlchemy / Alembic head `018_add_quotations` / `Decimal`) and Fast Billing (`db/database.py` / SQLite `REAL` / `float`). Zero cross-DB fallback paths remain in Sales Return, Purchase Return, Purchase Entry, or `VoucherPrintService`.
- **IPC Boundaries & RBAC (`desktop/web_bridge.py`):**
  - Traditional slots enforce `_require_traditional_session()` / `_require_authorized_role()` and `_require_authorized_company()`.
  - Fast Billing POS/Master/Purchase/Inventory/Import slots enforce `_require_authorized_role(...)` (`createSaleInvoice` allows `Cashier`; Master, Modify, Purchase, Inventory, and `createCompany` post-onboarding restrict to `Administrator` / `Manager` / `Store Manager`; `importLocalStoragePayload` restricts to `Administrator`).
- **Import Engine Isolation (`services/data_import_engine.py`):** Verified `destination_engine="fast_billing"` writes strictly to Fast DB (`suppliers`, `items`) and rejects Traditional-only categories (`ledgers`, etc.).
- **Atomicity, Idempotency & Concurrency:** Verified idempotent replay (`idempotency_key`) in Traditional Sales, Purchase, Purchase Return, and Fast Billing `create_sale_invoice()`, atomic rollback on closed period / insufficient stock, and concurrent invoice numbering via `VoucherSequence` / `voucher_sequences`.

---

## 2. Financial & Inventory Integrity
- **Traditional Billing:**
  - Canonical creditor parity (`DEF-09`) verified across Purchase save, Supplier lookup, Supplier Payment, Payables Report, and AP Reconciliation.
  - Total-tax-first CGST/SGST (`sgst = total_tax - cgst`) + line-sum delta sync verified (`DEF-15`).
  - `get_sale_invoice()`, `audit_sales_invoices_payment_status()`, and `VoucherPrintService` delegate invoice outstanding to `get_customer_invoice_outstanding()` (`DEF-16`, `DEF-20`).
  - Complete Traditional Purchase Return (Debit Note) lifecycle (`record_purchase_return_journal`, atomic `record_purchase_return`, `create_purchase_return`, `get_supplier_bills_for_payment`, `reconcile_supplier_ap`, `VoucherPrintService`, `WebBridge`).
  - **Independent GL-to-Subledger Reconciliation:** Verified `reconcile_customer_ar() == BALANCED` (`diff = 0.00`), `reconcile_supplier_ap() == BALANCED` (`diff = 0.00`), and `audit_sales_invoices_payment_status() == CLEAN` on persisted E2E disposable DBs.
- **Fast Billing POS:**
  - Verified barcode lookup, fractional qty, discounts, `L/GST`/`I/GST`, `CASH`/`UPI`/`CARD`/`BANK`/`SPLIT` payments, `modify_sale_invoice()`, `create_sales_return()`, `actual_company_id` negative-stock enforcement, and `delete_sale_invoice()` fail-closed (`PermissionError`).
- **Unverified / Intentionally Unexposed Operations (Fail-Closed):**
  - Traditional `cancel_sale_invoice()` (`services/traditional_product_service.py:2829`): Does not restore deducted `StockBalance` or reverse `inv.journal_id` in GL. Remains unexposed in UI/IPC.
  - Traditional `cancel_sales_return()` (`services/traditional_product_service.py:2956`): Reverses GL & invoice status, but does not deduct back restored inventory (`STOCK_RET`). Remains unexposed in UI/IPC.
  - Traditional Purchase Modify (`openModifyPurchaseWorkspace` / `openModifyPurchaseVoucher` in `app.js`): Intentionally fail-closed to protect WAC (`Item.cogs_amount`) and `PurchasePriceHistory`.

---

## 3. Security & Data Protection
- **Authentication (`DEF-05`):** `core/security.py` enforces PBKDF2-HMAC-SHA256 (`100000` iterations, `salt$hash`), rejects empty passwords in `hash_password()` and `CompanyService.create_company()`, rejects plaintext/empty/malformed hashes at login, and provides explicit `change_user_password()` + `migrate_legacy_user_password()`.
- **Backup & Restore (`DEF-10`):** `DatabaseManager.restore_database()` and `BackupService.restore_from_file()` now dispose both `self.db.dispose()` (Fast DB SQLAlchemy pool) and `self.traditional_db.close()`, clean `-wal`/`-shm` sidecars, verify SHA-256 & `PRAGMA integrity_check`, and roll back on failure.
- **Data Import Security:** `data_import_parsers.py` enforces pre-decode Base64 size limits, `sanitize_csv_export_cell()` CSV formula-injection neutralization, and `_safe_parse_xml_bytes()` XML depth/size guards (`defusedxml` / `ET` hardening).
- **Protected Databases (Read-Only Verified):** All 4 protected files remain unmodified with `integrity_check=ok` and `fk_violations=0`:
  - `data/traditional_billing.db`: `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae`
  - `backups/forensic_traditional_billing_20261204_090017.db`: `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae`
  - `backups/pristine_traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3`
  - `data/anti_matrix_billing.db`: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd`

---

## 4. Windows & Low-Resource Readiness *(UNVERIFIED ON TARGET HARDWARE)*
- **Packaging Inspection Findings (`DEF-07`):**
  - `anti_matrix_billing.spec` (root) is outdated and omits `js/`, `desktop/qwebchannel.js`, `traditional_alembic.ini`, `traditional_migrations/`, `assets/`, `sqlalchemy`, `alembic`, `cryptography`, and `services.traditional_*`.
  - `packaging/pyinstaller.spec` is the active candidate spec, **but** omits `db/migrations` (Fast Billing SQLite migrations), `openpyxl` (XLSX Data Import), and `hiddenimports` for `services.data_import_engine`, `services.data_import_parsers`, `services.traditional_product_service`, `services.traditional_customer_service`, `services.traditional_quotation_service`.
  - `requirements.txt` omits `openpyxl` (and `bcrypt` if retained for legacy compatibility).
- **Reproducible Windows Test Plan (To Execute on Windows 10/11 x64):**
  1. Update `packaging/pyinstaller.spec` (`db/migrations`, `openpyxl`, missing `services.*` hiddenimports) and build via `pyinstaller packaging/pyinstaller.spec --clean`.
  2. Launch packaged `.exe` from a non-repo working directory (`C:\Users\Test\Desktop\`) with empty `%LOCALAPPDATA%` to verify `DEF-03` (`traditional_migrations` & `db/migrations` run cleanly).
  3. Execute full Fast Billing POS bill -> thermal/A4 PDF print -> Traditional Sales & Purchase Return -> Full Backup & Restore (`WinError 32` pool disposal test) -> XLSX/Tally XML Data Import.
- **Genuine 2 GB RAM Validation Plan (To Execute on 2 GB RAM Windows VM / Hardware):**
  - **Target Thresholds:** Cold startup to Login screen `<= 12s`; idle RSS `<= 350 MB`; peak RSS during PyQtWebEngine + PDF preview + 1,000-row XLSX import `<= 900 MB`; POS barcode scan-to-cart response `<= 250 ms`; zero OOM / WebEngine renderer crashes across 50 consecutive invoices.

---

## 5. Data Migration Certification
- **Verified (Synthetic Fixtures):** CSV, XLSX (including worksheet selection & mapping templates), and Tally XML (nested multi-line `<VOUCHER>` + `<ALLINVENTORYENTRIES.LIST>`) parsers and `DataImportMigrationEngine` pass all 16 tests in `tests/test_data_import_migration_centre.py` + `test_fast_billing_data_import_compatibility`.
- **Unverified (Real-Source Certification Pending):** Zero anonymised live exports from **Tally / TallyPrime** (`T1`–`T4`) or **BUSY** (`B1`–`B2`) exist in the repository (`BUSY_TALLY_SAMPLE_EXPORT_REQUIREMENTS.md`). Real-source certification remains **OPEN** until customer/QA sample exports are supplied and tested.

---

## 6. Outstanding Owner Decisions Register

| ID | Topic | Options | Current Safe Default | Status |
|---|---|---|---|---|
| **DEC-01** | `cancel_sale_invoice()` & `cancel_sales_return()` reversal policy | (A) Implement atomic GL + Stock reversal (`REVERSAL` / `STOCK_OUT` check); or (B) Permanently disallow cancellation on posted invoices (Credit Note only) | Fail-closed (unexposed in UI/IPC) | **OWNER DECISION PENDING** |
| **DEC-02** | Fast Billing `float` vs `Decimal` arithmetic | (A) Keep `float` + `round(..., 2)` for v2 POS; or (B) Schedule phased `Decimal` / paise-integer migration | `float` + `round(..., 2)` preserved | **OWNER DECISION PENDING** |
| **DEC-03** | `DEF-27` historical `bd75b7ef...` hash-lock baseline in 7 legacy tests | (A) Update the 7 legacy test baselines to `8d4ee9f2...` (after archiving `009` baseline); or (B) Restore `data/traditional_billing.db` from `009` & re-run controlled migration | Preserved untouched (`7` known failures) | **OWNER DECISION PENDING** |
| **DEC-04** | Traditional Purchase Modify policy | Keep permanently disabled (Debit Note / new bill only) vs. allow edit on unallocated/unsold vouchers | Fail-closed in `app.js` | **OWNER DECISION PENDING** |

---

## 7. Exact Test Commands & Results (Verified in Phase 5)
- **Consolidated 9-Suite Audit Run:**
  ```bash
  .venv/bin/pytest \
    tests/traditional/test_phase_2_sales_and_purchase.py \
    tests/fast_billing/test_phase_3_fast_billing_pos.py \
    tests/test_phase_4_security_release_hardening.py \
    tests/test_data_import_migration_centre.py \
    tests/test_separate_traditional_and_fast_billing.py \
    tests/test_phase4_security_and_authorization.py \
    tests/test_backup_restore.py \
    tests/traditional/test_phase_1_rejection_remediation.py \
    tests/traditional/test_phase_1_migration_safety_final.py \
    -q --tb=short --show-capture=no --disable-warnings
  ```
  **Result:** **89 passed, 0 failed** in `24.15s`.
- **Previously Observed Baselines (Not Re-Run in Phase 5):**
  - Phase 2 16-suite Traditional regression: `263 passed, 7 failed` (`82.86s`; all 7 are `DEF-27` `bd75b7ef...` vs `8d4ee9f2...` hash-lock mismatches).
  - Pre-existing stale UI tests: `test_p2d3_sales_return_workspace.py` (`test_05` fixture sets `activeBillingMode='traditional'`), `test_login_first_and_dashboard_isolation.py` (`2` stale tail/clock checks).

---

## 8. Prioritized Release Closure Plan
1. **P0 (Owner Decisions):** Resolve `DEC-01` (cancellation policy), `DEC-02` (Fast Billing `float` vs `Decimal`), and `DEC-03` (`DEF-27` baseline disposition).
2. **P0 (Packaging & Windows Gate):** Fix `packaging/pyinstaller.spec` (`db/migrations`, `openpyxl`, missing `services.*` hiddenimports) and `requirements.txt`, build Windows `.exe`, and execute the Windows test plan.
3. **P0 (Low-Resource Gate):** Execute the 2 GB RAM Windows VM/hardware benchmark and verify RSS/latency targets.
4. **P1 (Data Migration Certification):** Obtain anonymised TallyPrime (`T1`–`T4`) and BUSY (`B1`–`B2`) exports per `BUSY_TALLY_SAMPLE_EXPORT_REQUIREMENTS.md` and certify real-source imports.
5. **P2 (UI Test Hygiene):** Clean up stale test fixtures (`DEF-13` `test_p2d3_sales_return_workspace.py:81`, `test_login_first_and_dashboard_isolation.py`) and `DEF-19` PDF `₹` font embedding (`DejaVuSans` / TTF) if needed for thermal/PDF Unicode rendering.
