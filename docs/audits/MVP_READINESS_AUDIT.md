# Billing Software MVP Readiness Audit

**Audit Date:** 2026-12-02  
**Repository:** `/Users/dhvira/Documents/ANTI - MATRIX/Billing`  
**Git HEAD:** `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`  
**Audit Scope:**
- **A. Purchase**
- **B. Sales**
- **C. Separate Quotation with acceptance-to-Sales conversion**
- **D. Low-memory performance optimization**

> **Constraint Compliance:** Read-only audit. No source code, database schemas, migrations, or production databases were modified.

---

## 1. Executive Summary & Architectural Diagnosis

The repository implements a dual-engine PyQt5 + `QWebEngineView` (`QWebChannel`) desktop ERP with **two completely separate databases and service stacks**:

1. **Fast Billing / POS (`data/anti_matrix_billing.db`):** Raw `sqlite3` / `REAL` (`Float`) schema (`db/models.py`, `db/migrations/001`–`008`), driven by `services/billing_service.py`, `services/purchase_service.py`, `services/supplier_service.py`, `services/inventory_service.py`, and `services/reporting_service.py`.
2. **Traditional Billing (`data/traditional_billing.db`):** SQLAlchemy ORM + `Numeric(15, 2)` (`Decimal`) + scaled integer stock (`qty_scaled`) schema (`db/traditional_models.py`, `traditional_migrations/versions/001`–`017`), driven by `services/traditional_product_service.py`, `services/traditional_payment_service.py`, `services/traditional_accounting_service.py`, `services/traditional_inventory_service.py`, `services/traditional_ar_ageing_service.py`, and `services/traditional_collections_service.py`.

### Root Causes Blocking the 2-Day MVP
1. **Split-Brain Purchase & Sales Routing:**
   - **Traditional Purchase is BROKEN:** `TraditionalProductService` has zero purchase methods. UI purchase screens (`app.js:13285–14443`) ignore `activeBillingMode` and call `PurchaseService`, which runs Fast-Billing-shaped raw SQL against Traditional tables (`suppliers`, `godowns`, `stock_batches`, `voucher_sequences.voucher_type`, `stock_movements.qty`, `journal_entries.vch_no`) inside `try/except` blocks—silently dropping GL/stock entries or crashing on `LEFT JOIN suppliers` and `purchase_return_items.sn`.
   - **Traditional Sales UI/IPC Disconnect:** Backend Sales, Sales Returns, Credit Allocations, and Customer Refunds are implemented and tested in `TraditionalProductService` and `TraditionalPaymentService` (`2F.2C-1..5`), **but** `view-sales-voucher` hardcodes `payment_method: "CASH"` (`app.js:7865, 7913`), searches Fast DB customers (`app.js:7018–7029`), and `desktop/web_bridge.py` has **no** `traditional_*` IPC slots for Sales List, Sales Modify, Sales Cancel, Sales Returns, Credit Applications, Refunds, or Sales Reports.
2. **Quotation Module is 100% MISSING:** Zero database tables, migrations, ORM models, services, IPC slots, or UI screens exist for Quotations or Quotation-to-Sales conversion (only a `"quotation"` test argument in `tests/test_p2f1_ipc_purchase_reports_security_backup.py:572, 620`).
3. **Production DB Revision Lag & Missing Backfill:** `data/traditional_billing.db` is at Alembic revision `009_merge_config_and_payments` while code expects `017_add_credit_note_allocations_and_refunds`; `data/anti_matrix_billing.db` is at `007` (missing `008`). Migration `011` creates `sales_invoice_items` without invoking `scripts/backfill_sales_invoice_items.py` for existing invoice `001`.
4. **High Memory & Startup Overhead:** Startup runs Alembic twice synchronously (`app.py:86` + `desktop/web_bridge.py:112`), eagerly imports 25+ services + creates 3 SQLAlchemy engines at import time, parses an 8,052-line `index.html` + 22,631-line `app.js` + 5 serial CSS `@import`s + `qrcode.js` upfront, runs unbounded queries and N+1 loops across Dashboard/AR/Collections/Reports, and re-fetches full tables on every keystroke without debounce.

---

## 2. Production Baseline Verification (Read-Only)

| Check | Observed Value | Status |
|---|---|---|
| Git `HEAD` | `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` | Clean baseline |
| `data/anti_matrix_billing.db` SHA-256 | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | Untouched |
| `data/traditional_billing.db` SHA-256 | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | Untouched |
| Traditional Prod Alembic Revision | `009_merge_config_and_payments` | Behind head `017` |
| Traditional Prod Invoice Count | `sales_invoices = 1` (`001`, `items_json` only, 0 `sales_invoice_items` rows) | Needs backfill on upgrade |
| Fast Prod DB Migration State | `schema_migrations` at `007_party_masters_enhanced_fields.sql` (`sales_vouchers = 607`, `sales_returns = 41`) | Migration `008` not applied |

---

## 3. Module-by-Module Workflow Classification

### A. Purchase Module

| Workflow | Fast Billing | Traditional Billing | Overall Status | Primary Evidence & Gaps |
|---|---|---|---|---|
| **Purchase Entry / Invoice** | **COMPLETE** (minor UI bugs) | **BROKEN** | **BROKEN (Trad)** / **COMPLETE (Fast)** | `PurchaseService.create_purchase_voucher` (`services/purchase_service.py:497`) works on Fast DB. On Traditional DB, it inserts into non-existent `suppliers`/`stock_batches` and mismatched `voucher_sequences.voucher_type`, `stock_movements.qty`, `journal_entries.vch_no` inside `try/except`—silently dropping GL & stock movements. `TraditionalProductService` has zero purchase methods; `TraditionalAccountingService.record_purchase_journal` (`:3185`) & `TraditionalInventoryService.record_stock_inward` (`:302`) exist but are unwired. UI `calcPurchaseTotals` (`app.js:13594`) splits tax 50/50 CGST/SGST (never IGST); rate-precedence banner (`app.js:13444`) & price history modal (`app.js:13558`) read wrong JSON keys. |
| **Purchase List / Register** | **COMPLETE** (unpaginated) | **BROKEN** | **BROKEN (Trad)** | `list_purchase_vouchers` (`services/purchase_service.py:1614`) and `get_purchase_voucher_details` (`:1662, 1672`) execute unguarded `LEFT JOIN suppliers s`, crashing with `no such table: suppliers` on a cleanly migrated Traditional DB. |
| **Purchase Modify** | **PARTIAL** (broken UI path) | **BROKEN** | **PARTIAL / BROKEN** | `modify_purchase_voucher` (`services/purchase_service.py:949`) works on Fast DB, broken on Traditional DB. In UI, `js/navigation.js:674` -> `openModifyPurchaseVoucher()` (`app.js:13941`) -> `openModifyPurchaseWorkspace()` (`app.js:5609`) opens **deleted DOM `view-select-purchase-modify`** (blank screen). Only `F2` (`app.js:17820`) opens `modal-select-purchase-modify` (`index.html:7407`). |
| **Purchase Cancel / Delete** | **COMPLETE** (blocked by design) | **MISSING** | **PARTIAL** | `deletePurchaseVoucher` & `cancelPurchaseVoucher` (`desktop/web_bridge.py:1056, 1065`) enforce security block (`PermissionError`). No Traditional cancel/reversal service exists. |
| **Purchase Return (Debit Note)** | **PARTIAL** (rate & duplicate UI bugs) | **BROKEN** | **BROKEN** | Fast DB backend works (`services/purchase_service.py:1730`), but UI `openPurchaseReturnWorkspace()` (`app.js:15762`) maps `it.cost_rate \|\| it.rate \|\| it.price` instead of `it.purchase_rate` (rate loads as `0`), omits `original_line_id`/`sn`, and duplicates legacy `modal-purchase-return` (`index.html:7152`). On Traditional DB, `create_purchase_return` crashes querying `pri.sn, pri.qty` (`:1824`) and silently fails inserting Fast columns into Migration `012` `purchase_returns`/`purchase_return_items` (`voucher_number`, `return_date`, `quantity`, `purchase_rate`, `taxable_amount`). `TraditionalAccountingService` lacks `record_purchase_return_journal`; `TraditionalInventoryService.record_purchase_return` (`:964`) is unwired. |
| **Supplier Master & Ledger** | **COMPLETE** (ledger omits payments) | **PARTIAL** (split-brain) | **PARTIAL** | `SupplierService` (`services/supplier_service.py:34`) creates an unmigrated `suppliers` table in Traditional DB and inserts `accounts` without `account_group_mappings`. `get_supplier_ledger()` (`:341`) queries Fast-shaped `purchase_returns` and omits `supplier_payments`. |
| **Supplier Payment & Bill Allocation** | **MISSING** | **PARTIAL** | **PARTIAL** | Fast DB has no `supplier_payments` table/service. Traditional backend (`TraditionalPaymentService.create_supplier_payment`, `allocate_supplier_payment`, `reverse_supplier_payment`) is complete and tested, **except** `get_supplier_bills_for_payment()` (`services/traditional_payment_service.py:2341`) is a stub (`bills: []`, `"Friend 2 pending"`) and `view-supplier-payment` (`app.js:18539`) hardcodes `allocations: []`. |
| **Accounts Payable / Outstanding UI** | **BROKEN** | **PARTIAL** | **PARTIAL** | `view-supplier-outstanding` (`app.js:19026`) calls `traditional_listSuppliersOutstanding` unconditionally (fails in Fast mode). In Traditional mode, `renderSupplierOutstandingView` (`app.js:19065`) reads `s.total_purchases` instead of `total_purchased` (`traditional_accounting_service.py:2865`), and `renderSupplierOutstandingReport` (`app.js:10751`) reads absent `bill_count`. |
| **Purchase Reports (Register / ITC)** | **MISSING** | **MISSING** | **MISSING** | `view-reports` (`index.html:5733–5797`) and `reporting_service.py` have no Purchase Register, Purchase Summary, Purchase Return, or Input GST (ITC) report. |
| **Supplier Invoice OCR** | **BROKEN** | **MISSING** | **BROKEN** | `js/navigation.js:326` references missing `modalId: "modal-ocr"` (`index.html:6977` is `modal-invoice-ocr`). `app.js:14956–15024` reads `extracted_*` keys while `ocr_service.py:178–186` returns `supplier_name`, `items`, etc. |

---

### B. Sales Module

| Workflow | Fast Billing | Traditional Billing | Overall Status | Primary Evidence & Gaps |
|---|---|---|---|---|
| **Sales Invoice Creation** | **COMPLETE** (`view-fast-billing`) | **PARTIAL** (broken UI defaults/lookup) | **PARTIAL** | Fast POS (`billing_service.create_sale_invoice`) is complete. Traditional backend (`traditional_product_service.save_sale_invoice` + `record_stock_outward` + `record_sales_journal` + credit policy) is complete, **but** UI `view-sales-voucher` (`index.html:1374–1425`) lacks a Cash/Credit payment selector, `app.js:7865, 7913` **hardcodes `payment_method: "CASH"`** (so credit sales/AR balances can never be created from UI), and `initSalesVoucherScreen` (`app.js:7018`) + `vchPartyInput` (`app.js:6833`) query Fast DB `searchCustomers` instead of `traditional_listCustomers`. |
| **Sales Invoice List & Modify** | **COMPLETE** | **MISSING** (routes to Fast DB) | **PARTIAL** | `TraditionalProductService` lacks `list_sale_invoices` and `modify_sale_invoice`; `web_bridge.py` lacks `traditional_listSaleInvoices` and `traditional_modifySaleInvoice`. `view-sales-list` (`app.js:8153`) and `openModifySaleInvoice` (`app.js:8028`) route unconditionally to Fast DB `listVouchers`/`getVoucherDetails`/`modifySaleInvoice`. |
| **Sales Invoice Cancel / Void** | **COMPLETE** (blocked by design) | **PARTIAL** (backend only) | **PARTIAL** | `TraditionalProductService.cancel_sale_invoice` (`:2608`) is complete & tested, but has **no** `@pyqtSlot` in `web_bridge.py` and **no** UI button. |
| **Sales Return & Credit Note** | **COMPLETE** | **PARTIAL** (backend only; print/IPC/UI missing) | **PARTIAL** | Traditional backend (`get_sale_invoice_for_return`, `create_sales_return`, `get_sales_return`, `list_sales_returns`, `cancel_sales_return` in `traditional_product_service.py:1850–2864`) is complete & tested (`119/119`), **but** `web_bridge.py` has **zero** `traditional_*SalesReturn*` slots; `view-sales-return` (`app.js:15052, 15467`) calls Fast Billing `getVoucherDetails`/`createSalesReturn`; and `voucher_print_service._get_sales_return_record` (`:286–382`) queries Fast DB columns only. |
| **Credit Note Application & Customer Refund** | **MISSING** | **PARTIAL** (backend only) | **PARTIAL** | `TraditionalPaymentService` (`2410–3266`) + Migration `017` implement full credit bifurcation, `apply_credit_to_invoice`, `create_customer_refund`, and reversals, **but** zero `@pyqtSlot` methods or UI views exist. |
| **Customer Receipt** | **MISSING** (inline POS `payments` only) | **COMPLETE** | **COMPLETE (Trad)** | `view-customer-receipt`, `view-receipt-list`, `web_bridge.py` slots `31–36`, `TraditionalPaymentService` are wired end-to-end. |
| **AR Ageing & Collections** | **MISSING** | **COMPLETE** | **COMPLETE (Trad)** | `view-customer-outstanding`, `view-collections`, `js/collections.js`, slots `45–87` are complete and tested. |
| **Sales Reports (Daily / GST / Profit / DayBook / Trial Balance)** | **COMPLETE** | **BROKEN** (routes to Fast DB) | **PARTIAL** | `generateActiveReport()` (`app.js:9921–9984`) routes `daily_sales`, `payment_summary`, `gst_summary`, `gross_profit`, `day_book`, and `trial_balance` to Fast-only `getReportFiltered`/`getDayBook`/`getTrialBalance` (`reporting_service.py` / `accounting_service.py`). Only `cust_outstanding` & `reconciliation` call `traditional_*` slots. |
| **Bill Layout & Voucher Numbering & Invoice Print** | **COMPLETE** | **COMPLETE** (except Sales Return print) | **COMPLETE** (Invoice) | Both DB-backed (`bill_layout_configurations`, `voucher_numbering_configurations`) and wired in `TraditionalProductService.save_sale_invoice`. `voucher_print_service._get_sales_return_record` is broken for Traditional returns; `sub-print-thermal` / `sub-print-invoice` (`js/navigation.js:287–288`) are placeholders (config lives in `view-configuration`). |

---

### C. Separate Quotation with Acceptance-to-Sales Conversion

| Workflow | Status | Evidence |
|---|---|---|
| **Quotation DB Schema & Migrations** | **MISSING** | Zero tables in `db/models.py`, `db/migrations/`, `db/traditional_models.py`, and `traditional_migrations/versions/001–017`. |
| **Quotation Backend Service (CRUD, Status Lifecycle, Validity/Expiry, Numbering)** | **MISSING** | Zero methods in any `services/*.py`. `voucher_numbering_service.py:37` and `bill_layout_config_service.py:30` only define `("sales_invoice", "sales_return", "purchase_invoice", "purchase_return")` — `"quotation"` exists only in 2 test calls (`tests/test_p2f1_ipc_purchase_reports_security_backup.py:572, 620`). |
| **Quotation Acceptance -> Sales Invoice Conversion** | **MISSING** | No acceptance workflow, no atomic conversion to `SaleInvoice` (or Fast `SalesVoucher`), no idempotency lock preventing duplicate conversion, and no linkage (`quotation_id` on invoice / `converted_invoice_id` on quotation). |
| **Quotation IPC Slots (`web_bridge.py`)** | **MISSING** | Zero `@pyqtSlot` methods for quotations. |
| **Quotation UI (`index.html`, `js/navigation.js`, `app.js`)** | **MISSING** | Zero menu items, views, forms, or print templates. |

---

### D. Low-Memory Performance Optimization

| Area | Status | Concrete Evidence & Bottlenecks |
|---|---|---|
| **Startup Execution & Migrations** | **BROKEN / INEFFICIENT** | `app.py:86` runs `traditional_db_manager.run_traditional_migrations()`, then `MainWindow` -> `BackendBridge.__init__` (`desktop/web_bridge.py:112`) calls `ensure_initialized()` -> `run_traditional_migrations()` **a second time synchronously** on the main UI thread. `web_bridge.py:31–95` eagerly imports ~25+ services (`cert_service`/`cryptography`, `ocr_service`, `mobile_scanner_service`, `backup_service`) and creates 2 SQLAlchemy engines at import time (`db/traditional_database.py:295`). |
| **WebEngine & Frontend Bundle Footprint** | **PARTIAL / HEAVY** | `app.py` / `desktop/main_window.py` set no `--renderer-process-limit`, `--js-flags`, or `QWebEngineProfile` HTTP cache cap. `index.html` (8,052 lines, 512 KB) keeps ~35 views & 20+ modals live in DOM; `app.js` (22,631 lines, 911 KB) runs ~270 top-level `getElementById` calls; `styles.css` (7,640 lines) triggers 5 serial `@import` fetches; `qrcode.js` (55 KB) loads eagerly upfront. |
| **Database Pooling, PRAGMAs & Query Hygiene** | **PARTIAL / HEAVY** | `DatabaseManager.get_connection()` (`db/database.py:344–353`) opens a new `sqlite3.connect` + 3 PRAGMAs on every call; `resolve_cached_company_id` (`services/company_service.py:55`) & `PurchaseService._get_db_and_company_id` (`services/purchase_service.py:74`) instantiate new `DatabaseManager` engines on Traditional checks. Neither DB sets `PRAGMA cache_size` or `temp_store = MEMORY`. |
| **N+1 Queries & Unbounded Loads** | **BROKEN (Scale Risk)** | N+1 loops in `get_today_sales_history` (`billing_service.py:1729`), `get_invoice_wise_ageing` (`traditional_ar_ageing_service.py:490`), `get_receivables_report`/`get_payables_report` (`traditional_accounting_service.py:2773, 2832`), `get_collections_worklist` (`traditional_collections_service.py:666`), `reconcile_ar_ageing_with_gl` (`traditional_ar_ageing_service.py:708`), and `_scan_audit_log_max_vch_no` (`traditional_product_service.py:1024`, parses all historical `AuditLog` JSON rows on every number preview). Unbounded `SELECT *` in `account_service.py`, `traditional_customer_service.py`, `inventory_service.py`, `reporting_service.py`, `accounting_service.py`. |
| **UI Responsiveness, Timers & Listener Leaks** | **PARTIAL / LEAKY** | `app.js:17312` (`10s` clock) & `js/dashboard.js:160` (`1s` clock) run continuously even on hidden views. `js/dashboard.js:616–629` attaches duplicate click listeners on every `renderActivities()` refresh. `renderSelectAccountModifyWorkspace` (`app.js:4019`) & `renderSelectItemModifyWorkspace` (`app.js:5547`) re-fetch all records and rebuild full DOM tables on **every keystroke** without debounce. `renderCustomerOutstandingView` (`app.js:18708`) triggers duplicate AR passes simultaneously. All `@pyqtSlot` methods block the Qt UI thread synchronously. |

---

## 4. Duplicate Implementations & Broken Dependencies Register

1. **Duplicate Databases & Services:** Fast (`billing_service`, `purchase_service`, `supplier_service`, `inventory_service`, `accounting_service`, `reporting_service`) vs Traditional (`traditional_product_service`, `traditional_payment_service`, `traditional_inventory_service`, `traditional_accounting_service`). Purchase & Reports lack Traditional parity, causing UI to leak across DBs.
2. **Duplicate `suppliers` Table in Traditional DB:** `SupplierService._ensure_suppliers_table` (`services/supplier_service.py:34`) creates an unmigrated `suppliers` table outside Alembic in Traditional DB, conflicting with `Account` (`GRP_SUNDRY_CREDITORS`) used by `purchase_vouchers` (`010`), `purchase_returns` (`012`), and `TraditionalPaymentService`.
3. **ORM vs Migration Drift (`PaymentAllocation`):** `db/traditional_models.py:1084` still omits `ForeignKey("purchase_vouchers.id", ondelete="SET NULL")` even though Migration `013` added that FK in SQLite.
4. **Deleted DOM Views Still Referenced in `app.js`:** `view-select-purchase-modify` (`app.js:5609`) and `view-select-payment-modify` (`app.js:5663`) no longer exist in `index.html`; `js/navigation.js:326` references `modal-ocr` instead of `modal-invoice-ocr`.
5. **Duplicate Purchase Return & Sales Return Modals:** Legacy `modal-purchase-return` (`index.html:7152`) / `modal-sales-return` (`index.html:7080`) coexist alongside workspace views `view-purchase-return` / `view-sales-return`.
6. **Stale `voucher_print_service._get_sales_return_record`:** Queries Fast DB schema unconditionally even in Traditional mode (`services/voucher_print_service.py:286–382`).
7. **Startup Double Migration:** `app.py:86` + `desktop/web_bridge.py:112` both execute `run_traditional_migrations()` synchronously; Fast DB `008` migration is not called at startup.

---

## 5. Existing Tests & Observed Execution Coverage

### Inventory & Coverage Gaps
- `pytest --collect-only -q` collected **1,352 tests** (with 5 scripts excluded in `pytest.ini`: `test_p29_gui_smoke.py`, `test_p29a_stock_ledger_ui.py`, `test_p210_isolation_audit.py`, `test_p215_desktop_startup_validation.py`, `test_p216_local_billing_workflow_validation.py`).
- **Critical Coverage Blind Spots:**
  - Zero Quotation tests (module does not exist).
  - Zero Traditional Purchase Entry / Modify / Purchase Return service tests (`test_phase_2f2b2_migrations.py` only tests DDL; `test_p2d3_purchase_return_workspace.py` actually asserts against Fast DB even when setting JS `activeBillingMode = 'traditional'`).
  - Zero IPC/UI tests for Traditional Sales Return, Credit Note Allocation, Customer Refund, or Traditional Sales Invoice Modify/Cancel/List (`test_phase_2f2c5_*` only test Python services directly).
  - Unisolated tests (`tests/test_bill_layout_configuration.py:30`, `tests/test_voucher_numbering_configuration.py:64`) call `traditional_db_manager.run_traditional_migrations()` without `tmp_path`.

### Tests Executed During This Audit (Isolated Disposable Databases)
Command:
```bash
./.venv/bin/pytest tests/fast_billing/test_fast_billing_e2e_integration_qa.py \
  tests/test_purchase_module_complete.py \
  tests/traditional/test_phase_2f2b2_migrations.py \
  tests/traditional/test_traditional_supplier_payments.py \
  tests/traditional/test_phase_2f2c5_*.py -q
```
- **Result:** **165 passed, 1 failed** in `44.76s` (`0` skipped).
- **Observed Failure:** `tests/traditional/test_phase_2f2b2_migrations.py::test_ts01_empty_disposable_database_upgrade` failed at line `96` (`AssertionError: assert '017_add_credit_note_allocations_and_refunds' in ('013_...', '014_...', '015_...', '016_...')`) because the test runs `command.upgrade(cfg, "head")` against a hardcoded revision whitelist not updated for Migration `017`.

---

## 6. Two-Day Prioritized MVP Implementation Plan

### Architectural Strategy for 2-Day Delivery
Standardize all 4 MVP pillars on **Traditional Billing (`traditional_billing.db` / `Numeric` `Decimal` + Alembic)** as the primary ERP engine (while keeping Fast Billing POS isolated and unbroken where already working, or clearly routing `activeBillingMode === 'traditional'` without cross-DB fallback).

### Day 1 — Schema, Core Backend & Critical Sales/Purchase Wiring (Blockers P0)
1. **Task 1 — Quotation Schema, Models & Migration `018` (~2h):**
   - Add `quotations` and `quotation_items` tables (`Decimal`, customer FK -> `accounts.id`, `validity_date`, `status` in `DRAFT|SENT|ACCEPTED|CONVERTED|REJECTED|EXPIRED`, `converted_invoice_id` FK -> `sales_invoices.id`, `idempotency_key`, unique `(company_id, financial_year, voucher_number)`).
   - Update `db/traditional_models.py` (including fixing `PaymentAllocation.purchase_voucher_id` FK alignment) and extend `voucher_numbering_service.py` / `bill_layout_config_service.py` `VOUCHER_TYPES` with `"quotation"`.
2. **Task 2 — Quotation Service & Acceptance-to-Sales Conversion (~2.5h):**
   - Implement `TraditionalQuotationService` (or in `TraditionalProductService`): `create_quotation`, `update_quotation`, `get_quotation`, `list_quotations`, `update_quotation_status` (`ACCEPT`/`REJECT`/`EXPIRE`), and atomic `convert_quotation_to_sale()` calling `save_sale_invoice` inside one `session_scope`, marking `CONVERTED` + `converted_invoice_id` idempotently (zero stock/GL impact prior to conversion).
3. **Task 3 — Traditional Purchase-to-Pay Core (`TraditionalProductService` + Accounting + Bills) (~3.5h):**
   - Implement `create_purchase_voucher`, `list_purchase_vouchers`, `get_purchase_voucher_details`, `create_purchase_return`, and `list_purchase_returns` in `TraditionalProductService` using `PurchaseVoucher`/`PurchaseReturn` (`010`/`012`), `Account` (`GRP_SUNDRY_CREDITORS`), `TraditionalInventoryService.record_stock_inward` / `record_purchase_return`, `TraditionalAccountingService.record_purchase_journal` + new `record_purchase_return_journal()`.
   - Replace stub `TraditionalPaymentService.get_supplier_bills_for_payment()` (`:2341`) with real query against `purchase_vouchers` + `payment_allocations`.
   - Add `traditional_*` Purchase & Purchase Return `@pyqtSlot` methods in `desktop/web_bridge.py` and prevent `PurchaseService` from mutating Traditional DB.
4. **Task 4 — Traditional Sales, Return & Startup Migration Blockers (~2h):**
   - Add `payment_method` (`CASH` / `CREDIT`) selector to `view-sales-voucher` (`index.html`/`app.js`), fix party lookup to use `traditional_listCustomers` in Traditional mode, expose `traditional_listSaleInvoices`, `traditional_cancelSaleInvoice`, `traditional_getSaleInvoiceForReturn`, `traditional_createSalesReturn`, `traditional_listSalesReturns` in `web_bridge.py`, and fix `voucher_print_service._get_sales_return_record` for Traditional mode.
   - Fix Migration `011` / startup backfill for legacy `SaleInvoice` `001` and fix `test_ts01_empty_disposable_database_upgrade` head assertion.

### Day 2 — Quotation UI, Purchase UI Repairs, Low-Memory Optimization & Verification
5. **Task 5 — Quotation UI & End-to-End Wiring (~2.5h):**
   - Add Quotation menu entry (`js/navigation.js`), Quotation Create/List/Detail view (`index.html`), status actions (`Accept`, `Reject`, `Convert to Sales Invoice`), and Quotation PDF print integration.
6. **Task 6 — Purchase UI Field & Routing Fixes (~2h):**
   - Route Purchase Entry, Purchase List, Purchase Return, and Supplier Outstanding (`total_purchased` key fix) to `traditional_*` slots when `isTrad` is true.
   - Fix `openModifyPurchaseVoucher` dead view (`view-select-purchase-modify` -> `modal-select-purchase-modify`), Purchase Return `purchase_rate` mapping (`app.js:15762`), and rate-precedence / price-history key mismatches (`app.js:13444, 13558`).
   - Wire `view-supplier-payment` bill allocation grid to `traditional_getSupplierBills` (if time permits; otherwise mark bill-level UI allocation optional if on-account works—prioritize bill grid!).
7. **Task 7 — Low-Memory Performance Optimization (~2.5h):**
   - Eliminate duplicate `run_traditional_migrations()` in `BackendBridge.__init__` (`desktop/web_bridge.py:112`).
   - Lazy-instantiate non-MVP/heavy services (`ocr_service`, `mobile_scanner_service`, `cert_service`, `backup_service`, Collections/AR-control) in `BackendBridge`; lazy-load `qrcode.js` only when Mobile Scanner opens.
   - Inline the 5 `styles.css` `@import`s, configure `QWebEngineProfile` HTTP cache cap + `--renderer-process-limit=1` / `--js-flags=--max-old-space-size=256`.
   - Fix SQLite `PRAGMA cache_size` / `temp_store = MEMORY`, remove `DatabaseManager(...)` re-instantiation in `company_service.py:55`, fix `get_today_sales_history` N+1 JOIN and `_scan_audit_log_max_vch_no` full-table scan, add SQL `LIMIT`/pagination to list queries (`list_accounts`, `list_customers`, `list_products`, `list_sale_invoices`, `list_purchase_vouchers`).
   - Debounce (`300ms`) modify-modal search inputs (`app.js:4019, 5547`), pause `js/dashboard.js` 1s clock when dashboard is inactive, and fix duplicate `.btn-activity-tab` listeners (`js/dashboard.js:616`).
8. **Task 8 — Isolated E2E & Regression Verification (~1h):**
   - Write & execute disposable-DB tests covering Quotation -> Accept -> Sales Conversion, Traditional Purchase -> Stock -> GL -> Return -> Supplier Payment, Traditional Sales Cash/Credit -> Return, and startup/query memory benchmarks.

---

## 7. Dependencies & Explicitly Deferred Features

### Key Dependencies
- **Production DB Upgrade Path:** Before production rollout (outside audit), `data/traditional_billing.db` (`009`) must migrate cleanly through `018` **and** run `scripts/backfill_sales_invoice_items.py` on existing invoice `001`.
- **Quotation Conversion Depends On:** `TraditionalProductService.save_sale_invoice` + Traditional `view-sales-voucher` payment-mode & customer fixes.
- **Traditional Supplier Bill Allocation Depends On:** `TraditionalProductService` persisting into `purchase_vouchers` (`010`) so `get_supplier_bills_for_payment` has real rows to settle.

### Features Explicitly Deferred Beyond 2-Day MVP
1. **UI Credit Note Application & Customer Refund Screens:** Backend (`2F.2C-5 B2.4`, Migration `017`) is complete and tested; building new frontend screens/modals is deferred unless time remains on Day 2.
2. **Traditional Sales Invoice Modification (`modify_sale_invoice`) & Purchase Voucher Modification:** In Traditional double-entry accounting, immutable vouchers + Returns/Credit/Debit Notes cover corrections safely within 2 days.
3. **Full SPA Modularization / Bundler Rewrite:** Splitting all 8,052 lines of `index.html` and 22,631 lines of `app.js` into lazy-loaded Web Components is deferred; targeted lazy-loading, debouncing, SQL pagination, and WebEngine limits deliver immediate low-memory relief within 2 days.
4. **Full Async `QThreadPool` IPC Refactor:** Rewriting all 100+ `@pyqtSlot` methods to async workers is deferred; eliminating N+1 queries and adding SQL `LIMIT` removes UI freezes.
5. **Broken Non-MVP Extras:** Invoice OCR (`ocr_service` / `modal-ocr`), Mobile Barcode Scanner (`mobile_scanner_service`), User/Role Admin UI (`sub-admin-users` placeholder), Standalone Dr./Cr. Note w/o Items, Bulk Updates, Change Financial Year UI, and full statutory GSTR-1/GSTR-3B export suites.

---

## Post-Execution Resolution Addendum (2026-12-03)

Stages 0–4 executed against this baseline audit:
- **Root Cause #1 (Split-Brain Purchase & Sales):** RESOLVED for MVP — Traditional Purchase entry/list/details/rate-precedence/price-history/print/supplier-bills (`services/traditional_product_service.py`, `services/traditional_payment_service.py`) and Traditional Sales entry/payment-mode selector (`CASH`/`BANK`/`CREDIT`)/customer-lookup/product-lookup/register/print (`desktop/web_bridge.py`, `index.html`, `app.js`, `services/printing_service.py`) now route strictly to Traditional Billing DB.
- **Root Cause #2 (Quotation Module Missing):** RESOLVED — Standalone `Quotation` & `QuotationItem` models, Migration `018_add_quotations`, `services/traditional_quotation_service.py`, print HTML, 10 WebBridge IPC slots, and `#view-quotation-entry` / `#view-quotation-list` UI views implemented and verified.
- **Root Cause #3 (Production DB Preservation):** PRESERVED — Production databases remain untouched (`009_merge_config_and_payments` on `data/traditional_billing.db`); all MVP tests and benchmarks executed on disposable DBs.
- **Root Cause #4 (Startup & Memory Overhead):** OPTIMIZED — Single Alembic initialization per process, SQLite 4 MB bounded cache (`mmap_size=0`), Chromium `--max-old-space-size=192`, lazy domain service instantiation (`15 -> 3` at boot), batched Purchase N+1 queries (`189 -> 12` SQL queries for 60 vouchers), and reduced idle JS polling (`0.0%` idle CPU).
- See [MVP_FINAL_TEST_REPORT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/MVP_FINAL_TEST_REPORT.md), [MVP_KNOWN_ISSUES.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/MVP_KNOWN_ISSUES.md), and [MVP_RELEASE_CHECKLIST.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/MVP_RELEASE_CHECKLIST.md).
