# PHASE 2F.2C-4.4.0 — READ-ONLY PAYMENT STATUS ARCHITECTURE AUDIT
## Traditional Sales Invoice Payment Status & Document Lifecycle Audit

**Project:** Alpha Billing V2 / Anti-Matrix Billing V2  
**Milestone:** Phase 2F.2C-4.4.0 Read-Only Payment Status Architecture Audit  
**Date:** 2026-11-26  
**Status:** AUDIT COMPLETED  
**Scope:** Strict Read-Only Audit of Traditional Billing Payment Status Infrastructure  

---

## 1. EXECUTIVE SUMMARY

This audit establishes the architectural foundation for Phase 2F.2C-4.4: Traditional Sales Invoice Payment Status Lifecycle.
Prior to this milestone, Traditional Billing had established:
1. Relational line persistence (`sales_invoice_items`, Migration 011).
2. Physical inventory deduction and stock ledger recording (`stock_ledger`, Phase 2F.2C-2).
3. Automated double-entry GL journal integration (Phase 2F.2C-3).
4. Customer receipt recording and double-entry AR integration (Phase 2F.2C-4.2).
5. Customer receipt to sales invoice allocation workflow (Phase 2F.2C-4.3).

However, sales invoice settlement status (`SaleInvoice.status`) remained statically set at invoice creation (`PAID` for cash/bank sales, `UNPAID` for credit sales) and was never subsequently updated when customer receipts were allocated or reversed.
This audit examines the existing data model, dynamic outstanding calculation pipelines, status consumers, lifecycle event triggers, and architectural trade-offs to define a robust, transactionally safe payment status lifecycle.

---

## 2. SECTION A: SALES INVOICE DATA MODEL

### 2.1 Model Definition
- **ORM Class:** `SaleInvoice` (`db/traditional_models.py`, lines 386–443)
- **Table Name:** `sales_invoices`
- **Migration Origin:** `traditional_migrations/versions/003_sales_voucher_sequences.py`

### 2.2 Schema Columns
| Column Name | Type | Nullable | Default | Description |
|---|---|---|---|---|
| `id` | `String(36)` | False | `generate_uuid` | Primary Key |
| `voucher_id` | `String(36)` | False | None | Correlation ID |
| `company_id` | `String(36)` | False | None | Foreign Key (`companies.id`, CASCADE) |
| `branch_id` | `String(36)` | False | None | Foreign Key (`branches.id`, CASCADE) |
| `user_id` | `String(36)` | True | None | Foreign Key (`users.id`, SET NULL) |
| `financial_year` | `String(20)` | False | None | e.g., '2024-2025' |
| `series` | `String(50)` | False | 'Main' | Voucher numbering series |
| `sequence_number`| `BigInteger` | False | None | Scoped sequence integer |
| `voucher_number` | `String(50)` | False | None | Formatted voucher number (e.g., 'INV-0001') |
| `vch_date` | `String(20)` | False | None | Transaction date ('YYYY-MM-DD' or 'DD-MM-YYYY') |
| `party_name` | `String(255)` | False | None | Customer display name |
| `account_id` | `String(36)` | True | None | Foreign Key (`accounts.id`, SET NULL) - Debtor |
| `customer_category`| `String(50)`| True | 'Direct Customer' | Category |
| `sale_type` | `String(50)` | False | None | 'Tax Invoice', 'Bill of Supply' |
| `payment_method` | `String(50)` | False | 'CASH' | 'CASH', 'CREDIT', 'BANK', 'UPI', etc. |
| `narration` | `Text` | True | None | Voucher narration |
| `subtotal` | `Numeric(12, 2)`| False | None | Pre-tax item total |
| `taxable_amount` | `Numeric(12, 2)`| False | None | Taxable subtotal |
| `cgst_amount` | `Numeric(12, 2)`| False | 0.00 | Central GST |
| `sgst_amount` | `Numeric(12, 2)`| False | 0.00 | State GST |
| `igst_amount` | `Numeric(12, 2)`| False | 0.00 | Integrated GST |
| `round_off_amount`| `Numeric(12, 2)`| False | 0.00 | Monetary round-off |
| `grand_total` | `Numeric(12, 2)`| False | None | Final invoice total payable |
| `total_amount` | `Numeric(12, 2)`| True | None | Mirror total amount |
| `payment_mode` | `String(50)` | True | 'CASH' | Mode alias |
| `status` | `String(20)` | True | 'PAID' | Document & settlement status |
| `items_json` | `Text` | False | None | Legacy serialized item payload |
| `created_at` | `DateTime` | False | `utc_now` | UTC creation timestamp |

### 2.3 Status Field vs. Payment Status Field
- The table `sales_invoices` has a single `status` column (`String(20)`).
- There is **no separate `payment_status` column** in `sales_invoices`.
- In `traditional_product_service.py` (`save_sale_invoice()`):
  ```python
  explicit_status = invoice_data.get("status")
  if explicit_status:
      inv_status = str(explicit_status).strip().upper()
  elif is_credit_sale:
      inv_status = "UNPAID"
  else:
      inv_status = "PAID"
  ```
- **Document Lifecycle vs. Payment Settlement:**
  - Document lifecycle represents administrative validity: `POSTED`, `CANCELLED`, `VOID`, `REVERSED`.
  - Payment settlement lifecycle represents financial settlement: `UNPAID`, `PARTIALLY PAID`, `PAID`.
  - In the existing implementation, `status` currently conflates both: credit invoices start as `"UNPAID"`, cash invoices start as `"PAID"`, and cancelled invoices become `"CANCELLED"`.
  - Crucially, database column `status` has `VARCHAR(20)` with NO check constraint, allowing it to safely store `"UNPAID"`, `"PARTIALLY PAID"`, `"PAID"`, and `"CANCELLED"`.

---

## 3. SECTION B: OUTSTANDING BALANCE CALCULATIONS

### 3.1 Authoritative Pipeline
The single authoritative source for invoice settlement is:
`TraditionalPaymentService.get_customer_invoice_outstanding(company_id, invoice_id, session)`

### 3.2 Calculation Mechanics
```python
alloc_query = (
    select(
        func.coalesce(func.sum(ReceiptAllocation.allocated_amount), Decimal("0.00")),
        func.coalesce(func.sum(ReceiptAllocation.discount_amount), Decimal("0.00")),
    )
    .join(CustomerReceipt, CustomerReceipt.id == ReceiptAllocation.receipt_id)
    .where(
        and_(
            ReceiptAllocation.invoice_id == invoice_id,
            CustomerReceipt.company_id == company_id,
            CustomerReceipt.status == "POSTED",
        )
    )
)
```
- **Formula:**
  $$\text{Total Paid} = \sum \text{allocated\_amount} + \sum \text{discount\_amount}$$
  $$\text{Outstanding} = \max\big(0.00, \text{grand\_total} - \text{Total Paid}\big)$$
  $$\text{is\_settled} = (\text{Outstanding} == 0.00)$$

### 3.3 Exclusion of Reversed & Cancelled Receipts
- The inner join with `CustomerReceipt.status == 'POSTED'` strictly excludes allocations belonging to `REVERSED` or `CANCELLED` receipts.
- Therefore, when a receipt is reversed, its allocations remain in the database for audit trails, but automatically cease to reduce the invoice's outstanding balance.

---

## 4. SECTION C: PAYMENT STATUS CONSUMERS

An exhaustive search across the codebase identified the following consumers of invoice status:

1. **`TraditionalProductService`:**
   - `save_sale_invoice()`: Sets initial `inv.status` to `"UNPAID"` (for credit) or `"PAID"` (for cash/bank).
   - `get_sale_invoice()`: Serializes and returns `"status": inv.status`.
2. **`TraditionalPaymentService`:**
   - `get_customer_invoice_outstanding()`: Returns `"status": invoice.status` and `"is_settled"`.
   - `get_customer_outstanding()`: Filters out cancelled invoices with `SaleInvoice.status != "CANCELLED"`.
   - `create_customer_receipt()`: Guards against settling cancelled invoices (`if inv.status in ("CANCELLED", "VOID")`).
   - `allocate_customer_receipt()`: Guards against settling cancelled invoices (`if inv.status in ("CANCELLED", "VOID")`).
3. **`TraditionalFinancialReconciliationService`:**
   - `reconcile_accounts_receivable()`: Filters `SaleInvoice.status != "CANCELLED"`.
4. **Desktop UI (`app.js`):**
   - Line 3217: `const status = vch.payment_status || "PAID";`
   - Line 13934: Checks `payStatusRaw === "PAID"`, `"PARTIAL"`, `"PARTIALLY PAID"`, `"UNPAID"`.
5. **IPC Bridge (`desktop/web_bridge.py`):**
   - `traditional_getSaleInvoice()`: Returns invoice payload to frontend UI.

---

## 5. SECTION D: EVENT AND LIFECYCLE TRIGGERS

The financial and operational events that impact sales invoice payment status are:

| Event | Operation | Financial Impact on Outstanding | Expected Payment Status Transition |
|---|---|---|---|
| **Invoice Creation (Cash/Bank)** | `save_sale_invoice(pm='CASH')` | Immediately settled (0.00 outstanding) | $\to$ `PAID` |
| **Invoice Creation (Credit)** | `save_sale_invoice(pm='CREDIT')`| Full invoice grand total outstanding | $\to$ `UNPAID` |
| **Receipt Creation (Partial)** | `create_customer_receipt()` | Reduces outstanding to $(0 < \text{bal} < \text{total})$ | `UNPAID` $\to$ `PARTIALLY PAID` |
| **Receipt Creation (Full)** | `create_customer_receipt()` | Reduces outstanding to $0.00$ | `UNPAID` or `PARTIALLY PAID` $\to$ `PAID` |
| **Advance Allocation (Partial)**| `allocate_customer_receipt()` | Reduces outstanding to $(0 < \text{bal} < \text{total})$ | `UNPAID` $\to$ `PARTIALLY PAID` |
| **Advance Allocation (Full)** | `allocate_customer_receipt()` | Reduces outstanding to $0.00$ | `UNPAID` or `PARTIALLY PAID` $\to$ `PAID` |
| **Receipt Reversal (Full)** | `reverse_customer_receipt()` | Restores outstanding back to full total | `PAID` or `PARTIALLY PAID` $\to$ `UNPAID` |
| **Receipt Reversal (Partial)** | `reverse_customer_receipt()` | Restores outstanding back to $(0 < \text{bal} < \text{total})$ | `PAID` $\to$ `PARTIALLY PAID` |
| **Invoice Cancellation** | (Administrative void/cancel) | Invoice cancelled; cannot be settled | $\to$ `CANCELLED` (Never overwritten by payment status) |

---

## 6. SECTION E: ARCHITECTURAL EVALUATION & DECISION

### Architectural Options:
1. **Option 1: Purely Derived at Read Time**
   - Payment status is never stored; computed on the fly in `get_customer_invoice_outstanding()` and `get_sale_invoice()`.
   - *Pros:* Zero risk of database status drift; zero extra write overhead.
   - *Cons:* SQL queries filtering invoices by payment status (`WHERE status = 'PAID'`) cannot easily filter on disk without SQL subquery joins.
2. **Option 2: Persisted Only**
   - Status updated in `SaleInvoice.status` column.
   - *Pros:* Simple SQL queries.
   - *Cons:* Severe risk of stale data if allocations are inserted or reversed outside synchronized entry points.
3. **Option 3: Hybrid Architecture (Adopted)**
   - **Authoritative Source of Financial Truth:** Dynamic calculation in `TraditionalPaymentService.get_customer_invoice_outstanding()`.
   - **Transactional Synchronization:** Whenever a receipt is created, allocated, or reversed, `SaleInvoice.status` is transactionally updated within the same database transaction.
   - **API Harmony:** Both `status` (persisted) and `payment_status` (derived) are returned in read models (`get_sale_invoice()`, `get_customer_invoice_outstanding()`), guaranteeing 100% consistency across UI and backend.
   - **Document Protection:** Invoices with `status in ('CANCELLED', 'VOID', 'REVERSED')` are never overwritten by payment state synchronizations.

---

## 7. AUDIT CONCLUSION & NEXT ACTIONS

The audit confirms that the hybrid approach is optimal, transactionally safe, and fully compatible with the existing database schema without requiring production migrations.
Next stage: **Phase 2F.2C-4.1 — Business Rules & Authoritative Status Calculation**.
