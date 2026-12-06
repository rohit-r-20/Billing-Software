# PHASE 2F.2A — DATABASE MIGRATION BLUEPRINT
**Project:** Alpha Billing V2 — Anti-Matrix  
**Phase:** 2F.2A — Read-Only Architecture Assessment  
**Report:** 5 of 6 — Database Migration Blueprint  
**Status:** FINAL — DESIGN ONLY  
**Date:** 2026-11-26  

> [!IMPORTANT]
> This is a **design blueprint only**. No migration files have been created. No database schemas have been modified. All existing data — 792 Fast journal entries, 604 Fast sales vouchers, 147 Fast purchase journals, 873 Fast stock movements, and all Traditional DB records — must be preserved by any future migration.

---

## 1. OVERVIEW

The confirmed defects identified in Phase 2F.2A require the following database changes, organized into four priority tiers:

| Priority | Scope | Addresses |
|----------|-------|-----------|
| P1 — Data Model Foundation | Add missing tables in Traditional DB | GAP-P-06, GAP-P-07, GAP-S-08 |
| P2 — Sales Invoice Normalization | Extract `items_json` into relational rows | GAP-S-07 |
| P3 — Fast GL Account FK | Add account FK to Fast `journal_entry_lines` | GAP-A-01, GAP-S-03 |
| P4 — Fast AR & Bill Allocation | Add accounts receivable for credit sales | GAP-S-01, GAP-S-04, GAP-P-03 |

---

## 2. PRIORITY 1 — DATA MODEL FOUNDATION (Traditional DB)

### 2.1 Add `suppliers` Table (Traditional DB)

**Purpose:** Traditional billing currently has no native supplier entity. All supplier payments reference a Creditor `Account` by `account_id`. A dedicated `suppliers` table is needed to unify supplier identity across both billing modes and to link Fast `suppliers.id` ↔ Traditional `accounts.id`.

**Proposed Schema:**
```sql
CREATE TABLE suppliers (
    id               VARCHAR(36)     PRIMARY KEY,
    supplier_name    VARCHAR(255)    NOT NULL,
    contact_person   VARCHAR(255),
    phone            VARCHAR(20),
    email            VARCHAR(255),
    gstin            VARCHAR(15),
    address          TEXT,
    account_id       VARCHAR(36)     REFERENCES accounts(id),
    fast_supplier_id VARCHAR(36),    -- cross-DB reference to Fast suppliers.id (soft link)
    company_id       VARCHAR(36)     NOT NULL REFERENCES companies(id),
    created_at       TIMESTAMP       NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMP
);

CREATE INDEX idx_suppliers_company_id ON suppliers(company_id);
CREATE INDEX idx_suppliers_account_id ON suppliers(account_id);
CREATE UNIQUE INDEX idx_suppliers_name_company ON suppliers(supplier_name, company_id);
```

**Backfill strategy:** INSERT one `suppliers` row per existing Creditor `Account` where `account_type='CREDITOR'` in `accounts` table. Set `account_id = accounts.id`. `fast_supplier_id` populated manually during Phase 2F.2D unification.

**Rollback:** `DROP TABLE suppliers;` — no other table depends on it at P1 stage.

**Verification query:**
```sql
SELECT s.supplier_name, a.account_name
FROM suppliers s
JOIN accounts a ON s.account_id = a.id
WHERE s.company_id = '<company_id>';
```

---

### 2.2 Add `purchase_vouchers` and `purchase_voucher_items` Tables (Traditional DB)

**Purpose:** Currently all purchase vouchers are written to the Fast DB. Traditional billing needs its own purchase voucher tables to enforce company isolation and enable Traditional purchase return and accounting journal workflows.

**Proposed Schema — `purchase_vouchers`:**
```sql
CREATE TABLE purchase_vouchers (
    id               VARCHAR(36)     PRIMARY KEY,
    voucher_number   VARCHAR(50)     NOT NULL,
    voucher_date     DATE            NOT NULL,
    supplier_id      VARCHAR(36)     REFERENCES suppliers(id),
    supplier_name    VARCHAR(255)    NOT NULL,
    subtotal         NUMERIC(15,2)   NOT NULL DEFAULT 0,
    discount_amount  NUMERIC(15,2)   NOT NULL DEFAULT 0,
    taxable_amount   NUMERIC(15,2)   NOT NULL DEFAULT 0,
    cgst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    sgst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    igst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    freight_amount   NUMERIC(15,2)   NOT NULL DEFAULT 0,
    total_amount     NUMERIC(15,2)   NOT NULL DEFAULT 0,
    payment_mode     VARCHAR(20)     NOT NULL DEFAULT 'CREDIT',
    payment_status   VARCHAR(20)     NOT NULL DEFAULT 'UNPAID',
    is_draft         BOOLEAN         NOT NULL DEFAULT FALSE,
    notes            TEXT,
    company_id       VARCHAR(36)     NOT NULL REFERENCES companies(id),
    created_at       TIMESTAMP       NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMP,
    UNIQUE(voucher_number, company_id)
);

CREATE INDEX idx_pv_company_date ON purchase_vouchers(company_id, voucher_date);
CREATE INDEX idx_pv_supplier ON purchase_vouchers(supplier_id);
```

**Proposed Schema — `purchase_voucher_items`:**
```sql
CREATE TABLE purchase_voucher_items (
    id               VARCHAR(36)     PRIMARY KEY,
    voucher_id       VARCHAR(36)     NOT NULL REFERENCES purchase_vouchers(id) ON DELETE CASCADE,
    item_id          VARCHAR(36)     REFERENCES items(id),
    item_name        VARCHAR(255)    NOT NULL,
    hsn_code         VARCHAR(20),
    quantity         NUMERIC(15,3)   NOT NULL,
    unit             VARCHAR(20),
    rate             NUMERIC(15,2)   NOT NULL,
    discount_pct     NUMERIC(5,2)    NOT NULL DEFAULT 0,
    taxable_amount   NUMERIC(15,2)   NOT NULL DEFAULT 0,
    cgst_rate        NUMERIC(5,2)    NOT NULL DEFAULT 0,
    sgst_rate        NUMERIC(5,2)    NOT NULL DEFAULT 0,
    igst_rate        NUMERIC(5,2)    NOT NULL DEFAULT 0,
    cgst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    sgst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    igst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    total_amount     NUMERIC(15,2)   NOT NULL DEFAULT 0
);

CREATE INDEX idx_pvi_voucher ON purchase_voucher_items(voucher_id);
CREATE INDEX idx_pvi_item ON purchase_voucher_items(item_id);
```

**Backfill strategy:** No existing Traditional purchase data to backfill (Traditional purchase tables confirmed absent; purchases went to Fast DB). Zero rows to migrate.

**Rollback:** `DROP TABLE purchase_voucher_items; DROP TABLE purchase_vouchers;`

---

### 2.3 Add `sale_returns` and `purchase_returns` Tables (Traditional DB)

**Purpose:** Traditional billing has no return mechanism. These tables are prerequisite for return journal posting and stock reversal in Traditional mode.

**Proposed Schema — `sale_returns`:**
```sql
CREATE TABLE sale_returns (
    id               VARCHAR(36)     PRIMARY KEY,
    voucher_number   VARCHAR(50)     NOT NULL,
    return_date      DATE            NOT NULL,
    original_invoice_id VARCHAR(36)  REFERENCES sale_invoices(id),
    customer_name    VARCHAR(255),
    total_amount     NUMERIC(15,2)   NOT NULL DEFAULT 0,
    cgst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    sgst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    igst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    items_json       TEXT,           -- transitional; replaced in P2
    notes            TEXT,
    company_id       VARCHAR(36)     NOT NULL REFERENCES companies(id),
    created_at       TIMESTAMP       NOT NULL DEFAULT NOW(),
    UNIQUE(voucher_number, company_id)
);
```

**Proposed Schema — `purchase_returns`:**
```sql
CREATE TABLE purchase_returns (
    id               VARCHAR(36)     PRIMARY KEY,
    voucher_number   VARCHAR(50)     NOT NULL,
    return_date      DATE            NOT NULL,
    original_voucher_id VARCHAR(36)  REFERENCES purchase_vouchers(id),
    supplier_id      VARCHAR(36)     REFERENCES suppliers(id),
    supplier_name    VARCHAR(255),
    total_amount     NUMERIC(15,2)   NOT NULL DEFAULT 0,
    cgst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    sgst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    igst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    notes            TEXT,
    company_id       VARCHAR(36)     NOT NULL REFERENCES companies(id),
    created_at       TIMESTAMP       NOT NULL DEFAULT NOW(),
    UNIQUE(voucher_number, company_id)
);
```

**Dependency:** `purchase_returns` depends on `purchase_vouchers` (P1 — 2.2 above). Must migrate after `purchase_vouchers` is created.

**Backfill strategy:** No existing return data in Traditional DB. Zero rows to migrate.

---

## 3. PRIORITY 2 — SALES INVOICE NORMALIZATION (Traditional DB)

### 3.1 Add `sale_invoice_items` Table

**Purpose:** `sale_invoices.items_json` stores line items as a TEXT blob. This prevents: per-item stock deduction, per-item GL posting, line-item queries, item-level reporting.

**Proposed Schema:**
```sql
CREATE TABLE sale_invoice_items (
    id               VARCHAR(36)     PRIMARY KEY,
    invoice_id       VARCHAR(36)     NOT NULL REFERENCES sale_invoices(id) ON DELETE CASCADE,
    item_id          VARCHAR(36)     REFERENCES items(id),
    item_name        VARCHAR(255)    NOT NULL,
    hsn_code         VARCHAR(20),
    quantity         NUMERIC(15,3)   NOT NULL,
    unit             VARCHAR(20),
    rate             NUMERIC(15,2)   NOT NULL,
    discount_pct     NUMERIC(5,2)    NOT NULL DEFAULT 0,
    taxable_amount   NUMERIC(15,2)   NOT NULL DEFAULT 0,
    cgst_rate        NUMERIC(5,2)    NOT NULL DEFAULT 0,
    sgst_rate        NUMERIC(5,2)    NOT NULL DEFAULT 0,
    igst_rate        NUMERIC(5,2)    NOT NULL DEFAULT 0,
    cgst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    sgst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    igst_amount      NUMERIC(15,2)   NOT NULL DEFAULT 0,
    total_amount     NUMERIC(15,2)   NOT NULL DEFAULT 0
);

CREATE INDEX idx_sii_invoice ON sale_invoice_items(invoice_id);
CREATE INDEX idx_sii_item ON sale_invoice_items(item_id);
```

**Backfill strategy:**
1. For each existing `sale_invoices` row: parse `items_json` TEXT column
2. INSERT one `sale_invoice_items` row per parsed item
3. Verify `SUM(sale_invoice_items.total_amount)` = `sale_invoices.total` for each invoice
4. Only after verification: `ALTER TABLE sale_invoices DROP COLUMN items_json` (or nullify; keep for rollback period)

**Rollback:** `DROP TABLE sale_invoice_items;` — existing `items_json` column remains intact if not dropped.

**Verification:**
```sql
SELECT si.id, si.total,
       SUM(sii.total_amount) AS items_total,
       si.total - SUM(sii.total_amount) AS discrepancy
FROM sale_invoices si
JOIN sale_invoice_items sii ON sii.invoice_id = si.id
GROUP BY si.id
HAVING ABS(si.total - SUM(sii.total_amount)) > 0.01;
-- Expect 0 rows
```

**Risk:** `items_json` parsing must handle edge cases: null items, zero-quantity lines, free items, bundled items.

---

## 4. PRIORITY 3 — FAST GL ACCOUNT FK (Fast DB)

### 4.1 Add `account_id` to `journal_entry_lines` (Fast DB)

**Purpose:** `journal_entry_lines.account_name` TEXT causes: silent split Trial Balance, no referential integrity, no account balance computation by ID.

**Proposed approach:** Add nullable `account_id` FK column alongside existing `account_name` TEXT column. Backfill by matching `account_name` to `accounts.account_name` for cash/bank/customer lines, and to system account name constants for Sales/Purchase/GST lines.

**Proposed Schema Change (SQLite — requires table recreation):**
```sql
-- SQLite does not support ADD COLUMN with FK; requires table recreation
CREATE TABLE journal_entry_lines_new (
    id                VARCHAR(36)   PRIMARY KEY,
    journal_entry_id  VARCHAR(36)   NOT NULL REFERENCES journal_entries(id),
    account_name      TEXT          NOT NULL,          -- keep for backward compat
    account_id        VARCHAR(36)   REFERENCES accounts(id),   -- NEW: nullable FK
    debit             REAL          NOT NULL DEFAULT 0,
    credit            REAL          NOT NULL DEFAULT 0,
    line_order        INTEGER
);

INSERT INTO journal_entry_lines_new
SELECT id, journal_entry_id, account_name, NULL, debit, credit, line_order
FROM journal_entry_lines;

DROP TABLE journal_entry_lines;
ALTER TABLE journal_entry_lines_new RENAME TO journal_entry_lines;
```

**Backfill strategy:**
1. Create system accounts in `accounts` table for each hard-coded name string: `"Sales Account"`, `"Purchase Account"`, `"Output CGST Account"`, etc.
2. `UPDATE journal_entry_lines SET account_id = (SELECT id FROM accounts WHERE account_name = journal_entry_lines.account_name AND company_id = ...)` — using company-scoped match
3. For party names (customer/supplier as free text): match against `accounts.account_name` or `suppliers.supplier_name` → resolve `account_id`
4. After backfill: verify `COUNT(*) WHERE account_id IS NULL` = 0 for all 3,208 lines

**Risk:** 3,208 existing lines. Party name matches may fail if account_name strings were inconsistent. Any unmatched lines remain with `account_id = NULL` (nullable column ensures no crash).

**Rollback:** Revert table recreation (restore from backup). Column `account_name` is preserved throughout.

**Verification:**
```sql
SELECT COUNT(*) FROM journal_entry_lines WHERE account_id IS NULL;
-- Target: 0 after full backfill
```

---

## 5. PRIORITY 4 — FAST AR & BILL-BY-BILL ALLOCATION (Fast DB)

### 5.1 Add `accounts_receivable` Table (Fast DB)

**Purpose:** Fast billing hardcodes `payment_status='PAID'` and has no AR ledger. For credit sales, an AR record should be created and reduced on receipt.

**Proposed Schema:**
```sql
CREATE TABLE accounts_receivable (
    id               VARCHAR(36)   PRIMARY KEY,
    voucher_id       VARCHAR(36)   NOT NULL REFERENCES sales_vouchers(id),
    account_id       VARCHAR(36)   NOT NULL REFERENCES accounts(id),
    original_amount  REAL          NOT NULL,
    outstanding      REAL          NOT NULL,
    due_date         TEXT,
    status           TEXT          NOT NULL DEFAULT 'OPEN', -- OPEN/PARTIAL/CLOSED
    company_id       VARCHAR(36)   NOT NULL,
    created_at       TEXT          NOT NULL
);

CREATE INDEX idx_ar_account ON accounts_receivable(account_id, company_id);
CREATE INDEX idx_ar_voucher ON accounts_receivable(voucher_id);
CREATE INDEX idx_ar_status ON accounts_receivable(status);
```

### 5.2 Add `receipt_allocations` Table (Fast DB)

**Purpose:** Link customer receipts to specific AR records (bill-by-bill matching).

**Proposed Schema:**
```sql
CREATE TABLE receipt_allocations (
    id               VARCHAR(36)   PRIMARY KEY,
    receipt_id       VARCHAR(36)   NOT NULL,  -- payment/receipt voucher id
    ar_id            VARCHAR(36)   NOT NULL REFERENCES accounts_receivable(id),
    allocated_amount REAL          NOT NULL,
    allocation_date  TEXT          NOT NULL,
    company_id       VARCHAR(36)   NOT NULL,
    created_at       TEXT          NOT NULL
);

CREATE INDEX idx_ra_ar ON receipt_allocations(ar_id);
CREATE INDEX idx_ra_receipt ON receipt_allocations(receipt_id);
```

**Backfill strategy:** 604 existing Fast sales vouchers all have `payment_status='PAID'`. Backfill: INSERT `accounts_receivable` rows with `status='CLOSED'` and `outstanding=0` for each existing voucher (all treated as already settled). No `receipt_allocations` rows needed for historical data.

**Future behavior:** New credit sales set `payment_status='CREDIT'` and INSERT AR row with `outstanding = total_amount`. Receipts reduce AR `outstanding` via `receipt_allocations`.

---

## 6. DEPENDENCY GRAPH

```mermaid
flowchart TD
    P1A["P1-A: Traditional suppliers table"] --> P1C["P1-C: Traditional purchase_returns\n(depends on P1-B)"]
    P1B["P1-B: Traditional purchase_vouchers\n+ purchase_voucher_items"] --> P1C
    P1A --> P1D["P1-D: Traditional sale_returns"]
    P2["P2: sale_invoice_items\n(normalize items_json)"]
    P3["P3: Fast journal_entry_lines\naccount_id FK column"]
    P4A["P4-A: Fast accounts_receivable"] --> P4B["P4-B: Fast receipt_allocations"]

    P1A -.->|"enables supplier ledger\nconsolidation"| P3
    P1B -.->|"enables Traditional purchase\nGL posting"| P2
    P2 -.->|"enables per-item\nstock deduction"| P4A
    P3 -.->|"enables reliable\nTrial Balance"| P4A

    style P1A fill:#d4edda
    style P1B fill:#d4edda
    style P1C fill:#d4edda
    style P1D fill:#d4edda
    style P2 fill:#fff3cd
    style P3 fill:#fff3cd
    style P4A fill:#f8d7da
    style P4B fill:#f8d7da
```

**Safest implementation order:**
1. P1-A (`suppliers`) — no dependencies
2. P1-B (`purchase_vouchers`, `purchase_voucher_items`) — depends on P1-A for supplier FK
3. P1-C (`purchase_returns`) — depends on P1-B
4. P1-D (`sale_returns`) — depends on P1-A (soft) for supplier context
5. P2 (`sale_invoice_items`) — independent but logical after P1
6. P3 (Fast `journal_entry_lines` account_id) — independent, requires system account backfill first
7. P4-A (`accounts_receivable`) — depends on P3 for clean account references
8. P4-B (`receipt_allocations`) — depends on P4-A

---

## 7. EXISTING DATA PRESERVATION PLAN

| Dataset | Count | Preservation Method |
|---------|-------|---------------------|
| Fast journal entries | 792 | No schema change to `journal_entries` table structure — only ADD COLUMN to lines |
| Fast journal entry lines | 3,208 | Table recreation (P3) with full data copy — `account_name` column preserved |
| Fast sales vouchers | 604 | No change to `sales_vouchers` table |
| Fast purchase vouchers | 147 | No change to `purchase_vouchers` table |
| Fast stock movements | 873 | No change to `stock_movements` table |
| Traditional sale invoices | 1 | `items_json` preserved; new `sale_invoice_items` rows added alongside |
| Traditional accounts | 3 | Referenced as `account_id` FK targets — no deletion |
| Traditional journal entries | 1 | No change |

> [!CAUTION]
> SQLite table recreation (P3) must be done inside a transaction. The sequence is: `BEGIN; CREATE TABLE new; INSERT INTO new SELECT … FROM old; DROP TABLE old; ALTER TABLE new RENAME TO old; COMMIT;` — if any step fails, the transaction rolls back and original data is intact.

---

## 8. MIGRATION EXECUTION NOTES

| Concern | Recommendation |
|---------|----------------|
| SQLite ALTER TABLE limitations | SQLite does not support `ADD COLUMN … REFERENCES`. Table recreation required for FK additions. |
| Traditional DB (PostgreSQL) | Standard `ALTER TABLE ADD COLUMN` works; Alembic migration preferred. |
| Alembic migration files | To be created in `traditional_migrations/versions/` during Phase 2F.2B — NOT created in this phase. |
| Fast DB migration scripts | To be created as Python scripts calling SQLite `PRAGMA foreign_keys = ON` — NOT created in this phase. |
| Test database isolation | All migrations must run against test DBs first; production DBs only after test suite passes. |
| Regression requirement | pytest baseline must remain at 869 passed, 15 skipped after each migration. |

---

*Report generated: Phase 2F.2A Read-Only Audit. No migration files created. No source files modified.*
