# Phase 2F.2C-5 — Stage A: Architectural Audit & Design Review
## Traditional Sales Returns, Credit Notes & Invoice Reversals

**Milestone:** Phase 2F.2C-5 — Stage A (Architectural Audit & Design Review)  
**Author:** DeepMind Antigravity Core Verification & Architecture Engine  
**Date:** 2026-11-29  
**Decision Gate:** **DESIGN READY FOR B1**  
**Execution Status:** STAGE A COMPLETE — ZERO IMPLEMENTATION (AWAITING STAGE B1 AUTHORIZATION)  

---

## 1. Executive Summary

This document presents the authoritative architectural audit and engineering design specification for **Phase 2F.2C-5: Traditional Sales Returns, Credit Notes & Invoice Reversals**.

Alpha Billing V2 has successfully operationalized the forward sales lifecycle in Traditional Billing:
- **Phase 2F.2C-1:** Relational Line Item Persistence (`SaleInvoiceItem` dual-write and query).
- **Phase 2F.2C-2:** Real-Time Stock Deduction & Immutable Ledger Tracking (`TraditionalInventoryService.record_stock_outward()`).
- **Phase 2F.2C-3:** Double-Entry General Ledger Integration (`TraditionalAccountingService.record_sales_journal()`).
- **Phase 2F.2C-4:** Complete Accounts Receivable, Receipts, Ageing, Controls, Credit Management, and Collections Subsystems (`C4.1` through `C4.8`).

### The Critical Gap Identified
Traditional Billing currently possesses **zero capability to process sales returns, issue credit notes, or void/cancel committed sales invoices**. Once an invoice is committed in Traditional Billing:
1. Returned merchandise cannot be re-admitted into inventory.
2. No formal Credit Note voucher can be generated.
3. No reversing double-entry journal can be posted to the General Ledger.
4. Accounts Receivable subledgers cannot be credited for returned goods.
5. Inadvertently posted or erroneous invoices cannot be cancelled, leaving them permanently outstanding in AR aging and Collections worklists.
6. The existing desktop UI (`view-sales-return`) routes exclusively to Fast Billing's `BillingService.create_sales_return()`, which operates solely on `data/anti_matrix_billing.db`, causing failures or cross-database mismatches when logged into a Traditional company.

### Primary Audit Finding: Zero Migrations Required
Independent inspection confirms that **Migration 012 (`012_add_sales_and_purchase_returns.py`) already materialized the complete relational schema** for `sales_returns` and `sales_return_items` in Traditional Billing, and the corresponding ORM models `SaleReturn` and `SaleReturnItem` exist in `db/traditional_models.py`. Physical stock restoration (`record_sales_return()`) is already implemented in `TraditionalInventoryService`. 

Therefore, **Phase 2F.2C-5 requires ZERO database migrations**. The entire operational lifecycle can be realized through service wiring, accounting integration, IPC exposure, and frontend dispatch.

---

## 2. Evidence Inventory

| Category | Component / Artifact | Source Location | Current State / Finding |
| :--- | :--- | :--- | :--- |
| **Data Models** | `SaleInvoice`, `SaleInvoiceItem` | `db/traditional_models.py` L400–475 | Active, operational in Traditional Billing. |
| **Data Models** | `SaleReturn`, `SaleReturnItem` | `db/traditional_models.py` L478–534 | Materialized in Migration 012; zero service instantiation. |
| **Migrations** | `012_add_sales_and_purchase_returns.py` | `traditional_migrations/versions/` | Materializes `sales_returns` & `sales_return_items`. |
| **Inventory** | `record_sales_return()` | `services/traditional_inventory_service.py` L874–955 | Implemented; manages own session (needs session sharing). |
| **Accounting** | `record_sales_journal()` | `services/traditional_accounting_service.py` L2885–2968 | Implemented for forward sales; no return journal method. |
| **Accounting** | `reverse_journal_entry()` | `services/traditional_accounting_service.py` L985–1065 | Fully functional compensating journal reverser. |
| **AR / Payments** | `get_customer_invoice_outstanding()` | `services/traditional_payment_service.py` L1100–1180 | Tracks receipts; currently unaware of credit notes. |
| **IPC Bridge** | `createSalesReturn`, `listSalesReturns` | `desktop/web_bridge.py` L1322–1340 | Routes strictly to Fast Billing (`billing_service`). |
| **UI Screen** | `view-sales-return`, `modal-sales-return` | `index.html` L2115–2160, L7080–7145 | UI markup exists; routes exclusively to Fast Billing. |
| **UI Logic** | `submitSalesReturnWorkspace()` | `app.js` L15390–15490 | Calls Fast Billing bridge slot; no Traditional dispatch. |

---

## 3. Existing Architecture Review

```
FORWARD SALES LIFECYCLE (PHASES 2F.2C-1 .. 2F.2C-4) - FULLY OPERATIONAL:
[UI Checkout] ---> [web_bridge.py] ---> [TraditionalProductService.save_sale_invoice]
                                                |
                         +----------------------+----------------------+
                         |                      |                      |
                         v                      v                      v
              [sales_invoices]        [TraditionalInventory]    [TraditionalAccounting]
              [sales_invoice_items]   record_stock_outward()    record_sales_journal()
              (Relational Rows)       (StockMovement OUTWARD)   (DR Debtor / CR Sales+GST)

RETURN & CANCELLATION LIFECYCLE - CURRENT STATUS:
[UI Return]   ---> [web_bridge.py] ---> [BillingService (Fast DB ONLY)] ---> [CROSS-TENANT FAILURE]
                         |
                         x (Traditional Service Missing)
                         v
              [sales_returns]          (Schema exists from Migration 012, but unused)
              [sales_return_items]     (Schema exists from Migration 012, but unused)
              [Stock Restitution]      (record_sales_return exists, but uncalled)
              [Credit Note Journal]    (record_sales_return_journal DOES NOT EXIST)
              [Invoice Cancellation]   (cancel_sale_invoice DOES NOT EXIST)
```

---

## 4. Existing Database Schema Analysis (Migration 012)

The tables `sales_returns` and `sales_return_items` were materialized in Migration 012:

### 4.1 Header Table: `sales_returns`
- `id`: `VARCHAR(36)`, Primary Key.
- `company_id`: `VARCHAR(36)`, Foreign Key to `companies.id` (`ON DELETE CASCADE`), Indexed.
- `branch_id`: `VARCHAR(36)`, Foreign Key to `branches.id` (`ON DELETE CASCADE`), Indexed.
- `financial_year`: `VARCHAR(20)`, Not Null.
- `voucher_number`: `VARCHAR(50)`, Not Null.
- `return_date`: `VARCHAR(20)`, Not Null (`YYYY-MM-DD`).
- `original_invoice_id`: `VARCHAR(36)`, Foreign Key to `sales_invoices.id` (`ON DELETE SET NULL`), Indexed.
- `account_id`: `VARCHAR(36)`, Foreign Key to `accounts.id` (`ON DELETE RESTRICT`), Indexed.
- `party_name`: `VARCHAR(255)`, Not Null.
- `narration`: `TEXT`, Nullable.
- `taxable_amount`: `NUMERIC(12, 2)`, Default `0.00`, Not Null.
- `cgst_amount`: `NUMERIC(12, 2)`, Default `0.00`, Not Null.
- `sgst_amount`: `NUMERIC(12, 2)`, Default `0.00`, Not Null.
- `igst_amount`: `NUMERIC(12, 2)`, Default `0.00`, Not Null.
- `round_off`: `NUMERIC(12, 2)`, Default `0.00`, Not Null.
- `grand_total`: `NUMERIC(12, 2)`, Default `0.00`, Not Null.
- `journal_id`: `VARCHAR(36)`, Foreign Key to `journal_entries.id` (`ON DELETE SET NULL`), Nullable.
- `status`: `VARCHAR(20)`, Default `'POSTED'`, Not Null.
- `created_by`: `VARCHAR(36)`, Foreign Key to `users.id` (`ON DELETE SET NULL`), Nullable.
- `created_at`: `DATETIME` (`UTCDateTime`), Not Null.
- **Constraints & Indexes:**
  - `uq_sales_returns_comp_fy_vch`: Unique constraint on `(company_id, financial_year, voucher_number)`.
  - `ix_sales_returns_comp_date`: Index on `(company_id, return_date)`.
  - Foreign key indexes on `company_id`, `branch_id`, `original_invoice_id`, `account_id`.

### 4.2 Line Items Table: `sales_return_items`
- `id`: `VARCHAR(36)`, Primary Key.
- `return_id`: `VARCHAR(36)`, Foreign Key to `sales_returns.id` (`ON DELETE CASCADE`), Indexed.
- `item_id`: `VARCHAR(36)`, Foreign Key to `items.id` (`ON DELETE SET NULL`), Indexed.
- `item_name`: `VARCHAR(255)`, Not Null.
- `quantity`: `NUMERIC(12, 3)`, Not Null.
- `rate`: `NUMERIC(12, 2)`, Not Null.
- `taxable_amount`: `NUMERIC(12, 2)`, Not Null.
- `tax_rate`: `NUMERIC(5, 2)`, Default `0.00`.
- `cgst_amount`: `NUMERIC(12, 2)`, Default `0.00`.
- `sgst_amount`: `NUMERIC(12, 2)`, Default `0.00`.
- `igst_amount`: `NUMERIC(12, 2)`, Default `0.00`.
- `line_total`: `NUMERIC(12, 2)`, Not Null.

**Audit Verification:** The schema completely satisfies all functional, relational, financial, and audit requirements for sales returns and credit notes.

---

## 5. Existing Service Methods Inspection

1. **`TraditionalProductService`:**
   - Implements `save_sale_invoice()`: manages atomic commits, line calculation, stock outward deduction, and GL journal posting.
   - Implements `get_sale_invoice()`: eager-loads lines via `joinedload(SaleInvoice.items)`.
   - Implements `get_next_voucher_number()`: sequence calculation for series and financial years.
   - **Missing:** `create_sales_return()`, `get_sales_return()`, `list_sales_returns()`, `cancel_sale_invoice()`.
2. **`TraditionalInventoryService`:**
   - Implements `record_sales_return()` (lines 874–955): validates positive quantity, converts to scaled integer (`scale=1000`), increments `balance.current_qty_scaled`, and inserts `StockMovement(movement_type="SALES_RETURN")`.
   - **Limitation:** Opens its own `with self.db.session_scope() as session:`, preventing participation in an external transaction.
3. **`TraditionalAccountingService`:**
   - Implements `record_sales_journal()`: constructs balanced lines and invokes `post_journal_entry()`.
   - Implements `reverse_journal_entry()`: inverts debits and credits, marks original `REVERSED`, and posts compensating `REVERSAL` journal.
   - **Missing:** `record_sales_return_journal()`.
4. **`TraditionalPaymentService`:**
   - Implements `get_customer_invoice_outstanding()`: calculates outstanding balance by subtracting allocated receipts from `invoice.total_amount`.
   - **Limitation:** Does not deduct Credit Notes from invoice outstanding balance.

---

## 6. Existing Accounting & Standard Accounts

Standard accounts are materialized per company via `ensure_standard_accounts()`:
- `SALES`: General Sales (`GRP_SALES`, Nature: `INCOME`).
- `OUTPUT_CGST`: Output CGST (`GRP_OUTPUT_GST`, Nature: `LIABILITY`).
- `OUTPUT_SGST`: Output SGST (`GRP_OUTPUT_GST`, Nature: `LIABILITY`).
- `OUTPUT_IGST`: Output IGST (`GRP_OUTPUT_GST`, Nature: `LIABILITY`).
- `ROUND_OFF`: Round Off (`GRP_INDIRECT_EXPENSE`, Nature: `EXPENSE`).
- `CASH`: Cash in Hand (`GRP_CASH`, Nature: `ASSET`).
- Debtor accounts: Mapped dynamically under `GRP_SUNDRY_DEBTORS` (`ASSET`).

---

## 7. Existing Inventory & Valuation (WAC) Review

`TraditionalInventoryService` implements strict fixed-point arithmetic:
- **Quantity Scale:** Multiplied by $1000$ (`current_qty_scaled`).
- **Valuation Strategy:** Weighted Average Cost (WAC).
- **Sales Return Restocking:**
  - Adds physical quantity back to `balance.current_qty_scaled`.
  - Appends `StockMovement` with `movement_type = "SALES_RETURN"`.
  - Unit cost on return: Should inherit original line unit cost or master standard cost. Restocking at original cost preserves gross margin integrity without introducing phantom inventory gains.

---

## 8. Existing AR & Receipt Lifecycle Review

In Phase 2F.2C-4, customer receipts were integrated:
- `CustomerReceipt` (POSTED) links to `ReceiptAllocation` rows.
- `SaleInvoice.status` reflects:
  - `PAID`: `allocated_amount >= total_amount`.
  - `PARTIALLY_PAID`: `0 < allocated_amount < total_amount`.
  - `UNPAID`: `allocated_amount == 0`.
- **Credit Note Integration Design:**
  A Credit Note issued against an invoice acts as a non-cash credit reduction:
  $$\text{Effective Outstanding} = \max\left(0.00, \text{total\_amount} - \sum \text{Allocated Receipts} - \sum \text{Credited Returns}\right)$$
  When $\text{Allocated Receipts} + \text{Credited Returns} \ge \text{total\_amount}$, the invoice status becomes `PAID` (or `SETTLED`).

---

## 9. Sales Return Detailed Engineering Design

### 9.1 Return Processing Lifecycle

```
[Search Active Invoices]
           |
           v
[Fetch Invoice & Returnable Balance]
           |  (returnable_qty = sold_qty - sum(prior_returns))
           v
[Operator Inputs Return Items & Qty]
           |
           v
[Backend Validation Boundary]
   * Invoice must exist & company_id must match.
   * Invoice status must NOT be 'CANCELLED'.
   * Item must belong to original invoice.
   * return_qty <= returnable_qty (Cumulative Lock).
   * rate & tax_rate preserved from original invoice line.
   * return_date >= original_invoice.vch_date.
   * Accounting period must be OPEN.
           |
           v
[ATOMIC DATABASE TRANSACTION (session_scope)]
   1. Acquire FOR UPDATE lock on original SaleInvoice.
   2. Insert SaleReturn header record.
   3. Insert SaleReturnItem line records.
   4. Invoke TraditionalInventoryService.record_sales_return(session=session).
   5. Invoke TraditionalAccountingService.record_sales_return_journal(session=session).
   6. Link return.journal_id = journal.id.
   7. Re-evaluate SaleInvoice payment status.
   8. Record AuditLog(event_type="SALES_RETURN_CREATED").
           |
           v
[Transaction Commit & Return Payload to UI]
```

### 9.2 Rate and Tax Preservation Invariants
- `rate`: Must exactly equal original invoice line `rate`.
- `tax_rate`: Must exactly equal original invoice line `tax_rate`.
- `taxable_amount`: Calculated as $\text{round\_money}(\text{quantity} \times \text{rate} \times (1 - \text{discount\_pct}/100))$.
- Proportional GST: `cgst_amount`, `sgst_amount`, `igst_amount` calculated deterministically.
- `line_total`: $\text{taxable\_amount} + \text{cgst} + \text{sgst} + \text{igst}$.

---

## 10. Cumulative Return Controls & Concurrency (B.2)

To prevent fraudulent over-returns:
1. **Row-Level Lock:** On return submission, the service locks the parent `SaleInvoice` row (`with_for_update()` on PostgreSQL / `BEGIN IMMEDIATE` on SQLite).
2. **Cumulative Return Query:**
   ```sql
   SELECT item_id, SUM(quantity) as total_returned
   FROM sales_return_items sri
   JOIN sales_returns sr ON sri.return_id = sr.id
   WHERE sr.original_invoice_id = :invoice_id
     AND sr.status != 'CANCELLED'
   GROUP BY item_id;
   ```
3. **Over-Return Guard:**
   For each line item:
   $$\text{prior\_returned} + \text{new\_return\_qty} \le \text{original\_invoiced\_qty}$$
   If exceeded, transaction aborts immediately with `ReturnQuantityExceededError`.

---

## 11. Credit Note Accounting Design (B.3)

### Double-Entry Formulation for Credit Notes
When a Credit Note is issued, the original sale entry is offset:

$$\text{Credit Note Grand Total} = \text{Taxable Amount} + \text{CGST} + \text{SGST} + \text{IGST} \pm \text{Round Off}$$

| Line | Account | Debit / Credit | Amount | Narration |
| :---: | :--- | :---: | :---: | :--- |
| **1** | `SALES` (or `SALES_RETURNS`) | **DEBIT** | $\text{Taxable Amount}$ | Sales Revenue Reduction |
| **2** | `OUTPUT_CGST` | **DEBIT** | $\text{CGST Amount}$ | CGST Liability Reduction |
| **3** | `OUTPUT_SGST` | **DEBIT** | $\text{SGST Amount}$ | SGST Liability Reduction |
| **4** | `OUTPUT_IGST` | **DEBIT** | $\text{IGST Amount}$ | IGST Liability Reduction |
| **5** | Customer Account (Sundry Debtors) | **CREDIT** | $\text{Grand Total}$ | Accounts Receivable Reduction |
| **6** | `ROUND_OFF` | **DEBIT / CREDIT** | $\text{Round Off}$ | Rounding Adjustment |

### Invariant Verification:
$$\sum \text{Debits} = \text{Taxable} + \text{CGST} + \text{SGST} + \text{IGST} \pm \text{Round Off} = \text{Grand Total} = \sum \text{Credits}$$

### Cash / Immediate Refund Scenario
If a walk-in retail customer who paid cash returns merchandise and receives an immediate cash refund:
- Line 5 credits `CASH` (or Bank) instead of Customer AR.

---

## 12. Sales Invoice Cancellation Design (B.6)

### Cancellation vs. Sales Return

| Dimension | Sales Invoice Cancellation | Sales Return (Credit Note) |
| :--- | :--- | :--- |
| **Use Case** | Same-day data entry error, voiding before issuance. | Customer returns goods post-issuance. |
| **Eligibility** | **Strictly Unpaid & Zero Returns.** Must have 0 receipts and 0 returns. | Allowed against paid, unpaid, or partial invoices. |
| **Voucher Generated** | No new document; `SaleInvoice.status` becomes `'CANCELLED'`. | Formal Credit Note voucher (`sales_returns` row). |
| **Inventory Impact** | Compensating movement (`movement_type = "CANCELLATION"`). | Stock return movement (`movement_type = "SALES_RETURN"`). |
| **GL Impact** | Reversal journal posted via `reverse_journal_entry()`. | New Credit Note journal entry posted. |
| **GST Regulatory** | Reported as cancelled document in Document Summary. | Reported in GSTR-1 Table 9B (Credit Notes). |

### Cancellation Workflow
1. Verify `invoice.status in ('UNPAID', 'PENDING')`.
2. Verify count of `receipt_allocations` is 0.
3. Verify count of `sales_returns` is 0.
4. Verify accounting period is open.
5. In one transaction:
   - For each item: restore stock balance and append `StockMovement(movement_type="CANCELLATION")`.
   - Reverse journal entry via `accounting_service.reverse_journal_entry()`.
   - Update `SaleInvoice.status = 'CANCELLED'`.
   - Record `AuditLog(event_type="SALES_INVOICE_CANCELLED")`.

---

## 13. GST & Statutory Compliance Analysis (B.7)

1. **Credit Note Voucher Numbering:** Unique sequence per company and financial year (`uq_sales_returns_comp_fy_vch`).
2. **Original Invoice Reference:** Required for GST Credit Note compliance (links `original_invoice_id` and original invoice number/date).
3. **Tax Rate Continuity:** Tax components (CGST, SGST, IGST) must match the original supply. A tax rate cannot be changed during return processing.
4. **GST Reporting Implication:** Credit notes will feed directly into GSTR-1 Table 9B in Phase 2F.2C-6.

---

## 14. Permissions and Security (B.8)

1. **Company Isolation:** `session.company_id` injected from server session.
2. **Branch Isolation:** Non-administrators restricted to `session.branch_id`.
3. **Role-Based Access Control (RBAC):**
   - Read / Lookup: All authenticated users.
   - Post Sales Return: `Administrator`, `Store Manager`, `Manager`.
   - Cancel Sales Invoice: `Administrator`, `Store Manager` only (Cashiers strictly blocked).

---

## 15. Transaction Architecture & Boundaries

```
Single Session Boundary: session_scope()
+---------------------------------------------------------------------------------------+
|  1. Lock Parent Invoice: SaleInvoice FOR UPDATE                                       |
|  2. Check Cumulative Return Limits against committed returns                          |
|  3. Validate Accounting Period: accounting_service.validate_period_is_open()           |
|  4. Persist Return Header: SaleReturn                                                 |
|  5. Persist Return Lines: SaleReturnItem(s)                                           |
|  6. Restock Inventory: inventory_service.record_sales_return(session=sess)            |
|  7. Post Credit Note Journal: accounting_service.record_sales_return_journal(sess=sess) |
|  8. Update Return Record: return.journal_id = journal.id                              |
|  9. Re-evaluate Invoice Payment Status: update SaleInvoice.status                     |
| 10. Audit Trail: session.add(AuditLog)                                                |
+---------------------------------------------------------------------------------------+
         |
         +---> SUCCESS: Commit all 10 operations atomically.
         |
         +---> FAILURE: Rollback all changes completely (Zero partial mutations).
```

---

## 16. Proposed IPC & WebBridge Design (Gate E)

### Allocated IPC Slots in `desktop/web_bridge.py`:

| Slot | Method Name | Parameters | Purpose | Role Required |
| :---: | :--- | :--- | :--- | :--- |
| **88** | `traditional_getReturnableInvoices` | `query: str, customer_id: str, limit: int` | Search non-cancelled invoices eligible for return | Session Auth |
| **89** | `traditional_getSaleInvoiceForReturn` | `invoice_id: str` | Fetch invoice lines with cumulative returnable quantities | Session Auth |
| **90** | `traditional_createSalesReturn` | `return_json: str` | Validate and atomically post Sales Return / Credit Note | Manager / Admin |
| **91** | `traditional_listSalesReturns` | `customer_id: str, start_date: str, end_date: str, limit: int` | List posted credit notes / returns | Session Auth |
| **92** | `traditional_getSalesReturnDetails` | `return_id: str` | Fetch full return header, lines, journal, and stock links | Session Auth |
| **93** | `traditional_cancelSaleInvoice` | `invoice_id: str, reason: str` | Void unpaid invoice with stock and journal reversal | Manager / Admin |

---

## 17. Proposed UI Design & Workflow (Gate E)

### Workspace Dispatch Architecture
In `app.js` (`submitSalesReturnWorkspace()`):
1. Detect active company mode:
   ```javascript
   const isTrad = (window.BusinessContext && typeof window.BusinessContext.isTraditionalMode === "function")
     ? window.BusinessContext.isTraditionalMode()
     : (activeCompany && activeCompany.billing_mode === "traditional");
   ```
2. If `isTrad` is true:
   - Route call to `window.backend.traditional_createSalesReturn(JSON.stringify(payload))`.
3. If Fast Billing mode:
   - Preserve existing call to `window.backend.createSalesReturn()`.

### Interactive UI Enhancements
- **Invoice Search Modal:** Search invoices by invoice number or customer name.
- **Line Item Return Grid:** Displays:
  - `Item Name` | `Sold Qty` | `Prior Returned` | `Available Qty` | `Return Qty (Input)` | `Rate` | `Tax Rate` | `Line Total`
- **Condition Selector:** `SALEABLE` (restocks inventory) vs. `DAMAGED` / `SCRAP` (quarantine).
- **Credit Summary Display:** Subtotal, CGST, SGST, IGST, Round Off, Net Credit Note Amount.

---

## 18. Database and Migration Assessment (Gate D)

### Migration Determination: **ZERO MIGRATIONS NEEDED**
- All required tables (`sales_returns`, `sales_return_items`) were already created by Migration 012.
- All foreign keys, indexes, and unique constraints exist in the schema definition.
- ORM classes `SaleReturn` and `SaleReturnItem` exist in `db/traditional_models.py`.
- **Conclusion:** No Alembic migrations required for Phase 2F.2C-5.

---

## 19. Edge Cases & Safeguards

1. **Zero / Negative Return Quantity:** Rejected by `parse_decimal_qty()`.
2. **Return Quantity Exceeding Sold Quantity:** Blocked by cumulative return limit query.
3. **Multiple Partial Returns:** Aggregated deterministically.
4. **Cancelled Invoice Return Attempt:** Rejection on lookup (`SaleInvoice.status == 'CANCELLED'`).
5. **Closed Accounting Period:** Blocked by `validate_period_is_open()`.
6. **Concurrent Duplicate Submissions:**
   - Parent invoice row-level locking.
   - Unique constraint `uq_sales_returns_comp_fy_vch`.
   - UI submission button debouncing (`state.submitting.sales_return`).
7. **Invoice Cancellation against Paid Invoices:** Rejected if allocated receipts $> 0$.
8. **Invoice Cancellation against Partially Returned Invoices:** Rejected if returns $> 0$.

---

## 20. Comprehensive Testing Strategy (Gate F)

A dedicated test suite `tests/traditional/test_phase_2f2c5_sales_returns_reversals.py` (~25 tests) will be authored in disposable SQLite databases:

1. **Unit & Calculation Tests:**
   - Single item partial return tax and total calculation.
   - Multi-item return with mixed GST rates (5%, 12%, 18%).
   - Inter-state return tax calculation (IGST debit).
   - Round-off handling.
2. **Cumulative Return Controls:**
   - Multiple sequential partial returns up to exact sold quantity.
   - Over-return rejection on first return attempt.
   - Over-return rejection on subsequent return attempt ($4 + 7 > 10$).
3. **Inventory Restitution Tests:**
   - Physical stock increment verification.
   - Immutable `StockMovement` creation (`movement_type = "SALES_RETURN"`).
   - Non-saleable condition handling (`DAMAGED`).
4. **General Ledger Integration Tests:**
   - Balanced Credit Note journal verification ($\sum \text{Debits} = \sum \text{Credits}$).
   - Revenue debit and liability tax debits.
   - Closed period rejection.
5. **Invoice Cancellation Tests:**
   - Unpaid invoice cancellation: status updated to `'CANCELLED'`.
   - Stock restored via cancellation movement.
   - Journal entry reversed via `reverse_journal_entry()`.
   - Paid invoice cancellation rejection.
   - Partially returned invoice cancellation rejection.
6. **Concurrency & Race Condition Tests:**
   - Concurrent return submissions on same invoice using `ThreadPoolExecutor`.
   - Verify only valid return succeeds and total never exceeds sold quantity.
7. **Full System Regression Suite:**
   - Execute all 361 regression tests across 18 test files to certify zero side effects.

---

## 21. Proposed Stage B Implementation Roadmap (Gate G)

```
+----------------------------------------------------------------------------------------------------+
| STAGE B1: CORE BACKEND RETURN & CANCELLATION DOMAIN (SERVICES)                                     |
|   - Update TraditionalInventoryService.record_sales_return() to accept optional session.           |
|   - Implement TraditionalAccountingService.record_sales_return_journal().                          |
|   - Implement TraditionalProductService.create_sales_return() with cumulative return limits.       |
|   - Implement TraditionalProductService.cancel_sale_invoice() with atomic reversals.               |
|   - Deliverable: Dedicated service tests (12 tests) passing on disposable DB.                      |
+----------------------------------------------------------------------------------------------------+
                                                 |
                                                 v
+----------------------------------------------------------------------------------------------------+
| STAGE B2: AR SUBLEDGER & REVERSAL RECONCILIATION                                                   |
|   - Update TraditionalPaymentService.get_customer_invoice_outstanding() to deduct returns.         |
|   - Implement TraditionalProductService.get_sale_invoice_for_return().                             |
|   - Verify customer AR balance reduction and credit exposure reconciliation.                       |
|   - Deliverable: AR integration tests (6 tests) passing on disposable DB.                          |
+----------------------------------------------------------------------------------------------------+
                                                 |
                                                 v
+----------------------------------------------------------------------------------------------------+
| STAGE B3: IPC / WEBBRIDGE INTEGRATION (SLOTS 88-93)                                                |
|   - Implement Slots 88-93 in desktop/web_bridge.py with company & branch authorization.            |
|   - Role-based permissions (Manager/Admin for mutations).                                          |
|   - Deliverable: Dedicated IPC tests (6 tests) passing on disposable DB.                           |
+----------------------------------------------------------------------------------------------------+
                                                 |
                                                 v
+----------------------------------------------------------------------------------------------------+
| STAGE B4: UI INTEGRATION & WORKFLOW ROUTING                                                        |
|   - Update app.js submitSalesReturnWorkspace() to dispatch to Traditional slots when isTrad.       |
|   - Implement invoice return lookup, line return grid, and Credit Note summary preview.            |
|   - Deliverable: DOM and UI binding tests (4 tests) passing.                                       |
+----------------------------------------------------------------------------------------------------+
                                                 |
                                                 v
+----------------------------------------------------------------------------------------------------+
| STAGE B5: COMPREHENSIVE SUBSYSTEM AUDIT & REGRESSION CERTIFICATION                                 |
|   - Full dedicated 2F.2C-5 test suite execution (~28 tests).                                       |
|   - Full system regression suite execution (361+ tests).                                           |
|   - Production database SHA-256 hash invariance verification.                                      |
|   - Deliverable: PHASE_2F_2C_5_STAGE_B_COMPLETION_REPORT.md.                                       |
+----------------------------------------------------------------------------------------------------+
```

---

## 22. Risks & Mitigations

1. **Risk:** Concurrency race over-returning goods on simultaneous requests.  
   **Mitigation:** Row-level locking on parent `SaleInvoice` and database-level unique constraint on return voucher number.
2. **Risk:** Inventory unit cost skewing WAC upon return.  
   **Mitigation:** Restocking records original invoice unit cost in the movement ledger.
3. **Risk:** Breaking existing Fast Billing sales return workflow.  
   **Mitigation:** Strict conditional dispatch in `app.js`: Fast Billing calls `createSalesReturn`; Traditional Billing calls `traditional_createSalesReturn`.

---

## 23. Acceptance Criteria for Phase 2F.2C-5

1. Cumulative returns exceeding original sold quantity are strictly rejected.
2. Unit selling prices and GST tax rates match original invoice lines.
3. Inventory balance is incremented and immutable `StockMovement` logged upon return.
4. Balanced double-entry Credit Note journal posted to General Ledger.
5. Invoice cancellation voids unpaid invoices, restores stock, and reverses journals.
6. Zero database schema migrations created.
7. Production database hashes and Alembic revision 009 remain strictly unchanged.
8. 100% test pass on dedicated 2F.2C-5 suite and full system regression suite (361+ tests).

---

## 24. Explicit Exclusions

- Zero changes to Fast Billing financial or database logic.
- Zero modifications to Phase 2F.2C-4.8 Collections subsystem.
- No Purchase Returns (Debit Notes) — reserved for Phase 2F.2D.
- No GSTR-1 extraction queries — reserved for Phase 2F.2C-6.
- No production database writes or migration executions.

---

## 25. Database Integrity Verification

Verified prior to completing Stage A:
- `data/anti_matrix_billing.db`: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (Verified Invariant)
- `data/traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (Verified Invariant)
- `traditional_alembic_version`: `009_merge_config_and_payments` (Verified Invariant)
- **Source Code State:** Zero code modifications, zero migrations created, zero commits.

---

## 26. Final Recommendation & Decision Gate

### Decision: **DESIGN READY FOR B1**

**Summary of Determination:**
- Database schema is fully materialized (Migration 012).
- Models exist in `db/traditional_models.py`.
- Inventory engine is prepared.
- Accounting double-entry rules are fully balanced.
- Architectural boundaries and stage gates are clearly defined.
- Zero schema migrations are required.

**Stage A is complete. Execution is stopped awaiting user authorization to begin Stage B1 (Core Backend Return & Cancellation Domain).**
