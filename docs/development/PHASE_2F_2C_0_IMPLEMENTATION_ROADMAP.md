# PHASE 2F.2C-0 — IMPLEMENTATION ROADMAP
## Phased Implementation Plan for Traditional Sales-to-GL Integration (Phases 2F.2C-1 to 2F.2C-6)

**Milestone:** Phase 2F.2C-0: Traditional Sales-to-GL Read-Only Workflow Audit  
**Author:** Anti-Matrix Core Engineering Architecture Team  
**Date:** 2026-11-26  
**Status:** COMPLETE & AUTHORITATIVE  
**Database Integrity:** Verified Unchanged (`data/traditional_billing.db`, `data/anti_matrix_billing.db`)

---

## 1. Architectural Strategy & Guiding Principles

This implementation roadmap outlines the step-by-step engineering plan to transition Traditional Sales Invoicing from an isolated data silo into a fully unified enterprise ERP engine.

### Strict Non-Negotiable Invariants:
1. **Zero Downtime & Zero Regression:** Preserve Phase 2E.2 financial rounding and Fast Billing database isolation (`data/anti_matrix_billing.db` must remain physically separate).
2. **Single Transaction Boundary:** An invoice transaction must commit atomically across `sales_invoices`, `sales_invoice_items`, `stock_balances`, `stock_movements`, `journal_entries`, `journal_entry_lines`, and `audit_logs`.
3. **Disposable Database Validation First:** Every phase must be developed, tested, and validated on disposable temporary databases before touching staging or production configurations.
4. **Preserve Production Databases:** Production SQLite database hashes must remain invariant until an approved production migration window.

---

## 2. Phased Roadmap Overview

```mermaid
flowchart TD
    Audit["Phase 2F.2C-0: Workflow Audit (Complete)"] --> Phase1["Phase 2F.2C-1: Relational Line Items Persistence"]
    Phase1 --> Phase2["Phase 2F.2C-2: Real-Time Stock Deduction"]
    Phase2 --> Phase3["Phase 2F.2C-3: Double-Entry General Ledger Integration"]
    Phase3 --> Phase4["Phase 2F.2C-4: Receivables & Settlement Tracking"]
    Phase4 --> Phase5["Phase 2F.2C-5: Sales Returns & Reversals"]
    Phase5 --> Phase6["Phase 2F.2C-6: Unified Reporting & Reconciliation Gate"]
```

---

## 3. Detailed Phase Breakdown

### Phase 2F.2C-1: Sales Line Item Relational Persistence
- **Objective:** Activate dual-write and relational query capabilities for `sales_invoice_items` (materialized in Migration 011).
- **Deliverables:**
  1. Update `TraditionalProductService.save_sale_invoice()`:
     - Compute line-item taxes (`taxable_amount`, `tax_rate`, `cgst_amount`, `sgst_amount`, `igst_amount`, `line_total`).
     - Instantiate and persist `SaleInvoiceItem` objects associated with `sale_inv.items`.
     - Maintain backward compatibility by continuing to populate `items_json`.
  2. Implement `TraditionalProductService.get_sale_invoice(invoice_id)`:
     - Query `SaleInvoice` with eager load `joinedload(SaleInvoice.items)`.
     - Return structured invoice dictionary with normalized line items.
  3. Add WebBridge slot: `traditional_getSaleInvoice(invoice_id: str) -> str`.
- **Target Files:**
  - `services/traditional_product_service.py`
  - `desktop/web_bridge.py`
- **Testing Scope:**
  - Create `tests/traditional/test_traditional_sales_items_persistence.py`.
  - Validate relational item count, tax calculations, foreign key integrity, and cascade behavior.

---

### Phase 2F.2C-2: Real-Time Stock Deduction & Ledger Integration
- **Objective:** Decrement physical inventory and append immutable movement records upon invoice save.
- **Deliverables:**
  1. Refactor `TraditionalInventoryService.record_stock_outward()`:
     - Add `session: Optional[Session] = None` argument to permit transaction sharing.
     - When session is provided, execute within caller's scope without creating a new session.
  2. Wire Stock Deduction in `TraditionalProductService.save_sale_invoice()`:
     - For each line item, call `inventory_service.record_stock_outward(..., session=session)`.
     - Handle `allow_negative_stock` policy. If insufficient stock, raise `InsufficientStockError` causing complete transaction rollback.
  3. Wire Idempotency: `idempotency_key = f"STOCK_OUT:{invoice_id}:{item_id}"`.
- **Target Files:**
  - `services/traditional_inventory_service.py`
  - `services/traditional_product_service.py`
- **Testing Scope:**
  - Create `tests/traditional/test_traditional_sales_stock_deduction.py`.
  - Validate stock balance decrements, fixed-point scale accuracy (scale=1000), `stock_movements` ledger entries, negative stock policy blocking, and rollback atomicity.

---

### Phase 2F.2C-3: Automated General Ledger & Journal Integration
- **Objective:** Wire `TraditionalAccountingService.record_sales_journal()` into `save_sale_invoice()`.
- **Deliverables:**
  1. Inject `TraditionalAccountingService` into `TraditionalProductService`.
  2. Validate period status before voucher generation: `accounting_service.validate_period_is_open(company_id, vch_date, session=session)`.
  3. Invoke `accounting_service.record_sales_journal()` inside `save_sale_invoice()` session:
     - Route Cash Sales to `CASH` or specified bank account.
     - Route Credit Sales to verified `customer_account_id` in `GRP_SUNDRY_DEBTORS`.
     - Credit `SALES` (General Sales Revenue).
     - Credit `OUTPUT_CGST`, `OUTPUT_SGST`, `OUTPUT_IGST`.
     - Balance via `ROUND_OFF`.
     - Set `idempotency_key = f"SALES_JOURNAL:{invoice_id}"`.
- **Target Files:**
  - `services/traditional_product_service.py`
  - `services/traditional_accounting_service.py`
- **Testing Scope:**
  - Create `tests/traditional/test_traditional_sales_accounting_integration.py`.
  - Validate balanced journal entries ($\text{Debits} = \text{Credits}$), trial balance impact, profit & loss revenue recognition, and period closure rejection.

---

### Phase 2F.2C-4: Receivables & Customer Receipts Allocation Integration
- **Objective:** Reconcile commercial payment modes with invoice status and Accounts Receivable subledger.
- **Deliverables:**
  1. Correct `SaleInvoice.status` logic:
     - Cash / Immediate Settlement $\rightarrow$ `'PAID'`.
     - Credit Sale $\rightarrow$ `'UNPAID'`.
     - Verify customer account exists, is active, and is mapped to `GRP_SUNDRY_DEBTORS`.
  2. Validate `TraditionalPaymentService.create_customer_receipt()`:
     - Verify partial allocations update remaining balance without mutating invoice header.
     - Validate multi-invoice settlements.
  3. Reconcile AR: Confirm `reconcile_customer_ar()` achieves zero variance ($\text{diff} = 0.00$).
- **Target Files:**
  - `services/traditional_product_service.py`
  - `services/traditional_payment_service.py`
- **Testing Scope:**
  - Create `tests/traditional/test_traditional_sales_ar_integration.py`.
  - Test credit invoice generation, receipt settlement, partial payments, and subledger-to-GL zero variance.

---

### Phase 2F.2C-5: Traditional Sales Returns, Credit Notes & Reversals
- **Objective:** Implement full lifecycle of Sales Returns (Credit Notes) and invoice cancellations.
- **Deliverables:**
  1. Implement `TraditionalProductService.create_sales_return(company_id, user_id, return_data)`:
     - Validate original invoice and ensure it is not cancelled.
     - Enforce cumulative return limit ($\sum \text{Returns} \le \text{Sold Qty}$).
     - Preserve original invoice line rates and tax rates.
     - Insert `sales_returns` header and `sales_return_items`.
     - Restore inventory via `TraditionalInventoryService.record_sales_return()`.
     - Post double-entry Credit Note journal via `record_sales_return_journal()`.
  2. Implement `traditional_cancelSaleInvoice(invoice_id, reason)`:
     - Atomically reverse stock and journal entry, marking status `'CANCELLED'`.
  3. WebBridge slots: `traditional_createSalesReturn`, `traditional_listSalesReturns`, `traditional_cancelSaleInvoice`.
- **Target Files:**
  - `services/traditional_product_service.py`
  - `services/traditional_inventory_service.py`
  - `services/traditional_accounting_service.py`
  - `desktop/web_bridge.py`
- **Testing Scope:**
  - Create `tests/traditional/test_traditional_sales_returns_reversals.py`.
  - Test partial returns, full returns, over-return rejection, stock re-entry, credit note journal balancing, and invoice cancellation.

---

### Phase 2F.2C-6: Unified Reporting, UI Alignment & Final Audit Gate
- **Objective:** Connect UI Sales Register to Traditional Billing, implement statutory GSTR-1 reporting, and certify final audit gate.
- **Deliverables:**
  1. Add WebBridge slot: `traditional_listSaleInvoices(filters_json: str) -> str`.
  2. Update `app.js`: In `renderSalesRegister()`, check `isTrad` mode. If true, invoke `traditional_listSaleInvoices` and populate the table with Traditional invoices.
  3. Implement Traditional GSTR-1 extraction queries (B2B, B2C Large, B2C Small, HSN Summary, Document Summary).
  4. Run full regression suite across Fast Billing and Traditional Billing.
- **Target Files:**
  - `desktop/web_bridge.py`
  - `app.js`
  - `services/reporting_service.py` or new `services/traditional_reporting_service.py`
- **Testing Scope:**
  - End-to-end integration tests verifying UI bridge communication, register filtering, GSTR-1 JSON output, and database hash preservation.

---

## 4. Phase Verification Matrix & Gate Criteria

| Phase | Core Deliverable | Verification Gate Criteria |
|---|---|---|
| **2F.2C-1** | `sales_invoice_items` persistence | $\text{Count}(\text{Header}) \times \text{Avg}(\text{Lines}) = \text{Count}(\text{Line Items})$. Zero orphaned lines. Strict decimal precision. |
| **2F.2C-2** | Real-time stock deduction | $\Delta \text{StockBalance} = -\text{Invoice Qty}$. `StockMovement` logged with `OUTWARD`. Negative stock policy respected. |
| **2F.2C-3** | Double-entry journal posting | $\sum \text{Debits} = \sum \text{Credits}$. Idempotency key prevents duplicates. Closed periods rejected. |
| **2F.2C-4** | Receivables & Settlement | Credit invoice status `'UNPAID'`. `reconcile_customer_ar()` reports $\text{diff} = 0.00$. |
| **2F.2C-5** | Sales Returns & Reversals | Over-returns rejected. Stock restored. Credit note journal balanced. Invoices cancelled cleanly. |
| **2F.2C-6** | UI Register & Statutory Reports | Sales Register displays Traditional bills. GSTR-1 extracts valid data. Full test suite passes. |
