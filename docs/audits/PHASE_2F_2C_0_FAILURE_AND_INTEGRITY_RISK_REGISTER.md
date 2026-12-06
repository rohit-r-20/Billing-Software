# PHASE 2F.2C-0 — FAILURE AND INTEGRITY RISK REGISTER
## Exhaustive Analysis of 16 High-Risk Failure Scenarios in Sales-to-GL Unification

**Milestone:** Phase 2F.2C-0: Traditional Sales-to-GL Read-Only Workflow Audit  
**Author:** Anti-Matrix Core Engineering Architecture Team  
**Date:** 2026-11-26  
**Status:** COMPLETE & AUTHORITATIVE  
**Database Integrity:** Verified Unchanged (`data/traditional_billing.db`, `data/anti_matrix_billing.db`)

---

## 1. Executive Summary

A core objective of the Phase 2F.2C unification is ensuring that commercial transactions are immune to data corruption, orphan records, floating-point rounding errors, and partial commits. This document evaluates sixteen specific edge cases and failure modes identified during the workflow audit.

---

## 2. Risk Severity & Likelihood Matrix

| ID | Failure Scenario | Likelihood | Impact | Current Status | Risk Rating |
|---|---|---|---|---|---|
| **R-01** | Partial DB commit: Header saved without relational line items | High | High | **VULNERABLE** | **CRITICAL** |
| **R-02** | Crash between invoice persistence and stock deduction | High | Critical | **VULNERABLE** | **CRITICAL** |
| **R-03** | Crash between stock deduction and general ledger journal posting | High | Critical | **VULNERABLE** | **CRITICAL** |
| **R-04** | Concurrent invoices simultaneously exhausting available stock | Medium | High | **PARTIALLY MITIGATED** | **HIGH** |
| **R-05** | Negative stock policy violation on invoice save | Medium | High | **VULNERABLE** | **HIGH** |
| **R-06** | Duplicate form submission (operator double-click) | High | Medium | **PARTIALLY MITIGATED** | **MEDIUM** |
| **R-07** | Network/IPC timeout during bridge response | Medium | Medium | **PARTIALLY MITIGATED** | **MEDIUM** |
| **R-08** | Client-side price tampering | High | Critical | **FULLY MITIGATED** | **LOW** |
| **R-09** | Missing, deleted, or inactive customer account mapping | Medium | High | **VULNERABLE** | **HIGH** |
| **R-10** | Inactive or deleted product included in invoice items | Low | High | **FULLY MITIGATED** | **LOW** |
| **R-11** | Invoice date falling inside a closed accounting period | Medium | High | **VULNERABLE** | **HIGH** |
| **R-12** | Financial year mismatch between invoice date and company FY | Medium | Medium | **PARTIALLY MITIGATED** | **MEDIUM** |
| **R-13** | Round-off calculation boundary errors (cents off) | Medium | Medium | **PARTIALLY MITIGATED** | **MEDIUM** |
| **R-14** | Mixed GST rate items within a single invoice voucher | High | High | **VULNERABLE** | **HIGH** |
| **R-15** | Over-allocation of customer receipts to sales invoices | Medium | High | **FULLY MITIGATED** | **LOW** |
| **R-16** | Sales return quantity exceeding originally sold quantity | High | Critical | **VULNERABLE** | **CRITICAL** |

---

## 3. Detailed Failure Scenario Analysis & Mitigation Specifications

### R-01: Partial DB Commit (Header Saved Without Line Items)
- **Technical Description:** `SaleInvoice` header is committed to the database, but insertion of normalized rows into `sales_invoice_items` fails or is skipped due to exception.
- **Current Vulnerability:** `save_sale_invoice()` currently does not write to `sales_invoice_items` at all!
- **Mitigation Design (Phase 2F.2C-1):** Enforce strict single-transaction boundary in SQLAlchemy:
  ```python
  with self.db.session_scope() as session:
      session.add(sale_inv)
      for it in validated_items:
          line = SaleInvoiceItem(invoice_id=sale_inv.id, ...)
          session.add(line)
      # Both commit together or rollback together
  ```

### R-02: Crash Between Invoice Persistence and Stock Deduction
- **Technical Description:** `SaleInvoice` is committed, but application crashes, power fails, or process terminates before inventory is decremented. Goods are sold on paper, but physical stock is not deducted.
- **Current Vulnerability:** Complete omission of stock deduction in `save_sale_invoice()`. Furthermore, `record_stock_outward()` currently opens its own session, preventing atomic shared transaction commits.
- **Mitigation Design (Phase 2F.2C-2):**
  1. Add `session: Optional[Session] = None` to `TraditionalInventoryService.record_stock_outward()`.
  2. Call `record_stock_outward(..., session=session)` inside the invoice's `session_scope()`. If inventory deduction fails or raises `InsufficientStockError`, the entire invoice transaction rolls back automatically.

### R-03: Crash Between Stock Deduction and Journal Posting
- **Technical Description:** Stock is decremented in inventory ledger, but process halts before double-entry journal entry is posted to General Ledger. Stock is depleted, but revenue and receivables are zero.
- **Current Vulnerability:** Complete omission of journal posting in `save_sale_invoice()`.
- **Mitigation Design (Phase 2F.2C-3):** Call `record_sales_journal(..., session=session)` within the exact same database session boundary as invoice creation and stock deduction. Single `COMMIT` or single `ROLLBACK`.

### R-04: Concurrent Invoices Simultaneously Exhausting Available Stock
- **Technical Description:** Item "X" has 5 units in stock. Cashier A bills 4 units and Cashier B bills 3 units concurrently. Without pessimistic locking, both read balance = 5 and proceed, resulting in an illegal negative stock balance of -2.
- **Current Vulnerability:** Traditional Inventory uses `select(StockBalance).with_for_update()` which handles PostgreSQL, and SQLite WAL `BEGIN IMMEDIATE`. But because `save_sale_invoice` does not call inventory service, this lock is not exercised on sales.
- **Mitigation Design (Phase 2F.2C-2):** Ensure `_get_or_create_stock_balance(session, ...)` is called inside the invoice transaction, maintaining row-level pessimistic locking until the invoice is committed.

### R-05: Negative Stock Policy Violation on Invoice Save
- **Technical Description:** An invoice is submitted for quantity exceeding available stock when company configuration strictly disallows negative stock.
- **Current Vulnerability:** `save_sale_invoice` allows sales regardless of available stock.
- **Mitigation Design (Phase 2F.2C-2):** Check `allow_negative_stock` from company configuration; if `False`, raise `InsufficientStockError` before committing any tables.

### R-06: Duplicate Form Submission (Operator Double-Click)
- **Technical Description:** Operator clicks "Save Bill" twice in rapid succession over slow IPC or network connection, creating duplicate invoices with two different sequence numbers.
- **Current Vulnerability:** `save_sale_invoice()` has no client idempotency token check.
- **Mitigation Design (Phase 2F.2C-1):** Add an optional `idempotency_key` (UUID generated on client form render) to the invoice payload. Check `SaleInvoice.idempotency_key` (or scan audit log) before executing.

### R-07: Network/IPC Timeout During Bridge Response
- **Technical Description:** Invoice is successfully committed to database, but Qt IPC times out or JavaScript client disconnects before receiving response. Operator assumes bill was not saved.
- **Mitigation Design:** Client checks voucher sequence or queries by client-generated `idempotency_key` upon reconnection before resubmitting.

### R-08: Client-Side Price Tampering
- **Technical Description:** Malicious or compromised UI script alters item selling price from ₹1000 to ₹1 in the JSON payload before IPC transmission.
- **Current Vulnerability:** **NONE.** `validate_invoice_items(..., strict_price=True)` explicitly compares `supplied_dec` with database `selling_price` and raises `ValueError("Manipulated price detected...")`.

### R-09: Missing, Deleted, or Inactive Customer Account Mapping
- **Technical Description:** Credit invoice is saved with `account_id` referencing a deleted or inactive account, or an account not mapped to `GRP_SUNDRY_DEBTORS`.
- **Current Vulnerability:** `save_sale_invoice` performs no validation on `account_id`! It blindly writes whatever string is provided into `SaleInvoice.account_id`.
- **Mitigation Design (Phase 2F.2C-3 & 2F.2C-4):** Validate that `account_id` exists in `accounts`, belongs to the same `company_id`, has `is_active = True`, and is mapped to `GRP_SUNDRY_DEBTORS`.

### R-10: Inactive or Deleted Product in Line Items
- **Technical Description:** Bill contains product ID that was deactivated by store manager while the invoice was being drafted.
- **Current Vulnerability:** **NONE.** `validate_invoice_items()` checks `if not item_record.is_active: raise ValueError(...)`.

### R-11: Invoice Date Falling Inside a Closed Accounting Period
- **Technical Description:** Operator backdates an invoice into an accounting period or financial year that was previously locked and closed.
- **Current Vulnerability:** `save_sale_invoice()` does not invoke `validate_period_is_open()`.
- **Mitigation Design (Phase 2F.2C-3):** Call `TraditionalAccountingService.validate_period_is_open(company_id, vch_date, session=session)` before allocating voucher number.

### R-12: Financial Year Mismatch Between Invoice Date and Company FY
- **Technical Description:** Invoice dated `15-04-2027` is submitted while company active financial year is `2026-2027`.
- **Mitigation Design:** `derive_financial_year()` dynamically infers Indian Financial Year (`YYYY-YYYY`), but must validate against active company configuration boundaries.

### R-13: Round-Off Calculation Boundary Errors
- **Technical Description:** Sum of individual rounded items differs from rounded sum of items, leading to a 1-cent discrepancy between subtotal + tax and grand total.
- **Current Vulnerability:** `calculate_invoice_totals()` calculates subtotal first, then tax on subtotal, and round-off as `grand_total - raw_total`. When moving to item-level tax calculation, rounding discrepancies must be explicitly balanced.
- **Mitigation Design (Phase 2F.2C-1):** Quantize each item line total to 2 decimal places using `ROUND_HALF_UP`, sum exact line totals, compute grand total integer rounding, and designate `round_off = grand_total - raw_total`.

### R-14: Mixed GST Rate Items Within a Single Invoice Voucher
- **Technical Description:** Invoice contains both 5% items and 18% items. Currently `calculate_invoice_totals()` applies uniform voucher-level `sale_type` rate.
- **Current Vulnerability:** Severe tax miscalculation if mixed items are present.
- **Mitigation Design (Phase 2F.2C-1 & 2F.2C-3):** Calculate line-item taxes in `SaleInvoiceItem` (`cgst_amount`, `sgst_amount`, `igst_amount`), sum per tax rate bucket, and post bucketed credits in `record_sales_journal()`.

### R-15: Over-Allocation of Customer Receipts to Sales Invoices
- **Technical Description:** A receipt is posted with an allocation amount higher than the remaining unpaid balance of the sales invoice.
- **Current Vulnerability:** **NONE.** `TraditionalPaymentService.create_customer_receipt()` calls `get_customer_invoice_outstanding()` and raises `OverAllocationError` if `alloc_amt > outstanding`.

### R-16: Sales Return Quantity Exceeding Originally Sold Quantity
- **Technical Description:** A customer bought 2 units of an item, but the operator issues a return voucher for 5 units, illegitimately inflating stock and crediting customer ledger.
- **Current Vulnerability:** Traditional Sales Return has no service implementation yet.
- **Mitigation Design (Phase 2F.2C-5):** Query `sales_return_items` joined to `sales_returns` for the given `original_invoice_id` and `item_id`. Compute $\sum \text{Previously Returned} + \text{Current Return} \le \text{Originally Invoiced Qty}$. Raise `ReturnQuantityExceededError` on violation.

---

## 4. Architectural Mitigation Summary

All sixteen risks are systematically mitigated by enforcing **Three Architectural Invariants**:
1. **The Single-Transaction Boundary:** All database writes for an invoice (Header + Lines + Stock Balance + Stock Movement + Journal Header + Journal Lines + Audit Log) must execute within a single SQLAlchemy `Session` participating in a single `BEGIN IMMEDIATE` / `COMMIT` cycle.
2. **Pessimistic Locking on Mutable Resources:** Stock balances and voucher sequences must be acquired with pessimistic row locks.
3. **Pre-Commit Invariant Validation:** Closed periods, negative stock limits, price integrity, account validity, and cumulative return limits must be validated before writing rows.
