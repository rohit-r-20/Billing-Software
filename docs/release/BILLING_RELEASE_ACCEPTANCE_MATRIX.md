# Anti-Matrix Billing V2 — Release Acceptance Matrix

**Audit Date:** 2026-12-03  
**Git Baseline:** `main` @ `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` (+ uncommitted MVP & B2.4 changes; Audit-Only)  
**Host Tested:** macOS `26.7.1` (`arm64`, 16 GB RAM, Chromium `offscreen` QPA plugin)

**Status Legend:**
- **PASS** — Independently verified by direct code audit + automated test/benchmark execution in this session.
- **FAIL** — Concrete defect or test failure reproduced with evidence.
- **NOT TESTED** — Required hardware, OS (`Windows`), interactive GPU display, or excluded test environment unavailable in this session.
- **BLOCKED** — Blocked by another defect/dependency (`DEF-*`).

---

## 1. Approved MVP Module Acceptance Matrix

| MVP Module / Sub-Area | Backend / Service Logic | Database & Schema | Desktop IPC (`web_bridge.py`) | UI (`index.html` / `app.js`) | Overall Gate Status | Key Evidence & Blocking Defects |
|---|---|---|---|---|---|---|
| **A1. Purchase Entry & Line Calculations (`Decimal`, GST/Non-GST, Landed Cost, WAC)** | **PASS** | **PASS** | **PASS** | **FAIL** (`DEF-12`) | **FAIL** | Backend `10/10` + E2E verified; UI grid checks scalar `p.barcode`/`p.code` vs `p.barcodes`/`p.sku`, lacks `purchase_type` header selector (`Non-GST`), omits `UPI`/`CARD` (`DEF-12`). |
| **A2. Supplier Selection & Validation** | **FAIL** (`DEF-09`) | **PASS** | **PASS** | **PASS** | **FAIL** | `_validate_supplier_account` & `save_purchase_voucher` reject `"Sundry Creditors"` / lowercase `"creditor"` (`DEF-09`, reproduced `PUR_SUNDRY_CREDITORS`). |
| **A3. Stock Inward, Supplier Payable, Purchase Register & Print** | **PASS** | **PASS** | **PASS** | **FAIL** (`DEF-19`) | **FAIL** | Query/register/AP ledger work in `tests/traditional/`; `format_purchase_voucher_html` omits `html.escape()` (`DEF-19`). PDF `₹` font broken (`DEF-19`). |
| **A4. Purchase Modify & Purchase Return (Debit Note)** | **FAIL** (`DEF-08`) | **PASS** (`012`) | **FAIL** (`DEF-08`) | **FAIL** (`DEF-08`) | **FAIL** | Missing `modify_purchase_voucher`/`create_purchase_return` in `TraditionalProductService` & `web_bridge.py`; Return/Modify UI routes to Fast DB (`DEF-08`). |
| **B1. Sales Entry, Tax Calculation & Payment Routing (Cash/Bank/UPI/Credit)** | **PASS** *(backend)* / **FAIL** *(JSON float)* | **PASS** | **FAIL** (`DEF-01`) | **FAIL** (`DEF-01`, `DEF-18`) | **FAIL** | Sending fractional price `42.5` from UI crashes with `TypeError: cannot be passed as float` (`DEF-01`, reproduced); `#vch-payment-method` omits explicit `UPI`/`CARD` (`DEF-18`); header-only GST & independent CGST/SGST rounding (`DEF-15`). |
| **B2. Customer Selection, AR Outstanding & Receipts (`B2.4` Canonical Debtor)** | **PASS** | **PASS** | **PASS** | **PASS** | **PASS** | All 5 Debtor types (`Debtor`, `Both`, `DEBTOR`, `Sundry Debtors`, `Customer`), immediate `CASH`/`BANK` invoices, unapplied return credits, walk-in returns, & read-only reports verified (`30/30` + `152/152`). |
| **B3. Sales History, Sales Return, Credit Application, Refunds & Sales Modify** | **PASS** *(backend returns/refunds)* / **FAIL** (`DEF-16`) | **PASS** (`011`..`017`) | **FAIL** (`DEF-08`) | **FAIL** (`DEF-08`) | **FAIL** | `get_sale_invoice` & `audit_sales_invoices_payment_status` omit returns/credit allocations (`DEF-16`); Sales Return/Modify/Refund/Cancel have no `traditional_*` IPC or UI (`DEF-08`, `DEF-20`). |
| **C1. Quotation Entry, Editing, Snapshot, Atomic Conversion & Print** | **PASS** *(service)* / **FAIL** (`DEF-17`) | **PASS** (`018`) | **FAIL** (`DEF-01`, `DEF-17`) | **FAIL** (`DEF-01`, `DEF-02`) | **FAIL** | Backend atomic single-tx conversion `6/6` passes cleanly; UI fractional prices crash (`DEF-01`), Print broken via wrong iframe ID `#print-purchase-voucher-frame` (`DEF-02`), & `acceptQuotation` skips expiry check (`DEF-17`). |

---

## 2. Architecture, Database, Security, Performance & Release Gates

| Release Gate | Status | Observed Evidence / Blockers |
|---|---|---|
| **G1. Traditional Database & Migrations (`001 -> 018`, Downgrade `base`)** | **PASS** *(with cutover note `DEF-06`)* | Disposable `upgrade head` -> `48` tables, `integrity=[('ok',)]`, `fk_errors=0`; symmetric `downgrade base` -> clean; `009 -> 018` clone upgrade idempotent (`DEF-06`: requires offline `scripts/backfill_sales_invoice_items.py` for prod invoice `001`; `DEF-22`: Postgres `==` check & `Account.opening_balance` `Decimal` import). |
| **G2. Production DB Safety & Baseline Integrity** | **PASS** | `data/anti_matrix_billing.db` (`bdd99c65...`, `integrity=ok`, `fk=0`), `data/traditional_billing.db` (`bd75b7ef...`, `009_merge_config_and_payments`, `integrity=ok`, `fk=0`), `backups/pristine_traditional_billing.db` (`bd75b7ef...`). Zero writes performed. |
| **G3. Automated Tests — Traditional (`tests/traditional/`)** | **FAIL** *(historical failures `DEF-27`)* | **`775 passed, 4 failed`** (`779` collected). Zero new product regressions; `4` pre-existing legacy pre-Purchase/pre-010/013 stub failures (`DEF-27`). |
| **G4. Automated Tests — Fast Billing (`tests/fast_billing/`) & Staging (`tests/staging/`)** | **PASS** | `tests/fast_billing/`: **`7 passed`** (`0.47s`); `tests/staging/`: **`17 passed`** (`7.89s`). |
| **G5. Automated Tests — Root UI/Desktop (`tests/test_*.py`)** | **FAIL** (`DEF-04`, `DEF-13`, `DEF-28`) | **`577 passed, 5 failed, 15 skipped`** (`597` ran); **`15` tests crashed** (`SIGSEGV` exit 139 under `offscreen` at `desktop/main_window.py:160`, `DEF-04`). Plus `5` files (`test_p29*`, `test_p210*`, `test_p215*`, `test_p216*`) excluded by `pytest.ini` (`NOT TESTED` by pytest). |
| **G6. Automated Tests — Frontend JS (`tests/*.js`) & Syntax** | **PASS** | All **8 JS test suites (`49/49` assertions)** pass under Node `v26.12.1`; all `7` core `.js` files pass `node --check`. |
| **G7. Financial Accounting & Double-Entry Precision (`Decimal`, GL, Trial Balance, AR)** | **PASS** *(Traditional AR/Customer)* / **FAIL** *(Supplier Creditor & Invoice GST/Return parity)* | Core services contain `0` floats, enforce `DR == CR`, reconcile AR & Ageing (`0.00` diff). Blocked cleanly by `DEF-01` (UI float), `DEF-09` (Creditor aliases), `DEF-15` (Sales GST), `DEF-16` (`get_sale_invoice`), `DEF-21` (Dashboard `branch_id`/cancelled). |
| **G8. Security & RBAC** | **FAIL** (`DEF-05`, `DEF-11`, `DEF-14`, `DEF-25`) | Fast Billing empty-hash fallback (`DEF-05`), unauthenticated `createCompany` & ~20 Cashier-accessible Fast slots (`DEF-11`), cross-mode session synthesis & headless token self-read (`DEF-14`), logged scanner tokens (`DEF-25`), arbitrary `exportVoucherPdf` path (`DEF-19`). |
| **G9. Packaging, Dependencies & Frozen Launch** | **FAIL** (`DEF-03`, `DEF-07`, `DEF-31`) | `requirements.txt` & `pyinstaller.spec` omit `bcrypt` and `css/`, `qwebchannel.js`, `desktop/static/`, `db/migrations/` (`DEF-07`); Traditional Alembic resolves relative to CWD (`DEF-03`); `.venv` split Python 3.11 / 3.14 (`DEF-31`). |
| **G10. Performance (Query Counts & Startup on Dev Host)** | **FAIL** *(N+1 / Unbounded hotspots `DEF-23`)* | List views optimized (`1–4` queries); however receipts (`53q`), supplier bills (`28q`), receivables (`101q`), and AR reconciliation (`277q` for `25` rows) exhibit severe N+1 scaling (`DEF-23`), plus 32-screen / 44-modal DOM & 38 eager service imports (`DEF-24`). |
| **G11. Real 2 GB Total System RAM Validation** | **NOT TESTED** | Host has 16 GB RAM (`17,179,869,184` bytes); `~298.6 MB` measured in `offscreen` mode excludes OS overhead (~1.5–1.8 GB on Windows 10/11), GPU textures, and live load growth. Real 2 GB hardware/VM test required before release sign-off. |
| **G12. macOS Platform Validation** | **PARTIAL / FAIL** (`DEF-04`, `DEF-03`, `DEF-07`) | Service logic & `offscreen` WebEngine load verified on macOS 26.7.1; `offscreen` QPA segfaults at `desktop/main_window.py:160` (`DEF-04`); non-CWD frozen launch fails (`DEF-03`); PyInstaller macOS `.app` bundle build/smoke test not executed (`NOT TESTED`). |
| **G13. Windows (`win32`) Platform Validation** | **NOT TESTED** (`DEF-10`, `DEF-25` risk identified) | No Windows host available; `BackupService.restore_from_file()` missing `self.db.dispose()` risks `WinError 32` (`DEF-10`), `db/database.py:595` raw path URI risk (`DEF-25`), and Win32 `ctypes` / printing / WebView2/WebEngine untested. |

---

## 3. Release Decision Recommendation

**RELEASE VERDICT: `NO-GO (HOLD — REQUIRES TARGETED REMEDIATION & PLATFORM VERIFICATION)`**

Do **not** package or ship a production release until **Phase 1–4** of [BILLING_REMEDIATION_PLAN.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_REMEDIATION_PLAN.md) (`DEF-01`..`DEF-14`, plus 2 GB VM & Windows smoke validation) are executed cleanly and verified.

---

## 4. Phase 1 Follow-Up Status Delta (2026-12-04 — Historical Baseline Preserved Above)

| Gate / Scope Item | Post-Follow-Up Status | Updated Evidence & Remaining Open Gates |
|---|---|---|
| **`DEF-01` (Decimal IPC)** | **PASS** *(Audited & Accepted)* | Verified across 12 Traditional JSON endpoints and Sales/Purchase/Quotation DB persistence. |
| **`DEF-05` (Password Security)** | **PASS** *(Audited & Accepted)* | Fail-closed `core/security.verify_password()` + `hmac.compare_digest()`; Fast Billing user hashes verified PBKDF2. |
| **`DEF-04` (Window Handling)** | **PASS *(macOS)* / NOT TESTED *(Win32)*** | Native Cocoa `10/10` pass; offscreen `test_remove_duplicate_window_controls.py` `5/5` pass; offscreen `test_enforce_maximized_window.py` `8/9` pass (no crash; virtual `800x600` width fails `> 800`); Windows runtime `NOT TESTED`. |
| **`DEF-03` (Migration Safety)** | **FIXED — READY FOR INDEPENDENT RE-AUDIT** | `BackendBridge.__init__()` no longer triggers migrations; `ensure_initialized()` distinguishes fresh vs head vs `<head` existing DBs (fails closed); `run_controlled_cutover()` requires verified backup + `scripts/backfill_sales_invoice_items.py`; `data/traditional_billing.db` post-incident state (`8d4ee9f2...`) and forensic copy (`backups/forensic_traditional_billing_20261204_090017.db`) preserved untouched; `backups/pristine_traditional_billing.db` intact (`bd75b7ef...`). |
| **`DEF-02` (Quotation Printing)** | **FIXED — READY FOR INDEPENDENT RE-AUDIT** | Dynamic browser print `<title>` (`Quotation ...`), `traditional_printQuotationPdf()` + `PrintingService.generate_pdf_quotation()`, modal close state cleanup, zero Purchase Voucher leakage. |
| **`DEF-12` (Purchase UI)** | **FIXED — READY FOR INDEPENDENT RE-AUDIT** | `Non-GST` toggle refreshes rendered per-row `.pur-row-taxable`/`.pur-row-total`/`.pur-row-tax-rate` immediately; `#pur-purchase-type-group` hidden & disabled in Fast Purchase mode; `barcodes[]`/`sku`/`alias` lookup & `UPI`/`CARD`/`NEFT`/`RTGS`/`CHEQUE` modes verified. |
| **Overall Release Readiness** | **`NO-GO / HOLD`** | Phase 1 awaits independent re-audit; Phases 2–7 (`DEF-06`..`DEF-11`, `DEF-13`..`DEF-33`), prod DB restoration decision from `pristine_traditional_billing.db`, Windows runtime, and 2 GB RAM hardware validation remain open.

---

## 5. Phase 1 Final Migration Safety Remediation Delta (2026-12-04)

| Gate B Item | Status (Implementation Complete — Pending Final Re-Audit) | Evidence Summary |
|---|---|---|
| **Partial Sales Invoice-Item Backfill Detection & Atomic Cutover** | **FIXED — PENDING FINAL INDEPENDENT RE-AUDIT** | Per-invoice inspection (`_inspect_sales_invoice_backfill_sqlite`, `_is_invoice_backfill_complete`), live GST/IGST & `sales_return_items.invoice_line_id` FK compatibility, fail-closed `run_backfill=False` & rollback inside `session_scope()`, post-backfill `parity_verified` check (`10/10` pass in `test_phase_1_migration_safety_final.py`). |
| **WAL-Aware Backup Creation & Verification** | **FIXED — PENDING FINAL INDEPENDENT RE-AUDIT** | Online `backup(pages=-1)` standalone `DELETE`-mode snapshots, committed-WAL inclusion vs uncommitted-write exclusion, canonical `_compute_logical_snapshot_sha256()`, bounded lock check, non-empty backup `-wal` rejection, zero sidecar creation on quiescent WAL sources, `expected_source_path=db_path` enforced on `create_backup=True` (`10/10` pass in `test_phase_1_migration_safety_final.py`). |

---

## 6. Phase 1 Final Rejection Remediation Delta (2026-12-04)

| Closure Finding | Status (Pending Final Independent Re-Audit) | Evidence Summary |
|---|---|---|
| **Finding 1: Live `save_sale_invoice()` Financial Contract (`amount` vs `gross_amount`, pre-tax JSON vs post-tax DB `line_total`)** | **RESOLVED & ACCEPTED (`2026-12-04`)** | Verified via [PHASE_1_FINAL_INDEPENDENT_REAUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FINAL_INDEPENDENT_REAUDIT.md) against `TraditionalProductService.save_sale_invoice()` (fractional rounding `tea/sugar` `100%` parity, zero tax-inclusive pricing, UUID/tax/return-FK preservation, fail-closed rejection on corrupted/ambiguous rows). |
| **Finding 2: Cross-Company `Item.id` Linkage Isolation** | **RESOLVED & ACCEPTED (`2026-12-04`)** | Company-scoped `valid_items_by_company` quarantines foreign `Item.id` (`CROSS_COMPANY_ITEM_ID`) without duplicate-name relinking while preserving same-company active/inactive and deleted/`UNKNOWN_ITEM_ID` soft-links; adversarial Company B probe blocked cleanly. |
| **Finding 3: Half-Cutover `018` Startup Fail-Closed Guard (`ensure_initialized()`)** | **RESOLVED & ACCEPTED (`2026-12-04`)** | `ensure_initialized()` and `app.py` (`sys.exit(1)`) fail closed when `invoices_requiring_backfill > 0` or `invoices_invalid_count > 0`; `BackendBridge.__init__()` triggers zero migrations (`17/17` targeted + `55/55` Fast/config). |

---

## 7. Phase 1 Formal Closure Status (`2026-12-04` — Distinct from Overall Release Readiness)

| Governance / Gate Item | Formal Closure Status | Details & Boundaries |
|---|---|---|
| **Phase 1 Scope (`DEF-01`..`DEF-05`, `DEF-12`, Findings 1–3)** | **`PHASE 1 CLOSED — ACCEPTED`** | Independent verdict **`ACCEPTED`** ([PHASE_1_FINAL_INDEPENDENT_REAUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FINAL_INDEPENDENT_REAUDIT.md)); formal closure recorded in [PHASE_1_FORMAL_CLOSURE.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FORMAL_CLOSURE.md). Historical baselines in Sections 1–6 preserved intact. |
| **Overall Product Release Readiness** | **`NO-GO / HOLD`** | Phase 1 acceptance applies strictly to Phase 1 migration-safety and critical remediation scope and does **not** constitute full application release readiness; Phases 2–7 remain open. |
| **Historical DB Hash-Lock Test Failures (`4` cases)** | **KNOWN HISTORICAL BASELINE MISMATCHES (FAIL — NOT NEWLY PASSING)** | `test_production_database_isolation_check` (Suite 2: `26 passed, 1 failed`) and `test_web_bridge_traditional_sales_ipc_print_and_prod_isolation`, `test_classification_remediation_production_dbs_untouched`, `test_production_databases_unchanged_readonly` (Suite 4: `115 passed, 3 failed`) remain failing solely because `data/traditional_billing.db` retains its post-incident SHA-256 (`8d4ee9f2... != bd75b7ef...`). |
| **Invalid-JSON Diagnostic Limitation (`_inspect_sales_invoice_backfill_sqlite`)** | **NON-CRITICAL FOLLOW-UP** | On `0`-line unbackfilled invoices with invalid JSON lines (e.g., `CROSS_COMPANY_ITEM_ID`), preflight sets `invoices_requiring_backfill > 0` while `invoices_invalid_count` stays `0` until `backfill_sales_invoice_items(dry_run=True)` runs (`quarantined=1`). Fail-closed startup and cutover blocking still work cleanly. |
| **Windows Packaging & Runtime (`G9`, `G13`)** | **OPEN RELEASE GATE (`NOT TESTED`)** | Windows runtime, Win32 paths/handles (`DEF-10`, `DEF-25`), and frozen PyInstaller packaging remain unverified and required prior to production release. |
| **Genuine 2 GB Total System RAM Validation (`G11`)** | **OPEN RELEASE GATE (`NOT TESTED`)** | Measured only in `offscreen` mode on a 16 GB macOS arm64 host; physical/VM 2 GB RAM validation remains required prior to production release. |
| **Traditional DB Restoration (`data/traditional_billing.db`)** | **UNAUTHORIZED & SEPARATE** | Restoring `data/traditional_billing.db` (`8d4ee9f2...`) from `backups/pristine_traditional_billing.db` (`bd75b7ef...`) is **not** authorized by Phase 1 closure and requires separate explicit operational approval. |
