# PHASE 2F.2C-2 — TRANSACTION ATOMICITY REPORT
## Single-Transaction Atomicity & All-or-Nothing Rollback Guarantees

**Milestone:** Phase 2F.2C-2 — Traditional Sales Stock Deduction & Stock Ledger Integration  
**Date:** 2026-11-26  
**Status:** VALIDATED & ENFORCED  

---

## 1. Atomic Transaction Scope

All mutations performed during Traditional Sales invoice generation operate strictly within a single SQLAlchemy transaction managed by:
```python
with self.db.session_scope() as session:
```

### Sequence of Operations within the Single Transaction:
1. **Schema Prerequisite Guard:** Asserts existence of table `sales_invoice_items`.
2. **Branch & Financial Year Resolution:** Resolves active tenant context.
3. **Sequence Allocation:** Pessimistic lock on `voucher_sequences` and next sequence number assignment.
4. **Header Insertion:** Instantiates and inserts `SaleInvoice`.
5. **Relational Child Persistence:** Instantiates, validates, and adds `SaleInvoiceItem` child rows.
6. **Stock Availability Pre-Validation:** Batch validation across all outward items (`validate_stock_availability`).
7. **Stock Balance Deduction:** Row-level decrement of `StockBalance.current_qty_scaled`.
8. **Stock Ledger Insertion:** Insertion of immutable `StockMovement` rows.
9. **Audit Trail Logging:** Insertion of structured `AuditLog` row.
10. **Atomic Commit:** Session commits all entities simultaneously or issues an immediate rollback on any exception.

---

## 2. Failure Scenarios and Rollback Verifications

| Trigger Event | Point of Failure | Handled By | System State After Failure |
| :--- | :--- | :--- | :--- |
| **Insufficient Stock on Item 1** | Pre-validation | `InsufficientStockError` | 0 headers, 0 lines, 0 movements, balance unchanged |
| **Insufficient Stock on Item N (Multi-item)** | Outward deduction loop | `InsufficientStockError` | Rollback of all preceding items in batch, balance unchanged |
| **Database Check Constraint Violation** | `chk_stock_balances_qty_non_neg` | `IntegrityError` | Complete rollback, 0 invoices persisted |
| **Price Manipulation / Validation Failure** | Master price validation | `ValueError` | Aborted before session creation |
| **Missing Schema Prerequisite** | Rev 009 target database | `RelationalSchemaMissingError` | Aborted before voucher or invoice insertion |

---

## 3. Test Evidence

Validated in [tests/traditional/test_phase_2f2c2_sales_stock_integration.py](file:///Users/dhvira/Documents/ANTI - MATRIX/Billing/tests/traditional/test_phase_2f2c2_sales_stock_integration.py):
- `test_insufficient_stock_prevalidation_rejection`: Confirmed 0 invoices, 0 movements, and unchanged balance.
- `test_zero_stock_item_rejection`: Confirmed rejection with 0 stock.
- `test_atomic_rollback_on_multi_item_insufficient_stock`: Confirmed that when Item 2 fails in a multi-item invoice, Item 1's deduction is completely rolled back to its initial stock balance.
