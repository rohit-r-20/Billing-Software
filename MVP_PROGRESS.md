# Billing Software MVP Delivery Progress

**Last Updated:** 2026-12-04 (Phase 1 Formal Closure — `ACCEPTED`)  
**Git Baseline HEAD:** `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`  
**Target:** Two-Day MVP Delivery (Purchase, Sales, Separate Quotation + Sales Conversion, Low-Memory Optimization)  
**Detailed Audit:** [MVP_READINESS_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/MVP_READINESS_AUDIT.md)

---

## Current Status Summary

| Task | Scope Area | Status | Notes |
|---|---|---|---|
| **Task 0** | **MVP Readiness Audit & Baseline Verification** | **COMPLETE** | Audited UI, IPC, services, models, migrations, memory/startup, and tests. Zero code/DB modifications made. |
| **Task 1** | Quotation Schema, ORM Models & Migration `018` | PENDING | Not started (awaiting authorization). |
| **Task 2** | Quotation Service & Acceptance-to-Sales Conversion | PENDING | Not started (awaiting authorization). |
| **Task 3** | Traditional Purchase-to-Pay Core, Supplier Bills, Purchase UI/IPC & Migration `017` Test Fix | **COMPLETE** | Implemented Traditional Purchase entry/list/details/rate-precedence/price-history, inventory inward & WAC, GL journal posting, supplier bill allocation wiring, Purchase Entry/Register/Supplier Payment/Supplier Master UI routing, explicit branch isolation fix, Migration `017` head test fix, and `tests/traditional/test_traditional_purchase_mvp.py`. |
| **Task 4** | Traditional Sales/Returns IPC Wiring, Payment Selector & Migration Backfill | PENDING | Not started (awaiting authorization). |
| **Task 5** | Quotation UI, Navigation & Print Integration | PENDING | Not started (awaiting authorization). |
| **Task 6** | Purchase Return / Voucher Edit UI & Remaining Traditional Mode Routing | PENDING | Purchase Entry, Register, Print, Supplier Master & Supplier Payment bill allocation completed in Task 3; Debit Note / Purchase Return & Modify remain pending (awaiting authorization). |
| **Task 7** | Low-Memory Performance Optimization (Startup, SQLite, N+1, Frontend) | PENDING | Not started (awaiting authorization). |
| **Task 8** | End-to-End Isolated Verification & Regression Gate | PENDING | Not started (awaiting authorization). |

---

## Task 0 Log — MVP Readiness Audit (Completed 2026-12-02)

- **What was inspected:**
  - Startup & Desktop Shell: `app.py`, `desktop/main_window.py`, `desktop/web_bridge.py`, `core/configuration.py`.
  - Frontend SPA: `index.html`, `app.js`, `styles.css`, `js/navigation.js`, `js/business_context.js`, `js/header.js`, `js/dashboard.js`, `js/global_search.js`, `js/collections.js`.
  - Services: `purchase_service.py`, `supplier_service.py`, `billing_service.py`, `reporting_service.py`, `accounting_service.py`, `inventory_service.py`, `ocr_service.py`, `voucher_numbering_service.py`, `bill_layout_config_service.py`, `printing_service.py`, `voucher_print_service.py`, `company_service.py`, `traditional_product_service.py`, `traditional_payment_service.py`, `traditional_accounting_service.py`, `traditional_inventory_service.py`, `traditional_ar_ageing_service.py`, `traditional_collections_service.py`, `traditional_customer_service.py`, `traditional_dashboard_service.py`, `traditional_financial_reconciliation_service.py`.
  - Databases & Migrations: `db/database.py`, `db/models.py`, `db/migrations/`, `db/traditional_database.py`, `db/traditional_models.py`, `traditional_migrations/versions/001`–`017`.
  - Tests: `pytest.ini`, `tests/fast_billing/`, `tests/test_purchase_module_complete.py`, `tests/test_p2d3_*.py`, `tests/test_p2f1_*.py`, `tests/traditional/test_phase_2f2b2_migrations.py`, `tests/traditional/test_phase_2f2c*.py`, `tests/traditional/test_traditional_supplier_payments.py`.
- **Files changed:** Created `MVP_READINESS_AUDIT.md` and `MVP_PROGRESS.md` only. Zero source or DB edits.
- **Tests executed:**
  - `pytest --collect-only -q`: 1,352 tests collected (5 ignored per `pytest.ini`).
  - Isolated disposable-DB run (`test_fast_billing_e2e_integration_qa.py`, `test_purchase_module_complete.py`, `test_phase_2f2b2_migrations.py`, `test_traditional_supplier_payments.py`, `test_phase_2f2c5_*.py`): **165 passed, 1 failed** (`test_ts01_empty_disposable_database_upgrade` failed due to hardcoded revision list missing `017_add_credit_note_allocations_and_refunds`).
- **Production DB Integrity:**
  - `data/anti_matrix_billing.db`: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (unchanged).
  - `data/traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (unchanged, rev `009_merge_config_and_payments`).
- **Key Blockers Identified:**
  1. Traditional Purchase Entry/List/Modify/Return is broken (no methods in `TraditionalProductService`; UI calls `PurchaseService` Fast-SQL against mismatched Traditional tables; `get_supplier_bills_for_payment` is a stub).
  2. Traditional Sales UI hardcodes `payment_method: "CASH"` and queries Fast DB customers; Traditional Sales List/Modify/Return/Credit/Refund/Reports have no `web_bridge.py` slots or UI wiring; `voucher_print_service._get_sales_return_record` hardcodes Fast DB.
  3. Quotation module + acceptance-to-Sales conversion is 100% missing across DB, services, IPC, and UI.
  4. Startup runs Alembic twice synchronously, loads ~25+ services + 8,052-line DOM + 22,631-line `app.js` eagerly, executes N+1 / unbounded queries, runs un-debounced keystroke full-table reloads, and leaks dashboard click listeners & 1s/10s timers.

---

## Task 3 Log — Traditional Purchase Billing MVP (Completed 2026-12-02)

- **What was inspected:**
  - Models & migrations: `db/traditional_models.py`, `traditional_migrations/versions/010_materialize_purchase_tables.py`, `tests/traditional/test_phase_2f2b2_migrations.py`, Alembic graph (`heads`: `017_add_credit_note_allocations_and_refunds`).
  - Backend services: `services/traditional_product_service.py`, `services/traditional_inventory_service.py`, `services/traditional_accounting_service.py`, `services/traditional_payment_service.py`, `services/traditional_customer_service.py`, `services/traditional_financial_reconciliation_service.py`, `services/traditional_auth_service.py`, `services/printing_service.py`, `services/voucher_numbering_service.py`.
  - IPC & UI: `desktop/web_bridge.py`, `index.html`, `app.js`.
- **What changed:**
  - `services/traditional_product_service.py`: Added Traditional Purchase exceptions (`PurchaseError`, `PurchaseValidationError`, `PurchaseNotFoundError`, `DuplicatePurchaseError`) and methods (`get_next_purchase_voucher_number`, `save_purchase_voucher`, `list_purchase_vouchers`, `get_purchase_voucher_details`, `get_latest_purchase_rate`, `get_item_purchase_history`, plus `Decimal` GST/IGST/landed-cost/WAC helpers, `VoucherSequence(series=f"PUR_{series}")` isolation, `TraditionalInventoryService.record_stock_inward`, `TraditionalAccountingService.record_purchase_journal`, explicit tenant branch validation, and `idempotency_key` + `(supplier_id, supplier_invoice_no)` duplicate protection).
  - `services/traditional_payment_service.py`: Added `_validate_purchase_bill_allocation` (enforcing supplier ownership and preventing over-allocation when `purchase_voucher_id` is passed) and replaced the `get_supplier_bills_for_payment()` stub with a live query combining `PurchaseVoucher`, `PaymentAllocation`, and `SupplierPayment`.
  - `desktop/web_bridge.py`: Added Traditional Purchase `@pyqtSlot` IPC endpoints (`traditional_getNextPurchaseVoucherNumber`, `traditional_createPurchaseVoucher`, `traditional_listPurchaseVouchers`, `traditional_getPurchaseVoucherDetails`, `traditional_getLatestPurchaseRate`, `traditional_getPurchasePriceHistory`, `traditional_getPurchaseVoucherPrintHtml`, `traditional_saveSupplier`).
  - `index.html`: Replaced `"Purchase module integration pending"` in `#view-supplier-payment` with `#pmt-bills-table` bill allocation schedule, `#pmt-disp-unpaid-count`, `#btn-pmt-auto-allocate`, `#btn-pmt-clear-allocate`, `#pmt-sum-allocated`, and `#pmt-sum-discount`.
  - `app.js`: Added `isTraditionalPurchaseMode()` routing for Purchase Entry (including barcode scan & rate-precedence banner), Purchase Register & Print HTML (`openPrintPurchaseVoucher`), Item Purchase Price History modal, Supplier Master (`renderSupplierMaster`/`saveSupplierMaster`), Supplier Outstanding (`total_purchases ?? total_purchased`), and Supplier Payment bill allocation grid (`onSupplierPaymentSupplierChanged`, `renderSupplierBillsAllocationGrid`, `autoAllocateSupplierPayment`, `clearSupplierPaymentAllocations`, `saveSupplierPayment`).
  - `tests/traditional/test_phase_2f2b2_migrations.py`: Updated `test_ts01_empty_disposable_database_upgrade` expected head tuple to include `017_add_credit_note_allocations_and_refunds` after verifying `alembic -c traditional_alembic.ini heads`.
  - `tests/traditional/test_traditional_purchase_mvp.py`: Created 10 isolated disposable-DB tests covering intra-state CGST/SGST, inter-state IGST + free qty + freight/handling apportionment + WAC, Non-GST/Cash/Bank purchases, Supplier Payment bill allocation & AP reconciliation, validation errors, idempotency/duplicate protection, closed-period & mid-tx GL rollback, company/branch isolation, concurrent submissions, and WebBridge IPC/RBAC/print/prod-DB isolation.
- **Tests executed and results:**
  - `./.venv/bin/pytest tests/traditional/test_traditional_purchase_mvp.py -v`: **10 passed** in 3.45s.
  - Combined regression (`tests/traditional/test_traditional_purchase_mvp.py`, `tests/traditional/test_traditional_supplier_payments.py`, `tests/traditional/test_phase_2f2b2_migrations.py`, `tests/traditional/test_phase_2f2c5_*.py`, `tests/traditional/test_traditional_accounting.py`, `tests/traditional/test_traditional_inventory.py`, `tests/traditional/test_traditional_financial_reconciliation.py`, `tests/fast_billing/test_fast_billing_e2e_integration_qa.py`, `tests/test_purchase_module_complete.py`) + `node --check app.js`: **227 passed** in 65.06s, JS syntax exit code 0.
- **Production DB Integrity & Git State:**
  - `data/anti_matrix_billing.db`: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (unchanged).
  - `data/traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (unchanged, rev `009_merge_config_and_payments`).
  - Git HEAD: `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` (uncommitted, as instructed).
- **Remaining defects / blockers (out of Task 3 scope):**
  - Purchase Return / Debit Note & Purchase Voucher Modification remain outside Traditional Purchase entry MVP scope (Task 6).
  - Traditional Sales/Returns IPC & Quotation modules remain untouched and pending authorization (Tasks 1, 2, 4, 5, 7, 8).

### Stage 0 Gate Verification (Completed 2026-12-03)
- **Independent Audit Result:** PASS — Verified Decimal GST/discount/freight/WAC math, single stock inward (`PURCHASE` movement), balanced GL journal (`PURCHASE`), duplicate invoice protection (`DuplicatePurchaseError`), idempotency (`idempotency_key`), rollback on closed period/mid-tx error, explicit tenant branch rejection, and Migration `017` head (`017_add_credit_note_allocations_and_refunds`).
- **Extra Safeguard Fixed:** Updated `_validate_purchase_bill_allocation` in `services/traditional_payment_service.py` to reject bill allocations against immediate-paid (`CASH`/`BANK`) purchase vouchers, and added regression assertion in `test_traditional_purchase_mvp.py`.
- **Stage 0 Verification Run:** `tests/traditional/test_traditional_purchase_mvp.py`, `tests/traditional/test_traditional_supplier_payments.py`, `tests/traditional/test_phase_2f2b2_migrations.py` -> **42 passed** in 12.02s.

---

## Stage 1 Log — Traditional Sales MVP (Completed 2026-12-03)

- **What was inspected:**
  - `services/traditional_product_service.py` (`validate_invoice_items`, `calculate_invoice_totals`, `save_sale_invoice`, `get_sale_invoice`), `services/traditional_accounting_service.py` (`ensure_standard_accounts`, `validate_period_is_open`, `record_sales_journal`), `services/traditional_payment_service.py` (`_validate_customer_account`, `get_customer_outstanding`), `services/printing_service.py`, `services/voucher_print_service.py`, `desktop/web_bridge.py`, `index.html` (`#view-sales-voucher`, `#view-sales-list`), and `app.js`.
- **What changed:**
  - `services/traditional_product_service.py`: Added `list_sale_invoices`, added `idempotency_key` duplicate replay protection in `save_sale_invoice`, added explicit tenant `branch_id` validation, validated payment methods (`CASH`/`BANK`/`UPI`/`CARD`/`NEFT`/`RTGS`/`CHEQUE`/`CREDIT`) and Debtor/Both/`Sundry Debtors`/`Customer` accounts, separated Customer `account_id` from Bank/Cash GL resolution (fixing BANK sales with named customers so GL debits `BANK` instead of AR), supported `Non-GST`/`Exempt` 0% tax in `calculate_invoice_totals`, pre-validated open accounting periods before mutating `VoucherSequence`, and returned `"PAID"` / `"0.00"` outstanding cleanly for immediate-paid CASH/BANK invoices in `get_sale_invoice`.
  - `services/traditional_accounting_service.py`: Added `ensure_default_bank_account` and normalized `DD-MM-YYYY` <-> `YYYY-MM-DD` comparison in `validate_period_is_open`.
  - `services/printing_service.py`: Added `format_sales_invoice_html`.
  - `desktop/web_bridge.py`: Added `traditional_listSaleInvoices` and `traditional_getSaleInvoicePrintHtml`.
  - `index.html` & `app.js`: Added `#vch-payment-method` (`CASH`, `BANK`, `CREDIT`) and `Non-GST` sale type option; removed hardcoded `"CASH"`; routed Sales party lookup/autocomplete (`traditional_listCustomers`), product search (`traditional_listProducts`), Sales Register (`traditional_listSaleInvoices`), and invoice print (`traditional_getSaleInvoice`) away from Fast Billing DB; wired `salesSubmitIdempotencyKey` and Credit-customer guard.
  - `tests/traditional/test_traditional_sales_mvp.py`: Created 7 comprehensive tests covering CASH/BANK/CREDIT/Non-GST/IGST sales, single stock deduction, AR & GL accuracy, idempotency, closed period & crash rollback, tenant/branch isolation, WebBridge IPC & print HTML, and production DB isolation.
- **Stage 1 Regression Gate Results:**
  - `node --check app.js`: exit code `0`.
  - `./.venv/bin/pytest tests/traditional/test_traditional_sales_mvp.py -v`: **7 passed** in 3.66s.
  - `./.venv/bin/pytest tests/traditional/test_traditional_sales_mvp.py tests/traditional/test_traditional_purchase_mvp.py tests/traditional/test_phase_2f2c1_sales_line_persistence.py tests/traditional/test_phase_2f2c2_sales_stock_integration.py tests/traditional/test_phase_2f2c3_sales_gl_integration.py tests/traditional/test_phase_2f2c4_3_receipt_invoice_allocations.py tests/traditional/test_phase_2f2c4_4_payment_status_lifecycle.py tests/traditional/test_traditional_accounting.py tests/traditional/test_traditional_inventory.py -q`: **151 passed** in 48.38s.
- **Deferred (Out of Stage 1 Scope):** Advanced Sales Return / Credit Note UI & Modify Sales Invoice in Traditional mode (existing return backend suites remain intact and passing).

---

## Stage 2 Log — Separate Quotation Module (Completed 2026-12-03)

- **Database & Migration `018`:**
  - Added `Quotation` and `QuotationItem` SQLAlchemy models to `db/traditional_models.py` (`quotations` & `quotation_items`).
  - Created `traditional_migrations/versions/018_add_quotations.py` (head revision `018_add_quotations` revising `017_add_credit_note_allocations_and_refunds`) with strict constraints (`chk_quotations_status`, `uq_quotations_scope_vch_no`, `uq_quotations_scope_seq_no`, `uq_quotations_comp_idemp`, `uq_quotations_conv_inv`, `chk_qi_qty_positive`, `chk_qi_line_total_non_neg`) and indexes, plus symmetric `downgrade()`.
  - Updated `tests/traditional/test_phase_2f2b2_migrations.py` expected head revision tuple.
- **Backend Service & Atomic Conversion:**
  - Created `services/traditional_quotation_service.py` implementing standalone `DRAFT`, `SENT`, `ACCEPTED`, `REJECTED`, `EXPIRED`, `CONVERTED` lifecycle with `QTN-000001` scoped sequence (`QTN_<series>`), Decimal GST/round-off calculations, zero pre-conversion side effects on stock/GL/AR/payments, immutable `acceptance_snapshot_json`, and atomic single-transaction conversion (`convert_quotation_to_sale_invoice`) via conditional SQLite write-lock claim and `TraditionalProductService.save_sale_invoice(..., strict_price=False, session=session)`.
  - Updated `validate_invoice_items` and `save_sale_invoice` in `services/traditional_product_service.py` to support optional caller `session`, `strict_price` override for accepted quotation conversion, and `inspect(session.connection())` (eliminating nested SQLite connection `BEGIN IMMEDIATE` self-deadlocks).
- **Printing, IPC & UI:**
  - Added `PrintingService.format_quotation_html` in `services/printing_service.py`.
  - Exposed 10 session/RBAC-guarded `@pyqtSlot` Quotation methods on `BackendBridge` in `desktop/web_bridge.py`.
  - Added `Quotation / Estimate` navigation submenu (`js/navigation.js`), standalone `#view-quotation-entry` and `#view-quotation-list` views (`index.html`), and full JS controller (`app.js`).
- **Stage 2 Gate Verification:**
  - `node --check app.js && node --check js/navigation.js`: exit code `0`.
  - `./.venv/bin/alembic -c traditional_alembic.ini heads`: `018_add_quotations (head)`.
  - `./.venv/bin/pytest tests/traditional/test_phase_2f2b2_migrations.py -v`: **8 passed** in 0.81s.
  - `./.venv/bin/pytest tests/traditional/test_traditional_quotations_mvp.py -v`: **6 passed** in 3.48s.

---

## Stage 3 Log — Low-Memory Performance Optimization (Completed 2026-12-03)

- **Baseline vs Optimized Measurements (Disposable Temp DB, macOS arm64):**
  - Cold `BackendBridge` init time: **284.7 ms -> 113.68 ms** (`-60.1%`), eager domain services at boot: **15 -> 3** (auth, company, user only).
  - Cold `MainWindow(load_webengine=True)` offscreen UI load: **846.7 ms -> 306.13 ms** (`-63.8%`), eliminating duplicate Alembic execution on boot.
  - Purchase screen load (60 vouchers + suppliers + sequence): **19.02 ms / 189 SQL queries -> 5.62 ms / 12 SQL queries** (batch aggregation eliminates N+1 queries).
  - Settled Idle Footprint (2.5s post-load, `QT_QPA_PLATFORM=offscreen`): **184.0 MB** main Python RSS + **106.6 MB** `QtWebEngineProcess` RSS (**~290.6 MB** combined), **0.0% idle CPU**.
- **Optimizations Applied:**
  - `db/traditional_database.py`: Added SQLite low-memory PRAGMAs (`cache_size = -4000`, `temp_store = MEMORY`, `mmap_size = 0`) and process-level `_migrated_urls` guard in `ensure_initialized()` to prevent repeated Alembic runs.
  - `app.py` & `desktop/main_window.py`: Added Chromium memory caps (`--js-flags=--max-old-space-size=192`, `--disk-cache-size=10485760`, `--media-cache-size=1048576`) preserving sandbox semantics.
  - `desktop/web_bridge.py`: Converted 12 heavy domain Traditional services to on-demand lazy `@property` getters/setters.
  - `services/traditional_product_service.py`: Replaced `3 * N` N+1 queries in `list_purchase_vouchers` with 3 batch `IN` / `GROUP BY` queries.
  - `services/traditional_customer_service.py`: Added default `limit=500` bound to `list_customers`.
  - `js/dashboard.js` & `app.js`: Fixed `.btn-activity-tab` duplicate listener accumulation, cached static Quick Actions panel, lowered idle clock polling from `1s`/`10s` to `30s`, and debounced quotation search.
- **Environment Limitation Recorded:** Measured on macOS arm64 host (`QT_QPA_PLATFORM=offscreen` for WebEngine); physical Windows & physical 2 GB RAM hardware were NOT tested in this session.

---

## Stage 4 Log — Final Independent MVP Verification (Completed 2026-12-03)

- **Scope Verified:** Complete source audit across Purchase (`Stage 0`), Sales (`Stage 1`), Separate Quotations & Atomic Conversion (`Stage 2`), Low-Memory Performance (`Stage 3`), Production DB integrity, Git baseline, JS syntax, and regression test suites on disposable DBs.
- **Bugs Caught & Fixed During Stage 4 Deep Sweep:**
  1. `services/traditional_product_service.py` & `services/traditional_quotation_service.py`: Made customer `account_type` validation case-insensitive (`DEBTOR`, `BOTH`, `SUNDRY DEBTORS`, `CUSTOMER`) after `test_phase_2f2c5_sales_returns_b1_domain.py` failed on uppercase `"DEBTOR"`.
  2. `services/traditional_dashboard_service.py`: Added dynamic `PRAGMA table_info(purchase_vouchers)` inspection (`grand_total`, `vch_no`, `cgst+sgst+igst+cess`, `payment_type`, `is_cancelled`) fixing `no such column: total_amount` crashes post-Migration `010`.
  3. `tests/traditional/test_phase_2f2c4_8_collections_b1_data_model.py`: Added `"018_add_quotations"` to `test_01_migration_015_upgrade_head` expected head tuple.
  4. Incident Recovery: During Stage 3 offscreen WebEngine benchmark, setting `_db_url` instead of `_url` on `traditional_db_manager` unintentionally upgraded `data/traditional_billing.db` to `018_add_quotations`. Detected immediately via `test_production_database_isolation_check`; cleanly restored byte-for-byte from `backups/pristine_traditional_billing.db` and verified SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` + revision `009_merge_config_and_payments`.
- **Final Post-Edit Test Gate (`task-41703`):**
  - `node --check app.js && node --check js/dashboard.js && node --check js/navigation.js`: exit code `0`.
  - Targeted regression sweep across all MVP suites, migrations, accounting, inventory, AR, collections, sales returns, auth, isolation, and Fast Billing QA: **686 passed, 1 failed** (`test_traditional_web_bridge_payments.py::test_web_bridge_supplier_payment_lifecycle`, legacy pre-Purchase stub `"pending"` message check).
- **Stage 4 Deliverables Created:** `MVP_FINAL_TEST_REPORT.md`, `MVP_KNOWN_ISSUES.md`, `MVP_RELEASE_CHECKLIST.md`.
- **Final Verdict:** `READY WITH DOCUMENTED LIMITATIONS`

---

## Post-Audit AR Remediation Log (Completed 2026-12-03)

- **Trigger:** Read-only Post-MVP Audit (`MVP_INDEPENDENT_AUDIT.md`) identified a `FAIL` defect where `TraditionalPaymentService.get_customer_invoice_outstanding()`, `derive_invoice_payment_status()`, `get_customer_outstanding()`, and `audit_sales_invoices_payment_status()` treated immediate-paid `CASH`/`BANK` customer invoices (`status = "PAID"`) as `UNPAID` receivables (`-354.00` / `-50.00` / `404.00` AR reconciliation discrepancies).
- **Root Cause & Fix:**
  - `services/traditional_payment_service.py`: Added `IMMEDIATE_PAYMENT_METHODS` & `_is_immediate_paid_invoice()`; updated `derive_invoice_payment_status()`, `get_customer_invoice_outstanding()`, and `get_sales_return_credit_status()` to settle immediate `CASH`/`BANK`/`UPI`/`CARD`/`NEFT`/`RTGS`/`CHEQUE` `PAID` invoices at `0.00` outstanding (`PAID`) and preserve full `AVAILABLE` store credit on returns from immediate-paid invoices.
  - `services/traditional_financial_reconciliation_service.py`: Updated `audit_sales_invoices_payment_status()` to reuse `self.payment_service._is_immediate_paid_invoice()`.
  - `tests/traditional/test_phase_2f2c4_6_ar_controls.py`: Fixed `INV-FAKE-PAID` fixture in `test_06_invoice_status_mismatch_paid_with_balance` by setting explicit `payment_method="CREDIT"` (zero assertions modified or weakened).
  - `tests/traditional/test_traditional_ar_remediation_mvp.py`: Created 6 isolated disposable-DB integration tests covering CASH/BANK (named + unnamed), upgraded `pristine_traditional_billing.db` clone parity, CREDIT partial/multi-payment receipts, BANK return + credit note + refund reconciliation, duplicate/isolation guards, rollback, and prod DB SHA-256 verification.
- **Verification Results:**
  - `tests/traditional/test_traditional_ar_remediation_mvp.py -v`: **6 passed** in `1.94s`.
  - Full 33-suite regression (`task-41979` covering MVP, migrations, payments, sales, AR controls/ageing, collections, returns, accounting, inventory, reconciliation & Fast Billing isolation): **594 passed, 0 failed** in `158.82s`.
  - Production DBs unchanged (`anti_matrix_billing.db`: `bdd99c65...`; `traditional_billing.db`: `bd75b7ef...`, rev `009_merge_config_and_payments`).
- **Deliverable Created:** `MVP_AR_REMEDIATION_REPORT.md`

---

## B2.4 Unapplied Sales Return Credit Reconciliation Follow-Up (Completed 2026-12-03)

- **Trigger:** Independent Acceptance Audit (`MVP_AR_ACCEPTANCE_AUDIT.md`) confirmed `TraditionalFinancialReconciliationService.reconcile_customer_ar()` omitted unapplied sales-return credits (causing a `-354.00` mismatch vs Customer AR GL before application/refund) and identified a read-session write failure (`attempt to write a readonly database`) in `reconcile_ar_ageing_with_gl()` on uninitialized companies.
- **Fixes Applied:**
  - `services/traditional_financial_reconciliation_service.py`: Updated `reconcile_customer_ar()` to include committed per-customer `available_credit` (`get_sales_return_credit_status(..., as_of_date=as_of_date)`) in `subledger_net = cust_invoice_outstanding - total_advances - total_unapplied_credits`, pass `as_of_date` into `get_customer_invoice_outstanding()`, and expose `subledger_unapplied_return_credits` / `total_unapplied_return_credits`.
  - `services/traditional_accounting_service.py`: Removed mutating `ensure_standard_accounts()` calls from read-only `get_receivables_report()` and `get_payables_report()`, and added read-only `"LIABILITY"` fallback in `get_general_ledger()` for unmapped `"Creditor"` accounts.
  - `services/traditional_ar_ageing_service.py`: Added `SaleReturn.account_id.isnot(None)` filter in `reconcile_ar_ageing_with_gl()` return credit aggregation.
  - `tests/traditional/test_b24_unapplied_return_credit_reconciliation.py`: Added 4 disposable-DB tests covering unapplied, partially applied, fully applied, refunded, reversed, multi-return-per-invoice, `as_of_date`, uninitialized read-only execution, and production DB SHA-256 verification.
- **Verification Results:**
  - `tests/traditional/test_b24_unapplied_return_credit_reconciliation.py -v`: **4 passed** in `1.03s`.
  - Targeted AR/Return/Accounting regression (`6` suites): **124 passed** in `39.35s`.
  - Full `tests/traditional/` run (`task-42152`, `752` tests): **748 passed, 4 failed** in `209.23s` (all `4` failures are pre-existing pre-Purchase/pre-Migration-010/013 legacy tests; `0` regressions).
  - Production DBs unchanged (`anti_matrix_billing.db`: `bdd99c65...`; `traditional_billing.db`: `bd75b7ef...`, rev `009_merge_config_and_payments`).
- **Deliverable Created:** `B24_UNAPPLIED_RETURN_CREDIT_REMEDIATION_REPORT.md`

---

## B2.4 Follow-Up — Walk-in CASH Classification & Read-Only Accounting Reports (Completed 2026-12-03)

- **Trigger:** Acceptance Audit (`B24_REMEDIATION_ACCEPTANCE_AUDIT.md`) flagged a walk-in `CASH` return filter edge case in `reconcile_ar_ageing_with_gl()` and read-session write failures across 6 uninitialized accounting report methods.
- **Fixes Applied:**
  - `services/traditional_ar_ageing_service.py`: Updated `reconcile_ar_ageing_with_gl()` to join `Account` and include committed `SaleReturn` credits only for Debtor account types (`DEBTOR`, `BOTH`, `SUNDRY DEBTORS`, `CUSTOMER`), excluding walk-in `CASH` (`Cash`) / `Bank` returns.
  - `services/traditional_accounting_service.py`: Added pure `_infer_default_nature()` helper and removed `ensure_standard_accounts()` write calls from `get_chart_of_accounts()`, `get_trial_balance()`, `get_profit_and_loss()`, `get_balance_sheet()`, `get_cash_book()`, and `get_bank_book()`, returning clean read-only empty structures on uninitialized companies under `PRAGMA query_only=ON`.
  - `tests/traditional/test_b24_followup_walkin_and_readonly_reports.py`: Added 4 disposable-DB tests covering walk-in vs named `CASH`/`BANK`/`CREDIT` returns, multi-return partial applications, all 6 read-only reports (`0` SQL writes verified via cursor listener) across uninitialized pristine clone/bare/initialized/multi-tenant states, and prod DB SHA-256 verification.
- **Verification Results:**
  - Focused Task A/B + B2.4 parity (`2` suites): **8 passed** in `1.90s`.
  - Relevant AR, return & accounting regression (`9` suites): **152 passed** in `47.02s`.
  - Full `tests/traditional/` (`52` modules, `task-42269`): **752 passed, 4 failed** in `218.58s` (exact same `4` pre-existing legacy pre-Purchase/pre-Migration-010/013 failures; `0` regressions).
  - Production DBs unchanged (`anti_matrix_billing.db`: `bdd99c65...`; `traditional_billing.db`: `bd75b7ef...`, rev `009_merge_config_and_payments`).
- **Deliverable Created:** `B24_FOLLOWUP_REMEDIATION_REPORT.md`

---

## Final B2.4 Account Classification Consistency Remediation (Completed 2026-12-03)

- **Trigger:** Acceptance Audit (`B24_FOLLOWUP_ACCEPTANCE_AUDIT.md`) flagged a non-blocking `WARNING` where `reconcile_ar_ageing_with_gl()` accepted `("DEBTOR", "BOTH", "SUNDRY DEBTORS", "CUSTOMER")` while `get_receivables_report()` and `reconcile_customer_ar()` filtered strictly on `["Debtor", "Both"]`.
- **Fix Applied:**
  - `services/traditional_accounting_service.py`: Defined canonical `DEBTOR_ACCOUNT_TYPES = ("DEBTOR", "BOTH", "SUNDRY DEBTORS", "CUSTOMER")`, `is_debtor_account_type()`, and `debtor_account_filter()`, and updated `get_receivables_report()`.
  - `services/traditional_financial_reconciliation_service.py` & `services/traditional_ar_ageing_service.py`: Updated `reconcile_customer_ar()` and `reconcile_ar_ageing_with_gl()` to share `debtor_account_filter()` + `Account.is_active == True` + `Account.company_id == company_id` cleanly.
  - `tests/traditional/test_b24_account_classification_consistency.py`: Added 8 disposable-DB tests covering `Debtor`, `Both`, `DEBTOR`, `Sundry Debtors`, `Customer`, `Cash`, `Bank`, `"Customer Deposits"` substring traps, invalid types, foreign-company isolation, walk-in/named returns, and prod DB SHA-256 verification.
- **Verification Results:**
  - Focused classification suite: **8 passed** in `2.37s`.
  - Targeted 9-suite regression: **152 passed** in `47.13s`.
  - Full `tests/traditional/` (`53` modules, `task-42370`): **760 passed, 4 failed** in `218.60s` (`764` collected, exact same `4` pre-existing legacy failures; `0` regressions).
  - Production DBs unchanged (`anti_matrix_billing.db`: `bdd99c65...`; `traditional_billing.db`: `bd75b7ef...`, rev `009_merge_config_and_payments`).
- **Deliverable Created:** `B24_ACCOUNT_CLASSIFICATION_REMEDIATION_REPORT.md`

---

## B2.4 Payment Account Validation Remediation (Completed 2026-12-03)

- **Trigger:** Read-only Audit (`B24_PAYMENT_ACCOUNT_VALIDATION_AUDIT.md`) confirmed `TraditionalPaymentService._validate_customer_account()` (`L269`) still filtered strictly on `("Debtor", "Both")`, blocking legitimate Customer AR aliases (`DEBTOR`, `Sundry Debtors`, `Customer`) from `get_customer_outstanding()` and `create_customer_receipt()`.
- **Fix Applied:**
  - `services/traditional_payment_service.py`: Imported `is_debtor_account_type` from `services.traditional_accounting_service` (verified zero circular imports) and replaced `acc_type not in ("Debtor", "Both")` in `_validate_customer_account()` (`L269`) with `not is_debtor_account_type(acc.account_type)`, preserving `InvalidCustomerAccountError`, the `"Only 'Debtor' or 'Both' accounts can receive customer receipts"` error substring, company scoping, active-account checks, and transaction atomicity.
  - `tests/traditional/test_b24_payment_account_validation.py`: Created 15 isolated disposable-DB tests covering all 5 valid canonical Debtor types (`Debtor`, `Both`, `DEBTOR`, `Sundry Debtors`, `Customer`), atomic rejection of `Cash`/`Bank`/`Creditor`/`UnexpectedType`/`Customer Deposits`/inactive/foreign-company accounts, advance allocation + receipt reversal lifecycle, GL/AR parity, and prod DB SHA-256 verification.
- **Verification Results:**
  - Focused new + `test_phase_2f2c4_receipt_accounting_integration.py`: **30 passed in 9.00s** (`15` new + `15` existing).
  - Targeted 9-suite AR/accounting regression (`task-42488`): **152 passed in 45.69s**.
  - Full `tests/traditional/` (`task-42493`): **775 passed, 4 failed in 215.03s** (`779` collected; exact same `4` pre-existing legacy pre-Purchase/pre-Migration-010/013 failures; `0` regressions).
  - Production DBs unchanged (`anti_matrix_billing.db`: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd`; `traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3`, `traditional_alembic_version = 009_merge_config_and_payments`).
- **Deliverable Created:** `B24_PAYMENT_ACCOUNT_VALIDATION_REMEDIATION_REPORT.md`

---

## Comprehensive Release Readiness Baseline Audit (Completed 2026-12-03 — Audit Only)

- **Audit Mode & Guardrails:** Strictly read-only full-repository, financial, schema/migration, security, performance, and platform audit (`0` source edits, `0` test edits, `0` DB/migration writes, `0` commits).
- **Verified Baseline (`main` @ `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`):** `66` modified tracked files + `242` untracked pre-audit paths; `.venv` split Python `3.11.15` (`python`) vs `3.14.3` (`pytest`); host `macOS 26.7.1 arm64` (`16 GB` RAM).
- **Test & Quality Sweep Executed:**
  - `pytest` (`pytest.ini` collects `1,415` tests, excluding `5` files): **`1,376 passed, 9 failed, 15 skipped, 15 crashed`** (`775 passed, 4 failed` in `tests/traditional/`; `7 passed` in `tests/fast_billing/`; `17 passed` in `tests/staging/`; `577 passed, 5 failed, 15 skipped` in root `tests/`; `15` tests across `test_enforce_maximized_window.py` & `test_remove_duplicate_window_controls.py` segfaulted under `QT_QPA_PLATFORM=offscreen` at `desktop/main_window.py:160`).
  - Frontend Node JS tests: **8/8 suites (`49/49` assertions) + 7/7 `node --check` syntax checks passed**.
- **Production DBs & Disposable Migration Verification:** `anti_matrix_billing.db` (`bdd99c65...`), `traditional_billing.db` (`bd75b7ef...`, rev `009_merge_config_and_payments`), and `pristine_traditional_billing.db` (`bd75b7ef...`) remain bit-identical (`integrity=ok`, `0` FK errors). Disposable `base -> head (018)` & `018 -> base` succeeded cleanly; clone `009 -> 018` confirmed offline `scripts/backfill_sales_invoice_items.py` is required for prod invoice `001`.
- **Key Blockers & Platform Status:** Identified **33 defects** (`5` Critical, `9` High, `12` Medium, `7` Low), notably UI fractional-rate `parse_decimal` float crash in Sales/Quotations (`DEF-01`), broken Quotation Print iframe (`DEF-02`), CWD-relative `traditional_alembic.ini` (`DEF-03`), `offscreen` Cocoa segfault (`DEF-04`), Fast Billing empty-hash fallback (`DEF-05`) & RBAC gaps (`DEF-11`, `DEF-14`), missing `bcrypt`/assets in packaging (`DEF-07`), Traditional Return/Modify misrouting (`DEF-08`), Creditor `"Sundry Creditors"` rejection (`DEF-09`), N+1 scaling (`277q` AR recon for 25 rows, `DEF-23`), and unverified **2 GB RAM (`NOT TESTED`)** & **Windows (`NOT TESTED`)** environments.
- **Release Decision:** **`NO-GO / HOLD`** pending execution of Phases 1–7 in [BILLING_REMEDIATION_PLAN.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_REMEDIATION_PLAN.md).
- **Deliverables Created:** `BILLING_COMPREHENSIVE_BASELINE_AUDIT.md`, `BILLING_DEFECT_REGISTER.md`, `BILLING_RELEASE_ACCEPTANCE_MATRIX.md`, `BILLING_REMEDIATION_PLAN.md`.

---

## Phase 1 Critical Defect Remediation (Completed 2026-12-03 — Pending Independent Audit)

- **Scope:** Fixed Phase 1 critical runtime, financial-input, security, and Traditional Purchase defects (`DEF-01`, `DEF-02`, `DEF-03`, `DEF-04`, `DEF-05`, `DEF-12`) without touching production DBs, weakening tests, committing changes, or breaking Fast Billing isolation.
- **Changes Made:**
  - `desktop/web_bridge.py` (`DEF-01`): Added `_parse_decimal_json()` (`json.loads(raw, parse_float=Decimal)`) across Traditional JSON endpoints (`traditional_saveProduct`, `traditional_saveCustomer`, `traditional_saveSaleInvoice`, `traditional_createCustomerReceipt`, `traditional_createSupplierPayment`, `traditional_setCustomerCreditProfile`, `traditional_recordCollectionActivity`, `traditional_createPromiseToPay`, `traditional_createPurchaseVoucher`, `traditional_saveSupplier`, `traditional_saveQuotation`, `traditional_convertQuotationToSaleInvoice`) and `default=str` serialization on save responses.
  - `app.js` & `index.html` (`DEF-01`, `DEF-02`, `DEF-12`): Added `toExactDecimalStr()`, `matchesPurchaseProduct()`, and `syncPurchaseEntryModeOptions()`; serialized decimal item/charge fields cleanly across Traditional Sales/Purchase/Quotation; fixed `openPrintQuotation()` to target `#pur-print-preview-frame`; added `#pur-purchase-type` (`GST Purchase`, `Non-GST`) and Traditional-only `#pur-payment-mode` options (`UPI`, `CARD`, `NEFT`, `RTGS`, `CHEQUE`) preserving Fast Billing (`CASH`/`BANK`/`CREDIT`) isolation.
  - `db/traditional_database.py` & `app.py` (`DEF-03`): Resolved `traditional_alembic.ini` and script/version/sys-path settings from `config.BASE_DIR` and made `app.py` fail closed (`sys.exit(1)`) on Traditional migration errors.
  - `core/security.py` (`DEF-05`): Hardened `verify_password()` with `hmac.compare_digest()` and strict PBKDF2 format validation (rejecting empty/plaintext/malformed/unsupported hashes).
  - `desktop/main_window.py` (`DEF-04`): Guarded `_disable_native_maximize_button()` by active Qt `platformName()` (`cocoa`, `windows`, `direct2d`), preventing `offscreen` SIGSEGV.
  - `tests/traditional/test_phase_1_remediation.py`: Added 10 isolated disposable-DB regression tests covering `1A`–`1F` and production DB SHA-256 invariance.
- **Verification Results (Post-Final-Edit):**
  - Targeted Phase 1, Sales/Purchase/Quotation, Security & Fast Billing gate: **`101 passed in 25.09s`** (`exit 0`, including `10 passed in 3.29s` for `test_phase_1_remediation.py`).
  - Frontend Node JS suites & syntax: **`8/8` suites passed (`49/49` assertions)** + `node --check app.js` OK.
  - `tests/test_remove_duplicate_window_controls.py` (`offscreen`): **`5 passed in 1.72s`**; `tests/test_enforce_maximized_window.py` (native `cocoa`): **`10 passed in 4.00s`**.
  - Root desktop/integration regression suites (`9` suites, `offscreen`): **`79 passed in 5.09s`**.
  - Full `tests/traditional/`: **`785 passed, 4 failed in 217.04s`** (`789` collected; `+10` new Phase 1 passes over `775 passed, 4 failed` baseline; same 4 historical pre-Purchase/pre-010/013 failures).
  - Production DBs unchanged (`anti_matrix_billing.db`: `bdd99c65...`; `traditional_billing.db` & `pristine_traditional_billing.db`: `bd75b7ef...`, `integrity=ok`, `0` FK errors).
- **Release Decision:** **`NO-GO / HOLD`** — Phases 2–7 remain open; Phase 1 awaits independent review.
- **Deliverables Created:** `PHASE_1_REMEDIATION_REPORT.md`, `PHASE_1_TEST_EVIDENCE.md`.

---

## Phase 1 Critical Migration Incident Containment (Recorded 2026-12-04 — Gate 0)

- **Incident Summary:** During the read-only Phase 1 acceptance audit (`2026-12-04 09:00:17`), instantiating `BackendBridge()` outside `pytest` / `tests/conftest.py` triggered `BackendBridge.__init__() -> traditional_db_manager.ensure_initialized() -> command.upgrade(..., "head")` directly against `data/traditional_billing.db`, automatically migrating it from revision `009_merge_config_and_payments` (`602112` bytes, SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3`) to `018_add_quotations` (`1110016` bytes, SHA-256 `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae`) without a pre-migration backup or `scripts/backfill_sales_invoice_items.py`. Phase 1 was formally **`REJECTED`** in [PHASE_1_INDEPENDENT_ACCEPTANCE_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_INDEPENDENT_ACCEPTANCE_AUDIT.md).
- **Pre-Remediation Baseline State Recorded (`main` @ `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`, `317` `git status` paths, zero open DB handles):**
  - `data/traditional_billing.db` (`1110016` bytes, SHA-256 `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae`, rev `018_add_quotations`, `integrity=ok`, `fk=0`).
  - `backups/pristine_traditional_billing.db` (`602112` bytes, SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3`, rev `009_merge_config_and_payments`, `integrity=ok`, `fk=0`) — **UNTOUCHED**.
  - `data/anti_matrix_billing.db` (`5066752` bytes, SHA-256 `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd`, rev `alembic_version=[]`, `integrity=ok`, `fk=0`) — **UNTOUCHED**.
  - **Forensic Copy Created & Verified:** `backups/forensic_traditional_billing_20261204_090017.db` (`1110016` bytes, SHA-256 `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` exact match).
- **Containment Guardrails Active:** Neither `data/traditional_billing.db`, `data/anti_matrix_billing.db`, nor `backups/pristine_traditional_billing.db` may be modified, restored, backfilled, or targeted during Phase 1 follow-up remediation.

---

## Phase 1 Incident Containment & Follow-Up Remediation (Completed 2026-12-04 — Ready for Independent Re-Audit)

- **Gates Completed (`1`–`5`):**
  - **Gate 1 (`DEF-03` Migration Safety):** Removed `ensure_initialized()` and its silent error catch from `BackendBridge.__init__()` ([desktop/web_bridge.py:115-119](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L115-L119)); added `TraditionalMigrationRequiredError`, `TraditionalMigrationSafetyError`, `inspect_migration_state()`, `verify_backup_file()`, `run_controlled_cutover()`, and fresh-vs-existing-`<head` differentiation in `ensure_initialized()` ([db/traditional_database.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_database.py)) so startup initializes only fresh DBs, no-ops at `head`, fails closed on behind-head customer DBs without touching them, and requires verified pre-migration backup + `scripts/backfill_sales_invoice_items.py` backfill during explicit cutover.
  - **Gate 2 (`DEF-02` Quotation Printing):** Added `PrintingService.generate_pdf_quotation()` ([services/printing_service.py:1214](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/printing_service.py#L1214)), `BackendBridge.traditional_printQuotationPdf()` ([desktop/web_bridge.py:4978](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py#L4978)), dynamic quotation browser print `<title>${docTitle}</title>`, and isolated modal PDF routing in [app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js).
  - **Gate 3 (`DEF-12` Purchase UI):** Immediate per-row `.pur-row-taxable`/`.pur-row-total`/`.pur-row-tax-rate` DOM refresh inside `calcPurchaseTotals()` when switching `GST <-> Non-GST`, and complete hiding/disabling of `#pur-purchase-type-group` + `#pur-purchase-type` in Fast Purchase mode ([index.html:2413](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/index.html#L2413), [app.js:13419, 13833](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js#L13419)).
  - **Gate 4 (Evidence Accuracy):** Corrected `PHASE_1_TEST_EVIDENCE.md` to separate native macOS Cocoa (`10/10`) vs offscreen (`8/9`, virtual `800x600` width assertion failure) and Windows (`NOT TESTED`).
  - **Gate 5 Verification:** New [tests/traditional/test_phase_1_followup_remediation.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_1_followup_remediation.py) passes `7/7`; all `8/8` Node JS test suites pass; root/Fast/auth suites pass (`127 passed`, with `1 failed` + `6 setup errors` solely from pre-incident staging DB hash locks); native Cocoa `10/10` passes; full `tests/traditional/` runs `771 passed, 25 failed` (`21` pre-incident `bd75b7ef...` DB lock assertions + `4` baseline `DEF-27` failures; `0` functional regressions). All 4 DB/backup files (`8d4ee9f2...` post-incident & forensic copy, `bd75b7ef...` pristine backup, `bdd99c65...` Fast DB) remain untouched and `integrity=ok`, `fk=0`.
- **Decision:** **`READY FOR INDEPENDENT RE-AUDIT`** (Overall Release Decision remains **`NO-GO / HOLD`**; Phase 2 NOT started; awaiting re-audit & explicit approval before restoring `data/traditional_billing.db` from `backups/pristine_traditional_billing.db`).
- **Deliverables Created / Updated:** `PHASE_1_REMEDIATION_FOLLOWUP_REPORT.md`, `PHASE_1_REMEDIATION_FOLLOWUP_TEST_EVIDENCE.md`, `PHASE_1_TEST_EVIDENCE.md`, `BILLING_DEFECT_REGISTER.md`, `BILLING_RELEASE_ACCEPTANCE_MATRIX.md`.

---

## Phase 1 Final Migration Safety Remediation (Completed 2026-12-04 — Ready for Final Independent Re-Audit)

- **Scope:** Narrowly closed the two remaining Gate B migration-safety defects identified in [PHASE_1_FINAL_INDEPENDENT_REAUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FINAL_INDEPENDENT_REAUDIT.md) without modifying protected databases, committing changes, or starting Phase 2.
- **Changes Made:**
  - `scripts/backfill_sales_invoice_items.py` (audited & hardened): Replaced per-invoice blind delete/re-insert with `_extract_expected_line_specs()`, `_parse_decimal_strict()`, `_is_invoice_backfill_complete()`, and `_get_referenced_invoice_line_ids()` (`sa_inspect(session.connection())`). Complete normalized invoices (including live post-migration intra-state GST and inter-state IGST rows where per-line tax fields live on `SaleInvoiceItem` rather than `items_json`) are skipped without rewriting UUIDs or breaking `sales_return_items.invoice_line_id` FKs. Pre-016 schemas without `sales_return_items` are handled safely. Missing/malformed JSON, non-list JSON, non-dict items, missing `name`/`qty`, non-positive `qty`, invalid numeric strings, and partial invoices referenced by `sales_return_items` fail closed (`quarantined`/`failures`). Returns structured diagnostic counts (`total_invoices`, `processed`, `succeeded`, `quarantined`, `lines_inserted`, `invoices_examined`, `invoices_already_complete`, `invoices_requiring_backfill`, `invoices_backfilled`, `rows_created`, `incomplete_invoices`, `invalid_invoices`, `skipped_invoices`, `failures`, `exceptions`, `discrepancies`, `parity_verified`).
  - `db/traditional_database.py` (`inspect_migration_state`, `verify_backup_file`, `run_controlled_cutover`, and WAL/snapshot helpers):
    - Replaced `existing_lines == 0` with per-invoice completeness inspection (`_inspect_sales_invoice_backfill_sqlite`), dry-run pre-check inside `session_scope()`, failure/quarantine rollback check **inside** `session_scope()` prior to commit, and post-backfill independent parity verification (`parity_verified` and `invoices_requiring_backfill == 0`).
    - Added WAL-aware read-only snapshot & backup verification (`_has_nonempty_wal`, `_is_wal_header`, `_connect_sqlite_readonly` avoiding spurious sidecar creation on quiescent WAL headers while honoring locks in rollback mode, bounded lock probe `BEGIN DEFERRED; SELECT COUNT(*) FROM sqlite_master;` before `backup()`, canonical `_compute_logical_snapshot_sha256()`, and `_snapshot_source_logical_state()`). `create_backup=True` creates standalone `DELETE`-mode snapshots via SQLite's online backup API and validates against `expected_source_path=db_path`. `verify_backup_file()` rejects non-self-contained WAL-dependent backups, corrupt/empty/missing/FK-broken files, stale backups missing WAL commits, and mismatched snapshots with `"SHA-256"` error diagnostics.
  - `tests/traditional/test_phase_1_migration_safety_final.py`: Added 10 comprehensive disposable-DB test functions covering the full Backfill/Cutover and WAL/Backup safety matrix.
- **Verification Results:**
  - `tests/traditional/test_phase_1_migration_safety_final.py`: **`10 passed in 1.49s`** (`exit 0`).
  - `tests/traditional/test_phase_2f2b2_migrations.py` + `tests/traditional/test_phase_1_followup_remediation.py`: **`14 passed, 1 failed in 3.29s`** (`1` pre-incident DB hash-lock failure `test_production_database_isolation_check` asserting `bd75b7ef...` vs post-incident `8d4ee9f2...`; follow-up `7/7` pass).
  - `tests/traditional/test_phase_1_remediation.py` + `tests/test_database_migrations.py` + `tests/test_backup_restore.py` + `tests/test_p218_backup_integrity_repair.py`: **`21 passed, 1 failed in 3.23s`** (`1` pre-incident DB hash-lock failure `test_production_databases_unchanged_readonly`).
  - Fast Billing & isolation (`tests/fast_billing/test_fast_billing_e2e_integration_qa.py`, `tests/test_separate_traditional_and_fast_billing.py`): **`19 passed in 0.44s`** (`exit 0`).
  - Core DB safety / migration workflows / P2F1 (`test_p211_database_safety.py`, `test_v2_migration_workflows.py`, `test_p2f1_ipc_purchase_reports_security_backup.py`): **`26 passed, 1 failed in 13.73s`** (`1` existing historical UI failure `test_b3_purchase_register_and_supplier_ledger_ui_rendering` unrelated to migration safety).
  - Traditional Sales, Purchase & Quotations MVP (`test_traditional_sales_mvp.py`, `test_traditional_purchase_mvp.py`, `test_traditional_quotations_mvp.py`): **`20 passed, 3 failed in 9.75s`** (all `3` failures are pre-incident `bd75b7ef...` vs `8d4ee9f2...` DB hash-lock checks).
  - Traditional Performance MVP + migration payload (`test_traditional_performance_mvp.py`, `test_migration_service.py`): **`4 passed in 0.76s`** (`exit 0`).
  - Traditional Sales Line Persistence, Stock, GL, AR Ageing/Controls/Credit & B24 suites: **`149 passed, 2 failed in 45.31s`** (both failures are pre-incident `bd75b7ef...` DB hash-lock assertions).
  - Frontend JS syntax (`node --check app.js` & `js/*.js`): **`JS_SYNTAX_OK`** (`exit 0`).
  - Protected DBs (`data/traditional_billing.db` `8d4ee9f2...`, `backups/forensic_traditional_billing_20261204_090017.db` `8d4ee9f2...`, `backups/pristine_traditional_billing.db` `bd75b7ef...`, `data/anti_matrix_billing.db` `bdd99c65...`): unchanged (`integrity=ok`, `fk=0`).
- **Status:** **`READY FOR FINAL INDEPENDENT RE-AUDIT`** (Phase 2 NOT started; Phase 1 awaits final independent re-audit verdict).
- **Deliverables Created:** `PHASE_1_MIGRATION_SAFETY_FINAL_REMEDIATION.md`, `PHASE_1_MIGRATION_SAFETY_TEST_EVIDENCE.md`.

---

## Phase 1 Final Rejection Remediation (`DEF-03` / Findings 1–3 — Completed 2026-12-04 — Ready for Final Independent Re-Audit)

- **Scope:** Narrowly fixed the three findings reported in [PHASE_1_FINAL_CLOSURE_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FINAL_CLOSURE_AUDIT.md) without touching protected databases, committing changes, or starting Phase 2.
- **Changes Made:**
  - `scripts/backfill_sales_invoice_items.py` & `db/traditional_database.py` (`_extract_expected_line_specs`, `_is_invoice_backfill_complete`, `_inspect_sales_invoice_backfill_sqlite`):
    - **Finding 1 (Live Invoice Financial Contract):** Fixed post-discount `taxable_amount` priority (`taxable_amount` -> `amount` -> `gross_amount - discount_amount` -> `rate * qty - discount_amount`) so discounted `save_sale_invoice()` invoices never overwrite post-discount `amount` (`90.00`) with pre-discount `gross_amount` (`100.00`). Recognized live pre-tax `items_json.line_total == taxable_amount` vs post-tax `SaleInvoiceItem.line_total == taxable + cgst + sgst + igst` when `existing` has valid non-zero GST XOR IGST arithmetic, preserving live GST/IGST/Exempt/fractional-rounding rows, UUIDs, and `sales_return_items.invoice_line_id` FKs while still rejecting corrupted rows (`line_total = 0.00` or `50.00`).
    - **Finding 2 (Company-Scoped Item Resolution):** Replaced global `valid_item_ids` with `valid_items_by_company` (`Item.company_id == inv.company_id`) + `all_catalog_item_ids` across both `backfill_sales_invoice_items()` and `_inspect_sales_invoice_backfill_sqlite()`. Preserves same-company active/inactive items and deleted/`UNKNOWN_ITEM_ID` soft-links while quarantining cross-company `Item.id` references (`CROSS_COMPANY_ITEM_ID`) without silently relinking by name.
  - `db/traditional_database.py` (`ensure_initialized()` — **Finding 3 Fail-Closed Startup**): Now fails closed (`TraditionalMigrationRequiredError`) whenever `invoices_requiring_backfill > 0` or `invoices_invalid_count > 0` even if `current_revision == head_revision`, exposing exact counts without auto-backfilling, auto-restoring, or deleting files.
  - Added [`tests/traditional/test_phase_1_rejection_remediation.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_1_rejection_remediation.py) (`4` comprehensive disposable-DB test suites covering real `TraditionalProductService.save_sale_invoice()` payloads, 7-case multi-company item resolution, and failed-cutover `ensure_initialized()` + `app.py` startup blocking).
- **Verification Results:**
  - `test_phase_1_rejection_remediation.py` + `test_phase_1_migration_safety_final.py`: **`17 passed in 3.32s`** (`exit 0`).
  - Fast Billing & isolation (`test_fast_billing_e2e_integration_qa.py`, `test_separate_traditional_and_fast_billing.py`): **`19 passed in 0.46s`** (`exit 0`).
  - `test_phase_2f2b2_migrations.py` + `test_phase_1_followup_remediation.py` + `test_database_migrations.py` + `test_backup_restore.py`: **`19 passed, 1 failed in 3.53s`** (`1` pre-incident `bd75b7ef...` vs `8d4ee9f2...` hash-lock check).
  - Config startup suites (`test_bill_layout_configuration.py`, `test_gst_tax_configuration.py`): **`36 passed in 0.34s`** (`exit 0`).
  - Traditional Sales, Performance, Line Persistence, GL, AR Ageing/Controls & B24 suites: **`115 passed, 3 failed in 37.38s`** (`3` pre-incident `bd75b7ef...` vs `8d4ee9f2...` hash-lock failures; `0` new regressions).
  - Protected DBs (`8d4ee9f2...`, forensic `8d4ee9f2...`, pristine `bd75b7ef...`, Fast `bdd99c65...`): unchanged (`integrity=ok`, `fk=0`).
- **Status:** **`READY FOR FINAL INDEPENDENT RE-AUDIT`**
- **Deliverables Created:** `PHASE_1_REJECTION_REMEDIATION_REPORT.md`, `PHASE_1_REJECTION_TEST_EVIDENCE.md`.

---

## Phase 1 Formal Closure (`PHASE 1 CLOSED — ACCEPTED` — 2026-12-04)

- **Acceptance Date:** `2026-12-04`
- **Independent Audit Verdict:** **`ACCEPTED`** — see [PHASE_1_FINAL_INDEPENDENT_REAUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FINAL_INDEPENDENT_REAUDIT.md)
- **Closure Record:** [PHASE_1_FORMAL_CLOSURE.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FORMAL_CLOSURE.md)
- **Scope Accepted:** Phase 1 critical remediation and `DEF-03` migration/backfill rejection remediation (`DEF-01`, `DEF-02`, `DEF-03` Findings 1–3, `DEF-04` on macOS Cocoa/offscreen, `DEF-05`, and `DEF-12`).
- **Known Baseline & Non-Critical Follow-Ups Preserved:**
  - **Historical DB Hash-Lock Mismatches (Not Newly Passing):** `4` pre-existing hash-lock assertions fail in regression runs (`test_production_database_isolation_check`, `test_web_bridge_traditional_sales_ipc_print_and_prod_isolation`, `test_classification_remediation_production_dbs_untouched`, `test_production_databases_unchanged_readonly`) solely because `data/traditional_billing.db` holds its post-incident SHA-256 (`8d4ee9f2...`) vs pristine `bd75b7ef...`.
  - **Non-Critical Follow-Up (Invalid-JSON Diagnostic Limitation):** On unbackfilled (`0`-line) invoices containing invalid JSON line data (e.g., `CROSS_COMPANY_ITEM_ID`), `_inspect_sales_invoice_backfill_sqlite()` increments `invoices_requiring_backfill` without populating `invoices_invalid_count` (`0` until `backfill_sales_invoice_items(dry_run=True)` runs and reports `quarantined=1`), though startup and cutover still fail closed.
- **Open Release Gates & Boundaries:**
  - **Overall Release Readiness:** **`NO-GO / HOLD`** (Phases 2–7 remain open).
  - **Open Environment Release Gates (`NOT TESTED`):** Windows packaging/runtime and genuine 2 GB RAM hardware validation remain open release gates.
  - **Unauthorized Traditional DB Restoration:** Restoring `data/traditional_billing.db` from `backups/pristine_traditional_billing.db` remains **unauthorized and separate** from Phase 1 acceptance. All four protected databases (`data/traditional_billing.db`, `backups/forensic_traditional_billing_20261204_090017.db`, `backups/pristine_traditional_billing.db`, `data/anti_matrix_billing.db`) remain verified unchanged.
  - **Phase 2:** **NOT STARTED** (awaiting separate authorization).

---

## Complete Data Import & Migration Centre Module (Completed 2026-12-04)

- **Scope:** Built the integrated, engine-isolated **Data Import & Migration Centre** supporting BUSY, Tally/TallyPrime, Excel (`.xlsx`), CSV, and XML migrations into either **Traditional Billing** or **Fast Billing POS**.
- **Delivered Files & Components:**
  - `services/data_import_parsers.py`: Security-hardened pure-stdlib parsers for CSV (UTF-8 BOM / delimiter sniffing / duplicate detection), Excel `.xlsx` (`zipfile` + XML with 50 MB decompression ZIP-bomb cap), and XML (pre-scanned XXE `<!DOCTYPE`/`<!ENTITY` rejection + `<ENVELOPE>/<TALLYMESSAGE>` support), with fail-closed rejection of `.xls`/`.900`/`.TSF`/`.bds` binaries and CSV export formula sanitization (`sanitize_csv_export_cell()`).
  - `services/data_import_engine.py`: `DataImportMigrationEngine` implementing persistent batches/templates under `config.DATA_DIR/migration_centre`, synonym field mapping, canonical `ACCOUNT_GROUP_MAPPING_RULES`, strict `Decimal` & tax-inclusive reverse calculation, date normalization (ISO, `DD-MM-YYYY`, `DD/MM/YYYY`, `DD-MMM-YYYY`, Excel `1900` serial), closing-balance & anti-double-counting cut-off guards, isolated disposable-clone Dry Run, owner confirmation gate, dependency-ordered execution across authoritative services, pre-import WAL-aware snapshot rollback (`FAILED_ROLLED_BACK`), quantitative Source-vs-Destination Reconciliation + Trial Balance parity check, unsupported record archive, sanitized CSV/JSON export, and 30-day staging cleanup.
  - `desktop/web_bridge.py`: Added 13 RBAC-guarded (`Administrator`, `Store Manager`, `Manager`) and company-isolated `migration_*` `@pyqtSlot` IPC endpoints (`migration_getOverview`, `migration_createSession`, `migration_getBatchState`, `migration_uploadAndAnalyzeFile`, `migration_updateFieldMapping`, `migration_saveMappingTemplate`, `migration_listMappingTemplates`, `migration_validateAndPreview`, `migration_runDryRun`, `migration_executeImport`, `migration_getReconciliationReport`, `migration_exportErrorReport`, `migration_cleanupTempArtifacts`).
  - `js/migration_centre.js`, `js/navigation.js`, `index.html`, `app.js`, `styles.css`: Wired `<section id="view-data-migration-centre">` cleanly under `Administration -> Data Export Import` while preserving exact top-level navigation menu structure (`11` administration labels intact) and legacy localStorage JSON import modal accessibility.
  - `tests/test_data_import_migration_centre.py`: Added `10` isolated disposable-DB end-to-end and adversarial tests.
- **Verification Results (Post-Final-Edit):**
  - `node --check js/migration_centre.js && node --check app.js && node --check js/navigation.js` + `pytest` across `test_data_import_migration_centre.py`, `test_migration_service.py`, `test_fast_billing_e2e_integration_qa.py`, `test_separate_traditional_and_fast_billing.py`, `test_phase_1_rejection_remediation.py`, `test_phase_1_migration_safety_final.py`: **47 passed, 0 failed** in `5.85s`.
  - UI & Auth tests (`test_alpha_billing_ui.py`, `test_login_first_and_dashboard_isolation.py`): **20 passed, 3 failed** (exact pre-existing repo baseline failures unrelated to Migration Centre; `test_administration_navigation_structure` & `test_index_html_alpha_shell_structure` pass).
  - Protected DBs (`data/traditional_billing.db` `8d4ee9f2...`, `backups/forensic_traditional_billing_20261204_090017.db` `8d4ee9f2...`, `backups/pristine_traditional_billing.db` `bd75b7ef...`, `data/anti_matrix_billing.db` `bdd99c65...`): unchanged (`integrity_check=ok`, `fk_violations=0`).
- **Deliverables Created:** `DATA_IMPORT_MIGRATION_ARCHITECTURE.md`, `DATA_IMPORT_SUPPORTED_FORMATS.md`, `DATA_IMPORT_FIELD_MAPPING.md`, `DATA_IMPORT_TEST_REPORT.md`.

---

## Phase 2 — Independent Migration Audit & Implementation Plan (Completed 2026-12-04 — Audit & Planning Only)

- **Audit Scope:** Strictly read-only technical audit of the Data Import & Migration Centre (`data_import_parsers.py`, `data_import_engine.py`, `migration_centre.js`, `web_bridge.py`, `DATA_IMPORT_*.md`) + disposable-DB adversarial probing (`Probe 1`–`Probe 4`) + baseline verification of the `3` failing UI tests (`DEF-28`) + readiness planning for Phase 2 Tracks A–D.
- **Migration Audit Verdict:** **`CONDITIONALLY FUNCTIONAL FOR SYNTHETIC CSV/XLSX/FLAT-XML — NOT YET CERTIFIED FOR PRODUCTION OR BUSY/TALLY EXPORTS`**. Identified `6` concrete defects (`MIG-F01`..`MIG-F06`):
  - `MIG-F01` (High): Purchase/Sales reconciliation accumulates recalculated service output (`L1672`, `L1717`) instead of independent source totals (masks source `Line Total` drift).
  - `MIG-F02` (High): Sales Invoice auto-allocates sequence `001` ignoring source `voucher_number`, breaking same-batch returns & allocations (`FAILED_ROLLED_BACK`).
  - `MIG-F03` (High): Intra-batch-only master deduplication (existing DB SKU fails mid-run in a second batch), batch-scoped idempotency keys, and cut-off archived invoice numbers staying in `staged_sales_vouchers`.
  - `MIG-F04` (Medium): Fast Billing `_execute_fast_billing()` omits `branches_godowns` and `tax_config` execution handlers.
  - `MIG-F05` (Medium): Mapped `credit_limit`/`credit_days`/`pan`/`min_stock`/`reorder_level`/`opening_balance` (party masters)/`allocated_invoice_no` (supplier payments) dropped from live service payloads.
  - `MIG-F06` (Medium): `js/migration_centre.js` does not wire template loading or worksheet `<select>`, `web_bridge.py:5142` lacks pre-decode base64 size check, and nested XML voucher line arrays stringify to JSON rather than unnesting.
- **UI Baseline Confirmation (`DEF-28`):** Re-running `test_alpha_billing_ui.py` & `test_login_first_and_dashboard_isolation.py` (`20 passed, 3 failed in 2.39s`) plus `git diff` confirms `0` new regressions from Migration Centre (`test_transaction_navigation_exactly_thirteen_entries`, `test_startup_app_js_routes_to_login`, and `test_dashboard_initializes_after_authentication` are pre-existing baseline failures).
- **Phase 2 Implementation Plan:** Defined clean dual-engine separated Tracks (`A`: Traditional Sales Billing, `B`: Traditional Purchase Entry, `C`: Fast Billing POS, `D`: BUSY/Tally Migration Certification including `MIG-F01`–`MIG-F06` remediation & real anonymised sample requirements).
- **Protected DB Verification:** All 4 protected databases (`8d4ee9f2...`, forensic `8d4ee9f2...`, pristine `bd75b7ef...`, Fast `bdd99c65...`) remain bit-identical (`integrity_check=ok`, `fk_violations=0`).
- **Deliverables Created:** `PHASE_2_MIGRATION_INDEPENDENT_AUDIT.md`, `PHASE_2_BILLING_IMPLEMENTATION_PLAN.md`, `BUSY_TALLY_SAMPLE_EXPORT_REQUIREMENTS.md`.

---

## Phase 2 — Critical Migration Fixes (`MIG-F01` to `MIG-F03` — Completed 2026-12-05)

- **Scope:** Targeted remediation of `MIG-F01` (Independent Reconciliation), `MIG-F02` (Source Voucher Identity & Dependency Resolution), and `MIG-F03` (Persistent Cross-Batch Idempotency & Cut-Off Consistency) in `services/data_import_engine.py` and `tests/test_data_import_migration_centre.py` (`0` schema migrations; `MIG-F04`–`MIG-F06` deferred).
- **Changes Made:**
  - `services/data_import_engine.py`:
    - `MIG-F01`: Added `_compute_independent_source_metrics()` and `_extract_sale_type_rate()` computing expected totals directly from parsed source records (`Decimal`, `ROUND_HALF_UP`), extended `_capture_trad_totals()` and `_build_reconciliation_report()` to compare independent persisted DB totals/counts + `excluded_summary`, and return blocking `"MISMATCH"` (`DRY_RUN_BLOCKED_MISMATCH` / `BLOCKED_RECONCILIATION_MISMATCH`) on any variance.
    - `MIG-F02`: Maintained explicit `voucher_map` (`source_voucher_no -> dest_id, dest_voucher_number`) across batches and in `returns` / `receipts_payments` dependency resolution.
    - `MIG-F03`: Added persistent per-`(engine, company_id)` identity ledger JSON (`config.DATA_DIR/migration_centre/identity_ledger/`) updated only on live commit success, destination DB master duplicate checks in `validate_and_preview()`, deterministic content-identity keys (`MIG2:...`), and consistent cut-off exclusion from `staged_sales_vouchers`.
  - `tests/test_data_import_migration_centre.py`: Added `test_mig_f01_independent_reconciliation_mismatch_999_vs_12`, `test_mig_f02_same_batch_src_inv_77_mapping_and_failed_dependency_rollback`, and `test_mig_f03_cross_batch_idempotency_renamed_files_and_retry_after_rollback`.
- **Verification Results (Post-Final-Edit):**
  - `node --check` (`js/migration_centre.js`, `app.js`, `js/navigation.js`) + `py_compile` + `pytest` (`test_data_import_migration_centre.py`, `test_migration_service.py`, `test_fast_billing_e2e_integration_qa.py`, `test_separate_traditional_and_fast_billing.py`, `test_phase_1_rejection_remediation.py`, `test_phase_1_migration_safety_final.py`): **50 passed, 0 failed** in `7.43s`.
  - Accounting & Inventory regression (`test_traditional_accounting.py`, `test_traditional_inventory.py`): **36 passed, 0 failed** in `10.61s`.
  - Protected DBs (`8d4ee9f2...`, forensic `8d4ee9f2...`, pristine `bd75b7ef...`, Fast `bdd99c65...`): unchanged (`integrity_check=ok`, `fk_violations=0`).
- **Remaining Open Migration Defects:** `MIG-F04`, `MIG-F05`, `MIG-F06`, and real anonymised BUSY/Tally export certification (migration NOT yet production-ready).
- **Deliverables Created:** `DATA_IMPORT_REMEDIATION_REPORT.md`, `DATA_IMPORT_REMEDIATION_TEST_REPORT.md`.

---

## Phase 2 — Complete Migration Remediation (`MIG-F04` to `MIG-F06` — Completed 2026-12-05)

- **Scope:** Completed targeted remediation of `MIG-F04` (Fast Billing `branches_godowns` & `tax_config`), `MIG-F05` (complete field persistence + explicit unsupported field reporting), and `MIG-F06` (nested Tally XML unnesting, pre-decode Base64 size cap, UI worksheet selector & template loader). Zero schema migrations added.
- **Files Changed:** `services/data_import_engine.py`, `services/data_import_parsers.py`, `desktop/web_bridge.py`, `index.html`, `js/migration_centre.js`, `tests/test_data_import_migration_centre.py`.
- **Verification Results (Post-Final-Edit):**
  - `node --check` (`js/migration_centre.js`, `app.js`, `js/navigation.js`) + `py_compile` + `pytest` (`8` suites: Migration Centre `16`, Legacy Migration `1`, Fast Billing E2E `7`, Dual-Mode Isolation `12`, Phase 1 Rejection/Safety `17`, Traditional Accounting `18`, Traditional Inventory `18`): **89 passed, 0 failed** in `19.02s`.
  - Protected DBs (`8d4ee9f2...`, forensic `8d4ee9f2...`, pristine `bd75b7ef...`, Fast `bdd99c65...`): unchanged (`integrity_check=ok`, `fk_violations=0`).
- **Remaining Boundary:** Real anonymised BUSY & Tally/TallyPrime export certification remains pending until sample files are supplied.
- **Reports Updated:** `DATA_IMPORT_REMEDIATION_REPORT.md`, `DATA_IMPORT_REMEDIATION_TEST_REPORT.md`.

### Phase 2 — Traditional Sales Billing & Purchase Entry Closure Audit (2026-12-05)
- **Scope:** Completed Traditional Purchase Return (Debit Note) lifecycle (`record_purchase_return_journal`, atomic `record_purchase_return` session support, `create_purchase_return` / `get_purchase_voucher_for_return` / `get_purchase_return` / `list_purchase_returns`, AP bill outstanding & `reconcile_supplier_ap` Debit Note adjustments, `VoucherPrintService` Traditional Purchase & Purchase Return routing, `WebBridge` IPC, and `app.js` routing + fail-closed Purchase Modify guard), plus `cancel_sale_invoice` / `cancel_sales_return` reversal specification and 7 hash-lock failure audit. Zero schema migrations (`018_add_quotations` head).
- **Files Changed:** `services/traditional_accounting_service.py`, `services/traditional_inventory_service.py`, `services/traditional_product_service.py`, `services/traditional_payment_service.py`, `services/traditional_financial_reconciliation_service.py`, `services/traditional_customer_service.py`, `services/voucher_print_service.py`, `desktop/web_bridge.py`, `index.html`, `app.js`, `tests/traditional/test_phase_2_sales_and_purchase.py`.
- **Verification Results (Post-Final-Edit):**
  - `tests/traditional/test_phase_2_sales_and_purchase.py`: **21 passed, 0 failed** in `6.60s` (including persisted DB checks & independent AR/AP/Stock/GL reconciliation).
  - 16-suite regression run (`pytest`): **263 passed, 7 failed** in `82.86s` (all 7 failures are the known historical `bd75b7ef...` vs `8d4ee9f2...` hash-lock mismatches on `data/traditional_billing.db`; zero functional failures).
  - Protected DBs (`8d4ee9f2...`, forensic `8d4ee9f2...`, pristine `bd75b7ef...`, Fast `bdd99c65...`): unchanged (`integrity_check=ok`, `fk_violations=0`).
- **Reports Updated:** `TRADITIONAL_SALES_PURCHASE_VERIFICATION.md`.

### Phase 3 — Fast Billing POS: Implementation & Verification (2026-12-05)
- **Scope:** Verified and hardened Fast Billing POS lifecycle (`BillingService`, `CatalogueService`, `InventoryService`, `TaxService`, `VoucherPrintService`, `DataImportMigrationEngine` `fast_billing` engine, and `BackendBridge` RBAC/idempotency) with strict isolation from Traditional Billing and zero schema migrations.
- **Files Changed:** `services/billing_service.py`, `desktop/web_bridge.py`, `tests/fast_billing/test_phase_3_fast_billing_pos.py`.
- **Verification Results (Post-Final-Edit):**
  - `tests/fast_billing/test_phase_3_fast_billing_pos.py`: **5 passed, 0 failed** in `0.27s`.
  - 9-suite Fast Billing, Cross-Engine, Security & Data Import regression (`pytest`): **85 passed, 0 failed** in `5.35s`.
  - Protected DBs (`8d4ee9f2...`, forensic `8d4ee9f2...`, pristine `bd75b7ef...`, Fast `bdd99c65...`): unchanged (`integrity_check=ok`, `fk_violations=0`).
- **Open Defects / Decisions:** `DEF-05` (Fast Billing legacy auth), `DEF-10` (Windows restore pool disposal), remaining `DEF-11` slots, `DEF-13` (`test_p2d3` stale `activeBillingMode` setup), and owner decision on Fast Billing `float` vs `Decimal` migration.
- **Reports Created:** `FAST_BILLING_VERIFICATION.md`.

### Phase 4 — Security & Release-Hardening Remediation (2026-12-05)
- **Scope:** Remediated `DEF-05` (non-empty password enforcement, `change_user_password()`, explicit `migrate_legacy_user_password()`), `DEF-11` (RBAC across remaining Fast Billing Purchase/Inventory/Import/Company/Discount IPC slots), `DEF-10` (`self.db.dispose()` in `BackupService.restore_from_file()` & `DatabaseManager.restore_database()`), diagnosed `DEF-13` (`test_p2d3_sales_return_workspace.py:81` stale fixture), and documented `Float vs Decimal` transition strategy (owner decision pending).
- **Files Changed:** `core/security.py`, `services/company_service.py`, `db/database.py`, `services/backup_service.py`, `desktop/web_bridge.py`, `tests/test_data_import_migration_centre.py`, `tests/test_phase_4_security_release_hardening.py`.
- **Verification Results (Post-Final-Edit):**
  - `tests/test_phase_4_security_release_hardening.py`: **5 passed, 0 failed** (`0.82s`).
  - 7-suite Security, Backup, Fast Billing & Migration regression (`pytest`): **58 passed, 0 failed** (`5.80s`).
  - Protected DBs (`8d4ee9f2...`, forensic `8d4ee9f2...`, pristine `bd75b7ef...`, Fast `bdd99c65...`): unchanged (`integrity_check=ok`, `fk_violations=0`).
- **Reports Created:** `PHASE_4_SECURITY_RELEASE_HARDENING.md`.

### Phase 5 — Consolidated Release-Readiness Audit (2026-12-05)
- **Verdict:** **CONDITIONAL GO (Staging / Controlled Pilot) — NO-GO for General Production Release** until external Windows packaging/runtime, genuine 2 GB RAM validation, real BUSY/Tally export certification, and pending owner decisions (`DEC-01`..`DEC-04`) are closed.
- **Consolidated Audit Run (9 Suites):** **89 passed, 0 failed** in `24.15s`.
- **Protected DBs:** All 4 protected DB/backup files verified unchanged (`integrity_check=ok`, `fk_violations=0`).
- **Reports Created:** `RELEASE_READINESS_AUDIT.md`.

### Phase 6A — Windows Packaging Remediation (`DEF-07`, 2026-12-06)
- **Scope:** Confirmed `packaging/pyinstaller.spec` as the supported build spec (`anti_matrix_billing.spec` marked deprecated); added missing `db/migrations` data directory, `bcrypt==5.0.0` in `requirements.txt` & `hiddenimports`, and all `services.*` / `core.security` modules in `hiddenimports` (confirmed `.xlsx` uses stdlib `zipfile` + `xml.etree.ElementTree`, so `openpyxl` is not required).
- **Files Changed:** `packaging/pyinstaller.spec`, `requirements.txt`, `anti_matrix_billing.spec`, `tests/test_packaging_spec_validation.py`.
- **Verification Results:** `tests/test_packaging_spec_validation.py`: **6 passed, 0 failed** in `1.39s`; all 4 protected DBs unchanged. Windows `.exe` build, Windows runtime smoke test, and 2 GB RAM validation remain pending execution on target Windows hardware.
- **Reports Created:** `WINDOWS_PACKAGING_REMEDIATION.md`.

### Phase 6B — Windows Build & Runtime Verification (2026-12-06)
- **Status:** **BLOCKED (`DEF-07 OPEN`)** — Host environment is `Darwin arm64` (macOS `26.7.1`); no Windows environment is available to build or execute `AntiMatrixBilling.exe`. Per strict audit rules, macOS simulation was not substituted.
- **Required External Environment:** Windows 10/11 x64 with Python 3.11 (64-bit), PyInstaller, VC++ Redistributable 2015–2022, and `requirements.txt` to execute `packaging/pyinstaller.spec` and the 11 runtime smoke checks.
- **Reports Updated:** `WINDOWS_PACKAGING_REMEDIATION.md`.

### Controlled Traditional Billing Invoice-Item Backfill Recovery (2026-12-06)
- **Pre-Backfill Backup Created & Verified:** `backups/pre_backfill_traditional_billing_20261206_094100.db` (`sha256=8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae`, `integrity_check=ok`, `fk_violations=0`).
- **Disposable Copy Dry-Run & Parity Check:** Passed (`invoices_requiring_backfill=1`, `quarantined=0`, `parity_verified=True`).
- **Controlled Backfill Execution (`data/traditional_billing.db`):**
  - Inserted **1** `sales_invoice_items` row (`id=78667cc2-8826-492b-9acd-4d0c1f2a5dd5`) for invoice `905eaa05-92c1-460c-a242-8d73bc70555b` (`"001"`, `"Milk"`, `item_id=9d46a625-777b-4b31-919e-68b7ddd94303`, `qty=1`, `rate=42`, `tax_rate=18`, `taxable_amount=42`, `cgst_amount=3.78`, `sgst_amount=3.78`, `igst_amount=0`, `line_total=42`).
  - **Before SHA-256:** `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` (`sales_invoice_items=0`, `invoices_requiring_backfill=1`).
  - **After SHA-256:** `8c1c91cfdf0ed36b59de0d993bc02256a603c40304130c2cd60162edf09f1e33` (`sales_invoice_items=1`, `invoices_requiring_backfill=0`, `invoices_invalid_count=0`, `integrity_check=ok`, `fk_violations=0`).
  - **Unchanged Records:** `sales_invoices` header (`PAID`, `grand_total=50`), `journal_entries=0`, `stock_movements=0`, `receipt_allocations=0`, plus all preserved backups (`pristine_traditional_billing.db`, `forensic_traditional_billing_20261204_090017.db`, `pre_backfill_traditional_billing_20261206_094100.db`) and Fast DB (`data/anti_matrix_billing.db`).
  - **Startup Validation:** `TraditionalDatabaseManager.ensure_initialized()` succeeded with zero errors.

### Phase 7 & 7B — Application-Wide UI Usability, Accessibility & Regression Baseline (2026-12-06)
- **Scope:** Improved global typography & layout tokens (`styles.css`), wired `#btn-zoom-reset` in `ZoomController.bindControls()`, unified unsaved-changes confirmation (`"Your changes have not been saved. Are you sure you want to leave?"`) with duplicate-dialog guard across `showScreen()`, `WorkspaceManager.closeWorkspace()`, `navigateBack()`, `exitSalesVoucher()`, `exitPurchaseEntry()`, and `closeConfigurationModal()`, redesigned Customer Category Management into **Commercial** and **Non-commercial** groups with custom category persistence (`services/billing_service.py` & `services/account_service.py`), standardized keyboard shortcuts (`Save: F2`, `List: F5`, `Copy: F12`, `Paste: Ctrl+V`, `Exit: Esc`), and corrected Phase 2/3 live DB SHA-256 runtime invariance assertions.
- **Files Changed:** `styles.css`, `index.html`, `app.js`, `services/billing_service.py`, `services/account_service.py`, `tests/test_phase_7_ui_usability.py`, `tests/fast_billing/test_phase_3_fast_billing_pos.py`, `tests/traditional/test_phase_2_sales_and_purchase.py`.
- **Verification Results:**
  - `node --check app.js` & `.venv/bin/python -m py_compile services/billing_service.py services/account_service.py`: **PASS**.
  - `tests/test_phase_7_ui_usability.py`: **9 passed, 0 failed** (`5.51s`, includes live PyQt5 WebEngine zoom `70%–150%` + reset, unsaved-changes, and keyboard shortcut checks).
  - `node tests/test_traditional_account_master_frontend.js`: **3 passed, 0 failed**.
  - 6-Suite Regression (`test_phase_7_ui_usability.py`, `test_global_zoom_controller.py`, `test_ui_ux_standardization.py`, `test_p2_workspace_tabs.py`, `test_phase_3_fast_billing_pos.py`, `test_phase_2_sales_and_purchase.py`): **60 passed, 0 failed, 1 skipped** (`49.08s`).
  - Protected DBs: all 5 protected DB/backup files verified unchanged (`8c1c91cf...` post-backfill Traditional DB, `bdd99c65...` Fast DB, and all 3 backups).
- **Reports Created:** `UI_USABILITY_AUDIT.md`.
