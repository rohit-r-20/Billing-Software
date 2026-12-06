# Phase 2F.2C-5 Stage B2-A: Architectural Audit & Design Report
# Traditional Sales Return → Credit Note, Stock Inflow & Accounting Integration

---

### Executive Summary

| Attribute | Architectural Audit & Design Details |
| :--- | :--- |
| **Milestone** | Phase 2F.2C-5 Stage B2-A — Architectural Audit & Design |
| **Stage Focus** | Sales Return Integration with Stock Restoration, Credit Notes, General Ledger & Accounts Receivable |
| **Scope Type** | **AUDIT & DESIGN ONLY** (Strictly non-mutating; zero code changes, zero commits, zero production DB writes) |
| **Accepted Baseline** | Stage B1 & B1.1 (`B1.1 ACCEPTED WITH LIMITATIONS` — 400/400 full regression pass) |
| **Target Limitation** | **L-1 (F-2)**: Invoice-line attribution for multiple lines with identical `item_id` at differing rates |
| **Fast Billing DB Hash** | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (Verified Invariant) |
| **Traditional Billing DB Hash** | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (Verified Invariant) |
| **Production Alembic Revision** | `009_merge_config_and_payments` (Verified Invariant) |
| **Architectural Verdict** | **DESIGN READY WITH CONDITIONS** |

---

## 1. Stage B1 & B1.1 Accepted Context

Stage B1 and B1.1 established the core backend domain for Traditional Sales Returns and Invoice Reversals:
1. **Core Domain Services:** `get_sale_invoice_for_return()`, `create_sales_return()`, and `cancel_sale_invoice()` in `TraditionalProductService`.
2. **Cumulative Limit Enforcement:** Rejects partial and sequential returns exceeding total sold quantities.
3. **Lifecycle Whitelisting (F-3):** Explicit `COMMITTED_RETURN_STATUSES = ("POSTED",)` restricts active returns to committed vouchers only.
4. **Authoritative Cancellation Guard (F-1):** Restricts cancellation to `UNPAID` and `PENDING` invoices; unconditionally rejects `PAID` cash sales and paid credit sales.
5. **Voucher Numbering & Invariant Lock:** Leverages `VoucherSequence` and preserves production DB hash invariants and migration lock.

### Known Deferred Limitation L-1
In Stage B1/B1.1, return balances and rates are pooled at the `item_id` level. When an original invoice contains multiple distinct lines referencing the identical `item_id` at different prices, discounts, or tax rates, B1 binds rate context to the last matching line. Stage B2 design directly resolves this limitation before financial GL posting is executed.

---

## 2. Source Files Inspected & Architecture Trace

The following production and service source files were traced in detail:

| Source File | Subsystem / Responsibility | Key Functions & Components Traced |
| :--- | :--- | :--- |
| `db/traditional_models.py` | Data Models & Schemas | `SaleInvoice`, `SaleInvoiceItem`, `SaleReturn`, `SaleReturnItem`, `StockBalance`, `StockMovement`, `JournalEntry`, `JournalEntryLine`, `CustomerReceipt`, `ReceiptAllocation` |
| `traditional_migrations/versions/011_add_sales_invoice_items.py` | Line Item DDL (Rev 011) | `sales_invoice_items` relational child table schema, foreign keys, constraints |
| `traditional_migrations/versions/012_add_sales_and_purchase_returns.py` | Return DDL (Rev 012) | `sales_returns` and `sales_return_items` table structure, constraints, indexes |
| `services/traditional_product_service.py` | Sales & Returns Domain | `save_sale_invoice()`, `get_sale_invoice_for_return()`, `create_sales_return()`, `cancel_sale_invoice()` |
| `services/traditional_inventory_service.py` | Stock & Movement Ledger | `record_stock_outward()`, `record_sales_return()`, `_get_or_create_stock_balance()`, `StockMovement` |
| `services/traditional_accounting_service.py` | General Ledger & Journals | `record_sales_journal()`, `post_journal_entry()`, `ensure_standard_accounts()`, `validate_period_is_open()` |
| `services/traditional_payment_service.py` | AR & Payment Lifecycle | `get_customer_invoice_outstanding()`, `derive_invoice_payment_status()`, `synchronize_invoice_payment_status()`, `get_customer_outstanding()` |
| `services/traditional_customer_credit_service.py` | Credit Policy & Limits | `calculate_customer_credit_exposure()`, `evaluate_sale_credit_policy()` |
| `services/traditional_ar_ageing_service.py` | AR Ageing Analysis | `get_invoice_wise_ageing()`, `reconcile_ar_ageing_with_gl()` |
| `services/traditional_financial_reconciliation_service.py` | Financial Reconciliation | `reconcile_customer_ar()`, `get_financial_reconciliation_summary()` |

### Key Architectural Discovery: Authoritative Subledger Anchor
Inspection revealed that `payment_service.get_customer_invoice_outstanding()` serves as the **single authoritative calculation engine** for:
- Invoice payment status (`synchronize_invoice_payment_status`)
- Customer total outstanding (`get_customer_outstanding`)
- AR invoice ageing (`get_invoice_wise_ageing`)
- Accounts Receivable financial reconciliation (`reconcile_customer_ar`)
- Customer credit exposure and credit limit evaluation (`calculate_customer_credit_exposure`)
- Collections Management follow-up worklists (`TraditionalCollectionsService`)

Consequently, integrating Sales Returns into `get_customer_invoice_outstanding()` guarantees immediate, harmonious alignment across all downstream accounting, ageing, credit, and collections subsystems.

---

## 3. Invoice-Line Attribution Design (Resolving Limitation L-1)

### 3.1 Problem Formalization
Consider an invoice `INV-001` containing:
- **Line 1 (`line_id_1`):** `item_id="P1"`, Qty = 10, Rate = ₹500.00, Disc = 10% (Net ₹450.00), Tax = 18% (CGST 9% = ₹40.50, SGST 9% = ₹40.50), Line Total = ₹4,950.00.
- **Line 2 (`line_id_2`):** `item_id="P1"`, Qty = 5, Rate = ₹400.00, Disc = 0% (Net ₹400.00), Tax = 18% (CGST 9% = ₹36.00, SGST 9% = ₹36.00), Line Total = ₹2,360.00.

If a customer returns 3 units:
- Returning from Line 1 yields a Credit Note of ₹1,593.00 (Taxable ₹1,350.00 + GST ₹243.00).
- Returning from Line 2 yields a Credit Note of ₹1,416.00 (Taxable ₹1,200.00 + GST ₹216.00).
Without immutable line-level attribution:
1. Financial variance occurs (₹177.00 discrepancy on tax and refund).
2. Rate attribution defaults to the last matching row in the dictionary.
3. Available return balance tracking per line is impossible.

### 3.2 Solution: Immutable Line-Level Attribution via Candidate Migration 016
To achieve strict relational integrity:
1. **Schema Extension on `sales_return_items`:**
   Add `invoice_line_id` column to `sales_return_items`:
   - `invoice_line_id`: `String(36)`, ForeignKey to `sales_invoice_items.id` on delete `SET NULL`, nullable=True, indexed.
2. **Line-Level Tracking in `get_sale_invoice_for_return()`:**
   Instead of aggregating returned quantities solely by `item_id`:
   ```python
   returned_by_line: Dict[str, Decimal] = {}
   for ret in prior_returns:
       for r_item in (ret.items or []):
           if r_item.invoice_line_id:
               returned_by_line[r_item.invoice_line_id] = (
                   returned_by_line.get(r_item.invoice_line_id, Decimal("0.000"))
                   + Decimal(str(r_item.quantity or "0.000"))
               )
   ```
   Each line item in the return preparation payload computes:
   ```python
   sold_qty = Decimal(str(line.quantity or "0.000")).quantize(Decimal("0.001"))
   ret_qty = returned_by_line.get(line.id, Decimal("0.000")).quantize(Decimal("0.001"))
   avail_qty = max(Decimal("0.000"), sold_qty - ret_qty)
   ```
   Line 1 and Line 2 maintain completely independent available returnable balances.
3. **Disambiguation Protocol in `create_sales_return()`:**
   The `items` payload accepts either:
   - Explicit `line_id`: `{"line_id": "<sales_invoice_item_id>", "quantity": 3}`
   - Fallback `item_id`: `{"item_id": "<item_id>", "quantity": 3}`
   
   **Disambiguation Logic:**
   - If `line_id` is supplied: Directly bind to `SaleInvoiceItem.id == line_id`. Enforce available quantity on that specific line. Use that line's rate, discount, and tax.
   - If `line_id` is omitted and the `item_id` appears exactly once on the parent invoice: Auto-resolve to that unique line.
   - If `line_id` is omitted and the `item_id` appears multiple times with differing rates or terms: Reject immediately with `SalesReturnValidationError(f"Item '{item_name}' appears multiple times on invoice '{vch_no}'. Please specify 'line_id' to indicate which line is being returned.")`.

This design preserves full backward compatibility, provides 100% mathematical precision on tax and price reversals, and prevents cross-line contamination.

---

## 4. Credit Note Accounting Architecture

### 4.1 Integration Function: `record_sales_return_journal()`
In `services/traditional_accounting_service.py`, implement `record_sales_return_journal()` to post the double-entry Credit Note voucher.

```python
def record_sales_return_journal(
    self,
    company_id: str,
    branch_id: str,
    return_id: str,
    return_number: str,
    return_date: str,
    customer_account_id: Optional[str],
    sales_return_amount: Union[Decimal, float, int, str],  # Taxable Amount
    output_cgst: Union[Decimal, float, int, str] = Decimal("0.00"),
    output_sgst: Union[Decimal, float, int, str] = Decimal("0.00"),
    output_igst: Union[Decimal, float, int, str] = Decimal("0.00"),
    round_off: Union[Decimal, float, int, str] = Decimal("0.00"),
    is_cash_refund: bool = False,
    cash_or_bank_account_id: Optional[str] = None,
    narration: Optional[str] = None,
    user_id: Optional[str] = None,
    session: Optional[Session] = None
) -> Dict[str, Any]:
```

### 4.2 Standard Double-Entry Structure
1. **Debit Sales Revenue:** `SALES` (or configured `SALES_RETURN` contra-revenue account under `GRP_SALES`) for `taxable_amount`.
2. **Debit Output GST:**
   - `OUTPUT_CGST` for `cgst_amount` (reverses output tax liability).
   - `OUTPUT_SGST` for `sgst_amount` (reverses output tax liability).
   - `OUTPUT_IGST` for `igst_amount` (reverses output tax liability).
3. **Debit / Credit Round Off:** `ROUND_OFF` (Debited if round-off > 0; Credited if round-off < 0).
4. **Credit Settlement:**
   - **Credit Sale Return:** Credit Customer Account (`customer_account_id` / Debtors) for `grand_total`.
   - **Cash Sale Return (Cash Refund):** Credit `CASH` (or specified Bank Account) for `grand_total`.

**Balanced Invariant:**
$$\sum \text{Debits} = \text{Taxable} + \text{CGST} + \text{SGST} + \text{IGST} + \text{RoundOff}_{\text{Dr}} = \text{Grand Total} + \text{RoundOff}_{\text{Cr}} = \sum \text{Credits}$$

### 4.3 Detailed Analysis of the 8 Financial Scenarios

```mermaid
flowchart TD
    Start["Sales Return Created"] --> QType{"Sale Type?"}
    QType -->|Cash Sale| CashFlow["Credit CASH / BANK (Refund)"]
    QType -->|Credit Sale| CreditFlow{"Invoice Outstanding vs Return Amount"}
    
    CreditFlow -->|Return <= Outstanding| ClearInv["Credit Debtors (Reduces Invoice Outstanding)"]
    CreditFlow -->|Return > Outstanding| SplitInv["Credit Debtors: Clears Invoice to 0.00<br/>Excess creates Customer Credit Balance"]
    CreditFlow -->|Invoice Already Paid| AdvBal["Credit Debtors (Creates Customer Advance / Credit Balance)"]
```

#### Scenario 1: Return against an unpaid credit invoice
- **Context:** Invoice ₹5,000, Outstanding ₹5,000. Return ₹1,000.
- **GL Entry:** Dr Sales Return ₹847.46, Dr Output GST ₹152.54, Cr Customer (Debtors) ₹1,000.00.
- **Subledger:** Invoice Outstanding reduced to ₹4,000. Invoice status remains `UNPAID` (or `PARTIALLY PAID` if partially settled).
- **Reconciliation:** Balanced.

#### Scenario 2: Return against a partially paid invoice
- **Context:** Invoice ₹5,000, Paid ₹2,000, Outstanding ₹3,000. Return ₹1,000.
- **GL Entry:** Dr Sales Return ₹847.46, Dr Output GST ₹152.54, Cr Customer (Debtors) ₹1,000.00.
- **Subledger:** Invoice Outstanding reduced to ₹2,000. Invoice status remains `PARTIALLY PAID`. If return equals remaining ₹3,000, invoice status transitions to `PAID`.
- **Reconciliation:** Balanced.

#### Scenario 3: Return against a fully paid credit invoice
- **Context:** Invoice ₹5,000, Paid ₹5,000, Outstanding ₹0.00. Return ₹1,000.
- **GL Entry:** Dr Sales Return ₹847.46, Dr Output GST ₹152.54, Cr Customer (Debtors) ₹1,000.00.
- **Subledger:** Invoice Outstanding remains ₹0.00 (cannot go negative). Customer Account has a Net Credit balance of ₹1,000 (Customer Advance / Credit Memo).
- **Reconciliation:** `GL Balance (-₹1,000 Cr) - (Outstanding 0 - Advances ₹1,000) = 0.00`. Balanced.

#### Scenario 4: Return against a cash invoice
- **Context:** Direct cash sale ₹1,000 (payment_method="CASH", party="CASH"). Return ₹1,000.
- **GL Entry:** Dr Sales Return ₹847.46, Dr Output GST ₹152.54, Cr Cash in Hand (`CASH`) ₹1,000.00.
- **Subledger:** Customer Debtors account is untouched. Cash in till is decremented.
- **Reconciliation:** Balanced.

#### Scenario 5: Partial goods return
- **Context:** 10 units sold @ ₹100, 3 units returned.
- **Accounting:** Proportional taxable amount (₹300.00) and GST (₹54.00) debited; ₹354.00 credited to customer.
- **Subledger:** Available returnable quantity for that line reduced to 7. Outstanding reduced by ₹354.00.

#### Scenario 6: Multiple returns against the same invoice
- **Context:** Sequential returns.
- **Accounting:** Each return voucher generates an independent, balanced `JournalEntry` with unique `idempotency_key = f"SALES_RETURN_JOURNAL:{return_id}"`.
- **Subledger:** Cumulative return amounts subtract from invoice outstanding. Cumulative quantities subtract from invoice line balances.

#### Scenario 7: Return amount exceeding invoice outstanding
- **Context:** Invoice ₹5,000, Customer previously paid ₹4,200. Outstanding = ₹800. Return = ₹1,500.
- **Accounting Entry:** Dr Sales Return ₹1,271.19, Dr Output GST ₹228.81, Cr Customer (Debtors) ₹1,500.00.
- **Subledger Effect:**
  - Invoice outstanding is reduced by ₹800 down to ₹0.00. Invoice status becomes `PAID`.
  - The excess ₹700.00 acts as a Customer Credit Balance / Advance on account, available for future invoice allocation.

#### Scenario 8: Return resulting in a customer credit balance
- **Context:** Customer account has ₹0.00 prior balance; return creates Net Credit balance of ₹1,000.
- **Accounting:** Ledger reflects ₹1,000 Cr balance (Liability: Customer Advance / Credit Note).
- **AR Controls & Ageing:** `calculate_customer_credit_exposure()` treats unallocated credit as an offset to gross exposure. `reconcile_customer_ar()` reconciles Net GL vs. (Outstanding - Unallocated Credit) = 0.00.

---

## 5. Accounts Receivable (AR) Integration Design

### 5.1 Subledger Deduction in `get_customer_invoice_outstanding()`
Update `services/traditional_payment_service.py` to subtract committed sales return amounts:
```python
return_total_query = select(func.coalesce(func.sum(SaleReturn.grand_total), 0)).where(
    and_(
        SaleReturn.company_id == company_id,
        SaleReturn.original_invoice_id == invoice_id,
        SaleReturn.status.in_(COMMITTED_RETURN_STATUSES),
    )
)
if norm_as_of:
    return_total_query = return_total_query.where(SaleReturn.return_date <= norm_as_of)
total_returned = Decimal(str(sess.scalar(return_total_query) or "0.00"))

outstanding = max(Decimal("0.00"), grand_total - total_allocated - total_discount - total_returned)
```

### 5.2 Payment Status Derivation
In `derive_invoice_payment_status()`:
```python
total_credits = total_allocated + total_discount + total_returned
if grand_total > Decimal("0.00") and total_credits >= grand_total:
    return "PAID"
elif outstanding <= Decimal("0.00"):
    return "PAID"
elif total_credits > Decimal("0.00") and outstanding > Decimal("0.00"):
    return "PARTIALLY PAID"
else:
    return "UNPAID"
```

### 5.3 Customer Credit Balance & Receipt Allocation Interaction
- Credit notes issued against paid invoices create a credit balance on the customer account.
- In `services/traditional_payment_service.py`, this credit balance is eligible for cross-allocation against other open unpaid invoices.
- **Double-Counting Guard:** Credit Notes must NOT be treated as `CustomerReceipt` rows. They are tracked as `SaleReturn` documents. Invoice outstanding is reduced either by linked return (`original_invoice_id`) or through explicit credit note allocation.

---

## 6. Inventory Integration Design

### 6.1 Stock Inflow via `TraditionalInventoryService`
In `services/traditional_inventory_service.py`, update `record_sales_return()`:
1. **Transaction Session Injection:** Add `session: Optional[Session] = None` to `record_sales_return()` so it executes within the caller's unit of work.
2. **Inward Stock Movement:**
   - Increments branch `StockBalance.current_qty_scaled += scaled_delta`.
   - Inserts `StockMovement`:
     - `movement_type = "SALES_RETURN"`
     - `qty_scaled = +scaled_delta`
     - `unit_cost = item.cogs_amount` (preserves historical cost)
     - `reference_type = "SALES_RETURN"`
     - `reference_id = return_id`
     - `idempotency_key = f"STOCK_RETURN:{return_id}:{item_id}:{line_sn}"`
3. **Inventory Configuration Policy:**
   - Honors `InventoryConfiguration.enable_inventory_tracking`.
   - Bypasses non-stock and service items (`is_service`, `is_non_stock`).
4. **Damaged / Unsellable Goods Policy:**
   - Add optional `is_damaged: bool = False` or `restockable: bool = True` per return line.
   - If marked non-restockable, stock movement is recorded with `movement_type = "SALES_RETURN_DAMAGED"` and does not increment salable stock balance.

---

## 7. Transaction, Concurrency & Lifecycle Architecture

### 7.1 Multi-Service Atomic Unit-of-Work
All financial, inventory, and document mutations execute inside a single database transaction in `create_sales_return()`:

```mermaid
sequenceDiagram
    autonumber
    actor Operator
    participant PS as TraditionalProductService
    participant DB as Database Session
    participant IS as TraditionalInventoryService
    participant AS as TraditionalAccountingService
    participant TS as TraditionalPaymentService

    Operator->>PS: create_sales_return(payload)
    PS->>DB: BEGIN Transaction (session_scope)
    PS->>DB: Lock SaleInvoice (with_for_update)
    PS->>DB: Validate line attribution & cumulative limits
    PS->>DB: Insert SaleReturn & SaleReturnItems (status='POSTED')
    PS->>IS: record_sales_return(session=session)
    IS->>DB: Increment StockBalance & Append StockMovement
    PS->>AS: record_sales_return_journal(session=session)
    AS->>DB: Validate Period & Insert JournalEntry/Lines
    PS->>DB: Update SaleReturn.journal_id
    PS->>TS: synchronize_invoice_payment_status(session=session)
    TS->>DB: Update SaleInvoice.status (PAID/PARTIALLY PAID)
    PS->>DB: Insert AuditLog (SALES_RETURN_POSTED)
    PS->>DB: COMMIT Transaction
    PS-->>Operator: Return Sales Return Dict with Journal ID
```

If any step fails (e.g. accounting period closed, invalid account, DB error), SQLAlchemy triggers `session.rollback()`. No partial state can persist.

### 7.2 Sales Return Lifecycle States
- **`POSTED` (Committed):** The return voucher is active. Stock is restored, Credit Note GL journal is posted, AR balance is reduced. Part of `COMMITTED_RETURN_STATUSES`.
- **`CANCELLED` (Voided):** Created but cancelled prior to posting (if draft workflow enabled) or voided.
- **`REVERSED` (Reversed):** A previously posted return is reversed via an explicit reversal voucher. Reverses stock inward (+qty negated), posts reversal GL journal, and restores invoice outstanding balance.

---

## 8. Migration Assessment: Candidate Migration 016

### 8.1 Schema Modification Specification
To implement immutable invoice-line attribution (resolving Limitation L-1), create **Migration 016**:
- **File Name:** `traditional_migrations/versions/016_add_invoice_line_id_to_sales_returns.py`
- **Revises:** `015_add_collections_management`
- **Target Table:** `sales_return_items`
- **Added Column:** `invoice_line_id`: `sa.String(length=36)`, nullable=True
- **Foreign Key:** `ForeignKeyConstraint(['invoice_line_id'], ['sales_invoice_items.id'], ondelete='SET NULL')`
- **Index:** `ix_sales_return_items_invoice_line_id`

### 8.2 SQLite Batch Mode Implementation
```python
def upgrade() -> None:
    with op.batch_alter_table('sales_return_items') as batch_op:
        batch_op.add_column(sa.Column('invoice_line_id', sa.String(length=36), nullable=True))
        batch_op.create_foreign_key(
            'fk_sri_invoice_line_id',
            'sales_invoice_items',
            ['invoice_line_id'],
            ['id'],
            ondelete='SET NULL'
        )
        batch_op.create_index('ix_sales_return_items_invoice_line_id', ['invoice_line_id'], unique=False)

def downgrade() -> None:
    with op.batch_alter_table('sales_return_items') as batch_op:
        batch_op.drop_index('ix_sales_return_items_invoice_line_id')
        batch_op.drop_constraint('fk_sri_invoice_line_id', type_='foreignkey')
        batch_op.drop_column('invoice_line_id')
```

### 8.3 Data Backfill Strategy
Existing records in `sales_return_items` (if any) have `invoice_line_id = NULL`. In SQLite/Postgres, `nullable=True` ensures zero data disruption. A backfill script can optionally match existing single-item invoice lines.

---

## 9. Comprehensive Testing Strategy (Stage B2 Matrix)

| Test Group | Test Case Name | Objective / Validation Boundary |
| :--- | :--- | :--- |
| **Line Attribution (L-1)** | `test_return_duplicate_item_lines_different_rates` | Invoice has two lines of same SKU @ ₹500 and ₹400. Returning Line 1 uses ₹500; Line 2 uses ₹400. |
| **Line Attribution (L-1)** | `test_return_line_specific_cumulative_limit` | Line 1 has 5 sold; Line 2 has 10 sold. Returning 6 from Line 1 is rejected; returning 6 from Line 2 succeeds. |
| **Line Attribution (L-1)** | `test_return_missing_line_id_multi_item_rejected` | When same SKU appears multiple times, omitting `line_id` raises `SalesReturnValidationError`. |
| **Accounting Integration** | `test_sales_return_journal_unpaid_credit_invoice` | Validates Dr Sales, Dr CGST/SGST, Cr Debtors. Net GL balance decrements. |
| **Accounting Integration** | `test_sales_return_journal_interstate_igst` | Validates Dr Output IGST for inter-state sales return. |
| **Accounting Integration** | `test_sales_return_journal_cash_sale_refund` | Validates Dr Sales, Dr CGST/SGST, Cr Cash in Hand (`CASH`). Debtors untouched. |
| **Accounting Integration** | `test_sales_return_journal_round_off_handling` | Validates exact half-up rounding and debit/credit placement of round-off. |
| **Accounting Integration** | `test_sales_return_closed_period_rejection` | Rejects return creation when return date falls in a closed accounting period (`ClosedPeriodError`). |
| **AR & Subledger** | `test_ar_invoice_outstanding_reduction` | Verifies `get_customer_invoice_outstanding()` subtracts committed returns. |
| **AR & Subledger** | `test_invoice_status_transition_to_paid_on_full_return` | Unpaid invoice transitions to `PAID` when returned quantity equals sold quantity. |
| **AR & Subledger** | `test_return_exceeding_outstanding_creates_customer_credit` | When return > outstanding, invoice outstanding = 0.00; customer GL reflects credit balance. |
| **AR Reconciliation** | `test_customer_ar_reconciliation_balanced_post_return` | Verifies `reconcile_customer_ar()` reports `Status = BALANCED` after return. |
| **Inventory Inflow** | `test_sales_return_stock_balance_increment` | Verifies branch `StockBalance.current_qty_scaled` increments by returned quantity. |
| **Inventory Inflow** | `test_sales_return_stock_movement_ledger_entry` | Verifies `StockMovement` created with `movement_type="SALES_RETURN"`, `qty_scaled > 0`. |
| **Inventory Inflow** | `test_non_stock_and_service_items_bypass_stock` | Verifies service items do not create stock movements. |
| **Atomicity & Rollback** | `test_gl_failure_rolls_back_return_and_stock` | Simulates GL failure (e.g. invalid account); asserts zero return records and zero stock changes. |
| **Concurrency** | `test_concurrent_return_submissions_line_limits` | Concurrent threads returning against same line respect line cumulative limit without over-return. |
| **Regression** | `test_collections_subsystem_unaffected` | 138 Collections tests pass without regression. |
| **Regression** | `test_production_database_hashes_and_revision_lock` | Fast Billing hash, Traditional hash, and Alembic version 009 remain untouched. |

---

## 10. Risks & Unresolved Business Decisions

| Risk / Decision Item | Severity | Architectural Recommendation | Business Input Required |
| :--- | :--- | :--- | :--- |
| **R-1: Cash Sale Return Refund Default** | Medium | Cash sale returns should credit `CASH` (Cash in Hand) by default, or credit a Customer Account if explicitly requested. | Confirm whether cash customers can receive store credit vs. immediate cash refund. |
| **R-2: Damaged Goods Godown Routing** | Low | Currently stock returns to branch inventory. If goods are damaged, routing to a damaged godown requires godown support. | Confirm whether B2 should restock salable inventory only or support damaged goods flags. |
| **R-3: Dedicated Sales Return Account** | Low | By default, returns debit `SALES`. If `SALES_RETURN` account exists, debit `SALES_RETURN`. | Confirm whether standard COA should include a dedicated `SALES_RETURN` ledger account. |

---

## 11. Implementation Sequence & Milestone Gates (Stage B2)

Stage B2 should be executed in four staged, testable sub-milestones:

1. **Stage B2.1: Schema & Data Model (Migration 016):**
   - Implement `traditional_migrations/versions/016_add_invoice_line_id_to_sales_returns.py`.
   - Update `SaleReturnItem` model in `db/traditional_models.py`.
   - Validate upgrade, downgrade, and re-upgrade on disposable test DBs.
2. **Stage B2.2: Line Attribution & Inventory Integration:**
   - Update `TraditionalInventoryService.record_sales_return()` to accept `session`.
   - Update `TraditionalProductService.create_sales_return()` and `get_sale_invoice_for_return()` to enforce line-level attribution (`line_id`).
   - Wire stock restoration within the unit of work.
3. **Stage B2.3: Credit Note Accounting & AR Integration:**
   - Implement `TraditionalAccountingService.record_sales_return_journal()`.
   - Update `TraditionalPaymentService.get_customer_invoice_outstanding()` to subtract committed returns.
   - Synchronize invoice status and link `SaleReturn.journal_id`.
4. **Stage B2.4: Regression, Invariants & Verification Gate:**
   - Execute dedicated B2 test suite, Collections regression suite (138 tests), and full regression suite (400+ tests).
   - Verify production DB hashes and Alembic revision 009 lock.

---

## 12. Explicit Scope & Integrity Verification

- **Code Modifications:** Zero application code modified during Stage B2-A.
- **Test Modifications:** Zero test files modified.
- **Migrations:** Zero migrations created or executed.
- **Production Databases:**
  - `data/anti_matrix_billing.db`: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (Preserved)
  - `data/traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (Preserved)
  - `traditional_alembic_version`: `009_merge_config_and_payments` (Preserved)
- **Git State:** Preserved; zero commits, zero resets, zero reverts.

---

## 13. Final Architectural Verdict

```
DESIGN READY WITH CONDITIONS
```

### Conditions for Stage B2 Implementation Authorization:
1. **Condition 1:** Migration 016 must be implemented to add `invoice_line_id` to `sales_return_items` to resolve Limitation L-1 before financial posting.
2. **Condition 2:** `TraditionalInventoryService.record_sales_return()` must be refactored to accept `session: Optional[Session] = None` to guarantee transactional atomicity with GL posting.
3. **Condition 3:** `TraditionalPaymentService.get_customer_invoice_outstanding()` must incorporate committed returns to maintain subledger/GL reconciliation balance.
4. **Condition 4:** Cash sale returns must default to `CASH` settlement unless a customer account is explicitly provided.
5. **Condition 5:** All implementation must proceed through staged sub-milestones B2.1 through B2.4 with independent audit gates.

---
*Report certified by Architectural Audit Agent.*
