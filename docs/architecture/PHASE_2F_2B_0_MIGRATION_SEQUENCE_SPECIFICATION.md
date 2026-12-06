# PHASE 2F.2B-0 — MIGRATION SEQUENCE SPECIFICATION
**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** Phase 2F.2B-0 — Data Model Reconciliation & Migration Specification  
**Status:** SPECIFICATION ONLY (DESIGN GATE — NO MIGRATIONS GENERATED OR EXECUTED)  
**Date:** 2026-11-26  

---

## 1. Migration Architecture & Tooling

1. **Alembic Root Configuration:**
   - Command invocation: `python3 -m alembic -c traditional_migrations/alembic.ini <command>`
   - Version tracking table: `traditional_alembic_version` in `data/traditional_billing.db`
   - Active revision head prior to Phase 2F.2B: `009_merge_config_and_payments`
2. **Transaction Boundaries & Connection Safeguards:**
   - Alembic migrations run within an explicit transaction context (`with context.begin_transaction():`).
   - `traditional_migrations/env.py` must register an active SQLite event listener:
     ```python
     @event.listens_for(engine, "connect")
     def set_sqlite_pragma(dbapi_connection, connection_record):
         cursor = dbapi_connection.cursor()
         cursor.execute("PRAGMA foreign_keys=ON")
         cursor.close()
     ```
3. **Symmetric Downgrade Requirement:**
   - Every revision script must define a fully functional `downgrade()` matching the inverse operations of `upgrade()`, dropping child foreign key references before dropping parent tables.

---

## 2. Migration Sequence

```mermaid
flowchart TD
    HEAD["009_merge_config_and_payments\n(Current Alembic Head)"] --> REV10["010_materialize_purchase_tables\n(purchase_vouchers, items, price_history)"]
    REV10 --> REV11["011_add_sales_invoice_items\n(sales_invoice_items)"]
    REV11 --> REV12["012_add_sales_and_purchase_returns\n(sales_returns, return_items, purchase_returns, return_items)"]
    REV12 --> REV13["013_link_payment_allocations_purchase_fk\n(payment_allocations -> purchase_vouchers FK)"]
    REV13 --> BACKFILL["Data Backfill Script (Offline)\nscripts/backfill_sales_invoice_items.py"]

    style HEAD fill:#d4edda
    style REV10 fill:#cce5ff
    style REV11 fill:#cce5ff
    style REV12 fill:#cce5ff
    style REV13 fill:#cce5ff
    style BACKFILL fill:#fff3cd
```

---

## 3. Detailed Step-by-Step Specification

### Step 1: Migration `010_materialize_purchase_tables`

- **Revision ID:** `010_materialize_purchase_tables`
- **Revises:** `009_merge_config_and_payments`
- **Target Database:** `data/traditional_billing.db`
- **Purpose:** Materialize the unmaterialized pre-defined purchase models (`PurchaseVoucher`, `PurchaseVoucherItem`, `PurchasePriceHistory`) in the Traditional database.
- **Tables Affected:**
  - `purchase_vouchers` (CREATE)
  - `purchase_voucher_items` (CREATE)
  - `purchase_price_history` (CREATE)
- **Pre-Migration Checks:**
  - Verify tables `purchase_vouchers`, `purchase_voucher_items`, `purchase_price_history` do NOT already exist in `sqlite_master`.
  - Verify parent tables `companies`, `branches`, `accounts`, `items` exist.
- **Expected Schema Operations:**
  - Create `purchase_vouchers` with FK `supplier_id REFERENCES accounts(id)` and unique constraint `uq_trad_purchase_vouchers_comp_vchno`.
  - Create `purchase_voucher_items` with FK `voucher_id REFERENCES purchase_vouchers(id) ON DELETE CASCADE`.
  - Create `purchase_price_history` with FKs to `companies`, `items`, `accounts`, and `purchase_vouchers`.
- **Post-Migration Verification:**
  - `SELECT name FROM sqlite_master WHERE type='table' AND name IN ('purchase_vouchers', 'purchase_voucher_items', 'purchase_price_history');` returns exactly 3 rows.
  - `PRAGMA foreign_key_check('purchase_vouchers');` returns 0 violations.
- **Downgrade Logic:**
  - Drop `purchase_price_history`
  - Drop `purchase_voucher_items`
  - Drop `purchase_vouchers`

---

### Step 2: Migration `011_add_sales_invoice_items`

- **Revision ID:** `011_add_sales_invoice_items`
- **Revises:** `010_materialize_purchase_tables`
- **Target Database:** `data/traditional_billing.db`
- **Purpose:** Create relational child table for sales line items to normalize `sales_invoices.items_json`.
- **Tables Affected:**
  - `sales_invoice_items` (CREATE)
- **Pre-Migration Checks:**
  - Verify parent table `sales_invoices` exists.
  - Verify table `sales_invoice_items` does not exist.
- **Expected Schema Operations:**
  - Create `sales_invoice_items` with FK `invoice_id REFERENCES sales_invoices(id) ON DELETE CASCADE` and FK `item_id REFERENCES items(id) ON DELETE SET NULL`.
  - Add indexes: `ix_sales_invoice_items_invoice`, `ix_sales_invoice_items_item`.
- **Post-Migration Verification:**
  - Confirm table existence via `sqlite_master`.
  - Verify `PRAGMA foreign_key_check('sales_invoice_items')` returns 0 errors.
- **Downgrade Logic:**
  - Drop `sales_invoice_items`.

---

### Step 3: Migration `012_add_sales_and_purchase_returns`

- **Revision ID:** `012_add_sales_and_purchase_returns`
- **Revises:** `011_add_sales_invoice_items`
- **Target Database:** `data/traditional_billing.db`
- **Purpose:** Add complete, normalized return structures for sales credit notes and purchase debit notes.
- **Tables Affected:**
  - `sales_returns` (CREATE)
  - `sales_return_items` (CREATE)
  - `purchase_returns` (CREATE)
  - `purchase_return_items` (CREATE)
- **Pre-Migration Checks:**
  - Verify `sales_invoices`, `purchase_vouchers`, and `accounts` exist.
- **Expected Schema Operations:**
  - Create `sales_returns` with FKs to `companies`, `branches`, `sales_invoices`, `accounts`, and `journal_entries`.
  - Create `sales_return_items` with FK `return_id REFERENCES sales_returns(id) ON DELETE CASCADE` and FK `item_id REFERENCES items(id) ON DELETE SET NULL`.
  - Create `purchase_returns` with FKs to `companies`, `branches`, `purchase_vouchers`, `accounts`, and `journal_entries`.
  - Create `purchase_return_items` with FK `return_id REFERENCES purchase_returns(id) ON DELETE CASCADE` and FK `item_id REFERENCES items(id) ON DELETE SET NULL`.
- **Post-Migration Verification:**
  - Verify all 4 tables exist.
  - Verify foreign key integrity.
- **Downgrade Logic:**
  - Drop in reverse dependency order:
    1. Drop `purchase_return_items`
    2. Drop `purchase_returns`
    3. Drop `sales_return_items`
    4. Drop `sales_returns`

---

### Step 4: Migration `013_link_payment_allocations_purchase_fk`

- **Revision ID:** `013_link_payment_allocations_purchase_fk`
- **Revises:** `012_add_sales_and_purchase_returns`
- **Target Database:** `data/traditional_billing.db`
- **Purpose:** Formally link `payment_allocations.purchase_voucher_id` to `purchase_vouchers(id)`.
- **Tables Affected:**
  - `payment_allocations` (ALTER / Recreate with FK)
- **Pre-Migration Checks:**
  - `purchase_vouchers` exists.
  - Check existing rows in `payment_allocations` (currently 0 in production Traditional DB). If any exist, ensure all `purchase_voucher_id` values reference valid `purchase_vouchers.id` or are `NULL`.
- **Expected Schema Operations:**
  - In SQLite (via Alembic batch mode): Add foreign key constraint linking `payment_allocations.purchase_voucher_id` to `purchase_vouchers(id)` with `ondelete="SET NULL"`.
- **Post-Migration Verification:**
  - `PRAGMA foreign_key_list(payment_allocations);` confirms foreign key to `purchase_vouchers`.
- **Downgrade Logic:**
  - Revert `payment_allocations` foreign key to unconstrained string.

---

### Step 5: Data Normalization Script `scripts/backfill_sales_invoice_items.py`

- **Execution Mode:** Offline application script (runs inside an explicit transaction).
- **Purpose:** Parse historical `sales_invoices.items_json` and insert normalized records into `sales_invoice_items`.
- **Algorithm & Safeguards:**
  1. Open transaction: `with traditional_db_manager.session_scope() as session:`
  2. Query all `sales_invoices` where `items_json` is not null.
  3. For each invoice:
     - Deserialize JSON payload.
     - Parse items array.
     - Resolve `item_id` by matching product barcode/sku or name in `items` table.
     - Construct `SaleInvoiceItem` ORM instances.
     - Calculate line totals sum.
     - Verify: `abs(sum(item.line_total) - invoice.grand_total) < 0.05` (allow standard roundoff). If discrepancy > threshold, log warning and record rounding variance.
     - Bulk insert `SaleInvoiceItem` rows.
  4. Verify count: `COUNT(sales_invoice_items) >= COUNT(distinct invoice_id in items_json)`.
  5. Commit transaction.
  6. **Safety Note:** `items_json` column is NOT dropped during Phase 2F.2B. It is kept as an authoritative audit fallback.

---

## 4. Rollback & Recovery Protocols

| Scenario | Rollback Procedure | Recovery SLA | Data Loss Risk |
|---|---|---|---|
| Migration 010 fails midway | Alembic rolls back transaction automatically; DB unchanged. | < 1 minute | Zero |
| Migration 011 fails | `alembic downgrade -1` removes partial table. | < 2 minutes | Zero |
| Backfill script encounters corrupted JSON | Script raises exception; transaction rolls back; historical DB completely untouched. | Immediate | Zero |
| Full rollback required to Phase 2F.2A state | Restore `data/traditional_billing.db.pre_2f2b.bak` snapshot. | < 30 seconds | Zero |
