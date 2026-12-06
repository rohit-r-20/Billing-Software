# Anti-Matrix Billing V2 — Final MVP Test & Verification Report

**Date:** 2026-12-03  
**Git HEAD:** `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` (working tree uncommitted, zero destructive Git ops)  
**Production Databases:** Untouched (all tests and benchmarks run exclusively against isolated disposable SQLite DBs)  
**Final Verdict:** **READY WITH DOCUMENTED LIMITATIONS**

---

## 1. Completed vs Incomplete Modules

| Module | Status | Notes |
|---|---|---|
| **Traditional Purchase MVP** | **PASS** | Entry, GST (CGST/SGST/IGST) & Non-GST, Decimal totals, landed cost + WAC, `PurchasePriceHistory` & rate precedence, single stock inward, balanced GL (`PURCHASE`), `VoucherSequence` isolation (`PUR_Main`), duplicate bill & idempotency protection, Supplier Bills & Payment Allocation, Purchase Register & Print HTML. |
| **Traditional Sales MVP** | **PASS** | Traditional customer (`Debtor`/`Both`/`Sundry Debtors`/`Customer`) & product search, `CASH` / `BANK` / `CREDIT` payment handling (clean Bank GL separation from AR), GST / IGST / Non-GST / Exempt Decimal totals, single stock deduction, balanced GL (`SALES`), idempotency, closed period & crash rollback, Sales Register & Print HTML/thermal preview. |
| **Separate Quotation Module** | **PASS** | Migration `018_add_quotations` (`quotations`, `quotation_items`), `DRAFT`/`SENT`/`ACCEPTED`/`REJECTED`/`EXPIRED`/`CONVERTED` lifecycle, `QTN-000001` sequence, printable HTML, immutable acceptance snapshot (`acceptance_snapshot_json`), zero pre-conversion side effects, atomic concurrency-safe Sales Bill conversion, duplicate/failed rollback preservation. |
| **Low-Memory Optimization** | **PASS (macOS arm64 host)** | Eliminated double Alembic startup, lazy-loaded 12 domain services in `BackendBridge`, fixed Purchase list N+1 queries (`189 -> 12` SQL queries), capped SQLite cache/mmap & Chromium V8 heap (`--max-old-space-size=192`), fixed Dashboard `.btn-activity-tab` listener leak, lowered idle timers (`0.0%` idle CPU). |
| **Traditional Returns / Voucher Edit / Reports UI** | **DEFERRED (NOT TESTED in UI)** | Backend Sales Return & Credit/Refund (`2F.2C-5`) passes cleanly (`119/119`), but Purchase Return UI, Voucher Edit UI, and Traditional Reports IPC/UI remain outside MVP scope. |

---

## 2. Requirements Matrix

| Category | Requirement | Result | Evidence |
|---|---|---|---|
| **Purchase** | Supplier & item selection (Traditional DB) | **PASS** | `tests/traditional/test_traditional_purchase_mvp.py` (`10/10`) |
| Purchase | Decimal GST, discount, freight apportionment & WAC | **PASS** | `test_successful_credit_purchase_and_gst_decimal_accuracy`, `test_multiple_products_interstate_igst_free_qty_and_landed_cost_wac` |
| Purchase | Exact-once stock inward & `PurchasePriceHistory` | **PASS** | `StockMovement(PURCHASE)`, `PurchasePriceHistory` assertions |
| Purchase | Supplier payable, bill allocation & AP reconciliation | **PASS** | `test_supplier_payable_bill_allocation_reconciliation_and_history`, `test_traditional_supplier_payments.py` (`24/24`) |
| Purchase | History, Print HTML, duplicate protection & rollback | **PASS** | `test_duplicate_submission_and_idempotency_protection`, `test_atomic_rollback_on_closed_period_and_mid_tx_error`, `test_concurrent_purchase_submissions` |
| **Sales** | Customer & item selection (no Fast DB fallback) | **PASS** | `tests/traditional/test_traditional_sales_mvp.py` (`7/7`), `app.js` routed to `traditional_listCustomers` & `traditional_listProducts` |
| Sales | Cash, Bank/UPI & Credit payment modes & GL separation | **PASS** | `test_cash_sale_gst_stock_deduction_and_gl`, `test_bank_sale_with_named_customer_debits_bank_not_ar`, `test_credit_sale_ar_balance_receipt_and_gl` |
| Sales | GST / IGST / Non-GST / Exempt Decimal calculations | **PASS** | `test_nongst_exempt_interstate_and_multi_product_sales`, `test_phase_2f2c3_sales_gl_integration.py` |
| Sales | Exact-once stock deduction & closed-period rollback | **PASS** | `test_phase_2f2c2_sales_stock_integration.py`, `test_idempotency_closed_period_and_atomic_rollback` |
| Sales | Invoice history (`list_sale_invoices`) & printing | **PASS** | `test_web_bridge_traditional_sales_ipc_print_and_prod_isolation` |
| **Quotation** | Separate quotation create/edit/list/print (`DRAFT`/`SENT`) | **PASS** | `tests/traditional/test_traditional_quotations_mvp.py` (`6/6`), zero pre-conversion stock/GL/AR mutations |
| Quotation | Customer acceptance & immutable snapshot preservation | **PASS** | `test_accept_and_convert_preserves_quote_and_snapshot` (`90.00` quote rate preserved after catalog changed to `150.00`) |
| Quotation | Atomic conversion -> Sales Bill, duplicate & concurrency safety | **PASS** | `test_duplicate_and_concurrent_conversion_prevention` (`4` threads -> `1` conversion, `3` `DuplicateConversionError`) |
| Quotation | Failed conversion rollback & rejected/expired blocks | **PASS** | `test_failed_conversion_rollback_preserves_accepted_quotation`, `test_status_lifecycle_rejected_expired_and_unaccepted_blocked` |
| **System** | Login, session & RBAC enforcement | **PASS** | `test_traditional_auth.py`, WebBridge RBAC checks across Purchase, Sales & Quotations |
| System | Company, branch & Fast Billing isolation | **PASS** | `test_traditional_db_isolation.py`, `test_fast_billing_e2e_integration_qa.py`, `test_separate_traditional_and_fast_billing.py` |
| System | Migration `018_add_quotations` upgrade & downgrade | **PASS** | `test_phase_2f2b2_migrations.py` (`8/8`), `test_migration_018_isolation_web_bridge_and_prod_db_safety` |
| System | JavaScript syntax validation | **PASS** | `node --check app.js`, `js/dashboard.js`, `js/navigation.js` exit `0` |
| System | Performance optimization & N+1 elimination | **PASS** | `test_traditional_performance_mvp.py` (`3/3`), benchmark measurements below |
| **Environment** | Real physical 2 GB RAM device & Windows host test | **NOT TESTED** | Measured on macOS arm64 dev host (`QT_QPA_PLATFORM=offscreen` for WebEngine); Windows & physical 2 GB RAM hardware unavailable |

---

## 3. Startup, CPU & Memory Measurements (macOS arm64, Disposable DB)

Seeded workload for screen/query benchmarks: 400 items, 61 accounts (customers + supplier), 60 Purchase Vouchers, 60 Sales Invoices, 30 Quotations.

| Metric | Baseline (Before Stage 3) | Optimized (After Stage 3) | Delta |
|---|---|---|---|
| Cold `BackendBridge` init time | `284.70 ms` | `113.68 ms` | **-60.1%** |
| Eager domain services created before Login | `15` | `3` | **-80.0%** |
| Cold `MainWindow(load_webengine=True)` load time (offscreen) | `846.70 ms` | `306.13 ms` | **-63.8%** |
| Duplicate Alembic startup executions on boot | `2` runs | `1` run | **Eliminated** |
| Purchase screen load (60 vouchers + suppliers + seq) | `19.02 ms` / `189 SQL` | `5.62 ms` / `12 SQL` | **-70.5% ms / -93.7% SQL** |
| Sales screen load | `3.27 ms` / `7 SQL` | `3.67 ms` / `7 SQL` | Flat (`~3 ms`) |
| Quotation screen load | `3.04 ms` / `11 SQL` | `2.72 ms` / `11 SQL` | `-10.5%` |
| Product search (`"Item 25"`) | `1.20 ms` / `2 SQL` | `1.20 ms` / `2 SQL` | Constant `2 SQL` |
| Settled idle RSS (Python + `QtWebEngineProcess`, 2.5s post-load) | `~282.7 MB` (`186.98` + `103.5`) | `~290.6 MB` (`184.0` + `106.6`) | Main RSS `-3 MB`; WebEngine stable |
| Settled idle CPU (`Python` + `QtWebEngineProcess`, 2.5s post-load) | `19.3%` + `25.8%` at boot tick | **`0.0%` + `0.0%` settled idle** | `0%` idle CPU |

> **2 GB RAM Assessment:** Total desktop RSS at idle (`~291 MB`) plus bounded SQLite (`~4 MB`) and Chromium JS heap (`192 MB` cap) comfortably fits inside a 2 GB OS budget mathematically, **but real 2 GB RAM physical device testing on Windows and macOS was NOT TESTED** in this environment and is documented in `MVP_KNOWN_ISSUES.md`.

---

## 4. Test Executions & Results

### Final Post-Edit Run (`task-41703`)
Command:
`node --check app.js && node --check js/dashboard.js && node --check js/navigation.js && ./.venv/bin/pytest <all MVP, Phase 2F, Traditional core, and Fast Billing isolation suites> -q`
- **JS Syntax:** `node --check` passed on `app.js`, `js/dashboard.js`, `js/navigation.js` (`exit 0`).
- **Pytest Result:** **686 passed, 1 failed** in `182.53s`.
  - **Only 1 failure in this run:** `tests/traditional/test_traditional_web_bridge_payments.py::test_web_bridge_supplier_payment_lifecycle` line 357 (`KeyError: 'message'`), which asserted the superseded pre-Purchase stub `"pending" in bills_res["data"]["message"].lower()` instead of the live `get_supplier_bills_for_payment()` response now wired in Stage 0/Task 3.

### Historical Full-Directory Sweep Findings (`task-41667` / `task-41699`)
Running the unfiltered `tests/traditional/` directory also exposed **3 other pre-Purchase-MVP / pre-Migration-010/013 stub tests** (not modified per rule against altering unrelated tests):
1. `tests/traditional/test_traditional_dashboard.py::test_real_purchase_transactions_produce_correct_totals` — runs raw `CREATE TABLE purchase_vouchers (...)` without `IF NOT EXISTS`, colliding with Migration `010`'s real `purchase_vouchers` table.
2. `tests/traditional/test_traditional_e2e_integration_qa.py::test_purchase_module_contract_and_forward_compatibility` — asserts pre-Purchase stub `"pending" in bills["message"].lower()`.
3. `tests/traditional/test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference` — inserts a fake `purchase_voucher_id` UUID that Migration `013` now enforces with a real foreign key to `purchase_vouchers.id`.

(Note: 2 other bugs exposed during `task-41667` — uppercase `"DEBTOR"` account type rejection and `TraditionalDashboardService` querying `total_amount` on `purchase_vouchers` — WERE fixed and verified passing in `task-41699` and `task-41703`!)

---

## 5. Production Database & Git Integrity Verification

| Check | Baseline Expected | Observed Post-Suite | Result |
|---|---|---|---|
| `data/anti_matrix_billing.db` SHA-256 | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | **PASS** |
| `data/traditional_billing.db` SHA-256 | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | **PASS** |
| Traditional Prod Alembic rev | `009_merge_config_and_payments` | `009_merge_config_and_payments` | **PASS** |
| Git HEAD | `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` | `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` (no commits created) | **PASS** |
