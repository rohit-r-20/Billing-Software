# PHASE 2F.2C-0 — STOCK AND RECEIVABLES AUDIT
## Real-Time Inventory Ledger, Costing Precision, and Accounts Receivable Tracking

**Milestone:** Phase 2F.2C-0: Traditional Sales-to-GL Read-Only Workflow Audit  
**Author:** Anti-Matrix Core Engineering Architecture Team  
**Date:** 2026-11-26  
**Status:** COMPLETE & AUTHORITATIVE  
**Database Integrity:** Verified Unchanged (`data/traditional_billing.db`, `data/anti_matrix_billing.db`)

---

## 1. Executive Summary

This audit assesses the physical inventory mutation and customer receivables mechanics associated with Traditional Sales Invoices in Alpha Billing V2.

### Critical Defect Register
1. **Zero Stock Mutation on Sale:** Saving a Traditional Sales Invoice via `traditional_saveSaleInvoice` performs zero inventory operations. Physical stock balances in `stock_balances` and movement records in `stock_movements` remain completely unaffected. Products can be sold infinitely without exhausting stock or triggering low-stock warnings.
2. **Transaction Boundary Blocker in Inventory Service:** `TraditionalInventoryService.record_stock_outward()` currently creates its own database session (`with self.db.session_scope() as session:`). It does NOT accept an external `session: Optional[Session] = None` parameter. Consequently, `save_sale_invoice` cannot currently include stock deduction in its atomic transaction boundary without risking deadlocks or inconsistent commits.
3. **Premature `PAID` Status on Invoices:** `save_sale_invoice()` hardcodes `SaleInvoice.status = 'PAID'` upon insertion, even when the invoice is a credit transaction billed to a Sundry Debtor account.
4. **Subledger & Ledger Desynchronization:** While `SaleInvoice.status` is marked `'PAID'`, `TraditionalPaymentService.get_customer_invoice_outstanding()` dynamically calculates outstanding balances from `ReceiptAllocation` records. Because no allocation exists, the subledger reports the invoice as 100% unpaid, while the GL reports 0% debt, producing severe accounting divergence.

---

## 2. Inventory Management Architecture in Traditional Billing

### 2.1 Fixed-Point Scaling & Decimal Arithmetic
Unlike Fast Billing (which uses SQLite floating-point types for quantities), Traditional Billing enforces exact fixed-point integer scaling:
- **Scaling Factor:** `QTY_SCALE = 1000` (e.g., $2.500\text{ kg} \rightarrow 2500$ integer).
- **Storage:** `stock_balances.current_qty_scaled` is an exact `BIGINT` / `INTEGER` column, eliminating floating-point rounding errors.
- **Conversion Helpers:**
  - `qty_to_scaled(qty: Decimal) -> int`
  - `scaled_to_qty(scaled: int) -> Decimal`

### 2.2 Table Structures
1. **`stock_balances`:**
   - Multi-tenant composite key: `(company_id, branch_id, item_id)`
   - Column: `current_qty_scaled`
   - Concurrency lock: Pessimistic `with_for_update()` on PostgreSQL / `BEGIN IMMEDIATE` on SQLite.
2. **`stock_movements`:**
   - Append-only immutable ledger.
   - Fields: `movement_type` (`OUTWARD`, `INWARD`, `ADJUSTMENT`, `TRANSFER`, `SALES_RETURN`, `PURCHASE_RETURN`), `quantity` (Decimal), `unit_cost`, `reference_type`, `reference_id`, `idempotency_key`, `created_at`.

---

## 3. Deep Dive into `TraditionalInventoryService.record_stock_outward()`

Located at lines 383–486 of `services/traditional_inventory_service.py`:

```python
def record_stock_outward(
    self,
    company_id: str,
    branch_id: str,
    item_id: str,
    qty: Union[Decimal, float, int, str],
    allow_negative_stock: bool = False,
    unit_cost: Union[Decimal, float, int, str] = CURRENCY_ZERO,
    reference_type: str = "SALES_INVOICE",
    reference_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    notes: Optional[str] = None,
    user_id: Optional[str] = None
) -> Dict[str, Any]:
```

### 3.1 Operational Mechanism
1. Quantizes quantity to 3 decimal places: `dec_qty = parse_decimal_qty(qty, "Outward Quantity")`.
2. Validates positive quantity: `if dec_qty <= 0: raise InvalidMovementError(...)`.
3. Opens session: `with self.db.session_scope() as session:`.
4. Idempotency check: Queries `StockMovement` for `idempotency_key`. If found, returns existing record without re-deducting.
5. Acquires row lock on `StockBalance` via `_get_or_create_stock_balance(session, clean_cid, clean_bid, clean_iid)`.
6. **Negative Stock Policy Enforcement:**
   ```python
   if not allow_negative_stock and balance.current_qty_scaled < scaled_delta:
       raise InsufficientStockError(
           f"Insufficient stock for '{item.name}'. Available: {current_avail:g}, "
           f"Requested: {dec_qty:g}. Negative stock is disabled by company policy."
       )
   ```
7. Mutates balance: `balance.current_qty_scaled -= scaled_delta`.
8. Appends `StockMovement` row with `movement_type = 'OUTWARD'`.

### 3.2 The Architectural Blocker: Session Scope Isolation
Notice that `record_stock_outward` opens its **own independent session**:
`with self.db.session_scope() as session:`
In SQLite WAL mode:
- If `save_sale_invoice()` opens an active write transaction on connection A, and then calls `record_stock_outward()` which requests a new write transaction on connection B, SQLite will raise `sqlite3.OperationalError: database is locked`!
- Furthermore, if `save_sale_invoice` succeeds in inserting `SaleInvoice` but an unexpected error occurs during journal posting, any inventory mutation committed in a separate session would remain committed, corrupting database consistency!
**Remediation for Phase 2F.2C-2:**
Refactor `record_stock_outward()` to accept `session: Optional[Session] = None`. When provided, it must use the caller's session without opening or closing its own scope.

---

## 4. Accounts Receivable & Customer Invoicing Audit

### 4.1 Payment Modes and Invoice Status Lifecycle
In commercial accounting:
- **Cash Sale:** Immediate cash receipt. `SaleInvoice.status` should be `'PAID'`.
- **Credit Sale:** Deferred payment. `SaleInvoice.status` must be `'UNPAID'` upon creation.
- **Partial Payment:** Part cash, part credit. Status must be `'PARTIALLY_PAID'`.

**Current Flaw in `save_sale_invoice` (lines 1114–1116):**
```python
payment_method = invoice_data.get("payment_method") or "CASH"
sale_inv = SaleInvoice(
    ...
    payment_method=payment_method,
    payment_mode=payment_method,
    status="PAID",  # <--- HARDCODED FOR ALL INVOICES!
    ...
)
```
Even if an invoice is billed to customer "Acme Corp" with `account_id = "acc_123"`, it is immediately stamped `status = "PAID"`.

### 4.2 Dynamic Outstanding Calculation in `TraditionalPaymentService`
`TraditionalPaymentService.get_customer_invoice_outstanding()` ignores `SaleInvoice.status` and computes:
$$\text{Outstanding} = \max(0, \text{Grand Total} - \sum \text{Allocated Receipts} - \sum \text{Discounts})$$
This calculation is architecturally robust and prevents stale status denormalization.
However, because `save_sale_invoice()` creates no `CustomerReceipt` or `ReceiptAllocation` for cash sales:
- Cash sales billed with an `account_id` still show a full outstanding balance under `get_customer_invoice_outstanding()`!
- Meanwhile, the invoice record claims it is `"PAID"`.
- This confuses the operator and leads to duplicate receipt collection attempts.

---

## 5. Subledger vs. General Ledger AR Divergence

`TraditionalFinancialReconciliationService.reconcile_customer_ar()` compares:
1. $\text{GL Balance} = \text{Sum of Debits} - \text{Sum of Credits}$ on Customer's GL Account.
2. $\text{Subledger Balance} = \sum \text{Invoice Outstanding} - \sum \text{Unallocated Advances}$.

Because Traditional Sales does not post to GL:
$$\text{GL Balance} = ₹0.00$$
$$\text{Subledger Balance} = ₹50,000.00$$
$$\text{Divergence} = -₹50,000.00 \quad (\text{Mismatched})$$

If the customer subsequently pays ₹50,000 via a Customer Receipt:
1. `create_customer_receipt()` posts to GL:
   - Debit: Cash ₹50,000
   - Credit: Customer Account ₹50,000
2. The Customer GL Account now has a **Credit balance of ₹50,000 (abnormal liability)**, as if the customer made an unearned advance payment, because the original ₹50,000 debit was never recorded!

---

## 6. Audit Conclusion & Phase 2F.2C Remediation Plan

To unify Stock and Receivables:
1. **Phase 2F.2C-2 (Stock Deduction):**
   - Add `session: Optional[Session] = None` to `TraditionalInventoryService.record_stock_outward()`.
   - In `save_sale_invoice()`, iterate through `validated_items` and invoke `record_stock_outward()` for each inventory-tracked item inside the invoice transaction boundary.
   - Respect company-level and branch-level negative stock settings.
2. **Phase 2F.2C-4 (Receivables & Status):**
   - Condition invoice status on payment mode:
     - Cash / Immediate: Mark `'PAID'` and either record an auto-receipt or route directly to Cash in GL.
     - Credit: Mark `'UNPAID'`.
   - Ensure `reconcile_customer_ar()` returns zero variance for all compliant invoices.
