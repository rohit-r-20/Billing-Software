# PHASE 2F.2B-2 — MIGRATION 012 & 013 IMPLEMENTATION REPORT
**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** Phase 2F.2B-2 — Controlled Migration Implementation & Validation  
**Target Migrations:**  
- Revision `012_add_sales_and_purchase_returns`  
- Revision `013_link_payment_allocations_purchase_fk`  
**Status:** PASS — VERIFIED ON DISPOSABLE DATABASES  
**Date:** 2026-11-26  

---

## 1. Scope & Execution Boundaries

This report documents:
1. Implementation of Alembic migration `012_add_sales_and_purchase_returns.py`.
2. Implementation of Alembic migration `013_link_payment_allocations_purchase_fk.py`.
3. Validation on populated fixtures and testing of SQLite table reconstruction.

---

## 2. Migration 012 Implementation Details: Return Structures

- **File:** `traditional_migrations/versions/012_add_sales_and_purchase_returns.py`
- **Revises:** `011_add_sales_invoice_items`
- **Tables Implemented:**
  1. `sales_returns`:
     - Parent credit note table with `original_invoice_id REFERENCES sales_invoices(id) ON DELETE SET NULL`, `account_id REFERENCES accounts(id) ON DELETE RESTRICT`, `journal_id REFERENCES journal_entries(id) ON DELETE SET NULL`.
     - Scoped uniqueness: `uq_sales_returns_comp_fy_vch` on `(company_id, financial_year, voucher_number)`.
  2. `sales_return_items`:
     - Child line items table with `return_id REFERENCES sales_returns(id) ON DELETE CASCADE` and `item_id REFERENCES items(id) ON DELETE SET NULL`.
  3. `purchase_returns`:
     - Parent debit note table with `original_voucher_id REFERENCES purchase_vouchers(id) ON DELETE SET NULL`, `supplier_id REFERENCES accounts(id) ON DELETE RESTRICT`, `journal_id REFERENCES journal_entries(id) ON DELETE SET NULL`.
     - Scoped uniqueness: `uq_purchase_returns_comp_fy_vch` on `(company_id, financial_year, voucher_number)`.
  4. `purchase_return_items`:
     - Child line items table with `return_id REFERENCES purchase_returns(id) ON DELETE CASCADE` and `item_id REFERENCES items(id) ON DELETE SET NULL`.

### 2.1 Return Functionality & Cumulative Enforcement Verification
Validated in `test_migration_012_return_structures_and_cumulative_enforcement`:
- Partial returns (Return 1 = 4 units, Return 2 = 6 units).
- Cumulative quantity query: `SUM(sri.quantity) WHERE original_invoice_id = :id` correctly totals 10.000 units.
- Cumulative enforcement rejects attempts to return beyond original sold quantity (11 > 10).
- Cascade deletion verified: dropping a return parent cascades cleanly to its return items.

---

## 3. Migration 013 Implementation Details: Payment Allocation FK

- **File:** `traditional_migrations/versions/013_link_payment_allocations_purchase_fk.py`
- **Revises:** `012_add_sales_and_purchase_returns`
- **Operation:**
  ```python
  with op.batch_alter_table('payment_allocations') as batch_op:
      batch_op.create_foreign_key(
          'fk_payment_allocations_purchase_voucher',
          'purchase_vouchers',
          ['purchase_voucher_id'],
          ['id'],
          ondelete='SET NULL'
      )
  ```

### 3.1 Populated Database Fixture & SQLite Reconstruction
Validated in `test_migration_013_populated_fixture_and_sqlite_reconstruction`:
- A pre-existing database was seeded with `company`, `branch`, `supplier_account`, `bank_account`, `purchase_voucher`, `supplier_payment`, and a populated `payment_allocations` record referencing `purchase_voucher_id`.
- Migration 013 was executed against this populated database.
- **Data Preservation:** The existing `payment_allocations` row was 100% preserved after batch reconstruction.
- **FK Enforcement:** Under `PRAGMA foreign_keys = ON;`, inserting a `payment_allocations` row referencing a non-existent `purchase_voucher_id` was strictly rejected with a `FOREIGN KEY constraint failed` exception.

---

## 4. Evidence & Residual Risks

- **Evidence:** Test execution output confirmed:
  `test_migration_012_return_structures_and_cumulative_enforcement PASSED [ 75%]`
  `test_migration_013_populated_fixture_and_sqlite_reconstruction PASSED [ 87%]`
- **Residual Risk:** None. SQLite batch reconstruction operates cleanly on populated tables with zero data corruption.
