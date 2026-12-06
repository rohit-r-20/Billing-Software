# Anti-Matrix Billing V2 — Post-MVP Independent Audit Report

**Audit Date:** 2026-12-03  
**Audit Mode:** Strictly Read-Only (Zero source edits, zero test edits, zero commits, zero production DB writes or migrations; all verification executed via `mode=ro&immutable=1` queries and disposable `tempfile` SQLite copies)  
**Repository Baseline (`HEAD`):** `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` (working tree uncommitted: 66 modified tracked files + untracked Phase 2/MVP migrations, services, tests, and docs)  
**Target Traditional Alembic Head:** `018_add_quotations`  

---

## Executive Summary of Findings

| Audit Area | Overall Rating | Key Outcome |
|---|---|---|
| **1. Production Safety & Backups** | **PASS (with incident audit note)** | Production DBs match documented baseline SHA-256 hashes identically; zero business data overwritten; Stage 3 accidental upgrade of `data/traditional_billing.db` cleanly restored from Nov 28 pristine snapshot (`009_merge_config_and_payments`). |
| **2. Traditional Purchase** | **PASS** (1 minor **WARNING**) | Decimal GST/IGST, freight/handling apportionment, landed cost, WAC, single stock inward, balanced GL, `PurchasePriceHistory`, idempotency, closed-period rollback, AP bill allocation guard, and branch isolation all verified. Minor warning: strict-case `account_type in ("Creditor", "Both")`. |
| **3. Traditional Sales** | **PASS with FAIL finding** | Cash/Bank/Credit GL separation, stock outward, Decimal GST/IGST/Non-GST, register & printing work cleanly; **HOWEVER, `FAIL`:** immediate-paid `BANK`/`CASH` sales with a registered customer `account_id` are misclassified as `UNPAID` in `TraditionalPaymentService.get_customer_invoice_outstanding()` & AR reconciliation. |
| **4. Separate Quotation Module** | **PASS** (1 minor **WARNING**) | Migration `018_add_quotations`, lifecycle states, zero pre-conversion side effects, immutable `acceptance_snapshot_json`, atomic `SaleInvoice` conversion (`strict_price=False`), concurrency/duplicate blocks, and exact-once stock/GL verified. |
| **5. Regression & Legacy Failures** | **PASS** | `58 passed` (MVP/perf/migrations/payments), `162 passed` (Phase 2F/accounting/inventory/auth/isolation), `41 passed` (Fast Billing & collections model). Re-verified all `4` failing legacy tests (`test_web_bridge_supplier_payment_lifecycle` + `3` historical tests) are obsolete pre-Migration-010/013 / pre-Purchase stub contracts, not MVP regressions. |
| **6. Performance & Low Memory** | **PASS (macOS dev) / NOT TESTED (2 GB & Windows)** | Lazy bridge (`15 -> 3`), single Alembic init (`_migrated_urls`), SQLite low-memory PRAGMAs (`cache_size = -4000`, `mmap_size = 0`), N+1 elimination (`<= 8` SQL), Chromium heap caps (`192 MB`), listener/timer fixes verified; physical 2 GB RAM & Windows UI **NOT TESTED**. |
| **7. Migration Safety (`010`–`018`)** | **PASS** | Disposable copy of `backups/pristine_traditional_billing.db` (`009`) upgraded cleanly to `018_add_quotations` (31 → 48 tables), backfilled idempotently via `scripts/backfill_sales_invoice_items.py` (`1` invoice, `1` line, `0` quarantined), and downgraded symmetrically (`018 -> 017 -> 009`, `31` tables). |
| **8. Financial Integrity** | **PASS with FAIL finding** | Purchase GL, WAC, AP settlement, Quotation conversion snapshot, GST, and closed-period rollbacks balance to exact Decimal; **FAIL** on AR subledger vs GL reconciliation (`reconcile_ar_ageing_with_gl` / `reconcile_customer_ar`) when registered customers have `CASH`/`BANK` `PAID` invoices. |

---

## 1. Production Safety & Database Integrity Audit

### 1.1 Findings & Classifications
- **Production Database Hashes & Revisions — `PASS`**
  - Read-only SHA-256 verification:
    - `data/anti_matrix_billing.db`: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (5,066,752 bytes, mtime `Nov 20 21:44:14 2026`, 40 tables).
    - `data/traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (602,112 bytes, mtime `Dec 3 07:51:30 2026`, 31 tables, `traditional_alembic_version = [('009_merge_config_and_payments',)]`).
    - `backups/pristine_traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (602,112 bytes, mtime `Nov 28 21:14:00 2026`, 31 tables, `traditional_alembic_version = [('009_merge_config_and_payments',)]`).
  - SQLite native integrity (`file:...?mode=ro&immutable=1`):
    - `PRAGMA integrity_check` = `ok` and `PRAGMA foreign_key_check` = `0` violations across `data/traditional_billing.db`, `backups/pristine_traditional_billing.db`, and `data/anti_matrix_billing.db`.
- **Restoration Investigation & Data Preservation — `PASS`**
  - `PHASE_2_19C_DATABASE_RESTORATION_FORENSIC_REPORT.md` confirms the pre-MVP baseline of `data/traditional_billing.db` (Nov 19, 2026) already had identical SHA-256 `bd75b7ef...` containing 1 company (`Anti - Matrix`), 1 branch, 3 accounts (`CASH`, `SALES`, `Arasu Traders`), 2 items (`Milk`, `chips`), and 1 sales invoice (`001`, `Arasu Traders`, `50`).
  - Read-only row counts on `data/traditional_billing.db` and `backups/pristine_traditional_billing.db` match 100%: `companies=1, branches=1, accounts=3, items=2, sales_invoices=1, journal_entries=0, stock_movements=0, supplier_payments=0`.
  - Conclusion: During Stage 3 offscreen testing, `traditional_db_manager` had been mis-patched using `_db_url` instead of `_url` (per `MVP_PROGRESS.md`), causing a schema upgrade on `data/traditional_billing.db`; byte-for-byte restoration from `backups/pristine_traditional_billing.db` completely reversed that incident with **zero production data lost or overwritten**.
- **Git & Test Isolation Guards — `PASS` (with `WARNING` on uncommitted tree)**
  - `git rev-parse HEAD`: `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` (no unauthorized commits; 66 modified tracked files + untracked Phase 2/MVP files).
  - `tests/conftest.py` (lines 17–42) redirects both `DATABASE_URL` and `TRADITIONAL_DATABASE_URL` to temporary `tempfile.mkdtemp` copies when pointing to live `data/*.db`, and `db/traditional_database.py` (`validate_traditional_database_target`, lines 25–47) blocks any fallback to `anti_matrix_billing.db`.
  - **WARNING:** Opening WAL-mode `data/traditional_billing.db` without `immutable=1` refreshed `data/traditional_billing.db-shm` (`32768` bytes, `Dec 3 07:58:06`) alongside a `0`-byte `-wal` file (`Dec 3 07:57:59`), while the `.db` file itself remained byte-identical. Also, `data/staging_traditional_billing.db` (31 tables, rev `009`) has SHA-256 `07d0071b47e6dd47588aee628edbdc62892926f87dfbad98cc8667dd2c3d5fb9` (distinct staging DB).

---

## 2. Traditional Purchase Verification

### 2.1 Code & Logic Review
- **Decimal & GST/Landed-Cost Math — `PASS`**: `services/traditional_product_service.py` (`_dec2`, `_dec3`, `save_purchase_voucher` lines 3646–3757) enforces `Decimal(..., ROUND_HALF_UP)` across quantity (`0.001`), rates, discounts, intra-state CGST/SGST split, inter-state IGST, freight/handling apportionment into `landed_cost` across `(qty + free_qty)`, and rupee round-off. Non-GST purchase types (`non-gst`/`exempt`/`unregistered`) zero tax rates cleanly.
- **Inventory Inward & WAC — `PASS`**: Lines 3952–3998 append one `StockMovement` via `TraditionalInventoryService.record_stock_inward(..., idempotency_key=f"STOCK_IN:{voucher_id}:{item_rec.id}:{cl['sn']}", session=session)` and recalculate `Item.cogs_amount` using weighted average cost against pre-inward branch stock while recording immutable `PurchasePriceHistory` rows (lines 3917–3950).
- **Supplier Payable, GL Balance & Payment Guard — `PASS`**: Lines 4003–4053 call `ensure_standard_accounts` / `ensure_default_bank_account` and post balanced `PURCHASE` journals (`Debit Purchase + Input Tax +/- RoundOff == Credit Supplier/Cash/Bank`). `services/traditional_payment_service.py` (`_validate_purchase_bill_allocation`, lines 2350–2394; `get_supplier_bills_for_payment`, lines 2396–2502) rejects over-allocation, cross-supplier allocation, and allocation onto immediate-paid (`CASH`/`BANK`) vouchers.
- **Idempotency, Rollback & Branch Isolation — `PASS`**: Enforces `idempotency_key` replay via `AuditLog` (`PURCHASE_VOUCHER_CREATED`), duplicate `(supplier_id, supplier_invoice_no)` rejection (`DuplicatePurchaseError`), explicit `branch_id` company-ownership validation (lines 3549–3560), and `validate_period_is_open` before `VoucherSequence` allocation (line 3600).
- **Minor Finding — `WARNING`**: Supplier type check at line 3578 (`str(supplier.account_type or "").strip() not in ("Creditor", "Both")`) is case-sensitive, whereas Sales `account_type` validation (`line 1291`) was normalized case-insensitively (`DEBTOR`, `BOTH`, `SUNDRY DEBTORS`, `CUSTOMER`). Additionally, `get_next_purchase_voucher_number` (line 3196) and `get_supplier_bills_for_payment` (`services/traditional_payment_service.py:2414`) call `inspect(session.get_bind())` inside standalone read scopes rather than `inspect(session.connection())`.

### 2.2 Test Evidence
- `tests/traditional/test_traditional_purchase_mvp.py`: **10/10 PASSED**
- `tests/traditional/test_traditional_supplier_payments.py`: **24/24 PASSED**

---

## 3. Traditional Sales Verification

### 3.1 Code & Logic Review
- **Payment Mode & GL Account Routing — `PASS`**: `save_sale_invoice` (`services/traditional_product_service.py` lines 1268–1323, 1441–1466, 1669–1689) validates payment modes (`CASH`, `BANK`, `UPI`, `CARD`, `NEFT`, `RTGS`, `CHEQUE`, `CREDIT`), supports `app.js` `#vch-payment-method` selector + `Non-GST` option, separates registered customer `account_id` from `settlement_gl_account_id`, auto-provisions/resolves `BANK` (`ensure_default_bank_account`, `services/traditional_accounting_service.py:759`), and debits `BANK` rather than customer AR on `BANK` sales.
- **Stock Deduction, GST, Rollback & Duplication — `PASS`**: Uses `validate_invoice_items` and `calculate_invoice_totals` (`Decimal`, `ROUND_HALF_UP`, `Non-GST`/`Exempt` 0%, `L/GST` CGST/SGST, `I/GST` IGST), deducts branch stock once (`STOCK_OUT:{invoice_id}:{item_id}:{sn}`), validates open periods (`validate_period_is_open` with `_norm_period_date`, line 821) before mutating `VoucherSequence`, replays `idempotency_key`, and exposes `list_sale_invoices`, `traditional_listSaleInvoices`, `traditional_getSaleInvoicePrintHtml`, and `PrintingService.format_sales_invoice_html`.
- **Customer AR Subledger Defect on Immediate-Paid Named-Customer Sales — `FAIL`**:
  - Root cause: `save_sale_invoice` preserves `SaleInvoice.account_id = customer_id` on `CASH`/`BANK` sales (line 1466) while setting `status = "PAID"` and debiting `BANK`/`CASH` in GL (instead of customer AR). While `TraditionalProductService.get_sale_invoice()` (lines 1854–1857) checks `elif doc_status == "PAID" and pm_upper != "CREDIT": outstanding = Decimal("0.00")`, **`TraditionalPaymentService.get_customer_invoice_outstanding()` (`services/traditional_payment_service.py` lines 581–595) and `derive_invoice_payment_status()` (lines 378–405) do NOT check `payment_method != "CREDIT"` or `status == "PAID"`**.
  - Observed reproduction on disposable upgraded DB clone:
    - Registered customer `BANK` sale `354.00` (`status='PAID'`, `payment_method='BANK'`):
      - `get_sale_invoice()` → `payment_status='PAID'`, `outstanding_amount='0.00'`.
      - `get_customer_invoice_outstanding()` → **`outstanding_amount='354.00'`, `is_settled=False`, `payment_status='UNPAID'`**.
      - `get_customer_outstanding()` → `net_ledger_outstanding='0.00'` (GL clean), **but `total_unpaid_invoices_amount='354.00'`, `unpaid_invoices_count=1`**.
      - Same behavior hits historical `CASH` / `PAID` invoice `'001'` (`Arasu Traders`, `50.00`) in the upgraded production schema (`audit_sales_invoices_payment_status` & `reconcile_customer_ar` flag it as `MISMATCHED` / `DISCREPANCIES_FOUND`).
  - Consequence: Existing tests (`test_bank_sale_with_named_customer_debits_bank_not_ar`) verified GL and `get_sale_invoice`, but not `get_customer_outstanding()` or AR reconciliation.

### 3.2 Test Evidence
- `tests/traditional/test_traditional_sales_mvp.py`: **7/7 PASSED**
- `tests/traditional/test_phase_2f2c1_sales_line_persistence.py`, `test_phase_2f2c2_sales_stock_integration.py`, `test_phase_2f2c3_sales_gl_integration.py`: **PASSED** (included in 162/162 run)

---

## 4. Separate Quotation Module Verification

### 4.1 Code & Logic Review
- **Schema & Isolation — `PASS`**: `traditional_migrations/versions/018_add_quotations.py` creates `quotations` and `quotation_items` with status check constraint (`DRAFT`, `SENT`, `ACCEPTED`, `REJECTED`, `EXPIRED`, `CONVERTED`), unique constraints (`uq_quotations_scope_vch_no`, `uq_quotations_scope_seq_no`, `uq_quotations_comp_idemp`, `uq_quotations_conv_inv`), positive quantity check, FKs (`companies`, `branches`, `accounts`, `sales_invoices`, `users`, `items`), and symmetric `downgrade()`.
- **Lifecycle, Snapshot & Exact-Once Conversion — `PASS`**: `services/traditional_quotation_service.py` enforces editable states (`DRAFT`, `SENT`), freezes `acceptance_snapshot_json` in `accept_quotation`, generates zero stock/GL/AR mutations prior to conversion, and executes `convert_quotation_to_sale_invoice` in a single atomic transaction:
  1. Conditional write claim (`update(Quotation)...where(status=='ACCEPTED', converted_invoice_id IS NULL)`, lines 817–821) + SQLite `BEGIN IMMEDIATE` serialization blocks concurrent duplicate conversions (`DuplicateConversionError`), while supporting idempotent replay when matching `conversion_idempotency_key` (`lines 837–845`).
  2. Reuses `TraditionalProductService.save_sale_invoice(..., strict_price=False, idempotency_key=f"QTN_CONV:{q.id}", session=session)` against the frozen snapshot so catalog price changes after acceptance never alter converted totals.
  3. Links `converted_invoice_id` & `converted_invoice_number`; any failure (closed period, stock error, policy failure) rolls back both claim and invoice cleanly, keeping `ACCEPTED`.
- **Minor Finding — `WARNING`**: In `convert_quotation_to_sale_invoice`, `valid_until` is enforced at acceptance time (`line 683`), not re-checked at conversion time; additionally, `send_quotation`/`accept_quotation`/`reject_quotation`/`expire_quotation` store `user_id` directly in `AuditLog` (`AuditLog.user_id` is nullable with no FK in `db/traditional_models.py:343`, so no crash, though `save_quotation` normalizes non-existent `user_id` to `None`).

### 4.2 Test Evidence
- `tests/traditional/test_traditional_quotations_mvp.py`: **6/6 PASSED** (includes 4-thread concurrency test: 1 conversion, 3 `DuplicateConversionError`, exact-once stock & GL).

---

## 5. Regression & Legacy Test Investigation

### 5.1 Independent Re-Execution Results (2026-12-03, Isolated Disposable DBs)
1. **JS Syntax Check:** `node --check app.js && node --check js/dashboard.js && node --check js/navigation.js` → **PASS** (`exit 0`).
2. **Core MVP, Migration & Payment Suites:** `tests/traditional/test_traditional_purchase_mvp.py`, `test_traditional_sales_mvp.py`, `test_traditional_quotations_mvp.py`, `test_traditional_performance_mvp.py`, `test_phase_2f2b2_migrations.py`, `test_traditional_supplier_payments.py` → **58/58 PASSED** (`21.40s`).
3. **Phase 2F, Accounting, Inventory, Auth & Isolation Suites:** `tests/traditional/test_phase_2f2c1_sales_line_persistence.py`, `test_phase_2f2c2_sales_stock_integration.py`, `test_phase_2f2c3_sales_gl_integration.py`, `test_phase_2f2c5_sales_returns_b1_domain.py`, `test_phase_2f2c5_sales_returns_b2_4_credit_settlement.py`, `test_traditional_accounting.py`, `test_traditional_inventory.py`, `test_traditional_financial_reconciliation.py`, `test_traditional_auth.py`, `test_traditional_db_isolation.py` → **162/162 PASSED** (`50.70s`).
4. **Fast Billing Regression & Collections Model Suite:** `tests/fast_billing/test_fast_billing_e2e_integration_qa.py`, `tests/test_purchase_module_complete.py`, `tests/test_separate_traditional_and_fast_billing.py`, `tests/traditional/test_phase_2f2c4_8_collections_b1_data_model.py` → **41/41 PASSED** (`4.62s`).
5. **Note on Claimed `686 passed, 1 failed` Run (`task-41703` in `MVP_FINAL_TEST_REPORT.md`):** Subsets re-executed independently here totaled **261 passed (0 failures)** across those targeted suites; the broader Phase 2F collections/returns/AR test files covered in `task-41703` (`686/687`) were not all re-invoked in full.

### 5.2 Root-Cause Classification of All 4 Legacy Failures
Executed directly via `pytest ... --tb=short`: **4 failed in 1.56s**. Classification: **All 4 are obsolete pre-Migration-010/013 / pre-Purchase-MVP stub contracts (test defects due to superseded assertions), NOT regressions:**

| Test Case | Observed Failure | Root Cause & Classification |
|---|---|---|
| `tests/traditional/test_traditional_web_bridge_payments.py::test_web_bridge_supplier_payment_lifecycle` (line 357) | `KeyError: 'message'` on `bills_res["data"]["message"]` | **Obsolete Stub Contract:** Asserts old pre-Purchase `"pending"` stub message; `get_supplier_bills_for_payment()` now returns live `{"supplier_id", "bills", "unpaid_count", "total_bills_outstanding"}` schema (`services/traditional_payment_service.py:2492`). |
| `tests/traditional/test_traditional_e2e_integration_qa.py::test_purchase_module_contract_and_forward_compatibility` (line 351) | `KeyError: 'message'` on `bills["message"]` | **Obsolete Stub Contract:** Calls `get_supplier_bills_for_payment(company_id, random_uuid)` expecting stub notice; live method validates supplier existence and returns real schema. |
| `tests/traditional/test_traditional_dashboard.py::test_real_purchase_transactions_produce_correct_totals` (line 200) | `sqlite3.OperationalError: table purchase_vouchers already exists` | **Obsolete Pre-Migration-010 Test:** Executes raw `CREATE TABLE purchase_vouchers (...)` without `IF NOT EXISTS` using legacy columns (`total_amount`, `voucher_number`); collides with real Migration `010` table. |
| `tests/traditional/test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference` (line 495) | `sqlite3.IntegrityError: FOREIGN KEY constraint failed` | **Obsolete Pre-Migration-013 Test:** Inserts nonexistent UUID `future_fake_voucher_id` into `payment_allocations.purchase_voucher_id`; Migration `013` now enforces a real FK to `purchase_vouchers.id` under `PRAGMA foreign_keys = ON`. |

### 5.3 Inspection of Migration & Collections Test File Changes (`PASS`)
- `tests/traditional/test_phase_2f2b2_migrations.py` (`lines 100–103`) and `tests/traditional/test_phase_2f2c4_8_collections_b1_data_model.py` (`lines 99–102`): Updated only the expected Alembic `heads` tuple to include `'018_add_quotations'` alongside `'017_add_credit_note_allocations_and_refunds'`. No assertions were weakened or deleted.

---

## 6. Performance & 2 GB RAM Optimization Audit

### 6.1 Source Verification (`PASS` on Implementation, `NOT TESTED` on Target Hardware)
- **Single Boot Initialization (`PASS`):** `app.py` (line 94) and `BackendBridge.__init__` (`desktop/web_bridge.py:113`) call `traditional_db_manager.ensure_initialized()`, which guards re-execution via `self._migrated_urls` (`db/traditional_database.py:286–295`). Verified in `test_sqlite_low_memory_pragmas_and_idempotent_init`.
- **SQLite Memory Bounds (`PASS`):** `db/traditional_database.py` (lines 138–140, 157–159) sets `PRAGMA cache_size = -4000` (~4 MB), `PRAGMA temp_store = MEMORY`, `PRAGMA mmap_size = 0`.
- **Lazy Domain Services (`PASS`):** `desktop/web_bridge.py` (lines 120–285) converts 12 heavy domain services into lazy `@property` getters/setters; verified by `test_backend_bridge_lazy_service_loading`.
- **Query Bounding & N+1 Removal (`PASS`):** `list_purchase_vouchers` (`services/traditional_product_service.py:4151–4191`) uses 3 batch `IN` / `GROUP BY` aggregations (`<= 8` SQL queries for 25 vouchers in `test_list_purchase_vouchers_constant_queries_no_n_plus_1`). `TraditionalCustomerService.list_customers` (`services/traditional_customer_service.py:175`) caps default queries at `limit=500`.
- **Chromium Flags & Frontend Cleanup (`PASS`, minor `WARNING`):** `app.py` (lines 24–36) and `desktop/main_window.py` (lines 13–25) add `--disable-logging`, `--js-flags=--max-old-space-size=192`, `--disk-cache-size=10485760`, `--media-cache-size=1048576` while keeping Chromium sandbox enabled unless `QTWEBENGINE_DISABLE_SANDBOX=1`. `js/dashboard.js` guards `.btn-activity-tab` with `dataset.tabBound` (line 618), caches quick actions via `container.dataset.rendered` (line 637), and sets `clockInterval` to `30000ms` (line 160).
  - **WARNING:** `MainWindow.closeEvent()` (`desktop/main_window.py:250–258`) stops `mobile_scanner_service` cleanly, but does not call `traditional_db_manager.close()` or `db_manager.close()`. Also, WebEngine page/view memory cleanup relies on Qt parent ownership teardown on exit.
- **Target Environment Gap — `NOT TESTED`**: Documented startup (`284.70 -> 113.68 ms` bridge; `846.70 -> 306.13 ms` offscreen WebEngine) and RSS (`~290.6 MB` Python + `QtWebEngineProcess`, `0.0%` idle CPU) numbers were measured **only on the macOS arm64 development host in `QT_QPA_PLATFORM=offscreen` mode**. Interactive desktop behavior and memory pressure on **physical 2 GB RAM Windows (`win32`) or macOS machines were NOT TESTED**.

---

## 7. Migration Safety (`010`–`018`) & Backfill Audit

### 7.1 Disposable Execution Results (`PASS`)
Using a disposable copy of `backups/pristine_traditional_billing.db` (`009_merge_config_and_payments`, 31 tables) inside `tempfile.TemporaryDirectory()`:
1. **Upgrade `009 -> 018_add_quotations` (`head`):** **PASS** — Ran sequentially `010 -> 011 -> 012 -> 013 -> 014 -> 015 -> 016 -> 017 -> 018_add_quotations`, resulting in `48` tables and `traditional_alembic_version = [('018_add_quotations',)]`.
2. **Sales Invoice Line Backfill (`scripts/backfill_sales_invoice_items.py`):** **PASS** — Preserves original `sales_invoices.items_json` (`001`, grand total `50`), inserts `1` normalized row in `sales_invoice_items` (`Total: 1, Succeeded: 1, Quarantined: 0, Lines: 1`), and re-running a second time remained idempotent (`sales_invoice_items` count = `1`, `0` duplicates).
3. **Symmetric Downgrades (`018 -> 017 -> 009`):** **PASS** — `downgrade 018 -> 017` dropped `quotations` and `quotation_items` (`quotation_tables_left: 0`, rev `017_add_credit_note_allocations_and_refunds`); `downgrade 017 -> 009` cleanly reverted all tables introduced in `010`–`017`, restoring the exact `31`-table `009_merge_config_and_payments` schema.

---

## 8. Independent Financial Integrity Verification

Executed directly against an upgraded disposable clone of `backups/pristine_traditional_billing.db` (`018_add_quotations`):

| Invariant Tested | Observed Evidence | Rating |
|---|---|---|
| **Purchase Decimal, Freight/WAC, Stock & Balanced GL** | `qty=10 + free_qty=2 @ 100.00`, `10%` disc, `18%` GST, `60.00` freight → `grand_total=1122.00`, `landed_cost=80.00`, `Item.cogs_amount=80.00`, `StockBalance=12.000`, `sum(DR)==sum(CR)==1122.00`. | **PASS** |
| **Purchase Idempotency, Partial AP Payment & BANK Guard** | Replay returned identical `pv['id']` (`is_idempotent_replay=True`, stock stayed `12.000`). `500.00` payment reduced remaining bill balance from `1122.00` to `622.00`; allocating onto a `BANK` purchase raised `ValueError`. | **PASS** |
| **BANK Sale GL Debit Separation (`BANK` vs Customer AR)** | `BANK` sale (`354.00`) with registered `account_id` debited `Bank` account (`sum(DR)==sum(CR)==354.00`) and left GL `net_ledger_outstanding='0.00'`. | **PASS** |
| **AR Subledger & Reconciliation After Paid `BANK`/`CASH` Customer Sales** | `get_customer_invoice_outstanding()` & `get_customer_outstanding()` reported `total_unpaid_invoices_amount='354.00'` (`unpaid_invoices_count=1`, `UNPAID`), causing `reconcile_ar_ageing_with_gl()` (`MISMATCHED`, `404.00`) and `reconcile_customer_ar()` (`MISMATCHED`, `-354.00` + `-50.00` for invoice `001`). | **FAIL** |
| **Quotation Snapshot Preservation, Single Conversion & Blocking Duplicate** | Quoted `120.00` (total `142.00`) accepted, catalog bumped to `200.00`, converted invoice posted `142.00` (`CONVERTED` + `converted_invoice_id`), duplicate conversion raised `DuplicateConversionError`, customer AR GL updated to `142.00`, stock deducted once (`12 + 1 - 2 - 1 = 10.000`). | **PASS** |
| **Closed-Period Atomic Rollback (Purchase & Sales)** | Closed period (`2026-04-01` to `2026-04-30`) raised `ClosedPeriodError` on both Purchase and Sales; `StockBalance` remained exact `10.000` with zero partial writes. | **PASS** |

---

## Overall Audit Conclusion

1. **Production DBs:** Untouched and verified bit-for-bit (`anti_matrix_billing.db` `bdd99c65...`; `traditional_billing.db` `bd75b7ef...` at `009_merge_config_and_payments`).
2. **Release Blocker Discovered (`FAIL`):** `TraditionalPaymentService.get_customer_invoice_outstanding()` and `derive_invoice_payment_status()` (`services/traditional_payment_service.py:378–405, 581–595`) do not treat immediate-paid (`CASH`/`BANK`/`UPI`/`CARD`/etc. with `status='PAID'`) customer invoices as settled `0.00` subledger balance, causing false unpaid bills and `MISMATCHED` AR-vs-GL reconciliation whenever a registered customer pays immediately (including existing invoice `'001'`).
3. **Environment Gap (`NOT TESTED`):** Real physical 2 GB RAM Windows/macOS execution remains unverified outside `offscreen` macOS benchmarks.
4. **Legacy Test Debt (`WARNING`):** Four untouched pre-Purchase/pre-Migration-010/013 tests fail strictly due to superseded stub/DDL assertions.
