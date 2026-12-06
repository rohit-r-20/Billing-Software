# PHASE 2F.2B-1 — MIGRATION 012 & 013 READINESS ASSESSMENT
**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** Phase 2F.2B-1 — Migration Readiness & Pre-Implementation Validation  
**Target Migrations:**  
- Revision `012_add_sales_and_purchase_returns`  
- Revision `013_link_payment_allocations_purchase_fk`  
**Status:** READINESS VALIDATED — READY FOR IMPLEMENTATION  
**Date:** 2026-11-26  

---

## 1. Executive Summary

This assessment validates the technical readiness of:
1. **Migration 012:** Creation of normalized parent and child return tables (`sales_returns`, `sales_return_items`, `purchase_returns`, `purchase_return_items`) in Traditional Billing.
2. **Migration 013:** Addition of a strict database-level Foreign Key constraint linking `payment_allocations.purchase_voucher_id` to `purchase_vouchers(id)`.

**Readiness Decision:** **READY**  
Both migrations are architecturally sound, respect SQLite constraints via Alembic batch mode, and carry zero risk of breaking historical or active data.

---

## 2. Validation of Migration 012 — Sales & Purchase Returns

### 2.1 Schema Architecture & Relations

Migration 012 introduces first-class credit note (sales return) and debit note (purchase return) structures.

| Table Name | Entity Purpose | Parent References | Child Line Table |
|---|---|---|---|
| `sales_returns` | Sales Return / Credit Note | `sales_invoices(id)` (original invoice), `accounts(id)` (customer ledger), `companies(id)`, `branches(id)`, `journal_entries(id)` | `sales_return_items` |
| `sales_return_items` | Normalized Sales Return Items | `sales_returns(id)` (CASCADE), `items(id)` (SET NULL) | — |
| `purchase_returns` | Purchase Return / Debit Note | `purchase_vouchers(id)` (original purchase), `accounts(id)` (supplier ledger), `companies(id)`, `branches(id)`, `journal_entries(id)` | `purchase_return_items` |
| `purchase_return_items` | Normalized Purchase Return Items | `purchase_returns(id)` (CASCADE), `items(id)` (SET NULL) | — |

### 2.2 Integration with Return Functionality & Workspace Safeguards

1. **Cumulative Return Enforcement (Phase 2D.3 Alignment):**
   - The schema supports tracking the `original_invoice_id` and `original_voucher_id`.
   - In Phase 2F.2C and 2F.2D, service-level validation will query:
     `SELECT SUM(quantity) FROM sales_return_items WHERE return_id IN (SELECT id FROM sales_returns WHERE original_invoice_id = :inv_id)`
     to guarantee cumulative return quantities never exceed the original sold/purchased quantity.
2. **Stock & Accounting Reversal:**
   - Both parent return tables carry a `journal_id` foreign key referencing `journal_entries.id`.
   - When a return is posted, the transaction updates `stock_balances` and inserts an offsetting journal entry in the same transaction.
3. **No Legacy Denormalization Debt:**
   - As resolved in Phase 2F.2B-0, no `items_json` column is introduced into returns. Returns are normalized from Day 1.

### 2.3 Migration 012 Safety Assessment
- All 4 tables are newly created tables (`CREATE TABLE`).
- No historical return records exist in `data/traditional_billing.db` (verified count = 0).
- Purely additive DDL with zero risk to existing production records.
- Status: **READY**.

---

## 3. Validation of Migration 013 — Payment Allocation FK

### 3.1 SQLite Alter Table & Reconstruction Analysis

In SQLite, adding a foreign key constraint to an existing table (`payment_allocations`) cannot be performed via a standard `ALTER TABLE ADD CONSTRAINT` statement because SQLite does not support adding constraints to existing tables directly.

However, Alembic's **batch mode** (`render_as_batch=True`, already configured in `traditional_migrations/env.py`) automatically and safely executes SQLite table reconstruction:
1. `CREATE TABLE _alembic_tmp_payment_allocations (...)` with the new FK constraint.
2. `INSERT INTO _alembic_tmp_payment_allocations SELECT ... FROM payment_allocations;`
3. `DROP TABLE payment_allocations;`
4. `ALTER TABLE _alembic_tmp_payment_allocations RENAME TO payment_allocations;`
5. Re-create all indexes and constraints.

### 3.2 Historical Data & Orphan Reference Audit

A live audit of `data/traditional_billing.db` was conducted:
```sql
SELECT COUNT(*) FROM payment_allocations;
```
- **Total Existing Rows:** **0 rows**.
- **Orphan Reference Risk:** **ZERO**. There are no historical rows in `payment_allocations`, so no existing record can violate the new foreign key to `purchase_vouchers(id)`.

### 3.3 Target Schema for `payment_allocations`

The reconstructed `payment_allocations` schema in Migration 013 will be:

| Column | Type | Nullable | Constraints & FKs |
|---|---|---|---|
| `id` | VARCHAR(36) | NO | PRIMARY KEY |
| `payment_id` | VARCHAR(36) | NO | FK `supplier_payments(id)` ON DELETE CASCADE, INDEX |
| `purchase_voucher_id`| VARCHAR(36) | YES | **FK `purchase_vouchers(id)` ON DELETE SET NULL, INDEX** |
| `bill_number` | VARCHAR(100) | YES | INDEX |
| `allocated_amount` | NUMERIC(15,2)| NO | CheckConstraint("allocated_amount > 0") |
| `discount_amount` | NUMERIC(15,2)| YES | CheckConstraint("discount_amount >= 0") |
| `created_by` | VARCHAR(36) | YES | FK `users(id)` ON DELETE SET NULL |
| `created_at` | DATETIME | NO | CURRENT_TIMESTAMP |

### 3.4 Indexes and Constraints Recreated
- `Index("ix_palloc_payment", "payment_id")`
- `Index("ix_palloc_bill_no", "bill_number")`
- `Index("ix_palloc_purchase_vch", "purchase_voucher_id")`
- `CheckConstraint("allocated_amount > 0", name="chk_palloc_allocated_positive")`
- `CheckConstraint("discount_amount >= 0", name="chk_palloc_discount_non_neg")`

---

## 4. Migration Safety & Rollback Verification

| Migration | Forward Execution | Downgrade Execution | Data Risk |
|---|---|---|---|
| **012 (Returns)** | Creates 4 tables with strict FKs. | Drops 4 tables in reverse dependency order. | Zero (additive). |
| **013 (Payment Allocations FK)** | Reconstructs `payment_allocations` with FK via Alembic batch mode. | Reconstructs `payment_allocations` without FK. | Zero (0 rows currently exist). |

---

## 5. Readiness Decision

- **Migration 012 Status:** **READY**
- **Migration 013 Status:** **READY**
- **Prerequisite Check:** Migration 010 must execute before Migration 013 so that the target parent table `purchase_vouchers` exists when the FK constraint is added.
