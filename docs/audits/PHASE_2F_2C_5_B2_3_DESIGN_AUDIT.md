# Phase 2F.2C-5 — Stage B2.3 Gate A: Architectural Source Audit & Design
## Inventory Restoration & Valuation Integration

**Project:** Anti-Matrix Billing V2  
**Phase:** 2F.2C-5 — Sales Returns, Credit Notes & Invoice Reversals  
**Stage:** B2.3 — Inventory Restoration & Valuation Integration (Gate A)  
**Predecessor:** Stage B2.2 — Credit Note AR & General Ledger Integration (ACCEPTED)  
**Status:** DESIGN READY FOR IMPLEMENTATION  
**Date:** November 30, 2026  

---

## 1. Executive Summary

Stage B2.3 completes the inventory lifecycle associated with traditional sales returns.

While Stage B1 established core domain validations and cumulative return tracking, Stage B2.1 established line attribution (`invoice_line_id`), and Stage B2.2 integrated double-entry General Ledger credit notes and dynamic Accounts Receivable, inventory stock restoration was explicitly deferred (`if restock_inventory: pass`).

This Gate A architectural source audit deeply inspected the actual inventory, costing, stock movement, and database architecture of Anti-Matrix Billing V2.

### Critical Source Discoveries
1. **Periodic / Hybrid Inventory Accounting Model:**  
   Anti-Matrix Traditional Billing operates a periodic inventory accounting model. Sales invoices do NOT post perpetual Cost of Goods Sold (COGS) GL journal entries; instead, sales post Revenue + GST + Accounts Receivable entries in the General Ledger, while simultaneously deducting physical stock in an operational inventory subledger (`stock_balances` and `stock_movements`). Purchases are debited to `PURCHASE` expense. The standard chart of accounts does not contain a `COGS` account. Therefore, sales return inventory restoration is an **operational stock movement integration** that increments branch `StockBalance` and records immutable `StockMovement` entries with historical unit cost. It must **not** post a duplicate perpetual COGS GL entry.
2. **Historical Cost Attribution Source of Truth:**  
   When a sales invoice is created, the outward stock movement (`StockMovement.movement_type = "SALE"`) records `unit_cost = item.cogs_amount` for that invoice line (`reference_type = "SALES_INVOICE"`, `reference_id = invoice_id`). Because Stage B2.1 established exact `SaleReturnItem.invoice_line_id` foreign key attribution, the return engine can query the exact historical unit cost from the original outward stock movement, falling back to `Item.cogs_amount`. This guarantees that returned inventory is valued at the exact historical cost basis of the original sale without current-cost revaluation distortion.
3. **Session Parameter Requirement in `record_sales_return`:**  
   While `record_stock_inward` and `record_stock_outward` in `TraditionalInventoryService` accept `session: Optional[Session] = None` and execute within the caller's transaction, the existing `record_sales_return` method hardcodes `with self.db.session_scope() as session:`. In Gate B, `record_sales_return` will be adapted to accept an optional external session, enabling atomic coordination with return persistence, GL credit note posting, and AR status synchronization.
4. **Zero Migration Required:**  
   The existing database tables (`stock_balances`, `stock_movements`, `sales_returns`, `sales_return_items`) already contain all necessary columns, constraints, foreign keys, and indexes to support stock restoration, quantity scaling, and idempotency. No schema migration is required.

---

## 2. Source Files & Line Ranges Inspected

The following source files were forensically inspected:

1. `services/traditional_product_service.py`:
   - Outward stock deduction on sales: Lines 1450–1524
   - Sales GL journal posting: Lines 1525–1562
   - Return creation and deferred restock hook: Lines 1951–2357
2. `services/traditional_inventory_service.py`:
   - Quantity scaling helpers (`qty_to_scaled`, `scaled_to_qty`): Lines 79–90
   - `_get_or_create_stock_balance` (pessimistic lock): Lines 143–177
   - `record_stock_inward`: Lines 302–402
   - `record_stock_outward`: Lines 403–515
   - Existing `record_sales_return`: Lines 874–956
   - `calculate_stock_breakdown` & ledger audit: Lines 1105–1245
3. `services/traditional_accounting_service.py`:
   - Standard core chart of accounts (`ensure_standard_accounts`): Lines 230–280
   - Sales journal posting (`record_sales_journal`): Lines 2885–2965
   - Return journal posting (`record_sales_return_journal`): Lines 2966–3095
   - Purchase journal posting (`record_purchase_journal`): Lines 3096–3160
4. `db/traditional_models.py`:
   - `Item`: Lines 260–290
   - `StockBalance`: Lines 322–337
   - `SaleReturn` & `SaleReturnItem`: Lines 478–536
   - `StockMovement`: Lines 710–739
   - `InventoryConfiguration`: Lines 1273–1330
5. `services/traditional_dashboard_service.py`:
   - Stock valuation calculation: Lines 80–90
6. `tests/traditional/test_phase_2f2c2_sales_stock_integration.py`:
   - Baseline sales stock integration testing patterns: Lines 1–120

---

## 3. Actual Inventory & Costing Architecture

### 3.1. Inventory Representation & Scaling Invariant
- **Model:** `StockBalance` tracks quantity per `(company_id, branch_id, item_id)`.
- **Scaling:** Inventory quantities are stored as **scaled integers** (`BigInteger`) scaled by 1,000 (`qty_scaled = int(round(Decimal(qty) * 1000))`).
- **Precision:** Supports up to 3 decimal places (e.g., kilograms, meters, litres, or piece fractions) with zero floating-point drift.
- **Constraints:** `chk_stock_balances_qty_non_neg` (`current_qty_scaled >= 0`) enforces non-negative stock at the database level when negative stock is disallowed.

### 3.2. Stock Movement Ledger
- **Model:** `StockMovement` is an append-only, immutable inventory ledger.
- **Movement Direction:** Positive `qty_scaled` represents inward movement; negative `qty_scaled` represents outward movement.
- **Movement Types:** Standard types include `SALE`, `PURCHASE`, `OPENING`, `ADJUSTMENT`, `TRANSFER_IN`, `TRANSFER_OUT`, and `SALES_RETURN`.
- **Idempotency:** Composite unique constraint `uq_stock_movements_company_idempotency` (`company_id`, `idempotency_key`) prevents duplicate movements at the database level.

```mermaid
flowchart TD
    SR["Sales Return<br>(Credit Note)"] --> VAL["Historical Cost Valuation<br>(Original Outward Stock Movement)"]
    VAL --> COND{"Condition<br>Check"}
    COND -- "SALEABLE" --> RESTOCK["record_sales_return()<br>(StockBalance +scaled_delta)"]
    RESTOCK --> MVT["StockMovement<br>(SALES_RETURN, +scaled_qty, unit_cost)"]
    COND -- "DAMAGED" --> LOG["Audit / Damaged Log<br>(Sellable Stock Not Incremented)"]
    MVT --> AR_GL["Atomic Unified Transaction<br>(GL Credit Note + AR Sync + Return Header)"]
```

---

## 4. Historical Cost Valuation & COGS Architecture

### 4.1. Accounting Model Identification
The audit verified the following architectural facts regarding inventory accounting:
1. **Periodic Accounting:** In Traditional Billing, sales do not post perpetual COGS journal entries. Purchases are debited to expense (`PURCHASE`), and sales are credited to income (`SALES`).
2. **No Standard COGS Account:** The standard core chart of accounts generated by `ensure_standard_accounts` does not contain a `COGS` account.
3. **Closing Stock Valuation:** Closing stock valuation is derived periodically from `StockBalance` quantities multiplied by item unit costs (as shown in `traditional_dashboard_service.py`).
4. **GL Treatment on Return:** Stage B2.2 already implemented the complete and balanced General Ledger reversal for the sale:
   - Debit: `SALES` (Revenue Reversal)
   - Debit: `OUTPUT_GST` (Tax Liability Reversal)
   - Debit/Credit: `ROUND_OFF` (Rounding Differential)
   - Credit: Customer Accounts Receivable
   **Posting an additional GL entry for COGS/Inventory on sales return would cause double-counting and corrupt the P&L.**
5. **Conclusion:** Stock restoration is an **operational inventory movement**. It updates physical branch balances and writes to the stock ledger with historical unit cost. No additional GL journal entry is required or permitted.

### 4.2. Historical Cost Source of Truth
To prevent inventory valuation distortion, the return unit cost must reflect the cost basis of the original sale, not current market prices or replacement costs.

**Hierarchy of Valuation Sources:**
1. **Primary Source:** The original outward `StockMovement` for the referenced invoice line:
   ```python
   select(StockMovement.unit_cost).where(
       StockMovement.company_id == company_id,
       StockMovement.reference_type == "SALES_INVOICE",
       StockMovement.reference_id == inv.id,
       StockMovement.item_id == line.item_id,
   )
   ```
   This gives the exact `unit_cost` recorded when the item was sold.
2. **Fallback Source:** `Item.cogs_amount` on the `Item` master record (used if the invoice was created before stock tracking was activated or if legacy movements are absent).
3. **Tax Exclusion:** The unit cost recorded on the `StockMovement` is strictly the net inventory cost; GST amounts are completely excluded.

---

## 5. Returned Goods Classification

### 5.1. Classification Model
To ensure business flexibility without introducing unnecessary warehouse management overhead, the engine will support line-level stock condition classification:

| Stock Condition | Meaning | Inventory Action | Stock Ledger Movement |
| :--- | :--- | :--- | :--- |
| **`SALEABLE`** (Default) | Goods returned in sound, resalable condition. | Increment `StockBalance` (+scaled_delta). | Record `StockMovement(movement_type="SALES_RETURN", qty_scaled=+scaled_delta, unit_cost=cost)`. |
| **`DAMAGED`** | Goods returned defective, broken, or expired. | **Do NOT** increment `StockBalance`. | Record operational audit log and optional zero-balance movement note. Prevents defective goods from being resold. |
| **`NON_RESTOCKABLE`** | Custom, scrap, or hazardous items. | **Do NOT** increment `StockBalance`. | Handled as financial credit note only. |

### 5.2. Document-Level Toggle (`restock_inventory`)
In `TraditionalProductService.create_sales_return`:
- Parameter: `restock_inventory: Optional[bool] = None`.
- If `restock_inventory is False`: bypasses all inventory restoration (financial-only credit note, e.g., price discount or service return).
- If `restock_inventory is True` or `None`:
  - Resolved via `InventoryConfiguration.enable_inventory_tracking` for the `(company_id, branch_id)`.
  - Lines with `stock_condition == "SALEABLE"` restore stock.
  - Lines with `stock_condition in ("DAMAGED", "NON_RESTOCKABLE")` do not increment sellable stock.

---

## 6. Stock Restoration & Movement Design

### 6.1. Service Modification: `TraditionalInventoryService.record_sales_return`
Update `record_sales_return` to support external session injection:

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
    user_id: Optional[str] = None,
    session: Optional[Session] = None, # <--- Added for atomic execution
) -> Dict[str, Any]:
```
Inside the method:
- Implements the standard `def _execute(sess: Session):` pattern.
- If `session is not None`: executes in caller's session without independent commit.
- If `session is None`: uses `with self.db.session_scope() as sess:`.

### 6.2. Balance Update Logic
- Fetches `StockBalance` via `_get_or_create_stock_balance(sess, company_id, branch_id, item_id)` (with pessimistic row lock `with_for_update()`).
- Increments `current_qty_scaled += scaled_delta`.
- Updates `updated_at = utc_now()`.

### 6.3. Ledger Movement Insertion
- Inserts `StockMovement`:
  - `movement_type`: `"SALES_RETURN"`
  - `qty_scaled`: `+scaled_delta` (positive integer)
  - `unit_cost`: `dec_cost` (historical unit cost)
  - `reference_type`: `"SALES_RETURN"`
  - `reference_id`: `return_id`
  - `idempotency_key`: `f"STOCK_RET:{return_id}:{item_id}:{line_sn}"`
  - `notes`: `f"Sales return {return_number} for item {item_name}"`
  - `user_id`: `user_id`

---

## 7. Atomic Transaction & Concurrency Design

### 7.1. Unified Atomic Transaction Boundary
All operations during sales return creation participate in a single database transaction session:

```mermaid
sequenceDiagram
    participant Caller
    participant ProductSvc as TraditionalProductService
    participant InventorySvc as TraditionalInventoryService
    participant AccountingSvc as TraditionalAccountingService
    participant PaymentSvc as TraditionalPaymentService
    participant DB as Database Session

    Caller->>ProductSvc: create_sales_return(..., session=None)
    ProductSvc->>DB: session_scope() starts
    ProductSvc->>DB: Lock & Validate SaleInvoice (with_for_update)
    ProductSvc->>DB: Insert SaleReturn
    ProductSvc->>DB: Insert SaleReturnItem lines
    ProductSvc->>AccountingSvc: record_sales_return_journal(..., session=sess)
    AccountingSvc->>DB: Insert JournalEntry & Lines
    ProductSvc->>InventorySvc: record_sales_return(..., session=sess)
    InventorySvc->>DB: Lock StockBalance (with_for_update)
    InventorySvc->>DB: Increment current_qty_scaled
    InventorySvc->>DB: Insert StockMovement
    ProductSvc->>PaymentSvc: synchronize_invoice_payment_status(..., session=sess)
    PaymentSvc->>DB: Update SaleInvoice.status
    ProductSvc->>DB: Insert AuditLog
    ProductSvc->>DB: session.commit()
    DB-->>Caller: Sales Return Dict (atomic success)
```

If ANY step fails (e.g., negative stock constraint violation, invalid account, closed accounting period, or database lock timeout), `session_scope()` catches the exception and executes `session.rollback()`. No partial state (no orphaned return records, no unbacked stock movements, and no dangling journals) can ever persist.

### 7.2. Concurrency Controls
1. **Invoice & Return Locking:** Original invoice and prior returns are queried with `.with_for_update()`.
2. **Stock Balance Locking:** `_get_or_create_stock_balance` locks the target `StockBalance` row with `.with_for_update()`.
3. **Database Constraints:**
   - `uq_stock_movements_company_idempotency` guarantees stock movements cannot be duplicated.
   - `uq_sales_returns_comp_fy_vch` guarantees voucher numbers cannot collide.
   - `uq_journal_entries_idempotency` guarantees credit note journals cannot be duplicated.

---

## 8. Multi-Tenant & Security Controls

1. **Company Isolation:** `company_id` is validated on original invoice, customer account, items, stock balances, and stock movements.
2. **Branch Attribution:** Stock is restored strictly to `inv.branch_id` (or explicitly authorized return branch). Cross-branch restoration is strictly prohibited unless inter-branch transfer is configured.
3. **Product Ownership:** `item_id` must belong to `company_id`.

---

## 9. Migration Assessment

- **Database Models Inspected:** `StockBalance`, `StockMovement`, `SaleReturn`, `SaleReturnItem`, `InventoryConfiguration`.
- **Existing Schema Analysis:**
  - `stock_movements` table already has all required columns (`movement_type`, `qty_scaled`, `unit_cost`, `reference_type`, `reference_id`, `idempotency_key`, `notes`).
  - `stock_balances` table already has `current_qty_scaled`.
  - `sales_return_items` table already has `invoice_line_id` (Migration 016).
- **Migration Verdict:** **NO MIGRATION REQUIRED.** Introducing a new migration would add unneeded complexity without schema benefit.

---

## 10. Comprehensive Test Matrix for B2.3 (Gate B)

The following tests will be implemented in dedicated suite `tests/traditional/test_phase_2f2c5_sales_returns_b2_3_inventory.py`:

| Test Category | Test Scenario | Expected Outcome |
| :--- | :--- | :--- |
| **Quantity Restoration** | Full return of sold items. | `StockBalance` increments by exact sold quantity; `StockMovement` created with `+scaled_qty`. |
| **Quantity Restoration** | Partial return of sold items. | `StockBalance` increments by partial return quantity; remaining eligible return qty decreases. |
| **Quantity Restoration** | Sequential partial returns. | Multiple returns cumulatively increment `StockBalance` up to original sold quantity. |
| **Historical Valuation** | Valuation from outward movement. | `StockMovement.unit_cost` matches original outward stock movement `unit_cost` exactly. |
| **Historical Valuation** | Valuation fallback to Item master. | When outward movement is absent, `unit_cost` falls back to `Item.cogs_amount`. |
| **Historical Valuation** | GST exclusion in valuation. | Return line tax amounts are excluded from inventory unit cost. |
| **Stock Condition** | Return with `stock_condition="SALEABLE"`. | Stock balance is restored and available for resale. |
| **Stock Condition** | Return with `stock_condition="DAMAGED"`. | Stock balance is NOT incremented; defective goods segregated. |
| **Stock Condition** | Document `restock_inventory=False`. | Financial credit note created; 0 stock movements and 0 stock balance changes. |
| **Non-Stock Items** | Return containing service/non-stock lines. | Non-stock lines bypass stock restoration; stockable lines restore correctly. |
| **Multi-Line Attribution** | Invoice with duplicate SKUs at different rates. | Line-specific return restores exact attributed quantity and unit cost. |
| **Atomicity & Rollback** | Simulated stock restoration failure. | Return header, return items, and GL credit note roll back 100%. |
| **Atomicity & Rollback** | Simulated GL journal failure after stock. | Stock movements and balance increments roll back 100%. |
| **Idempotency** | Duplicate stock restoration request. | Unique constraint / key prevents duplicate movements or balance double-counting. |
| **Concurrency** | Competing concurrent returns on same invoice. | Row locks serialize requests; cumulative limits enforced without over-return. |
| **Tenant & Branch** | Multi-company & multi-branch isolation. | Company A return cannot restore Company B stock; Branch A return restores Branch A stock. |
| **Audit Reconciliation** | Ledger breakdown reconciliation. | `calculate_stock_breakdown` and `reconcile_balance_with_ledger` pass with `is_reconciled=True`. |
| **Safety Preservation** | Production database and Git invariants. | Production hashes and Alembic revision `009_merge_config_and_payments` unchanged. |

---

## 11. Risk Register & Mitigations

| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| **Duplicate Stock Restoration** | Overstated inventory | Enforce `idempotency_key = f"STOCK_RET:{sr.id}:{item_id}:{sn}"` on `StockMovement`. |
| **Unbalanced GL Posting (COGS)** | Corrupted financial statements | Adhere to existing periodic inventory accounting. Do not post redundant perpetual COGS journals. |
| **Valuation Distortion** | Misstated inventory valuation | Bind return cost to original outward `StockMovement.unit_cost`, fallback to `item.cogs_amount`. |
| **Independent Session Commit** | Partial state on failure | Refactor `record_sales_return` to accept `session: Optional[Session] = None`. |
| **Damaged Stock Resale** | Defective product shipped to customer | Segregate `stock_condition="DAMAGED"` so sellable `StockBalance` is not incremented. |

---

## 12. Implementation Plan & Execution Boundaries (Gate B)

### Step-by-Step Implementation Sequence:
1. **Update `TraditionalInventoryService.record_sales_return`:**
   - Add parameter `session: Optional[Session] = None`.
   - Implement `def _execute(sess: Session):` pattern.
   - Accept external session to participate in caller's atomic transaction.
2. **Update `TraditionalProductService.create_sales_return`:**
   - Resolve `should_restock`: check `restock_inventory` parameter, `InventoryConfiguration.enable_inventory_tracking`, and item stockability.
   - If restocking:
     - For each stockable return line:
       - Check `stock_condition`.
       - If `"SALEABLE"`:
         - Resolve historical unit cost from original outward `StockMovement`, fallback to `Item.cogs_amount`.
         - Call `self.inventory_service.record_sales_return(..., session=sess)`.
       - If `"DAMAGED"`: bypass `StockBalance` increment and record non-sellable audit notes.
3. **Implement Dedicated Test Suite:**
   - Create `tests/traditional/test_phase_2f2c5_sales_returns_b2_3_inventory.py` covering all 18 matrix scenarios.
4. **Execute Cumulative Regressions:**
   - Run B2.3 suite, combined return suites (B1 + B2.1 + B2.2 + B2.3), Collections regression (138 tests), and full Phase 2F regression (445+ tests).
5. **Verify Production DB & Git Integrity:**
   - Verify SHA-256 hashes and `009_merge_config_and_payments` revision.

---

## 13. Gate A Audit Verdict

The inventory architecture, costing basis, session coordination, classification model, and transaction boundaries have been forensically audited and designed.

# **`DESIGN READY FOR IMPLEMENTATION`**

*(Awaiting explicit user authorization for B2.3 Gate B Implementation).*
