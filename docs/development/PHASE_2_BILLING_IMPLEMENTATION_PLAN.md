# Phase 2 — Billing & Migration Implementation Plan

**Date:** `2026-12-04`  
**Predecessors:**
- Phase 1 Formal Closure (`ACCEPTED` — [PHASE_1_FORMAL_CLOSURE.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FORMAL_CLOSURE.md))
- [PHASE_2_ENTRY_ASSESSMENT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_2_ENTRY_ASSESSMENT.md) & [PHASE_2_PREIMPLEMENTATION_VERIFICATION.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_2_PREIMPLEMENTATION_VERIFICATION.md)
- [PHASE_2_MIGRATION_INDEPENDENT_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_2_MIGRATION_INDEPENDENT_AUDIT.md)

**Architectural Invariant:** **Traditional Billing** (`TraditionalDatabaseManager` / SQLAlchemy `Decimal` / `QTY_SCALE=1000` / double-entry GL) and **Fast Billing POS** (`DatabaseManager` / lightweight POS workflows) **remain strictly separate destination and runtime engines**. No cross-database fallback is permitted.

---

## Cross-Track Dependency Sequence

```
[Owner Decisions 1–3 + Anonymised BUSY/Tally Samples]
   │
   ├──► Track B: Traditional Purchase Entry (DEF-09 Creditor Parity + DEF-08 Boundary)
   │       │
   │       └──► Track A: Traditional Sales Billing (DEF-08 Sales Return/Print Isolation + DEF-15 GST Math + DEF-16/17/18)
   │
   ├──► Track C: Fast Billing POS (DEF-11 RBAC + DEF-13 UI Isolation + DEF-26 Idempotency + Fast DB Separation + MIG-F04)
   │
   └──► Track D: BUSY/Tally Migration Certification
           ├─ Gate D1: Remediate Migration Audit Findings (MIG-F01..MIG-F06) & Track A source voucher preservation hook
           ├─ Gate D2: Parse, Map & Build Dedicated BUSY/Tally Flatteners Using Real Anonymised Samples
           └─ Gate D3: Disposable-DB End-to-End Certification + Reconciliation Sign-Off
```

*(Recommended Order: **Track B -> Track A -> Track C (parallelizable cleanly) -> Track D** so Migration Centre imports inherit finalized Traditional Creditor/GST/Purchase-Return/Fast-POS contracts without rework.)*

---

## Track A — Traditional Sales Billing (`TraditionalDatabaseManager` Only)

### 1. Scope & Defects Addressed
- **`DEF-08` (Workflow Isolation):** Expose `traditional_getSaleInvoiceForReturn`, `traditional_createSalesReturn`, `traditional_getSalesReturn`, `traditional_listSalesReturns` (plus `traditional_applyCreditToInvoice`, `traditional_createCustomerRefund`) in [web_bridge.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py), and route `#view-sales-return` & `openModifySaleInvoice()` in [app.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/app.js) strictly away from Fast Billing (`getVoucherDetails`, `createSalesReturn`, `modifySaleInvoice`). Fail closed on unsupported Traditional invoice modification unless explicitly implemented.
- **`DEF-20` (Voucher Print Isolation & Read Locks):** Update [voucher_print_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/voucher_print_service.py) to use `read_session_scope()` for read queries and query Traditional `SaleReturn`/`PurchaseVoucher`/`PurchaseReturn` when in Traditional mode.
- **`DEF-15` (Sales & Quotation GST Arithmetic Parity):** Standardize [traditional_product_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_product_service.py) (`calculate_invoice_totals`, `save_sale_invoice`, `create_sales_return`) and [traditional_quotation_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_quotation_service.py) so `total_tax` is computed first, `cgst = round(total_tax / 2)`, `sgst = total_tax - cgst`, and `SaleInvoice` headers match `SUM(SaleInvoiceItem)`. Enforce `parse_decimal()` on `qty` and discounts cleanly. *(Apply voucher-level vs per-item GST per Owner Decision #2.)*
- **`DEF-16` (Return/Credit-Aware Invoice Status):** Delegate invoice outstanding/audit checks in `get_sale_invoice()` and `TraditionalFinancialReconciliationService.audit_sales_invoices_payment_status()` to `TraditionalPaymentService.get_customer_invoice_outstanding()`.
- **`DEF-17` (Quotation Expiry & Scoped Numbering):** Pass today's `acceptance_date` in `traditional_acceptQuotation()`, scope manual quotation number uniqueness to `(company_id, branch_id, financial_year, series, quotation_number)`, and expose Expire button in Quotation UI.
- **`DEF-18` (Sales Payment Modes) & `DEF-21` / `DEF-29` (Sales Reporting Parity):** Expose `UPI`, `CARD`, `NEFT`, `RTGS`, `CHEQUE` in `#vch-payment-method` ([index.html](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/index.html)), route `#view-reports` / `#view-day-book` in Traditional mode away from Fast DB slots, exclude `CANCELLED` invoices and filter `branch_id` in [traditional_dashboard_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_dashboard_service.py), and enforce `as_of_date` on `CustomerReceipt` advances in `get_customer_outstanding()`.

### 2. Required Owner Decisions Before Track A Execution
- **Decision A1 (`DEF-15`):** Keep voucher-level `sale_type` GST rate (fixing odd-paisa split + line/header parity) vs switch Sales Invoices & Quotations to per-item `Item.tax_rate_percent` (matching Purchase).
- **Decision A2 (`cancel_sale_invoice` / `cancel_sales_return`):** Keep unexposed in UI during Phase 2 vs implement full GL + `STOCK_OUT`/`STOCK_RET` reversals first.

### 3. Acceptance & Verification Gate
- Zero calls from any Traditional Sales / Return / Quotation / Report / Print screen to Fast DB (`anti_matrix_billing.db` untouched).
- `cgst + sgst + igst == total_tax`; `SUM(SaleInvoiceItem)` matches `SaleInvoice` + GL; expired quotations rejected via IPC `traditional_acceptQuotation`; all accepted `2F.2C-5` Sales Return (`80/80` functional), Quotation (`6/6`), Sales Pricing, and Phase 1 tests pass on disposable DBs.

---

## Track B — Traditional Purchase Entry (`TraditionalDatabaseManager` Only)

### 1. Scope & Defects Addressed
- **`DEF-09` (Canonical Creditor Parity):** Mirror `DEBTOR_ACCOUNT_TYPES` in [traditional_accounting_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py) with `CREDITOR_ACCOUNT_TYPES = ("CREDITOR", "BOTH", "SUNDRY CREDITORS", "SUPPLIER")`, `is_creditor_account_type()`, and `creditor_account_filter()`. Apply consistently across all 5 supplier paths:
  1. `TraditionalProductService.save_purchase_voucher()` (`L3578`)
  2. `TraditionalPaymentService._validate_supplier_account()` (`L1486`)
  3. `TraditionalAccountingService.get_payables_report()` (`L2931`)
  4. `TraditionalFinancialReconciliationService.reconcile_supplier_ap()` (`L326`)
  5. `TraditionalCustomerService.list_customers(..., account_type="CREDITOR")` (`L188`) *(also sync Debtor branch `L186`)*
- **`DEF-08` (Purchase Modify & Purchase Return Disposition):**
  - Remove broken/cross-DB routes (`openModifyPurchaseWorkspace` opening missing `view-select-purchase-modify`; `#view-purchase-return` calling Fast `createPurchaseReturn` on `PurchaseService`).
  - **Per Owner Decision B1:** Either fail-closed clearly in Traditional mode (Option A), OR implement `TraditionalProductService.create_purchase_return()` + `TraditionalAccountingService.record_purchase_return_journal()` (integrating existing `TraditionalInventoryService.record_purchase_return()`) and `traditional_*` Purchase Return IPC slots (Option B).
- **`DEF-19` & `DEF-22` (Purchase Print Escaping & ORM Alignment):** Escape HTML/XML fields (`html.escape` / `xml_escape`) in `format_purchase_voucher_html()` & ReportLab Purchase PDF builders (`services/printing_service.py`); restore missing `Decimal` import in `db/traditional_models.py:228` and align `PaymentAllocation.purchase_voucher_id` ORM `ForeignKey("purchase_vouchers.id", ondelete="SET NULL")` with Migration `013` (zero schema migration required).
- **`DEF-23` Quick Hygiene:** Fix `list_purchase_vouchers(status=...)` dropping `.limit()` (`traditional_product_service.py:4138`).

### 2. Required Owner Decision Before Track B Execution
- **Decision B1 (`DEF-08`):** Confirm Option A (fail-closed Traditional Purchase Modify / Return UI buttons) vs Option B (build full Traditional Purchase Return + AP/GL reversal service).

### 3. Acceptance & Verification Gate
- Parameterized disposable-DB tests prove `"Creditor"`, `"Both"`, `"CREDITOR"`, `"Sundry Creditors"`, `"Supplier"` succeed uniformly across Purchase save, Supplier lookup, Supplier Payment, Payables, and AP Reconciliation, while `"Debtor"`/`"Cash"`/`"Sundry Creditor Accounts"` fail closed.
- Dual-role `"Both"` accounts never cross-contaminate AR and AP subledgers.
- Print builders safely render `"A & B <Corp>"` inputs; zero queries hit `anti_matrix_billing.db`.

---

## Track C — Fast Billing POS (`DatabaseManager` Only)

### 1. Scope & Defects Addressed
- **Strict Fast Database Isolation (Remove Legacy Fallback Bridges):** Eliminate cross-DB discovery in `services/supplier_service.py` (`_get_db_and_company_id()` prioritizes `traditional_db_manager`!) and `services/purchase_service.py` (falls back to `traditional_db_manager`), so Fast Billing services talk exclusively to Fast `DatabaseManager`. Also verify `_require_traditional_session()` in [web_bridge.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py) does not leak or synthesize cross-engine sessions improperly (`DEF-14`).
- **`DEF-11` (Fast Billing & Shared RBAC Hardening):** Add `_require_authorized_role(...)` & `_require_authorized_company(...)` guards to unguarded Fast/shared IPC slots (`createCompany`, `modifySaleInvoice`, `createSalesReturn`, `recordStockAdjustment`, `recordStockTransfer`, `getDayBook`, `getTrialBalance`, `getReportFiltered("gross_profit")`, `getLowStockAlerts`), blocking unauthorized `Cashier`/cross-company calls consistently.
- **`DEF-26` (Fast POS Checkout Idempotency & Accounting Consistency):** Add explicit `idempotency_key` deduplication on Fast Billing `BillingService.create_sale_invoice()` (preventing duplicate double-clicks/reprints) and enforce `DR == CR` validation if raw Fast `AccountingService` journals remain exposed.
- **`DEF-13` & `DEF-28` UI Fixes:** Restore standalone Fast UI mode tests (`test_p2d3`, `test_p2f1`), add optional chaining `container.dataset?.rendered` (`js/dashboard.js:637`), and resolve after approval whether `test_alpha_billing_ui.py:146` / `test_login_first_and_dashboard_isolation.py:54` are updated or UI layout synced.
- **Migration Hook (`MIG-F04`):** Implement missing `branches_godowns` (`branches` table) and `tax_config` (`GstTaxConfigService(fast_storage_path=...).save_fast_config(...)`) execution handlers inside `_execute_fast_billing()` cleanly isolated to `fast_db`.

### 2. Acceptance & Verification Gate
- Zero Fast Billing services or tests read or touch `traditional_billing.db`.
- `Cashier` / unauthenticated callers receive `authenticated: False` on restricted Fast Inventory/Report/Modify/Company slots; `7/7` Fast QA tests + isolated `DEF-11` / `DEF-26` / `DEF-13` tests pass cleanly.

---

## Track D — BUSY / Tally Migration Certification (`Data Import & Migration Centre`)

### Gate D1 — Pre-Certification Remediation (`MIG-F01`–`MIG-F06`)
1. **`MIG-F01` (Independent Source-vs-Destination Reconciliation):** Capture explicit source file sums (`opening_dr`, `opening_cr`, `purchase_source_total`, `sales_source_total`, `returns_source_qty`, `journals_dr`, `journals_cr`, and entity counts) during parsing/validation BEFORE live service execution so Reconciliation catches true mismatches (tax/discount/rounding drift between source export and recalculated ERP voucher) rather than comparing destination output to DB aggregates.
2. **`MIG-F02` (Historical Voucher Number Preservation):** Add controlled explicit `voucher_number` / historical import parameter on `TraditionalProductService.save_sale_invoice()` (uniquely scoped & sequence-synced cleanly) or maintain an immutable `batch_invoice_ref_map` (`source_voucher_no -> created_sale_invoice_id`) inside the batch so same-batch `returns` and `receipts_payments` allocations resolve source invoice references accurately.
3. **`MIG-F03` (Existing-DB Master Duplicate Handling & Cross-Batch Idempotency):** Query destination company existing `Item.sku` / `Account.name`/`code` during `validate_and_preview()` with configurable duplicate policy (`SKIP_EXISTING`, `FAIL_ON_EXISTING`); compute deterministic content-hash idempotency keys (company + category + source key) alongside batch log checks; exclude cut-off archived sales invoices from `staged_sales_vouchers`.
4. **`MIG-F05` & `MIG-F06` (Payload Completeness & UI Polish):** Forward `credit_limit`/`credit_days`/`pan` (`TraditionalCustomerCreditService`), `min_stock`/`reorder_level`, supplier `payment_terms`/`allocated_invoice_no` (`create_supplier_payment(..., allocations=...)`) into live execution payloads; wire `migration_listMappingTemplates` & sheet `<select>` dropdown in `js/migration_centre.js`; validate `len(file_b64)` prior to `base64.b64decode` in `web_bridge.py`.

### Gate D2 — Real Sample Adapter Implementation & Flattening
- Upon receipt of anonymised exports per [BUSY_TALLY_SAMPLE_EXPORT_REQUIREMENTS.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BUSY_TALLY_SAMPLE_EXPORT_REQUIREMENTS.md):
  1. Inspect actual XML/Excel/CSV header layouts, report banner rows, continuation lines, `Dr`/`Cr` conventions, Bill Sundry rows, and GST column splits without guessing schemas.
  2. Implement verified **Tally XML Unnester** (`<TALLYMESSAGE>` `<VOUCHER>` header + `ALLINVENTORYENTRIES.LIST` / `ALLLEDGERENTRIES.LIST` / `BILLALLOCATIONS.LIST` -> tabular multi-line rows) and verified **BUSY Banner/Continuation Pre-Processor** inside modular adapter helpers (`services/data_import_adapters.py` cleanly separated from core engine).

### Gate D3 — Full Certification Test Gate (Disposable DBs Only)
- Import full anonymised BUSY (`customers`, `suppliers`, `items`, `opening_balances`, `opening_stock`, `purchases`, `sales`, `returns`, `receipts_payments`, `journals`) and Tally XML/Excel datasets into clean disposable Traditional and Fast Billing DBs:
  - Verify `0.00` Trial Balance, AR/AP Subledger, Inventory Qty & Value, Tax Split, and Voucher Count variance against source `expected_totals`.
  - Verify midpoint crash rollback, repeat-file idempotency, cross-company/RBAC blocks, `PRAGMA integrity_check == 'ok'`, `foreign_key_check == []`, and unchanged protected DB hashes before declaring **BUSY & Tally Certified**.
