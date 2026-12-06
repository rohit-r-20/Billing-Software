# PHASE 2F.2C-0 — RETURNS AND REVERSALS AUDIT
## Sales Returns (Credit Notes), Inventory Re-Entry & Reversal Accounting Architecture

**Milestone:** Phase 2F.2C-0: Traditional Sales-to-GL Read-Only Workflow Audit  
**Author:** Anti-Matrix Core Engineering Architecture Team  
**Date:** 2026-11-26  
**Status:** COMPLETE & AUTHORITATIVE  
**Database Integrity:** Verified Unchanged (`data/traditional_billing.db`, `data/anti_matrix_billing.db`)

---

## 1. Executive Summary

This audit examines the return, cancellation, and reversal architecture for Traditional Sales Invoices. When goods are returned by a customer or an invoice is cancelled, an enterprise ERP must:
1. Re-admit the returned inventory into branch stock balances.
2. Append a compensatory movement to the immutable stock ledger.
3. Post a reversing or credit-note double-entry journal entry to the General Ledger.
4. Reduce customer accounts receivable or disburse a refund.
5. Prevent fraudulent over-returns where returned quantity exceeds sold quantity.

### Audit Finding: Schema Prepared, Service Layer Absent
- **Database Schema:** Migration 012 successfully materialized the normalized `sales_returns` and `sales_return_items` tables in the Traditional Database, complete with foreign keys, indexes, and constraints.
- **Inventory Engine:** `TraditionalInventoryService.record_sales_return()` is fully implemented to restore physical stock.
- **Missing Service Layer:** No service method exists in `TraditionalProductService` or any other traditional service to create, validate, or persist a Traditional Sales Return!
- **Missing WebBridge Methods:** `desktop/web_bridge.py` routes sales returns exclusively to Fast Billing's `BillingService.create_sales_return()`. Traditional Billing has zero sales return RPCs.
- **Missing Cancellation Workflow:** There is no method to void or cancel a committed Traditional Sales Invoice.

---

## 2. Relational Return Schema Materialized in Migration 012

Migration 012 defined the exact relational structure for Traditional Sales Returns:

### 2.1 Header: `sales_returns`
```sql
CREATE TABLE sales_returns (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    company_id VARCHAR(36) NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    branch_id VARCHAR(36) NOT NULL REFERENCES branches(id) ON DELETE CASCADE,
    financial_year VARCHAR(20) NOT NULL,
    voucher_number VARCHAR(50) NOT NULL,
    return_date VARCHAR(20) NOT NULL,
    original_invoice_id VARCHAR(36) REFERENCES sales_invoices(id) ON DELETE SET NULL,
    account_id VARCHAR(36) REFERENCES accounts(id) ON DELETE RESTRICT,
    party_name VARCHAR(255) NOT NULL,
    narration TEXT,
    taxable_amount NUMERIC(12, 2) DEFAULT 0.0 NOT NULL,
    cgst_amount NUMERIC(12, 2) DEFAULT 0.0 NOT NULL,
    sgst_amount NUMERIC(12, 2) DEFAULT 0.0 NOT NULL,
    igst_amount NUMERIC(12, 2) DEFAULT 0.0 NOT NULL,
    round_off NUMERIC(12, 2) DEFAULT 0.0 NOT NULL,
    grand_total NUMERIC(12, 2) DEFAULT 0.0 NOT NULL,
    journal_id VARCHAR(36) REFERENCES journal_entries(id) ON DELETE SET NULL,
    status VARCHAR(20) DEFAULT 'POSTED' NOT NULL,
    created_by VARCHAR(36) REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP NOT NULL,
    CONSTRAINT uq_sales_returns_comp_fy_vch UNIQUE (company_id, financial_year, voucher_number)
);
```

### 2.2 Line Items: `sales_return_items`
```sql
CREATE TABLE sales_return_items (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    return_id VARCHAR(36) NOT NULL REFERENCES sales_returns(id) ON DELETE CASCADE,
    item_id VARCHAR(36) REFERENCES items(id) ON DELETE SET NULL,
    item_name VARCHAR(255) NOT NULL,
    quantity NUMERIC(12, 3) NOT NULL,
    rate NUMERIC(12, 2) NOT NULL,
    taxable_amount NUMERIC(12, 2) NOT NULL,
    tax_rate NUMERIC(5, 2) DEFAULT 0.0,
    cgst_amount NUMERIC(12, 2) DEFAULT 0.0,
    sgst_amount NUMERIC(12, 2) DEFAULT 0.0,
    igst_amount NUMERIC(12, 2) DEFAULT 0.0,
    line_total NUMERIC(12, 2) NOT NULL
);
```

---

## 3. Stock Restoration via `TraditionalInventoryService.record_sales_return()`

Located at lines 846–927 of `services/traditional_inventory_service.py`:

```python
def record_sales_return(
    self,
    company_id: str,
    branch_id: str,
    item_id: str,
    qty: Union[Decimal, float, int, str],
    unit_cost: Union[Decimal, float, int, str] = CURRENCY_ZERO,
    reference_type: str = "SALES_RETURN",
    reference_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    notes: Optional[str] = None,
    user_id: Optional[str] = None
) -> Dict[str, Any]:
```
### Mechanics:
1. Validates positive return quantity.
2. Obtains locked `StockBalance` row for `(company_id, branch_id, item_id)`.
3. Adds quantity to physical balance:
   `balance.current_qty_scaled += scaled_delta`
4. Appends a new immutable `StockMovement` row with `movement_type = 'SALES_RETURN'`.
5. Idempotency protection prevents duplicate stock restoration on retries.

**Limitation:** Similar to `record_stock_outward()`, `record_sales_return()` currently manages its own session and must be updated to accept `session: Optional[Session] = None` in Phase 2F.2C-5.

---

## 4. Double-Entry Accounting for Sales Returns (Credit Notes)

When a Sales Return is processed, the original sale's accounting impact must be reversed or offset:

### Double-Entry Formulation:
$$\text{Return Total} = \text{Taxable Amount} + \text{CGST} + \text{SGST} + \text{IGST} + \text{Round Off}$$

- **Debit:** `SALES_RETURNS` Account (or `SALES` Account if direct reversal) for $\text{Taxable Amount}$ (Income reduction)
- **Debit:** `OUTPUT_CGST` for $\text{CGST}$ (Output tax liability reduction)
- **Debit:** `OUTPUT_SGST` for $\text{SGST}$ (Output tax liability reduction)
- **Debit:** `OUTPUT_IGST` for $\text{IGST}$ (Output tax liability reduction)
- **Credit:** Customer Ledger Account (Sundry Debtors) for $\text{Return Total}$ (Accounts Receivable reduction)
  *(Or Credit `CASH` if cash refund was paid to a walk-in retail customer)*
- **Credit / Debit:** `ROUND_OFF` for any rounding adjustment.

### Invariant Validation:
$$\sum \text{Debits} = \text{Taxable} + \text{Tax} \pm \text{Round Off} = \text{Return Total} = \sum \text{Credits}$$
Journal entry is perfectly balanced, referencing `reference_type = 'SALES_RETURN'`, `reference_id = return_id`.

---

## 5. Return Validation Rules & Cumulative Return Enforcement

To prevent financial fraud and inventory distortion, the implementation in Phase 2F.2C-5 must enforce four strict rules:

### Rule 1: Cumulative Return Limit Enforcement
For any line item on an invoice:
$$\sum_{\text{All Returns}} \text{Returned Qty} \le \text{Originally Sold Qty}$$
If an invoice sold 10 units of "Item A", and Return #1 returned 4 units:
- Available returnable quantity is 6 units.
- Any attempt to return $> 6$ units must raise `ReturnQuantityExceededError`.

### Rule 2: Price & Tax Rate Preservation
- Unit selling price and GST tax rates must match the original sales invoice line item.
- An operator cannot return goods at a higher price than originally billed.

### Rule 3: Valid Original Invoice Link
- `original_invoice_id` must reference an active, non-cancelled `SaleInvoice` belonging to the same tenant.
- Cannot process returns against an invoice with `status = 'CANCELLED'`.

### Rule 4: Chronological Integrity
- `return_date >= original_invoice.vch_date`.
- A return cannot be posted with a date prior to the original sale.

---

## 6. Invoice Cancellation vs. Sales Return

It is essential to distinguish between **Invoice Cancellation** and a **Sales Return**:

| Dimension | Invoice Cancellation | Sales Return (Credit Note) |
|---|---|---|
| **Use Case** | Data entry error, immediate bill voiding on same day. | Customer brings back goods days/weeks later; bill was already finalized and issued. |
| **Document Generated** | No new document; original invoice status becomes `CANCELLED`. | New formal voucher generated: Credit Note (`CN-001`). |
| **GST Regulatory Status** | Voided document reported in Document Summary. | Reported in GSTR-1 Table 9B (Credit/Debit Notes to registered/unregistered persons). |
| **Stock Ledger** | Restores stock with `movement_type = 'CANCELLATION'`. | Restores stock with `movement_type = 'SALES_RETURN'`. |
| **GL Accounting** | Direct reversal of original journal entry (via `reverse_journal_entry()`). | New independent Credit Note journal entry linked to `sales_returns.id`. |
| **Customer Statement** | Invoice disappears from outstanding; original debit is cancelled. | Invoice remains visible; credit note appears as a separate line offsetting the balance. |

---

## 7. Audit Conclusion & Phase 2F.2C-5 Specification

Phase 2F.2C-5 must implement:
1. `TraditionalProductService.create_sales_return(return_data)` validating original invoice, cumulative return limits, and price integrity.
2. Atomic multi-table commit: insert `sales_returns`, insert `sales_return_items`, restore stock via `record_sales_return()`, post credit note journal via `record_sales_return_journal()`.
3. WebBridge endpoints: `traditional_createSalesReturn` and `traditional_listSalesReturns`.
4. Invoice cancellation handler `traditional_cancelSaleInvoice(invoice_id, reason)` with atomic stock and journal reversal.
