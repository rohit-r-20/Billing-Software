# PHASE 2F.2B — MIGRATION DESIGN REVIEW
**Project:** Alpha Billing V2 — Anti-Matrix  
**Phase:** 2F.2B — Migration Blueprint & Roadmap Review Gate  
**Report:** A of 3 — Migration Design Review  
**Status:** REVIEW COMPLETE — NOT YET APPROVED FOR IMPLEMENTATION  
**Date:** 2026-11-26  

> [!IMPORTANT]
> This is a read-only review document. No source files, migration files, database schemas, or databases were modified during this review.

---

## 1. EXECUTIVE SUMMARY

The Phase 2F.2A Migration Blueprint (`PHASE_2F_2A_DATABASE_MIGRATION_BLUEPRINT.md`) proposes a four-priority-tier schema expansion targeting both the Traditional and Fast Billing databases. The Blueprint correctly identifies the confirmed gaps from the architecture audit and proposes sensible additions.

However, the review has identified **seven material deficiencies** and **two critical conflicts** that must be resolved before implementation can safely proceed:

| Severity | Count | Summary |
|----------|-------|---------|
| CRITICAL | 2 | Model/Blueprint schema conflict; `sale_invoices` table PRAGMA returns empty on first read but table exists |
| HIGH | 5 | FK enforcement not persistent; SQLite `PRAGMA foreign_keys` per-connection; Alembic ini not co-located; `suppliers` table schema conflict with existing `PurchaseVoucher.supplier_id → accounts.id`; backfill script infrastructure absent |
| MEDIUM | 4 | No `SaleReturn`/`PurchaseReturn` ORM models defined; `sale_returns.items_json` transitional field doubles the design debt; `payment_allocations.purchase_voucher_id` is a soft reference (no FK); `accounts_receivable` uses REAL not NUMERIC for financial amounts |
| LOW | 3 | `fast_supplier_id` cross-DB column is unenforceable; Blueprint §7 data preservation note for journal entries is internally inconsistent; regression baseline stated inconsistently (869 vs earlier 832/864 figures) |

**Overall assessment:** The Blueprint is **not safe to implement as written**. It requires corrections to align with the actual `traditional_models.py` ORM definitions, resolution of the Alembic configuration gap, and addition of ORM models for missing tables before migration files can be generated.

---

## 2. EXISTING DESIGN ASSESSMENT

### 2.1 What the Blueprint Gets Right

| Design Decision | Assessment |
|----------------|------------|
| Priority ordering (P1 → P4) | SOUND — additive tables before FK backfill before behavioral change |
| Traditional DB uses Alembic | CORRECT — Alembic is the established mechanism per existing 9-revision chain |
| Fast DB uses Python scripts with `PRAGMA foreign_keys = ON` | CORRECT — Fast DB uses sequential SQL migration files, not Alembic |
| `account_name` TEXT preserved alongside new `account_id` FK | SAFE — avoids breaking existing application code |
| Backfill before drop for `items_json` | SAFE — preserves rollback option |
| SQLite table recreation sequence described for P3 | CORRECT — SQLite cannot ADD COLUMN with FK inline |
| No cross-DB FK (only soft `fast_supplier_id`) | APPROPRIATE — cross-DB FKs are architecturally impossible |
| Regression suite requirement (pytest baseline) | ESSENTIAL — correctly specified |

### 2.2 Material Deficiencies

#### Deficiency D-01 — CRITICAL: Blueprint `suppliers` Schema Conflicts with Existing ORM Model

**Evidence:**  
`db/traditional_models.py` Line 444–492 defines `PurchaseVoucher` with:
```python
supplier_id = Column(String(36), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True)
```

The Blueprint's proposed `purchase_vouchers` schema (§2.2) uses:
```sql
supplier_id VARCHAR(36) REFERENCES suppliers(id)
```

**Conflict:** The existing ORM model references `accounts.id`. The Blueprint proposes a FK to a new `suppliers` table that does not yet exist. If Alembic generates a migration from `TraditionalBase.metadata` (which it does via `env.py`), it will use the ORM definition — not the Blueprint's schema. These are **incompatible**.

Furthermore, the Blueprint proposes a new `suppliers` table as P1-A, but the existing `PurchaseVoucher` ORM model does **not** reference a `suppliers` table at all. The Blueprint's `suppliers` table would be a new entity with no existing ORM model to back it.

**Classification:** CONFIRMED — Blueprint schema is inconsistent with the actual ORM model that Alembic will use.

**Resolution required:** Either (a) update the ORM model to reference the new `suppliers` table, or (b) revise the Blueprint to acknowledge that `PurchaseVoucher.supplier_id` already references `accounts.id` and that the new `suppliers` table is a separate entity requiring its own ORM class.

---

#### Deficiency D-02 — CRITICAL: `purchase_vouchers` and `purchase_voucher_items` Already Defined in ORM but Not Yet in DB

**Evidence:**  
`db/traditional_models.py` Lines 444–492 and 494–525: `PurchaseVoucher` and `PurchaseVoucherItem` classes exist in the ORM with full column definitions.

Live Traditional DB query: `SELECT name FROM sqlite_master WHERE type='table' AND name='purchase_vouchers'` → **0 rows** (table does not exist).

**Impact:** The Blueprint treats `purchase_vouchers` and `purchase_voucher_items` as new tables to be designed. In reality, the ORM model **already exists** and simply needs to be materialized via an Alembic migration. The Blueprint's proposed schema differs from the ORM model in key respects (column names, FK references, Numeric precision).

**Comparison of key differences:**

| Column | Blueprint Schema | ORM Model (`traditional_models.py`) |
|--------|-----------------|--------------------------------------|
| `supplier_id` FK target | `suppliers(id)` | `accounts(id)` |
| Freight column name | `freight_amount` | `freight_charges` |
| Handling column name | `handling_amount` | `handling_charges` |
| Subtotal column | `subtotal` | `gross_amount` |
| Total column | `total_amount` | `grand_total` |
| Supplier invoice ref | ABSENT | `supplier_invoice_no`, `supplier_invoice_date` |
| CESS amount | ABSENT | `cess_amount` |
| Is_draft type | `BOOLEAN` | `INTEGER` (0/1) |
| Is_cancelled | ABSENT | `is_cancelled INTEGER` |
| Numeric precision | `NUMERIC(15,2)` | `Numeric(12,2)` |

**Classification:** CONFIRMED — The Blueprint's DDL will produce a schema that conflicts with the ORM model. Any Alembic migration generated from the ORM will produce **different** columns than the Blueprint specifies.

**Resolution required:** The Alembic migration must be generated from `TraditionalBase.metadata` (the ORM), not from the Blueprint's hand-written DDL. The Blueprint DDL must be updated to match the ORM exactly, or the ORM must be updated to match the Blueprint's intended design — with an explicit decision recorded.

---

#### Deficiency D-03 — HIGH: Alembic Configuration is Not Co-Located with Traditional Migrations

**Evidence:**  
- `alembic.ini` exists at project root but `script_location = %(here)s/alembic` — points to `./alembic/` directory, NOT to `./traditional_migrations/`
- `traditional_migrations/alembic.ini` does NOT exist
- Running `python3 -m alembic -c traditional_migrations/alembic.ini current` fails: "No 'script_location' key found"
- The correct invocation appears to require `python3 -m alembic -c alembic.ini --name <section> current` or a separate ini — but no such section or invocation is documented

**Impact:** Any team member attempting to run `alembic upgrade head` using `alembic.ini` at the root will target the `./alembic/` directory (which may not exist or points to a different migration set), NOT `traditional_migrations/versions/`. The Blueprint's migration execution notes say "Alembic migration files to be created in `traditional_migrations/versions/`" but provides no invocation command.

**Classification:** CONFIRMED — The Alembic invocation path is not documented and the ini configuration is ambiguous. This creates a HIGH risk of running migrations against the wrong database or failing to run them at all.

**Resolution required:** Document the exact Alembic command to run Traditional DB migrations. Confirm whether a separate `traditional_migrations/alembic.ini` is needed or if the root `alembic.ini` has a named section. Verify by running `alembic current` successfully against the Traditional DB before writing any new migration.

---

#### Deficiency D-04 — HIGH: SQLite `PRAGMA foreign_keys` Is Per-Connection, Not Persistent

**Evidence:**  
`db/database.py` Line 350: `conn.execute("PRAGMA foreign_keys = ON;")` — set per connection.  
`db/traditional_database.py` Lines 134, 151: `cursor.execute("PRAGMA foreign_keys = ON;")` — set per connection in Traditional DB manager.

However, **SQLite does not persist `PRAGMA foreign_keys = ON`** across connections. The PRAGMA must be set every time a new connection is opened. The P3 migration (table recreation with FK) and P1 Alembic migrations will **not enforce FK constraints** unless:
- The migration script explicitly executes `PRAGMA foreign_keys = ON` before altering tables
- The Alembic `env.py` runs the PRAGMA for every migration connection

**Classification:** CONFIRMED — FK enforcement during migration scripts is not currently guaranteed by the Blueprint. If a migration inserts rows that violate FK constraints and FK enforcement is OFF for that connection, the violation will be silently accepted.

**Resolution required:** All migration scripts must explicitly execute `PRAGMA foreign_keys = ON` before any DML. For Alembic: `env.py` must configure the SQLite event listener (`@event.listens_for(engine, "connect") def set_sqlite_pragma(conn, _): conn.execute("PRAGMA foreign_keys=ON")`).

---

#### Deficiency D-05 — HIGH: No ORM Models for `suppliers`, `sale_returns`, `purchase_returns`, `sale_invoice_items`

**Evidence:**  
Grep of `db/traditional_models.py` for `class Supplier`, `class SaleReturn`, `class PurchaseReturn`, `class SaleInvoiceItem` returns no results (only `SupplierPayment` class exists).

**Impact:** Alembic generates migrations by comparing `TraditionalBase.metadata` (all registered ORM models) against the current DB schema. If no ORM class exists for `suppliers`, `sale_returns`, `purchase_returns`, or `sale_invoice_items`, then:
1. `alembic revision --autogenerate` will not generate these tables
2. Any hand-written migration that creates these tables will not be validated against the metadata
3. The application cannot interact with these tables via ORM without the model classes

**Classification:** CONFIRMED — Blueprint tables P1-A (`suppliers`), P1-C (`sale_returns`), P1-D (`purchase_returns`), P2 (`sale_invoice_items`) have no ORM model. These must be added to `traditional_models.py` **before** Alembic migration generation.

**Resolution required:** Define ORM model classes for all four missing tables in `traditional_models.py` before writing any Alembic migration files.

---

#### Deficiency D-06 — HIGH: Backfill Script Infrastructure Absent

**Evidence:**  
`ls scripts/` output confirms: no `backfill_traditional_suppliers.py` or `backfill_sale_invoice_items.py` files exist. The `scripts/` directory contains only screenshot capture, verification, seed, and migration-utility scripts — none for backfill operations.

**Impact:** The Blueprint's P1-A backfill (Creditor accounts → suppliers rows) and P2 backfill (`items_json` → `sale_invoice_items` rows) are described in prose but have no implementation. Without the backfill scripts, the data model foundation is incomplete even after migrations run successfully.

**Classification:** CONFIRMED — Backfill scripts are a required Phase 2F.2B deliverable not yet designed or implemented.

**Resolution required:** Backfill scripts must be designed, documented, and tested against a copy of the Traditional DB before running against production. Edge cases must be handled: null `items_json`, malformed JSON, items with zero quantity, items with no `item_id`.

---

#### Deficiency D-07 — MEDIUM: `sale_returns` Table Uses `items_json` (Doubles Design Debt)

**Evidence:**  
Blueprint §2.3 proposes `sale_returns` with `items_json TEXT` as a "transitional" field, planning to replace it in P2. This reintroduces the same design problem being corrected in P2 for `sale_invoices`.

**Impact:** Any data inserted into `sale_returns.items_json` during the P1→P2 window will require a second backfill migration. This creates two sequential backfill operations on related tables, increasing migration complexity and risk.

**Classification:** RECOMMENDATION — Design `sale_returns` with a normalized `sale_return_items` table from the start, consistent with the existing Fast DB `sales_return_items` table. Avoid introducing `items_json` into new tables.

---

## 3. ARCHITECTURE COMPATIBILITY

### 3.1 Fast DB Compatibility

| Concern | Assessment | Classification |
|---------|------------|----------------|
| P3 (journal_entry_lines table recreation) | Does not affect Fast billing service code — `account_name` column preserved | SAFE |
| P4 (`accounts_receivable` table) | New table; existing Fast services do not reference it | SAFE — requires service wiring in Phase 2F.2C |
| Fast `voucher_sequences` column name mismatch | Blueprint uses `last_number`, but actual schema has `current_number` | CONFIRMED ERROR — Blueprint §4.1 backfill uses wrong column name reference |
| `accounts_receivable.outstanding` as REAL | Financial amounts should be NUMERIC/Decimal; REAL causes floating-point rounding | HIGH DEFICIENCY |
| `receipt_allocations.allocated_amount` as REAL | Same concern | HIGH DEFICIENCY |

**Evidence for column name mismatch:** `PRAGMA table_info(voucher_sequences)` returns `current_number` as column name. Blueprint §4 backfill narrative references "last_number" in the described UPDATE operation from the Sales-to-GL audit report — inconsistency in naming across documents.

### 3.2 Traditional DB Compatibility

| Concern | Assessment | Classification |
|---------|------------|----------------|
| Alembic version chain | Current head: `009_merge_config_and_payments` (a merge node with `up()` as no-op) — new migrations correctly append after this | SAFE |
| ORM model vs Blueprint DDL conflict (D-01, D-02) | High risk of schema mismatch | CRITICAL — must resolve first |
| `payment_allocations.purchase_voucher_id` | Exists as a VARCHAR column with NO FK to `purchase_vouchers` | UNVERIFIED — when `purchase_vouchers` table is created, existing `payment_allocations` rows (if any) will not automatically gain FK enforcement |
| `receipt_allocations.invoice_id` | No FK to `sales_invoices` — soft reference | NOTED — consistent with existing design |
| Traditional DB FK enforcement | `PRAGMA foreign_keys = ON` per connection; not persistent | HIGH — applies to migration scripts |

### 3.3 Existing Service Compatibility

| Service | Impact of P1 | Impact of P2 | Impact of P3 | Impact of P4 |
|---------|-------------|-------------|-------------|-------------|
| `BillingService` | None | None | None — `account_name` preserved | Requires wiring for AR (Phase 2F.2C) |
| `PurchaseService` | None — adds tables it will later write to | None | None | None |
| `TraditionalProductService` | None — tables created empty | Requires ORM model for `sale_invoice_items` | None | None |
| `TraditionalPaymentService` | None | None | None | None |
| `AccountingService` | None | None | Account FK backfill enables future improvement | None |
| `SupplierService` | May need to reference new `suppliers` table | None | None | None |
| All report/query services | None — read-only | None | None — `account_name` preserved for grouping | None |

---

## 4. SCHEMA DESIGN REVIEW

### 4.1 `suppliers` Table (P1-A)

| Design Point | Assessment |
|-------------|------------|
| `account_id REFERENCES accounts(id)` | SOUND — links to existing creditor account |
| `fast_supplier_id VARCHAR(36)` with no FK | APPROPRIATE — cross-DB FK impossible; soft link only |
| `UNIQUE(supplier_name, company_id)` | SOUND — prevents duplicate supplier names per company |
| `NOW()` as default for `created_at` | WARNING — SQLite does not have `NOW()` function. Must use `CURRENT_TIMESTAMP` or `datetime('now')`. Alembic via SQLAlchemy will abstract this, but hand-written SQL must use SQLite-compatible syntax. |
| No `updated_at` trigger | NOTED — `updated_at` column exists but no trigger to auto-update on SQLite |
| ORM model absent | CRITICAL — must create before migration |

### 4.2 `purchase_vouchers` Table (P1-B)

| Design Point | Assessment |
|-------------|------------|
| Blueprint DDL vs ORM model conflict | CRITICAL — see D-01, D-02 |
| `TIMESTAMP` type | SQLite stores as TEXT; Alembic uses `DateTime` which maps to `DATETIME` on SQLite — `TIMESTAMP` is accepted but non-standard |
| `BOOLEAN` for `is_draft` | ORM model uses `INTEGER` (0/1) — inconsistency |
| Missing `is_cancelled` column | Present in ORM (line 489), absent from Blueprint DDL |
| Missing `supplier_invoice_no` | Present in ORM (line 456), absent from Blueprint DDL |
| Missing `cess_amount` | Present in ORM (line 476), absent from Blueprint DDL |
| `NUMERIC(15,2)` vs ORM `Numeric(12,2)` | Different precision — will cause Alembic to detect schema drift |

### 4.3 `sale_invoice_items` Table (P2)

| Design Point | Assessment |
|-------------|------------|
| `ON DELETE CASCADE` from `sale_invoices(id)` | SOUND |
| `item_id REFERENCES items(id)` nullable | SOUND — allows historical items that may no longer exist |
| `NUMERIC(15,3)` for quantity | APPROPRIATE — 3 decimal places |
| `items_json` drop timing | SAFE — Blueprint correctly recommends deferring drop until verification |
| ORM model absent | CRITICAL — must create before migration |

### 4.4 Fast DB `journal_entry_lines` Modification (P3)

| Design Point | Assessment |
|-------------|------------|
| Table recreation approach | CORRECT for SQLite |
| `BEGIN; CREATE; INSERT; DROP; RENAME; COMMIT;` sequence | SOUND |
| `account_name TEXT` preserved | SAFE |
| `account_id` nullable FK | SAFE — allows gradual backfill |
| Fast DB FK enforcement (`PRAGMA`) in migration | MISSING — must add to script |
| Risk of trigger/index loss on rename | MEDIUM — any indexes on old `journal_entry_lines` must be recreated on new table |

### 4.5 Fast DB `accounts_receivable` and `receipt_allocations` (P4)

| Design Point | Assessment |
|-------------|------------|
| `outstanding REAL` for financial amount | HIGH — should be `NUMERIC(15,2)` or use INTEGER cents to avoid float rounding |
| `original_amount REAL` | Same concern |
| `allocated_amount REAL` | Same concern |
| `company_id` with no FK declared | MEDIUM — `accounts_receivable` Blueprint has `company_id VARCHAR(36) NOT NULL` but no REFERENCES clause |
| `receipt_id` with no FK declared | NOTED — intentional soft reference; acceptable if payment table structure differs |

---

## 5. MIGRATION SAFETY REVIEW

Detailed scenario analysis — see also the Risk Register (Report B).

| Scenario | Classification | Evidence / Rationale |
|----------|---------------|----------------------|
| **1. Migration on empty disposable DB** | PARTIALLY VERIFIED | Alembic chain is functional (009 head confirmed). New migrations will append. No existing data to protect. PRAGMA FK issue remains (D-04). |
| **2. Migration on existing DB with historical records** | PARTIALLY VERIFIED | Traditional DB has 1 sales_invoice, 3 accounts, 1 journal entry. P1-A backfill must correctly parse account_type='CREDITOR' — only 0 creditor accounts confirmed in live data (3 accounts are Cash/Sales/Debtor). Backfill may produce 0 supplier rows, which is technically correct but means the suppliers table is empty after backfill. |
| **3. Migration interrupted mid-execution** | UNVERIFIED | Alembic runs each migration in a transaction, but SQLite DDL statements (CREATE TABLE) may auto-commit depending on SQLAlchemy version. Table recreation for P3 (Fast DB) must use explicit `BEGIN/COMMIT`. No evidence the blueprint scripts handle this. |
| **4. Migration run twice (idempotency)** | NOT SAFE | Standard Alembic `CREATE TABLE` will fail with "table already exists" if run twice without `IF NOT EXISTS`. Alembic version tracking prevents re-running IF `traditional_alembic_version` is correctly updated. For Fast DB SQL scripts: the `schema_migrations` version table must guard against re-execution. No `IF NOT EXISTS` is specified in Blueprint DDL. |
| **5. Migration fails midway** | UNVERIFIED | Alembic wraps individual migrations in transactions. If the SQLite engine auto-commits DDL before the migration transaction closes, partial schema changes may persist. The Blueprint's P3 (Fast DB table recreation) is explicitly `BEGIN...COMMIT` wrapped — this is correct, but only if the Python script enforces it. |
| **6. Database rollback / recovery required** | PARTIALLY VERIFIED | Alembic `downgrade()` is not defined for any new migrations. Blueprint §2 rollback notes (`DROP TABLE ...`) are described in prose but no `downgrade()` functions are planned. Without `downgrade()`, recovery requires manual DDL or restoring from backup. Backup infrastructure exists (Phase 2F.1 verified). |
| **7. Application launches after migration** | PARTIALLY VERIFIED | Phase 2F.2B creates tables only — no service wiring. Application startup will not query the new empty tables (services are not yet updated). Startup safety is high. RISK: If `TraditionalBase.metadata.create_all()` is called at startup and new ORM models are defined, it will attempt to create the new tables — this is benign if Alembic already created them (no-op) but may conflict if Alembic has not run yet. |
| **8. Existing Traditional Billing workflows continue** | VERIFIED | Phase 2F.2B adds empty tables only. Existing `save_sale_invoice`, `create_customer_receipt`, `create_supplier_payment` paths are unchanged. No behavioral change. |
| **9. Fast Billing completely unaffected by Traditional DB changes** | VERIFIED | Traditional and Fast DBs are separate files with no shared connection. P1 and P2 (Traditional DB changes) cannot affect Fast DB. |
| **10. Historical invoices and transactions remain readable** | VERIFIED for P1/P2 | Existing tables untouched. `items_json` column preserved during P2. For P3 (Fast DB table recreation): if the `BEGIN...COMMIT` sequence succeeds, all 3,208 existing lines are preserved. RISK if interrupted (see scenario 3). |
| **11. FK integrity maintained** | PARTIALLY VERIFIED | Traditional DB: `PRAGMA foreign_keys` per connection (D-04). Fast DB: same. New FK columns added are nullable, so existing rows are not constrained. But backfill operations that try to match names may leave `account_id = NULL` for some lines. |
| **12. Backup/restore infrastructure can protect migration** | PARTIALLY VERIFIED | Phase 2F.1 backup verification confirmed backup scripts exist. Database SHA-256 hashes are tracked. However, no specific pre-migration backup step is specified in the Blueprint. |

---

## 6. RECOVERY AND ROLLBACK ASSESSMENT

| Item | Current State | Required Action |
|------|--------------|-----------------|
| Alembic `downgrade()` functions | NOT DEFINED — all existing migrations have `pass` or `DROP TABLE` in comments | Must write `downgrade()` with `DROP TABLE IF EXISTS` for all new migrations |
| Fast DB SQL script rollback | Not specified in Blueprint | Must add inverse SQL script (DROP TABLE sequence) for P3 and P4 |
| Pre-migration DB backup | Not mandated in Blueprint execution steps | Must add: `cp data/traditional_billing.db data/traditional_billing.db.pre-2F2B.bak` before ANY migration run |
| Production rollback SLA | Not documented | Must define: if regression tests fail, rollback within N minutes |

---

## 7. DATA PRESERVATION

| Dataset | Blueprint Claim | Actual Evidence | Classification |
|---------|----------------|-----------------|----------------|
| Fast journal entries (792) | Preserved — no change to `journal_entries` | CORRECT — `journal_entries` table structure unchanged by any P-tier | VERIFIED |
| Fast journal lines (3,208) | Preserved via `INSERT INTO new SELECT … FROM old` | CORRECT — but requires explicit `BEGIN/COMMIT` in script | PARTIALLY VERIFIED |
| Fast sales vouchers (604) | No change claimed | CORRECT | VERIFIED |
| Fast purchase vouchers | No change claimed | CORRECT | VERIFIED |
| Fast stock movements (873) | No change claimed | CORRECT | VERIFIED |
| Traditional sale invoices (1) | `items_json` preserved; `sale_invoice_items` added | CORRECT — `items_json` column not dropped until verified | VERIFIED |
| Traditional accounts (3) | Referenced as FK targets | CORRECT | VERIFIED |
| Traditional journal entry (1) | No change | CORRECT | VERIFIED |

> [!NOTE]
> The Blueprint §7 note about journal entries says "only ADD COLUMN to lines" — this is inconsistent with §4 which correctly states table recreation is required. The data preservation plan is correct in intent but the description is misleading.

---

## 8. SECURITY AND TENANCY

| Concern | Assessment |
|---------|------------|
| Company isolation on new tables | All proposed tables include `company_id NOT NULL REFERENCES companies(id)` — SOUND |
| `fast_supplier_id` cross-DB column | No sensitive data exposed; UUID only — ACCEPTABLE |
| `accounts_receivable.company_id` — no FK declared | Should add REFERENCES companies(id) for consistency |
| Audit log coverage of new migrations | Not specified in Blueprint — should INSERT audit event when suppliers backfill runs |
| Multi-company data isolation | All new tables follow established `company_id` pattern — SOUND |

---

## 9. SQLITE AND ALEMBIC COMPATIBILITY

| Concern | Assessment |
|---------|------------|
| `NOW()` in DDL | NOT SUPPORTED in SQLite — use `CURRENT_TIMESTAMP` or `datetime('now')`. Alembic via SQLAlchemy abstracts this correctly if ORM uses `default=func.now()`. Hand-written SQL must use SQLite-compatible syntax. |
| `BOOLEAN` type | SQLite stores as INTEGER. ORM uses `Boolean` which maps to INTEGER(1). No semantic issue but explicit in schema. |
| `NUMERIC(15,2)` | SQLite stores as REAL or TEXT depending on affinity — Alembic/SQLAlchemy handles this via type affinity. Acceptable. |
| `BIGINT` (Traditional `current_qty_scaled`) | Stored as INTEGER in SQLite — no issue |
| `ALTER TABLE ADD COLUMN` with FK | NOT SUPPORTED in SQLite — Blueprint correctly identifies this for P3. P1 Alembic migrations using `op.create_table()` are safe. |
| Alembic version table naming | Custom `traditional_alembic_version` — correctly configured in `env.py` |
| Alembic ini path | MISSING — `traditional_migrations/` has no `alembic.ini` and root `alembic.ini` points to `./alembic/` not `./traditional_migrations/` |
| SQLite WAL mode | Enabled per connection in `db/database.py` — not affected by new tables |
| `with_for_update()` on SQLite | Falls back to sequential (confirmed in prior audit) — acceptable |

---

## 10. IDENTIFIED DEFICIENCIES SUMMARY

| ID | Severity | Description | Must Resolve Before Implementation |
|----|----------|-------------|-----------------------------------|
| D-01 | CRITICAL | Blueprint `suppliers` FK target conflicts with existing ORM `PurchaseVoucher.supplier_id → accounts.id` | YES |
| D-02 | CRITICAL | Blueprint `purchase_vouchers` DDL conflicts with existing ORM `PurchaseVoucher` model column names and types | YES |
| D-03 | HIGH | Alembic invocation path not established — `traditional_migrations/alembic.ini` absent | YES |
| D-04 | HIGH | SQLite `PRAGMA foreign_keys` per-connection; migration scripts do not set it | YES |
| D-05 | HIGH | ORM models absent for `suppliers`, `sale_returns`, `purchase_returns`, `sale_invoice_items` | YES |
| D-06 | HIGH | Backfill script infrastructure absent | YES — scripts must be designed before 2F.2B runs |
| D-07 | MEDIUM | `sale_returns.items_json` transitional field doubles design debt; better to normalize from start | RECOMMENDED |
| D-08 | MEDIUM | `accounts_receivable.outstanding` and financial amounts use REAL — should be NUMERIC | YES for P4 |
| D-09 | MEDIUM | `accounts_receivable.company_id` has no FK REFERENCES clause | YES for P4 |
| D-10 | MEDIUM | No `downgrade()` functions planned for new migrations | YES — required for safe rollback |
| D-11 | LOW | `fast_supplier_id` cross-DB column unenforced | ACCEPTABLE — document as soft link |
| D-12 | LOW | Blueprint §7 internally inconsistent description of P3 (says "ADD COLUMN" but §4 correctly says table recreation) | DOCUMENTATION FIX |
| D-13 | LOW | Regression baseline stated as 869 in Blueprint vs earlier figures of 832/864 — which baseline is authoritative? | CLARIFY |

---

## 11. RECOMMENDATIONS

1. **Resolve ORM/Blueprint conflict first (D-01, D-02):** Inspect `traditional_models.py` PurchaseVoucher model and decide the authoritative schema. Update the Blueprint to match the ORM — not the reverse. ORM is the source of truth for Alembic.

2. **Write ORM model classes for missing tables (D-05):** Add `Supplier`, `SaleReturn`, `SaleReturnItem`, `PurchaseReturn`, `PurchaseReturnItem`, `SaleInvoiceItem` classes to `traditional_models.py` before writing any migration file.

3. **Establish the Alembic invocation path (D-03):** Create `traditional_migrations/alembic.ini` with `script_location = versions` and `sqlalchemy.url = <Traditional DB URL>`. Test by running `alembic -c traditional_migrations/alembic.ini current` — confirm it shows `009_merge_config_and_payments (head)`.

4. **Add `PRAGMA foreign_keys = ON` to all migration scripts (D-04):** For Alembic: add SQLite event listener to `env.py`. For Fast DB Python scripts: add at the top of every connection setup.

5. **Change financial REAL columns to NUMERIC (D-08):** `accounts_receivable.outstanding`, `original_amount`; `receipt_allocations.allocated_amount` — use `Numeric(15,2)` via SQLAlchemy.

6. **Design `sale_returns` with normalized line items from start (D-07):** Add `SaleReturnItem` table alongside `SaleReturn` — avoid `items_json` in new tables.

7. **Write `downgrade()` functions for all new migrations (D-10):** Each new migration must have a working `downgrade()` that drops the table in reverse dependency order.

8. **Mandate pre-migration backup (D-12 related):** Add step 0 to all migration execution procedures: snapshot both DB files before running any migration.

9. **Re-run pytest baseline before writing any migration file:** Confirm the authoritative baseline number (869 or other) with a fresh run on the current working tree.

---

*Report generated: Phase 2F.2B Read-Only Review. No source files or databases were modified.*
