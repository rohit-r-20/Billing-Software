# PHASE 2F.2B-0 — ACCEPTANCE AND TEST PLAN
**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** Phase 2F.2B-0 — Data Model Reconciliation & Migration Specification  
**Status:** SPECIFICATION ONLY (DESIGN GATE — NO TEST MODIFICATIONS OR EXECUTION)  
**Date:** 2026-11-26  

---

## 1. Transaction & Data Integrity Design (Design Specification)

Before service implementation begins in Phase 2F.2C and 2F.2D, the transaction boundaries and atomicity rules must be formally specified.

### 1.1 Purchase Voucher Creation & Stock Receipt Boundary
- **Transaction Scope:** Single atomic `session_scope()` transaction.
- **Operations Included:**
  1. Allocate sequence from `voucher_sequences` within session.
  2. INSERT `purchase_vouchers` record.
  3. Bulk INSERT `purchase_voucher_items` records.
  4. If `is_draft == 0`:
     - UPDATE `stock_balances` (`current_qty_scaled = current_qty_scaled + qty * 1000`).
     - INSERT `stock_movements` (`movement_type = 'PURCHASE'`).
     - INSERT `purchase_price_history` record per line item.
     - Call `TraditionalAccountingService.record_journal(...)`:
       - DR `PURCHASE` account (taxable amount).
       - DR `INPUT_CGST` / `INPUT_SGST` / `INPUT_IGST` (tax amounts).
       - DR Inward Freight / Handling accounts (if charges > 0).
       - CR Supplier Creditor Account (`accounts.id`) for credit amount OR Cash/Bank account for paid amount.
  5. Commit transaction.
- **Atomicity Rule:** If journal posting fails, stock update fails, or item insert fails, the **entire session rolls back**. No orphan purchase vouchers may be committed without corresponding stock and GL entries (eliminating the Fast DB `try/except` flaw).

### 1.2 Supplier Payment & Payment Allocation Boundary
- **Transaction Scope:** Single atomic `session_scope()` transaction.
- **Operations Included:**
  1. Validate `supplier_account_id` has `account_type = 'CREDITOR'`.
  2. Allocate payment voucher sequence.
  3. INSERT `supplier_payments` record.
  4. For each bill allocation:
     - Verify `purchase_vouchers.id` exists and belongs to the same `company_id`.
     - Verify `allocated_amount <= purchase_vouchers.outstanding_balance`.
     - INSERT `payment_allocations` record.
     - UPDATE `purchase_vouchers.outstanding_balance = outstanding_balance - allocated_amount`.
     - UPDATE `purchase_vouchers.amount_paid = amount_paid + allocated_amount`.
  5. Post payment GL journal:
     - DR Supplier Creditor Account (`accounts.id`) for `total_amount`.
     - CR Source Bank / Cash Account (`accounts.id`) for `total_amount`.
  6. Commit transaction.

### 1.3 Purchase Return (Debit Note) Boundary
- **Transaction Scope:** Single atomic `session_scope()` transaction.
- **Operations Included:**
  1. Verify original `purchase_vouchers` record.
  2. Allocate return sequence number.
  3. INSERT `purchase_returns` and bulk INSERT `purchase_return_items`.
  4. Deduct stock:
     - UPDATE `stock_balances` (`current_qty_scaled = current_qty_scaled - returned_qty * 1000`).
     - INSERT `stock_movements` (`movement_type = 'PURCHASE_RETURN'`).
  5. Reverse GL journal:
     - DR Supplier Creditor Account (`accounts.id`) for `grand_total`.
     - CR `PURCHASE` account for taxable return.
     - CR `INPUT_CGST` / `INPUT_SGST` / `INPUT_IGST` for tax return.
  6. Reduce supplier balance / increase credit.
  7. Commit transaction.

### 1.4 Sales Integration Prerequisites
- In Phase 2F.2C, `save_sale_invoice` will insert into `sales_invoices` AND `sales_invoice_items`, decrement `stock_balances`, insert `stock_movements`, and post GL `journal_entries` within a single `session_scope()`.

---

## 2. Pre-Migration Gating Test Suite

The following 13 test suites must be developed, executed, and verified on a test harness **before any production database migration is authorized**.

| Suite # | Test Suite Name | Execution Target | Verification Method | Expected Result & Acceptance Criteria |
|---|---|---|---|---|
| **TS-01** | **Empty Disposable Database Test** | Fresh, unmigrated SQLite file | Run migrations 001 through 013 via Alembic CLI. | All migrations succeed without warnings. All 35+ tables created with valid types. Alembic version shows `013_link_payment_allocations_purchase_fk (head)`. |
| **TS-02** | **Existing Database Migration Test** | Copy of production `traditional_billing.db` | Execute `alembic upgrade head` from `009` to `013`. | Clean upgrade. Zero data corruption. Historical records (3 accounts, 1 invoice, 1 journal) remain 100% identical. |
| **TS-03** | **Migration Forward Progression Test** | Test database copy | Step through revisions one-by-one (`010`, then `011`, then `012`, then `013`). | Each individual revision upgrades cleanly without dependency errors. Intermediate schema states verified after each step. |
| **TS-04** | **Midway Migration Failure & Rollback Test** | Test database copy | Inject artificial constraint failure midway during migration 011. | Transaction aborts cleanly. Database rolls back to state at revision 010. No partial or corrupted tables persist. |
| **TS-05** | **Full Symmetric Downgrade Test** | Migrated test database | Run `alembic downgrade -4` back to `009_merge_config_and_payments`. | All newly added tables dropped in exact reverse dependency order. Head returns cleanly to `009`. |
| **TS-06** | **Migration Repeat / Idempotency Test** | Already-migrated test database | Re-run `alembic upgrade head`. | Migration runner reports "Nothing to do" or exits with code 0. No "table already exists" errors. |
| **TS-07** | **ORM-to-Schema Consistency Test** | Migrated test database | Run `alembic check` and SQLAlchemy metadata inspection. | Autogenerate detects **zero** schema drift between `TraditionalBase.metadata` and live database tables. |
| **TS-08** | **Strict Foreign Key Enforcement Test** | Migrated test database | With `PRAGMA foreign_keys = ON;`, attempt to insert orphan child row (e.g. `purchase_voucher_items` with fake `voucher_id`). | SQLite aborts with `FOREIGN KEY constraint failed`. Zero orphan rows permitted. |
| **TS-09** | **Company & Branch Multi-Tenancy Isolation Test** | Migrated test database | Query across two distinct company IDs. Attempt cross-company FK linking. | All records strictly scoped by `company_id`. Cascade delete on company removes child records cleanly. |
| **TS-10** | **Existing Workflow Regression Suite** | Pre-existing test suite | Run `pytest -q` on all 869+ tests in `tests/`. | Zero failures. Zero runtime errors. Pass count >= pre-migration baseline. Existing Traditional and Fast workflows operate seamlessly. |
| **TS-11** | **Fast Billing Physical Isolation Test** | Dual database instances | Execute write operations on `traditional_billing.db`. Inspect `anti_matrix_billing.db`. | Fast DB file size, modified time, and SHA-256 hash remain completely untouched during Traditional DB operations. |
| **TS-12** | **Backup & Restoration Verification** | Snapshot files | Create snapshot, execute migration, simulate rollback by restoring snapshot. | Database restores in < 30 seconds. SHA-256 of restored database matches pre-migration baseline bit-for-bit. |
| **TS-13** | **Data Normalization Backfill Test** | Copy of Traditional DB with `sales_invoices.items_json` | Execute `scripts/backfill_sales_invoice_items.py`. | All items parsed. `SUM(line_total) == grand_total` verified for all invoices. Discrepancy query returns 0 rows. |

---

## 3. Approval Gate Checklist for Phase 2F.2B Implementation

Implementation of Phase 2F.2B may **ONLY** begin when the product owner signs off on each of the following gates:

- [ ] **Gate 1:** All 4 specification reports approved:
  - `PHASE_2F_2B_0_BLOCKER_RESOLUTION_MATRIX.md`
  - `PHASE_2F_2B_0_FINAL_DATA_MODEL_SPECIFICATION.md`
  - `PHASE_2F_2B_0_MIGRATION_SEQUENCE_SPECIFICATION.md`
  - `PHASE_2F_2B_0_ACCEPTANCE_AND_TEST_PLAN.md`
- [ ] **Gate 2:** Test suites TS-01 through TS-13 pass on disposable test databases.
- [ ] **Gate 3:** Pre-migration SHA-256 database snapshot verified and archived.
- [ ] **Gate 4:** Full regression suite (`pytest -q`) confirms zero regressions vs baseline.
- [ ] **Gate 5:** Explicit written authorization from product owner to create Alembic migration scripts.
