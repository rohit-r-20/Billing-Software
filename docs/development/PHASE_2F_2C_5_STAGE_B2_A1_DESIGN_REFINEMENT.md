# Phase 2F.2C-5 — Stage B2-A.1 Architectural Design Refinement
# Traditional Sales Returns, Credit Notes, Stock Inflow & Accounting Integration

**Milestone:** Phase 2F.2C-5 — Traditional Sales Returns, Credit Notes & Invoice Reversals  
**Substage:** Stage B2-A.1 — Design Refinement (Audit & Architectural Analysis Only)  
**Execution Date:** 2026-11-29  
**Status:** COMPLETE — DESIGN REFINED  
**Verdict:** **DESIGN READY FOR B2 IMPLEMENTATION**

---

## Executive Summary

Stage B2-A.1 concludes the architectural investigation and design refinement authorized following Stage B2-A. This stage was conducted under strict **READ-ONLY AUDIT & DESIGN** rules: zero code modifications, zero test edits, zero migrations executed or created, zero database writes, and zero Git commits.

This report resolves the critical architectural risks identified during Stage B2-A across six designated domains:
1. **Accounts Receivable (AR) & Customer Credit Balance Model:** Exposed the fatal flaw in naive `max(0.00, ...)` truncation, which silently destroys customer store credit and causes General Ledger reconciliation failures. Formulated the authoritative decoupled model distinguishing document-level invoice receivables from customer-level unapplied credit note balances.
2. **Cash Sales & Return Settlement Paths:** Formalized the separation between Credit Note issuance on customer accounts, Immediate Cash Refunds from POS drawers, and Bank/Digital disbursements. Established strict account-master requirements for store credit and verified that direct cash refunds bypass Accounts Receivable completely.
3. **Stock Valuation & COGS Restoration:** Established from direct source inspection that Traditional Billing uses periodic GL inventory without continuous Weighted Average Cost (WAC) recalculation. Defined symmetric stock restoration at static `Item.cogs_amount` (or original outward movement cost) and specified the handling of damaged/unsellable inventory via explicit restockable flags.
4. **Migration 016 Refinement for Invoice-Line Attribution:** Resolved audit limitation L-1 by defining `sales_return_items.invoice_line_id` (`String(36)`, nullable=True, FK to `sales_invoice_items.id`), SQLite batch alter DDL, strict multi-tenant cross-invoice validation, and deterministic rejection of ambiguous return lines for duplicate item SKUs.
5. **Transaction & Concurrency Strategy:** Formulated dual-database concurrency controls: SQLite `BEGIN IMMEDIATE` transaction execution to prevent write lock contention, and PostgreSQL `SELECT ... FOR UPDATE` row-level pessimistic locking across `SaleInvoice` and `SaleInvoiceItem` rows to eliminate race conditions between returns, payments, and cancellations.
6. **Worked Accounting Entries:** Provided six fully calculated double-entry scenarios with taxes (CGST/SGST/IGST), discounts, round-offs, journal entries, invoice outstanding balances, GL debtor balances, and subledger reconciliation proofs.

---

## 1. Baseline Invariant & Preservation Verification

Prior to conducting this design analysis, all environment preservation boundaries and database hashes were verified:

| Invariant Component | Expected Value | Measured Value | Verification Status |
| :--- | :--- | :--- | :--- |
| **Fast Billing DB Hash** (`data/anti_matrix_billing.db`) | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | **PRESERVED** |
| **Traditional DB Hash** (`data/traditional_billing.db`) | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | **PRESERVED** |
| **Traditional Migration Version** | `009_merge_config_and_payments` | `009_merge_config_and_payments` | **PRESERVED** |
| **B1 Core Return Test Suite** | 39 / 39 Passing | 39 / 39 Passed (10.89s) | **PRESERVED** |
| **Git Working Tree** | Clean / Untracked preserved | No resets, no commits | **PRESERVED** |

---

## 2. Area 1: Accounts Receivable (AR) & Customer Credit Balance Model

### 2.1 The Critical Flaw in Naive `max(0)` Truncation

In Stage B2-A, a preliminary formula was proposed:
$$\text{Outstanding} = \max(0.00, \text{Grand Total} - \text{Allocations} - \text{Discounts} - \text{Committed Returns})$$

**Architectural Analysis:**
This formula is fundamentally flawed whenever goods are returned against an invoice that has been partially or fully paid.

*Example:*
- An invoice is issued for ₹10,000.00.
- Customer pays ₹7,000.00 (`ReceiptAllocation` = ₹7,000.00). Remaining invoice receivable is ₹3,000.00.
- Customer returns merchandise worth ₹5,000.00.
- If the naive formula is applied:
  $$\text{Outstanding} = \max(0.00, 10,000 - 7,000 - 0 - 5,000) = \max(0.00, -2,000) = 0.00$$
- Truncating this value to `0.00` silently destroys ₹2,000.00 of customer credit!
- In the General Ledger, the double-entry posting for the credit note correctly credited the Customer Account for ₹5,000.00:
  $$\text{Net GL AR} = \text{Dr } 10,000.00 - \text{Cr } 7,000.00 - \text{Cr } 5,000.00 = -\text{₹}2,000.00 \quad (\text{Cr } 2,000.00)$$
- In `reconcile_customer_ar()`, the subledger position is calculated as:
  $$\text{Subledger Net} = \sum \text{Invoice Outstanding} - \sum \text{Unallocated Advances} = 0.00 - 0.00 = 0.00$$
- Result:
  $$\text{Difference} = \text{GL Control Balance} - \text{Subledger Net} = -2,000.00 - 0.00 = -\text{₹}2,000.00 \quad (\mathbf{MISMATCHED})$$
- The entire AR reconciliation subsystem reports a severe out-of-balance discrepancy, and the customer's legitimate store credit cannot be tracked, aged, or applied against future purchases.

### 2.2 The Authoritative Mathematical and Financial Model

To maintain 100% financial fidelity, the system must strictly distinguish between **Document-Level Invoice Receivables** and **Customer-Level Unapplied Credit Balances**.

An invoice represents an account receivable claim against a debtor. An invoice claim can never be negative (a company cannot collect a negative balance from a customer on a sales voucher). However, a credit note issued against an invoice that exceeds the invoice's remaining receivable generates an **Unapplied Credit Note Balance** (Store Credit / Advance Credit) belonging to the customer.

Let:
- $G_{inv} = \text{Invoice Grand Total}$
- $R_{inv} = \sum \text{Valid Posted Receipt Allocations}$
- $D_{inv} = \sum \text{Valid Discounts Granted}$
- $C_{total} = \sum \text{Committed Sales Returns (Credit Notes) issued against this invoice}$

#### Step 1: Compute Remaining Pre-Return Receivable
$$\text{Pre-Return Receivable} = \max\Big(0.00, G_{inv} - R_{inv} - D_{inv}\Big)$$

#### Step 2: Bifurcate Return into Applied and Unapplied Components
$$\text{Applied Return } (C_{applied}) = \min\Big(\text{Pre-Return Receivable}, C_{total}\Big)$$
$$\text{Unapplied Return } (C_{unapplied}) = C_{total} - C_{applied}$$

#### Step 3: Compute Document-Level Invoice Outstanding
$$O_{inv} = \max\Big(0.00, G_{inv} - R_{inv} - D_{inv} - C_{applied}\Big)$$
- When $O_{inv} == 0.00$, the invoice is completely settled (`is_settled = True`).
- If $C_{applied} > 0.00$ and $R_{inv} == 0.00$ and $C_{applied} == G_{inv}$, payment status is `RETURNED`.
- If $C_{applied} > 0.00$ and $R_{inv} > 0.00$ and $O_{inv} == 0.00$, payment status is `SETTLED`.
- If $O_{inv} > 0.00$ and $(R_{inv} > 0.00 \text{ or } C_{applied} > 0.00)$, payment status is `PARTIALLY_PAID`.

#### Step 4: Register Customer Account Credit Balance
The unapplied component $C_{unapplied}$ does not belong to the invoice document. It is an **Unapplied Credit Note** held on the `Account` master, exactly symmetrical to an unallocated customer advance (`CustomerReceipt.unallocated_amount`).

### 2.3 Financial Transaction Definitions

| Financial Concept | Nature | Subledger Representation | General Ledger Representation | Effect on Customer Exposure |
| :--- | :--- | :--- | :--- | :--- |
| **Invoice Debit** | Asset (Receivable) | `SaleInvoice.grand_total` | Dr Customer Account (`Debtor`) | Increases Gross Exposure |
| **Receipt Allocation** | Asset Settlement | `ReceiptAllocation.allocated_amount` | Dr Cash/Bank, Cr Customer Account | Decreases Invoice Outstanding |
| **Discount Allowed** | Concession | `ReceiptAllocation.discount_amount` | Dr Discount Allowed, Cr Customer | Decreases Invoice Outstanding |
| **Credit Note (Applied)** | Revenue Reversal | $C_{applied}$ against specific invoice | Dr Sales/GST, Cr Customer Account | Decreases Invoice Outstanding |
| **Unapplied Credit Note** | Liability / Store Credit | $C_{unapplied}$ on Customer Account | Cr Customer Account (Credit Balance) | Reduces Net Exposure (Acts as Advance) |
| **Customer Advance** | Liability / Unallocated | `CustomerReceipt.unallocated_amount` | Dr Cash/Bank, Cr Customer Account | Reduces Net Exposure |
| **Cash/Bank Refund** | Asset Outflow | Direct voucher / settlement record | Dr Sales/GST, Cr Cash/Bank | Zero effect on Debtors / Exposure |
| **Credit Note Application** | Reallocation | Transfer from $C_{unapplied}$ to target invoice | No GL change (reclassification in subledger) | Decreases target Invoice Outstanding |

### 2.4 Trace Across Subsystems

#### 1. `get_customer_invoice_outstanding()` (`traditional_payment_service.py`)
Add return calculations to the dynamic query:
- Query `SaleReturn` where `original_invoice_id == invoice_id` and `status in COMMITTED_RETURN_STATUSES`.
- Calculate $C_{total} = \sum \text{SaleReturn.grand_total}$.
- Evaluate $C_{applied}$ and $C_{unapplied}$.
- Return payload includes:
  ```python
  {
      "invoice_id": invoice.id,
      "grand_total": str(grand_total),
      "total_allocated": str(total_allocated),
      "total_discount": str(total_discount),
      "total_returned": str(total_returned),
      "applied_return": str(applied_return),
      "unapplied_return": str(unapplied_return),
      "outstanding_amount": str(outstanding),
      "is_settled": outstanding == Decimal("0.00"),
      "payment_status": pay_status,
  }
  ```

#### 2. `get_customer_outstanding()` (`traditional_payment_service.py`)
- Query all active unpaid invoices ($O_{inv} > 0.00$).
- Sum all unallocated advance receipts (`CustomerReceipt.unallocated_amount`).
- Sum all unapplied credit notes across customer invoices ($\sum C_{unapplied}$).
- Net Subledger Position:
  $$\text{Net Subledger Outstanding} = \sum O_{inv} - \sum \text{Advances} - \sum C_{unapplied}$$
- Exactly equals General Ledger `net_gl_outstanding`.

#### 3. `reconcile_customer_ar()` (`traditional_financial_reconciliation_service.py`)
Update subledger net formula:
```python
subledger_net = cust_invoice_outstanding - total_advances - total_unapplied_credits
diff = round_money(net_gl_ar - subledger_net)
is_balanced = (diff == Decimal("0.00"))
```
Guarantees `BALANCED` status regardless of return volume, partial payments, or credit notes.

#### 4. AR Ageing (`traditional_ar_ageing_service.py`)
- Invoices where $O_{inv} > 0.00$ are aged based on invoice date and credit terms.
- Invoices where $O_{inv} == 0.00$ (fully settled via return or payment) are excluded from ageing buckets.
- Unapplied credit notes are reported in the customer summary statement as an offset against total aged debt.

#### 5. Customer Credit Exposure (`traditional_customer_credit_service.py`)
Authoritative exposure formula becomes:
$$\text{Current Net Exposure} = \max\Big(0.00, \text{Gross Outstanding} - \sum \text{Advances} - \sum C_{unapplied}\Big)$$
Unapplied credit notes provide immediate credit relief to the customer, allowing new sales orders within credit limits.

---

## 3. Area 2: Cash Sales and Return Settlement Paths

### 3.1 Separation of Return Settlement Paths

Sales returns originate from either Credit Sales or Cash Sales. The business must support three distinct settlement paths:

```
                                  Sales Return Created
                                           │
         ┌─────────────────────────────────┴─────────────────────────────────┐
         ▼                                                                   ▼
[Settlement: CREDIT_NOTE]                                          [Settlement: CASH_REFUND]
(Store Credit / AR Offset)                                         (Immediate Outflow)
         │                                                                   │
         ├─ Credit Customer Account (Debtors)                                ├─ Credit Cash-in-Hand (CASH) or Bank
         ├─ Generates $C_{applied}$ / $C_{unapplied}$                        ├─ Debtors Ledger is UNTOUCHED
         ├─ Requires Identified Customer Account                             ├─ Permitted for Anonymous Walk-in
         └─ Reduces Customer AR Exposure                                     └─ Bypasses Subledger AR Ageing
```

### 3.2 Handling Returns for Cash Invoices

1. **Immediate Cash Refund (POS Cash Drawer):**
   - Customer presents a cash sale receipt. Goods are accepted and cash is paid out directly.
   - **General Ledger Entry:**
     - Dr Sales Account (`SALES`): Taxable Amount
     - Dr Output GST (`OUTPUT_CGST` / `OUTPUT_SGST` / `OUTPUT_IGST`): Tax Amount
     - Cr Cash in Hand (`CASH`): Grand Total
   - **Accounts Receivable Impact:**
     - The Customer Debtors account is **never touched**.
     - Accounts Receivable subledger is **never touched**.
     - The Cash Book reflects the disbursement immediately.
     - AR Reconciliation remains completely balanced ($0.00 = 0.00$).

2. **Bank / Digital Transfer Refund:**
   - Same as immediate cash refund, except Cr Bank Account (`BANK`). Debtors account is untouched.

3. **Store Credit (Credit Note on Account):**
   - Customer returns goods purchased for cash but opts for (or store policy dictates) store credit for future purchases.
   - **Customer Master Requirement:**
     - **Anonymous walk-in customers CANNOT receive persistent store credit.**
     - A store credit is a legal and financial liability of the company to a specific entity. Issuing untracked credit notes to an anonymous `CASH` customer creates untraceable liabilities and enables internal fraud.
     - **Enforcement Rule:** If the original invoice was an anonymous cash sale, selecting `settlement_mode = "CREDIT_NOTE"` requires the operator to link or create a registered Customer Master (`Account` with `account_type in ("Debtor", "Both")`).
   - **General Ledger Entry:**
     - Dr Sales Account (`SALES`): Taxable Amount
     - Dr Output GST (`OUTPUT_CGST` / `OUTPUT_SGST`): Tax Amount
     - Cr Customer Account (Named Debtor): Grand Total
   - **Subledger Impact:**
     - The customer account receives an Unapplied Credit Note ($C_{unapplied} = \text{Grand Total}$).
     - The credit note can be selected and applied against subsequent sales invoices in the billing UI.

---

## 4. Area 3: Stock Valuation & COGS Restoration

### 4.1 Source Evidence on Inventory Valuation & Cost Basis

Inspection of `services/traditional_product_service.py` (lines 1478–1496) and `services/traditional_inventory_service.py` reveals the following architectural reality:
1. In `TraditionalProductService.save_sale_invoice()`, outward stock deduction is recorded as:
   ```python
   item_rec = session.scalar(select(Item).where(and_(Item.company_id == company_id, Item.id == rel_line.item_id)))
   unit_cogs = item_rec.cogs_amount if item_rec and item_rec.cogs_amount else Decimal("0.00")
   self.inventory_service.record_stock_outward(
       company_id=company_id,
       branch_id=resolved_branch_id,
       item_id=rel_line.item_id,
       qty=rel_line.quantity,
       unit_cost=unit_cogs,
       reference_type="SALES_INVOICE",
       reference_id=invoice_id,
       ...
   )
   ```
2. In `db/traditional_models.py`, `StockBalance` tracks only `current_qty_scaled` (`BigInteger`). It does **not** store moving average cost or current unit cost.
3. In `services/traditional_accounting_service.py`, `record_sales_journal()` posts revenue and GST only. **No perpetual COGS GL journal exists in Traditional Billing.**
4. Traditional Billing employs **periodic inventory accounting** on the General Ledger, while maintaining a perpetual quantitative movement ledger in `StockMovement`.

### 4.2 Explicit Statement on Weighted Average Cost (WAC)

> [!IMPORTANT]
> **Architectural Finding on WAC:** Continuous dynamic Weighted Average Cost (WAC) recalculation is **not implemented** in the Traditional Billing engine. Cost valuation relies on static `Item.cogs_amount` or purchase-voucher historical landed cost.
> 
> Introducing a dynamic continuous WAC engine within Stage B2 is **out of scope** and would introduce major architectural divergence from the rest of the application.

### 4.3 Stock Restoration Valuation Policy

To maintain complete symmetry with outward sales movements:
- When a sales return is recorded, `StockMovement(movement_type="SALES_RETURN")` must record `unit_cost` matching the outward unit cost:
  - If the original invoice line outward movement exists in `stock_movements`, use that recorded `unit_cost`.
  - Fallback: Use `Item.cogs_amount` as of the return transaction.
- Under no circumstances should goods be restored at selling price or rate (which includes markup and profit).

### 4.4 Damaged & Unsellable Goods Policy

Not all returned merchandise is fit for resale:
- **Restockable Items (`is_restockable = True`):**
  - Increments branch `StockBalance.current_qty_scaled`.
  - Records `StockMovement` with `movement_type = "SALES_RETURN"`.
  - Notes: `"Customer sales return - Restocked"`.
- **Damaged / Scrapped Items (`is_restockable = False`):**
  - Does **not** increment sellable `StockBalance`.
  - Records audit `StockMovement` with `movement_type = "SALES_RETURN_DAMAGED"`, `qty_scaled = 0` (or routed to a designated damaged godown/branch if multi-location quarantine is enabled).
  - Notes: `"Customer sales return - Damaged/Non-restockable"`.
  - Prevents damaged goods from appearing in available stock or being billed on subsequent sales orders.

---

## 5. Area 4: Migration 016 Refinement for Invoice-Line Attribution

### 5.1 Schema Specification

To resolve audit limitation L-1 (handling multiple invoice lines with identical `item_id`), `sales_return_items` must be explicitly linked to `sales_invoice_items`:

```sql
-- Migration 016 Specification
ALTER TABLE sales_return_items ADD COLUMN invoice_line_id VARCHAR(36) NULL REFERENCES sales_invoice_items(id) ON DELETE SET NULL;
CREATE INDEX ix_sales_return_items_invoice_line_id ON sales_return_items(invoice_line_id);
```

### 5.2 Alembic Migration DDL (SQLite Compatible)

Because SQLite requires table recreation for foreign key modifications, Migration 016 must utilize `batch_alter_table`:

```python
"""016_link_sales_return_items_invoice_line_fk

Revision ID: 016_link_sales_return_items_invoice_line_fk
Revises: 015_add_collections_management
Create Date: 2026-11-29
"""
from alembic import op
import sqlalchemy as sa

revision = '016_link_sales_return_items_invoice_line_fk'
down_revision = '015_add_collections_management'
branch_labels = None
depends_on = None

def upgrade():
    with op.batch_alter_table('sales_return_items', schema=None) as batch_op:
        batch_op.add_column(sa.Column('invoice_line_id', sa.String(length=36), nullable=True))
        batch_op.create_foreign_key(
            'fk_sales_return_items_invoice_line_id',
            'sales_invoice_items',
            ['invoice_line_id'],
            ['id'],
            ondelete='SET NULL'
        )
        batch_op.create_index('ix_sales_return_items_invoice_line_id', ['invoice_line_id'], unique=False)

def downgrade():
    with op.batch_alter_table('sales_return_items', schema=None) as batch_op:
        batch_op.drop_index('ix_sales_return_items_invoice_line_id')
        batch_op.drop_constraint('fk_sales_return_items_invoice_line_id', type_='foreignkey')
        batch_op.drop_column('invoice_line_id')
```

### 5.3 Handling Legacy Returns (Pre-016 Records)

- For returns created prior to Migration 016, `invoice_line_id` will be `NULL`.
- `nullable = True` ensures existing records remain 100% valid.
- **No speculative historical backfill:** Do not run heuristic scripts guessing line assignments on historical data. If an invoice had multiple duplicate items in the past, historical returns continue to validate against total item quantity.

### 5.4 Ambiguity Resolution Strategy (Resolving L-1)

When a return is submitted for an invoice:
1. **Explicit Line Binding (Standard):**
   - The UI/IPC payload provides `invoice_line_id`.
   - The backend validates that `line.invoice_id == return.original_invoice_id` and `line.company_id == return.company_id`.
   - Cumulative return quantity is strictly enforced against `line.quantity`:
     $$\sum \text{ReturnItem.quantity (where invoice\_line\_id == line.id and return.status } \in \text{COMMITTED)} + \text{proposed\_qty} \le \text{line.quantity}$$
2. **Implicit Auto-Binding (Unique SKU):**
   - If `invoice_line_id` is omitted from the payload, but the SKU (`item_id`) appears exactly once on the invoice, the backend automatically binds `invoice_line_id = matching_line.id`.
3. **Ambiguity Rejection (Duplicate SKU):**
   - If `invoice_line_id` is omitted, and the SKU appears on multiple lines with differing rates, discounts, or taxes, the backend **must reject the request**:
     ```python
     raise AmbiguousReturnLineError(
         f"Item '{item_name}' appears on multiple lines in invoice '{invoice.voucher_number}'. "
         f"Explicit 'invoice_line_id' is required to determine price and tax attribution."
     )
     ```
   - This eliminates any guessing, pricing errors, or incorrect GST credit note calculations.

---

## 6. Area 5: Transaction and Concurrency Strategy

### 6.1 Concurrency Risks in Sales Returns

In high-volume multi-user environments, three major race conditions exist:
1. **Concurrent Return Creation:** Two operators simultaneously submit returns for the same invoice, together exceeding the billed quantity or invoice grand total.
2. **Return vs. Payment Race:** An operator records a customer receipt allocating funds to an invoice at the exact instant another operator posts a sales return against the same invoice.
3. **Return vs. Cancellation Race:** An operator initiates invoice cancellation while another posts a sales return.

### 6.2 Dual-Database Locking Architecture

Traditional Billing supports both SQLite (local single-process desktop) and PostgreSQL (enterprise networked client-server).

```
┌────────────────────────────────────────────────────────────────────────┐
│                   Dual-Database Concurrency Engine                     │
├───────────────────────────────────┬────────────────────────────────────┤
│         SQLite Strategy           │        PostgreSQL Strategy         │
├───────────────────────────────────┼────────────────────────────────────┤
│ • File/Table-level locking        │ • Row-level pessimistic locking    │
│ • Write serialization via WAL     │ • SELECT ... FOR UPDATE            │
│ • BEGIN IMMEDIATE transaction     │ • Locks: SaleInvoice first, then   │
│   execution to prevent SQLITE_BUSY│   SaleInvoiceItem rows             │
│ • Busy timeout: 30,000ms          │ • NOWAIT or SKIP LOCKED avoided    │
└───────────────────────────────────┴────────────────────────────────────┘
```

#### PostgreSQL Row-Level Lock Acquisition Sequence
To prevent deadlocks, locks must be acquired in a strictly deterministic order:
1. **Lock Invoice Header:**
   ```python
   invoice = session.scalar(
       select(SaleInvoice)
       .where(and_(SaleInvoice.company_id == company_id, SaleInvoice.id == invoice_id))
       .with_for_update()
   )
   ```
2. **Lock Invoice Lines:**
   ```python
   lines = session.scalars(
       select(SaleInvoiceItem)
       .where(SaleInvoiceItem.invoice_id == invoice_id)
       .order_by(SaleInvoiceItem.sn.asc())
       .with_for_update()
   ).all()
   ```
3. **Lock Customer Account (if updating credit exposure/balance):**
   ```python
   account = session.scalar(
       select(Account)
       .where(and_(Account.company_id == company_id, Account.id == invoice.account_id))
       .with_for_update()
   )
   ```

#### Concurrency Resolution Proof (Return vs Cancellation)
- Operator A calls `cancel_sale_invoice(inv_id)`.
- Operator B calls `create_sales_return(inv_id)`.
- If Operator A acquires the lock first:
  - Validates active returns = 0. Sets status = `CANCELLED`. Commits.
  - Operator B acquires lock. Checks status: sees `CANCELLED`. Raises `InvalidReturnError("Cannot return cancelled invoice")`.
- If Operator B acquires the lock first:
  - Validates status = `UNPAID`. Posts return. Commits.
  - Operator A acquires lock. Checks active returns: sees `POSTED` return. Raises `InvoiceCancellationError("Cannot cancel invoice with active returns")`.
- Zero race condition; absolute consistency guaranteed.

### 6.3 Transaction Boundary and Atomicity

`TraditionalProductService.create_sales_return()` must encapsulate all side-effects within a **single atomic transaction**:

```
BEGIN TRANSACTION (with self.db.session_scope() as session):
  ├── 1. Acquire Locks (SaleInvoice & SaleInvoiceItems)
  ├── 2. Validate Eligibility & Cumulative Return Limits
  ├── 3. Insert SaleReturn Header & SaleReturnItem Lines
  ├── 4. Stock Restoration: TraditionalInventoryService.record_sales_return(..., session=session)
  ├── 5. General Ledger Posting: TraditionalAccountingService.record_sales_return_journal(..., session=session)
  ├── 6. Update SaleInvoice payment/settlement status
  └── COMMIT
IF ANY STEP RAISES EXCEPTION -> COMPLETE ROLLBACK
```

> [!NOTE]
> `TraditionalInventoryService.record_sales_return()` currently manages its own session (`with self.db.session_scope()`). In Stage B2 implementation, it must be refactored to accept `session: Optional[Session] = None`, identical to `record_stock_outward()`.

---

## 7. Area 6: Worked Accounting Entries (6 Concrete Scenarios)

### Standard Chart of Accounts Reference
- `SALES`: General Sales Revenue (INCOME, Cr normal)
- `OUTPUT_CGST`: Output CGST Liability (LIABILITY, Cr normal)
- `OUTPUT_SGST`: Output SGST Liability (LIABILITY, Cr normal)
- `OUTPUT_IGST`: Output IGST Liability (LIABILITY, Cr normal)
- `ROUND_OFF`: Round Off Difference (EXPENSE, Dr/Cr)
- `CASH`: Cash in Hand (ASSET, Dr normal)
- `BANK`: Bank Account (ASSET, Dr normal)
- `CUST_DEBTOR`: Customer Accounts Receivable (ASSET, Dr normal)

---

### Scenario 1: Unpaid Credit Invoice Return (Partial Return)

#### 1. Context
- Customer: "Alpha Traders" (Debtor account `CUST_ALPHA`).
- Invoice #INV-101: Taxable ₹10,000.00 + CGST (9%) ₹900.00 + SGST (9%) ₹900.00 = **Grand Total ₹11,800.00**.
- Customer has paid ₹0.00 (`allocated_amount` = ₹0.00).
- Outstanding before return: **₹11,800.00**.
- GL Balance before return: **Dr ₹11,800.00**.

#### 2. Return Event
- Customer returns 40% of the invoice items.
- Return Taxable: ₹4,000.00, CGST: ₹360.00, SGST: ₹360.00.
- **Return Grand Total (Credit Note): ₹4,720.00**.
- Settlement Mode: `CREDIT_NOTE`.

#### 3. General Ledger Journal Entry (`JV-RET-101`)
| Account Code | Account Name | Debit (₹) | Credit (₹) | Narration |
| :--- | :--- | :---: | :---: | :--- |
| `SALES` | General Sales | 4,000.00 | 0.00 | Sales Return - Reversal of Revenue |
| `OUTPUT_CGST` | Output CGST | 360.00 | 0.00 | Reversal of Output CGST Liability |
| `OUTPUT_SGST` | Output SGST | 360.00 | 0.00 | Reversal of Output SGST Liability |
| `CUST_ALPHA` | Alpha Traders (Debtor) | 0.00 | 4,720.00 | Credit Note issued against INV-101 |
| **TOTAL** | | **4,720.00** | **4,720.00** | *Balanced* |

#### 4. Subledger & Reconciliation Status
- Pre-Return Receivable: ₹11,800.00
- Applied Return to Invoice ($C_{applied}$): $\min(11,800.00, 4,720.00) = \mathbf{4,720.00}$
- Unapplied Return ($C_{unapplied}$): $4,720.00 - 4,720.00 = \mathbf{0.00}$
- New Invoice Outstanding ($O_{inv}$): $11,800.00 - 0.00 - 4,720.00 = \mathbf{7,080.00}$
- Invoice Payment Status: `PARTIALLY_PAID` (`is_settled = False`)
- Customer GL Balance: Dr ₹11,800.00 - Cr ₹4,720.00 = **Dr ₹7,080.00**
- Subledger Net: Invoices Outstanding (₹7,080.00) - Advances (₹0.00) - Unapplied Credits (₹0.00) = **₹7,080.00**
- **AR Reconciliation Difference:** $\text{GL } (7,080.00) - \text{Subledger } (7,080.00) = \mathbf{0.00}$ (**BALANCED**)

---

### Scenario 2: Partially Paid Credit Invoice Return (Return < Outstanding)

#### 1. Context
- Customer: "Beta Corp" (`CUST_BETA`).
- Invoice #INV-102: Grand Total **₹20,000.00** (Taxable ₹16,949.15 + GST ₹3,050.85).
- Customer previously paid **₹12,000.00** via Bank Receipt.
- Outstanding before return: $20,000.00 - 12,000.00 = \mathbf{8,000.00}$.
- Customer GL Balance before return: **Dr ₹8,000.00**.

#### 2. Return Event
- Customer returns goods worth **₹5,000.00** (Taxable ₹4,237.29 + CGST ₹381.36 + SGST ₹381.35).
- Return Amount (₹5,000.00) is less than remaining invoice outstanding (₹8,000.00).
- Settlement Mode: `CREDIT_NOTE`.

#### 3. General Ledger Journal Entry (`JV-RET-102`)
| Account Code | Account Name | Debit (₹) | Credit (₹) | Narration |
| :--- | :--- | :---: | :---: | :--- |
| `SALES` | General Sales | 4,237.29 | 0.00 | Revenue Reversal |
| `OUTPUT_CGST` | Output CGST | 381.36 | 0.00 | Tax Reversal |
| `OUTPUT_SGST` | Output SGST | 381.35 | 0.00 | Tax Reversal |
| `CUST_BETA` | Beta Corp (Debtor) | 0.00 | 5,000.00 | Credit Note against INV-102 |
| **TOTAL** | | **5,000.00** | **5,000.00** | *Balanced* |

#### 4. Subledger & Reconciliation Status
- Pre-Return Receivable: ₹8,000.00
- Applied Return ($C_{applied}$): $\min(8,000.00, 5,000.00) = \mathbf{5,000.00}$
- Unapplied Return ($C_{unapplied}$): $5,000.00 - 5,000.00 = \mathbf{0.00}$
- New Invoice Outstanding ($O_{inv}$): $20,000.00 - 12,000.00 - 5,000.00 = \mathbf{3,000.00}$
- Invoice Payment Status: `PARTIALLY_PAID` (`is_settled = False`)
- Customer GL Balance: Dr ₹8,000.00 - Cr ₹5,000.00 = **Dr ₹3,000.00**
- Subledger Net: Invoices Outstanding (₹3,000.00) - Advances (₹0.00) - Unapplied Credits (₹0.00) = **₹3,000.00**
- **AR Reconciliation Difference:** $\text{GL } (3,000.00) - \text{Subledger } (3,000.00) = \mathbf{0.00}$ (**BALANCED**)

---

### Scenario 3: Fully Paid Credit Invoice Return (Credit Balance vs Refund)

#### 1. Context
- Customer: "Gamma Logistics" (`CUST_GAMMA`).
- Invoice #INV-103: Grand Total **₹10,000.00**.
- Customer paid in full: `allocated_amount` = **₹10,000.00**.
- Outstanding before return: **₹0.00** (`is_settled = True`, status = `PAID`).
- Customer GL Balance before return: **₹0.00**.

#### 2. Return Event
- Customer returns goods worth **₹2,500.00** (Taxable ₹2,118.64 + GST ₹381.36).

---

#### Path 3A: Settled as Store Credit (Credit Note on Account)
- **General Ledger Journal Entry (`JV-RET-103A`):**
  | Account Code | Account Name | Debit (₹) | Credit (₹) | Narration |
  | :--- | :--- | :---: | :---: | :--- |
  | `SALES` | General Sales | 2,118.64 | 0.00 | Revenue Reversal |
  | `OUTPUT_IGST` | Output IGST | 381.36 | 0.00 | Tax Reversal |
  | `CUST_GAMMA` | Gamma Logistics | 0.00 | 2,500.00 | Credit Note Store Credit |
  | **TOTAL** | | **2,500.00** | **2,500.00** | *Balanced* |

- **Subledger & Reconciliation Status:**
  - Pre-Return Receivable: ₹0.00
  - Applied Return ($C_{applied}$): $\min(0.00, 2,500.00) = \mathbf{0.00}$
  - Unapplied Return ($C_{unapplied}$): $2,500.00 - 0.00 = \mathbf{2,500.00}$
  - Invoice Outstanding ($O_{inv}$): remains **₹0.00** (`is_settled = True`, `PAID`)
  - Customer GL Balance: ₹0.00 - Cr ₹2,500.00 = **-₹2,500.00 (Cr ₹2,500.00 Customer Credit Balance)**
  - Subledger Calculation:
    $$\text{Subledger Net} = O_{inv} (0.00) - \text{Advances } (0.00) - C_{unapplied} (2,500.00) = -\mathbf{2,500.00}$$
  - **AR Reconciliation Difference:** $-2,500.00 - (-2,500.00) = \mathbf{0.00}$ (**BALANCED**)

---

#### Path 3B: Settled as Immediate Bank Refund
- Customer requests payout to bank account rather than store credit.
- **General Ledger Journal Entry (`JV-RET-103B`):**
  | Account Code | Account Name | Debit (₹) | Credit (₹) | Narration |
  | :--- | :--- | :---: | :---: | :--- |
  | `SALES` | General Sales | 2,118.64 | 0.00 | Revenue Reversal |
  | `OUTPUT_IGST` | Output IGST | 381.36 | 0.00 | Tax Reversal |
  | `BANK` | HDFC Bank Account | 0.00 | 2,500.00 | Direct Bank Refund to Customer |
  | **TOTAL** | | **2,500.00** | **2,500.00** | *Balanced* |

- **Subledger & Reconciliation Status:**
  - Customer Account is **not touched** on GL.
  - Customer GL Balance remains: **₹0.00**.
  - Invoice Outstanding remains: **₹0.00**.
  - Unapplied Credit Note on Customer Account: **₹0.00**.
  - Subledger Net: **₹0.00**.
  - **AR Reconciliation Difference:** $0.00 - 0.00 = \mathbf{0.00}$ (**BALANCED**)

---

### Scenario 4: Cash Invoice with Cash Refund (Anonymous POS Customer)

#### 1. Context
- Retail walk-in counter sale: Invoice #INV-104.
- `is_cash_sale = True`, Customer: "Walk-in Cash Customer".
- Grand Total: **₹1,000.00** (Taxable ₹847.46 + CGST ₹76.27 + SGST ₹76.27).
- Original GL Entry: Dr `CASH` ₹1,000.00, Cr `SALES` ₹847.46, Cr `OUTPUT_CGST` ₹76.27, Cr `OUTPUT_SGST` ₹76.27.
- Accounts Receivable (Debtors): **₹0.00**.

#### 2. Return Event
- Customer returns item with receipt. Cashier accepts return and pays **₹1,000.00** cash from drawer.
- Settlement Mode: `CASH_REFUND`.

#### 3. General Ledger Journal Entry (`JV-RET-104`)
| Account Code | Account Name | Debit (₹) | Credit (₹) | Narration |
| :--- | :--- | :---: | :---: | :--- |
| `SALES` | General Sales | 847.46 | 0.00 | Cash Sale Return |
| `OUTPUT_CGST` | Output CGST | 76.27 | 0.00 | Tax Reversal |
| `OUTPUT_SGST` | Output SGST | 76.27 | 0.00 | Tax Reversal |
| `CASH` | Cash in Hand | 0.00 | 1,000.00 | Cash Refund from POS Drawer |
| **TOTAL** | | **1,000.00** | **1,000.00** | *Balanced* |

#### 4. Subledger & Reconciliation Status
- Debtors Ledger: Untouched.
- Cash-in-Hand GL Balance: Decreased by ₹1,000.00.
- Cash Book Statement reflects disbursement voucher.
- AR Reconciliation: Debtors GL = 0.00, Subledger = 0.00 (**BALANCED**).
- Invoice Status: Marked `RETURNED`.

---

### Scenario 5: Cash Invoice with Store Credit (Requires Identified Customer)

#### 1. Context
- Original sale was paid in cash: Invoice #INV-105 for **₹3,540.00** (Taxable ₹3,000.00 + GST ₹540.00).
- Customer returns goods worth **₹3,540.00**.
- Cashier does not disburse cash (store policy); customer is issued Store Credit.
- Customer provides phone and name: linked to Account `CUST_JOHN` (John Doe).

#### 2. General Ledger Journal Entry (`JV-RET-105`)
| Account Code | Account Name | Debit (₹) | Credit (₹) | Narration |
| :--- | :--- | :---: | :---: | :--- |
| `SALES` | General Sales | 3,000.00 | 0.00 | Cash Sale Return Revenue Reversal |
| `OUTPUT_CGST` | Output CGST | 270.00 | 0.00 | Tax Reversal |
| `OUTPUT_SGST` | Output SGST | 270.00 | 0.00 | Tax Reversal |
| `CUST_JOHN` | John Doe (Debtor) | 0.00 | 3,540.00 | Store Credit issued for Cash Return |
| **TOTAL** | | **3,540.00** | **3,540.00** | *Balanced* |

#### 3. Subledger & Reconciliation Status
- Original cash received remains in `CASH`.
- Customer Account `CUST_JOHN` GL Balance: **Cr ₹3,540.00 (-₹3,540.00)**.
- Subledger records Unapplied Credit Note: $C_{unapplied} = \mathbf{3,540.00}$.
- Subledger Net: $0.00 - 0.00 - 3,540.00 = -\mathbf{3,540.00}$.
- **AR Reconciliation Difference:** $-3,540.00 - (-3,540.00) = \mathbf{0.00}$ (**BALANCED**).

---

### Scenario 6: Return Exceeding Invoice Outstanding Receivable (Over-Return)

#### 1. Context
- Customer: "Delta Enterprises" (`CUST_DELTA`).
- Invoice #INV-106: Grand Total **₹15,000.00**.
- Customer paid **₹11,000.00** via Receipt (`allocated_amount` = ₹11,000.00).
- Remaining Invoice Outstanding before return: **₹4,000.00**.
- Customer GL Balance before return: **Dr ₹4,000.00**.

#### 2. Return Event
- Customer returns merchandise worth **₹9,000.00** (Taxable ₹7,627.12 + GST ₹1,372.88).
- Return Amount (₹9,000.00) exceeds remaining invoice outstanding (₹4,000.00) by **₹5,000.00**!
- Settlement Mode: `CREDIT_NOTE`.

#### 3. General Ledger Journal Entry (`JV-RET-106`)
| Account Code | Account Name | Debit (₹) | Credit (₹) | Narration |
| :--- | :--- | :---: | :---: | :--- |
| `SALES` | General Sales | 7,627.12 | 0.00 | Revenue Reversal |
| `OUTPUT_CGST` | Output CGST | 686.44 | 0.00 | Tax Reversal |
| `OUTPUT_SGST` | Output SGST | 686.44 | 0.00 | Tax Reversal |
| `CUST_DELTA` | Delta Enterprises (Debtor) | 0.00 | 9,000.00 | Credit Note exceeding outstanding |
| **TOTAL** | | **9,000.00** | **9,000.00** | *Balanced* |

#### 4. Subledger Bifurcation & Anti-Truncation Proof
- Pre-Return Receivable: ₹4,000.00
- **Applied Return ($C_{applied}$):**
  $$C_{applied} = \min(4,000.00, 9,000.00) = \mathbf{4,000.00}$$
- **Unapplied Return ($C_{unapplied}$):**
  $$C_{unapplied} = 9,000.00 - 4,000.00 = \mathbf{5,000.00}$$
- **New Invoice Outstanding ($O_{inv}$):**
  $$O_{inv} = \max(0.00, 15,000.00 - 11,000.00 - 4,000.00) = \mathbf{0.00}$$
- Invoice Payment Status: `SETTLED` (`is_settled = True`).
- **Customer Account Position:**
  - Invoices Outstanding: **₹0.00**
  - Unallocated Advances: **₹0.00**
  - Unapplied Credit Notes: **₹5,000.00**
  - Customer GL Balance: Dr ₹4,000.00 - Cr ₹9,000.00 = **-₹5,000.00 (Cr ₹5,000.00 Customer Credit)**
- **Subledger Net Position:**
  $$\text{Subledger Net} = \sum O_{inv} - \sum \text{Advances} - \sum C_{unapplied} = 0.00 - 0.00 - 5,000.00 = -\mathbf{5,000.00}$$
- **AR Reconciliation Difference:**
  $$\text{Difference} = \text{GL } (-5,000.00) - \text{Subledger } (-5,000.00) = \mathbf{0.00} \quad (\mathbf{BALANCED})$$

> [!TIP]
> **Comparison:** Had naive truncation `max(0.00, 15000 - 11000 - 9000) = 0.00` been used without tracking $C_{unapplied}$, Subledger Net would have been reported as `0.00`, producing an irreconcilable ₹5,000.00 difference against GL (-₹5,000.00). The bifurcation model guarantees 100% mathematical precision.

---

## 8. B2 Implementation Readiness, Preconditions & Architecture Gate

### 8.1 Implementation Scope for Stage B2
When implementation is authorized, Stage B2 will encompass:
1. **Migration 016:** Add `invoice_line_id` (`String(36)`, nullable=True, FK to `sales_invoice_items.id`) with index using SQLite `batch_alter_table`.
2. **Inventory Service Integration:** Refactor `TraditionalInventoryService.record_sales_return()` to accept `session: Optional[Session] = None` and support `is_restockable` flags.
3. **Accounting Service Integration:** Implement `TraditionalAccountingService.record_sales_return_journal()` supporting credit notes, cash refunds, and round-offs.
4. **Product Service Orchestration:** Enhance `TraditionalProductService.create_sales_return()` to execute return creation, line validation, stock restoration, and GL posting in a single atomic transaction with row locking.
5. **Payment & AR Reconciliation Integration:**
   - Update `get_customer_invoice_outstanding()` to compute $C_{applied}$ and $C_{unapplied}$.
   - Update `reconcile_customer_ar()`, `get_customer_outstanding()`, and `calculate_customer_credit_exposure()` to incorporate unapplied credit notes.

### 8.2 Architectural Verdict

```
╔══════════════════════════════════════════════════════════════════════════════╗
║                               FINAL VERDICT                                  ║
║                                                                              ║
║                     DESIGN READY FOR B2 IMPLEMENTATION                       ║
╚══════════════════════════════════════════════════════════════════════════════╝
```

All six architectural domains have been rigorously analyzed, verified against existing source code, and mathematically proven. No blocking architectural unknowns remain. Stage B2 implementation may proceed upon user authorization.
