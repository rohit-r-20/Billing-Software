# PHASE 2F.2B — ROADMAP VALIDATION
**Project:** Alpha Billing V2 — Anti-Matrix  
**Phase:** 2F.2B — Migration Blueprint & Roadmap Review Gate  
**Report:** C of 3 — Roadmap Validation  
**Status:** REVIEW COMPLETE  
**Date:** 2026-11-26  

> [!IMPORTANT]
> This is a read-only validation document. No source files, migration files, database schemas, or databases were modified during this review. The proposed roadmap requires corrections before Phase 2F.2B implementation can be authorized.

---

## 1. VALIDATED MILESTONE SEQUENCE

### 1.1 Overall Assessment

The four-stage roadmap (2F.2B → 2F.2C → 2F.2D → 2F.2E) is **sound in its broad ordering** — schema-first, then service wiring, then end-to-end reconciliation. However, several workstreams within stages are prematurely scheduled, and one stage (2F.2D) attempts too much in a single authorization window.

The recommended overall sequence is preserved with the following corrections:

```mermaid
flowchart LR
    A["2F.2B\nData Model Foundation\n🔧 CORRECTIONS REQUIRED"] --> B["2F.2C\nSales-to-GL\n(Traditional + Fast AR)\n🔒 AWAITING 2F.2B"]
    B --> C["2F.2D-α\nPurchase Journal Fix\n+ Traditional Purchase Routing\n🔒 AWAITING 2F.2C"]
    C --> D["2F.2D-β\nAR Receipt Allocation\n+ Supplier Ledger Unification\n🔒 AWAITING 2F.2D-α"]
    D --> E["2F.2E\nReconciliation & Hardening\n🔒 AWAITING 2F.2D-β"]
```

> [!NOTE]
> Phase 2F.2D should be **split** into 2F.2D-α (purchase journal and routing fixes) and 2F.2D-β (AR receipts and supplier ledger unification). This is recommended, not mandatory. The rationale is explained in §5.

---

## 2. PRE-IMPLEMENTATION PREREQUISITES (BEFORE ANY 2F.2B WORK)

The following prerequisites must be completed and verified before Phase 2F.2B begins. These are not part of the roadmap itself — they are preconditions:

| # | Prerequisite | Owner | Verification |
|---|-------------|-------|-------------|
| PRE-01 | Resolve ORM/Blueprint conflict: decide authoritative `purchase_vouchers` schema (ORM vs Blueprint DDL) | Architecture review | Written decision recorded |
| PRE-02 | Update Blueprint DDL to match ORM exactly (or update ORM to match Blueprint) | Schema owner | No column name or type discrepancies |
| PRE-03 | Correct all Blueprint references from `sale_invoices` to `sales_invoices` | Documentation | Grep confirms zero `sale_invoices` (singular) occurrences |
| PRE-04 | Create `traditional_migrations/alembic.ini` with correct `script_location` | Infrastructure | `alembic -c traditional_migrations/alembic.ini current` → `009_merge_config_and_payments (head)` |
| PRE-05 | Add SQLite PRAGMA FK event listener to `env.py` for migration connections | Infrastructure | Verified in `env.py` |
| PRE-06 | Add ORM model classes to `traditional_models.py` for `Supplier`, `SaleReturn`, `SaleReturnItem`, `PurchaseReturn`, `PurchaseReturnItem`, `SaleInvoiceItem` | Development | `alembic revision --autogenerate` detects all 6 missing tables |
| PRE-07 | Re-run pytest baseline on current working tree; record exact result | QA | Actual count recorded as Phase 2F.2B gating baseline |
| PRE-08 | Take SHA-256 snapshot of both DB files and record as pre-2F.2B baseline | Operations | `shasum -a 256 data/*.db` output recorded |
| PRE-09 | Design and test backfill scripts on a copy of Traditional DB | Development | Zero discrepancies in verification queries |

---

## 3. PHASE 2F.2B — DATA MODEL FOUNDATION (CORRECTED SCOPE)

### 3.1 Revised Objective

Create the missing database tables by generating Alembic migrations from the authoritative ORM models (after prerequisites are met), and backfill existing data into normalized structures. No service logic is changed.

### 3.2 Corrected Sub-Task Sequence

The Blueprint combines multiple tables into unordered Alembic migrations. The recommended sequence respects FK dependency order:

| Step | Migration | Tables Created | Dependency |
|------|-----------|---------------|-----------|
| 2F.2B-1 | `010_add_suppliers` | `suppliers` | None — first new table |
| 2F.2B-2 | `011_add_purchase_tables` | `purchase_vouchers`, `purchase_voucher_items`, `purchase_price_history` | `suppliers` |
| 2F.2B-3 | `012_add_return_tables` | `sale_returns`, `sale_return_items`, `purchase_returns`, `purchase_return_items` | `sales_invoices`, `purchase_vouchers`, `suppliers` |
| 2F.2B-4 | `013_add_sale_invoice_items` | `sale_invoice_items` | `sales_invoices` |
| 2F.2B-5 | Python script (Fast DB) | `accounts_receivable`, `receipt_allocations` (P4) | Fast DB `accounts`, `sales_vouchers` — NUMERIC amounts |
| 2F.2B-6 | Python script (Fast DB) | Add `account_id` column to `journal_entry_lines` (P3) | Fast DB `accounts` |
| 2F.2B-7 | Backfill script | Populate `suppliers` from Creditor accounts | After 2F.2B-1 |
| 2F.2B-8 | Backfill script | Populate `sale_invoice_items` from `items_json` | After 2F.2B-4 |

> [!IMPORTANT]
> Steps 2F.2B-5 and 2F.2B-6 (Fast DB changes) are **schema-only** in this phase — no service wiring yet. The `accounts_receivable` and `account_id` columns are created empty; application code that uses them is wired in Phase 2F.2C/D.

### 3.3 Required Acceptance Tests for Phase 2F.2B

**Before closing Phase 2F.2B, ALL of the following must be true:**

| Test | Method | Required Result |
|------|--------|-----------------|
| All Traditional migrations applied | `alembic -c traditional_migrations/alembic.ini current` | Shows `013_add_sale_invoice_items (head)` |
| All new Traditional tables exist | `sqlite3 data/traditional_billing.db ".tables"` | Shows all 8+ new tables |
| All new Fast DB tables exist | `sqlite3 data/anti_matrix_billing.db ".tables"` | Shows `accounts_receivable`, `receipt_allocations` |
| `journal_entry_lines` has `account_id` column | `PRAGMA table_info(journal_entry_lines)` | Column `account_id` present, nullable |
| `account_id` values all NULL (pre-backfill) | `SELECT COUNT(*) FROM journal_entry_lines WHERE account_id IS NOT NULL` | 0 — backfill deferred to 2F.2E |
| `sale_invoice_items` backfill correct | Verification query (see Blueprint §3.1) | 0 discrepancy rows |
| `suppliers` backfill correct | All Creditor accounts have a `suppliers` row | Verification query passes |
| All existing tests pass | `pytest -q` | ≥ [PRE-07 baseline] passed, 0 regressions |
| Traditional workflows unaffected | Manual or automated smoke test of `save_sale_invoice`, `create_supplier_payment` | No errors |
| Fast workflows unaffected | Manual or automated smoke test of `create_sale_invoice`, `create_purchase_voucher` | No errors |
| Fast DB SHA-256 unchanged (P3 aside) | `shasum -a 256 data/anti_matrix_billing.db` | Changed only by P3/P5 schema additions — record new post-migration hash |
| Traditional DB SHA-256 changed and recorded | `shasum -a 256 data/traditional_billing.db` | Record new hash as Phase 2F.2B baseline |
| Alembic downgrade tested | `alembic -c traditional_migrations/alembic.ini downgrade -4` on TEST copy | Drops all 4 new migrations successfully; original tables intact |

### 3.4 Approval Gate for 2F.2B → 2F.2C

Owner must review and explicitly approve:
1. All 13 acceptance tests above passed
2. New DB schema screenshots or inspection output
3. `pytest -q` output showing zero regressions
4. Downgrade test result on a disposable copy
5. Updated SHA-256 baseline for both databases recorded

---

## 4. PHASE 2F.2C — SALES-TO-GL UNIFICATION (VALIDATED)

### 4.1 Prerequisite Verification

Before Phase 2F.2C begins:
- Phase 2F.2B acceptance tests all passed
- All 6 new Traditional ORM models exist and their tables are confirmed in Traditional DB
- `sale_invoice_items` backfill verified (zero discrepancies)
- `accounts_receivable` and `receipt_allocations` tables exist in Fast DB (empty)

### 4.2 Scope Validation

The Blueprint's 2F.2C scope is **sound**. Three workstreams:

| Workstream | Assessment | Risk |
|-----------|-----------|------|
| C1 — Traditional sales GL posting | CORRECT — calls `TraditionalInventoryService` and `TraditionalAccountingService` inside same `session_scope` | HIGH — atomicity must be maintained; session must commit all three operations (invoice + stock + journal) or roll back all |
| C2 — Traditional sales return | CORRECT — depends on `sale_returns` table (from 2F.2B) | HIGH — requires new `SaleReturn` ORM service |
| C3 — Fast billing AR for credit sales | CORRECT — conditional on `payment_mode`; `accounts_receivable` table exists from 2F.2B | HIGH — must not break cash sale behavior |

### 4.3 Additional 2F.2C Prerequisite (Not in Blueprint)

The Blueprint does not specify that **system account rows** must exist in Fast DB `accounts` table before the AR journal can post. For credit sales, the Debtor DR journal line needs `account_id` to reference an `accounts` row. If the customer account does not exist in `accounts`, the FK insert will fail.

**Recommendation:** 2F.2C service changes must handle the case where `account_id` exists in `accounts` (use it) vs. where only a free-text `party_name` exists (create a stub account or use `account_name` TEXT fallback).

### 4.4 Required Acceptance Tests for Phase 2F.2C

| Test | Required Result |
|------|----------------|
| Traditional sale: `journal_entries` row inserted | Correct DR/CR amounts, narration, company_id |
| Traditional sale: `stock_balances.current_qty_scaled` reduced | Quantity × 1000 deducted |
| Traditional sale: `sale_invoice_items` rows inserted | Match `items_json` items |
| Traditional sale return: `sale_returns` + `sale_return_items` created | Stock restored; reversal journal posted |
| Fast credit sale: `accounts_receivable` row | `outstanding = total_amount`, `status = 'OPEN'`, `payment_status = 'CREDIT'` |
| Fast cash sale: NO `accounts_receivable` row | `payment_status = 'PAID'` as before |
| Existing Fast cash sale tests: UNCHANGED | Zero regressions in `test_p2a_master_workspaces.py` |
| `pytest -q` | Zero regressions vs 2F.2B baseline |

### 4.5 Approval Gate for 2F.2C → 2F.2D

Owner must approve all 2F.2C acceptance tests before 2F.2D begins.

---

## 5. PHASE 2F.2D — PURCHASE-TO-PAY UNIFICATION (RECOMMEND SPLIT)

### 5.1 Recommended Split into 2F.2D-α and 2F.2D-β

The Blueprint's Phase 2F.2D contains **five workstreams** (D1 through D5) spanning two different risk levels:
- **D1–D4** (purchase journal fix, Traditional routing, routing alignment, Traditional purchase return) — Backend service changes with HIGH regression risk
- **D5** (Fast AR receipt allocation) — Depends on D1–D4 being stable and also depends on Phase 2F.2C AR tables being populated

**Recommended split:**

**Phase 2F.2D-α:** Workstreams D1, D2, D3, D4 only  
**Phase 2F.2D-β:** Workstream D5 only (AR receipt allocation)

**Rationale:** D5 requires that:
- `accounts_receivable` has real data (credit sales posted in 2F.2C)
- `receipt_allocations` table is properly linked
- The Fast billing receipt pathway exists and is tested

Combining D1–D5 into one authorization window creates a single large change with 5+ modified files and very high regression surface. Splitting allows the purchase-side fixes to be verified before the AR receipt allocation is wired.

### 5.2 Phase 2F.2D-α Scope

| Workstream | Assessment |
|-----------|-----------|
| D1 — Remove journal `try/except` swallow | CORRECT — but must ensure exceptions are caught at the bridge layer, not silently dropped at the UI |
| D2 — Route Traditional purchases to Traditional tables | HIGH RISK — changes `_get_db_and_company_id()` behavior; regression risk is highest of all workstreams |
| D3 — Align routing order (SupplierService vs PurchaseService) | MUST resolve the direction (both Fast-first OR both Traditional-first) with explicit rationale before coding |
| D4 — Traditional purchase return | Depends on `purchase_returns` table from 2F.2B — SOUND |

**Additional prerequisite for D1:** Before removing the `try/except` from `create_purchase_voucher`, confirm that the UI/bridge caller handles Python exceptions gracefully. If the bridge does not catch exceptions, removing the swallow will cause the UI to freeze or show uncaught errors.

### 5.3 Phase 2F.2D-β Scope

| Workstream | Assessment |
|-----------|-----------|
| D5 — Customer receipt AR allocation | Depends on 2F.2C AR rows existing; depends on 2F.2D-α purchase workflow stability |

### 5.4 Required Acceptance Tests for Phase 2F.2D-α

| Test | Required Result |
|------|----------------|
| Fast purchase journal failure → transaction rollback | Orphaned purchase voucher NOT created when journal fails |
| Fast purchase journal failure → UI shows error | UI receives error response; no silent failure |
| Traditional purchase: `purchase_vouchers` row in Traditional DB | Not in Fast DB for Traditional company |
| Traditional purchase: `journal_entries` posted via `TraditionalAccountingService` | Correct DR Purchase + DR GST + CR Supplier amounts |
| Traditional purchase return: `purchase_returns` row | Stock reversed; GL reversed |
| `SupplierService` and `PurchaseService` resolve same company to same DB | No company found in Fast for a Traditional company and vice versa |
| Existing Fast purchase tests: UNCHANGED | Zero regressions in `test_p2b_voucher_workspaces.py` |
| `pytest -q` | Zero regressions vs 2F.2C baseline |

### 5.5 Required Acceptance Tests for Phase 2F.2D-β

| Test | Required Result |
|------|----------------|
| Customer receipt: `receipt_allocations` row inserted | `allocated_amount ≤ outstanding` |
| `accounts_receivable.outstanding` reduced by allocated amount | Correct subtraction |
| `accounts_receivable.status` → `'PARTIAL'` or `'CLOSED'` as appropriate | Correct status transition |
| Over-allocation rejected | Attempting to allocate more than `outstanding` raises an error |
| `pytest -q` | Zero regressions vs 2F.2D-α baseline |

### 5.6 Approval Gates

| Gate | Condition |
|------|-----------|
| 2F.2D-α → 2F.2D-β | All 2F.2D-α acceptance tests passed and owner approved |
| 2F.2D-β → 2F.2E | All 2F.2D-β acceptance tests passed and owner approved |

---

## 6. PHASE 2F.2E — RECONCILIATION AND HARDENING (VALIDATED)

### 6.1 Scope Assessment

| Task | Assessment |
|------|-----------|
| Fast `journal_entry_lines.account_id` backfill | COMPLEX — 3,208 rows; party name matching may be ambiguous for historical data. Requires decision on handling unmatched lines (keep NULL vs. reject). |
| Fast system accounts creation | PREREQUISITE for backfill — must create `accounts` rows for "Sales Account", "Purchase Account", etc. before backfilling. Ensure no `UNIQUE` constraint violations if system accounts already partially exist. |
| Supplier entity consolidation | COMPLEX — `fast_supplier_id` linkage requires case-insensitive name matching across two DBs. High manual review risk. |
| `accounts.current_balance` live update | SIGNIFICANT BEHAVIORAL CHANGE — this modifies the `create_sale_invoice` and `create_purchase_voucher` paths. Must be in a separate, clearly scoped authorization. Consider whether this belongs in 2F.2E or a separate 2F.2F milestone. |
| End-to-end reconciliation test | SOUND — should be a comprehensive automated test suite |

### 6.2 Recommended Split: `accounts.current_balance` Update

The task "Compute running balance from journal lines; update on each transaction" is a **behavioral change to core transaction paths**. It is not a "reconciliation" task — it modifies `create_sale_invoice` and `create_purchase_voucher` atomicity boundaries. This should be treated as a separate authorized workstream (possibly Phase 2F.2F) rather than bundled into 2F.2E hardening.

### 6.3 Required Acceptance Tests for Phase 2F.2E

| Test | Required Result |
|------|----------------|
| All Fast `journal_entry_lines` have non-null `account_id` | `SELECT COUNT(*) WHERE account_id IS NULL` = 0 |
| Trial Balance by `account_id` matches by `account_name` | Zero discrepancy query returns 0 rows |
| All system accounts exist in Fast `accounts` | Query for each hard-coded name returns exactly 1 row per company |
| End-to-end sale cycle | Invoice → AR → Receipt → AR closed → journal balanced |
| End-to-end purchase cycle | Voucher → GL → Supplier balance → Payment → settled |
| `pytest -q` | Zero regressions vs 2F.2D-β baseline |
| DB SHA-256 baseline updated and recorded | New post-2F.2E hashes documented |

---

## 7. DEPENDENCY CONFLICTS AND MISSING PREREQUISITES

| Issue | Affects | Recommendation |
|-------|---------|----------------|
| ORM/Blueprint schema conflict (RR-C-01, RR-C-02) | 2F.2B — cannot start until resolved | Resolve in pre-implementation review (PRE-01, PRE-02) |
| `sale_invoices` vs `sales_invoices` table name | 2F.2B, 2F.2C — migrations will fail | Correct all Blueprint references before writing migration files |
| Alembic ini path missing | 2F.2B — Alembic cannot run | Create `traditional_migrations/alembic.ini` as PRE-04 |
| ORM models missing for 4 tables | 2F.2B — `--autogenerate` won't detect tables | Add ORM models as PRE-06 |
| `downgrade()` not planned | 2F.2B through 2F.2E — no rollback | Write for all migrations as part of migration files (RR-H-06) |
| Bridge exception handling for D1 | 2F.2D-α — removing `try/except` could break UI | Confirm bridge handles exceptions before D1 |
| System accounts for Fast AR | 2F.2C — credit sale journal needs `account_id` | Pre-create system accounts in Fast DB as part of 2F.2C scope |
| `accounts.current_balance` update scope | 2F.2E — behavioral change bundled into reconciliation | Split into separate authorized milestone |

---

## 8. RECOMMENDED CORRECTIONS TO EXISTING ROADMAP

The following changes are recommended to the `PHASE_2F_2A_IMPLEMENTATION_ROADMAP.md`:

| Item | Current State | Recommended Correction |
|------|--------------|------------------------|
| Phase 2F.2B scope | Combines all priority tiers | Add pre-implementation prerequisites section (PRE-01 through PRE-09) before any 2F.2B work |
| Phase 2F.2B sub-task order | Unordered | Specify FK-dependency-ordered migration sequence (010 → 011 → 012 → 013) |
| Phase 2F.2C | No mention of system accounts prerequisite | Add: "Create Fast DB system account rows for all hard-coded account name strings before service wiring" |
| Phase 2F.2D | Five workstreams in one phase | Split into 2F.2D-α (D1–D4) and 2F.2D-β (D5); separate authorization gates |
| Phase 2F.2E | Includes `accounts.current_balance` live update | Move `current_balance` update to a separate Phase 2F.2F milestone |
| All phases | No `downgrade()` in acceptance criteria | Add: "Alembic downgrade tested on disposable DB copy" to each phase's acceptance tests |
| All phases | No pre-migration backup step | Add: "Snapshot both DB files before migration" as first step of every phase |
| Regression baseline | "869 passed" asserted without fresh run | Change to: "Re-confirmed baseline from PRE-07; zero regressions vs. that baseline" |

---

## 9. REQUIRED APPROVAL GATES (REVISED)

| Gate | Before Proceeding To | Required Evidence |
|------|---------------------|------------------|
| Design Review Approval | Phase 2F.2B Implementation | Owner approves this review document (C of 3) + design review (A of 3) |
| Prerequisites Complete | First 2F.2B migration file written | PRE-01 through PRE-09 all verified |
| 2F.2B → 2F.2C | Phase 2F.2C service changes | All 13 2F.2B acceptance tests passed; owner written approval |
| 2F.2C → 2F.2D-α | Phase 2F.2D-α service changes | All 2F.2C acceptance tests passed; owner written approval |
| 2F.2D-α → 2F.2D-β | Phase 2F.2D-β | All 2F.2D-α acceptance tests passed; owner written approval |
| 2F.2D-β → 2F.2E | Phase 2F.2E | All 2F.2D-β acceptance tests passed; owner written approval |
| 2F.2E → Production | Production deployment | All end-to-end tests passed; owner written approval; production backup verified |

---

## 10. FINAL READINESS ASSESSMENT

| Dimension | Status | Notes |
|-----------|--------|-------|
| Blueprint conceptual design | ✅ SOUND | Priority ordering, isolation model, Alembic choice |
| Blueprint DDL accuracy | ❌ CORRECTIONS REQUIRED | Column names, types, FK targets conflict with ORM |
| ORM model completeness | ❌ CORRECTIONS REQUIRED | 4 models missing; 1 model (PurchaseVoucher) has FK conflict |
| Alembic infrastructure | ❌ CORRECTIONS REQUIRED | `traditional_migrations/alembic.ini` absent |
| Migration safety | ⚠️ PARTIALLY READY | PRAGMA FK, `downgrade()`, and `NOW()` syntax issues |
| Backfill scripts | ❌ NOT READY | Not designed |
| Regression baseline | ⚠️ NEEDS RECONFIRMATION | Must re-run before 2F.2B starts |
| Roadmap sequencing | ✅ BROADLY SOUND | Recommend 2F.2D split; extract `current_balance` update |
| Phase 2F.2B authorization | 🔒 NOT YET SAFE | 11 blockers must be resolved first |

---

*Report generated: Phase 2F.2B Read-Only Roadmap Validation. No source files or databases were modified.*
