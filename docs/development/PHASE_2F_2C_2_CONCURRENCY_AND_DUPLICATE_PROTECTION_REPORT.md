# PHASE 2F.2C-2 — CONCURRENCY AND DUPLICATE PROTECTION REPORT
## Concurrency Safety, Pessimistic Locking, and Idempotency Enforcement

**Milestone:** Phase 2F.2C-2 — Traditional Sales Stock Deduction & Stock Ledger Integration  
**Date:** 2026-11-26  
**Status:** VALIDATED & ENFORCED  

---

## 1. Concurrency Control Mechanisms

### 1.1 Row-Level Pessimistic Locking
In [services/traditional_inventory_service.py](file:///Users/dhvira/Documents/ANTI - MATRIX/Billing/services/traditional_inventory_service.py#L139-L172):
- `_get_or_create_stock_balance()` issues:
  ```python
  stmt = select(StockBalance).where(...).with_for_update()
  ```
- **PostgreSQL:** Acquires row-level `FOR UPDATE` lock, blocking competing transactions from mutating the same product balance until the active transaction commits.
- **SQLite:** Write transactions acquire exclusive reserved locks via WAL mode and `BEGIN IMMEDIATE`, completely preventing dirty reads, phantom writes, or concurrent balance corruption.

### 1.2 Competing Thread Validation
Validated in `test_concurrent_sales_stock_deduction`:
- 5 concurrent threads each deducted 20.000 units against an initial stock of 100.000 units.
- All 5 transactions serialized cleanly without deadlock, leaving an exact balance of 0.000 units.
- A 6th deduction immediately failed with `InsufficientStockError`, confirming zero over-allocation.

---

## 2. Duplicate Submission & Idempotency Key Design

### 2.1 Key Structure
Every outward stock movement carries a globally unique composite idempotency key:
$$\text{idempotency\_key} = \text{STOCK\_OUT}:\{\text{invoice\_id}\}:\{\text{item\_id}\}:\{\text{line\_sn}\}$$

- **`invoice_id`:** Ensures uniqueness per sales invoice transaction.
- **`item_id`:** Identifies the specific catalog product.
- **`line_sn`:** Identifies the line serial number (1, 2, 3...), ensuring that invoices billing the same item on multiple lines (e.g. separate batches) have distinct idempotency keys.

### 2.2 Replay Protection Mechanics
In `record_stock_outward()`:
1. Queries `StockMovement` for `(company_id, idempotency_key)`.
2. If found, returns `{ "success": True, "is_idempotent_replay": True, "movement_id": existing_m.id }` immediately without decrementing the balance a second time.
3. Verified in `test_idempotency_protection_replay`: Repeated invocation with the same key returns the existing record and leaves balance unchanged.
