# PHASE 2F.2A — IMPLEMENTATION ROADMAP
**Project:** Alpha Billing V2 — Anti-Matrix  
**Phase:** 2F.2A — Read-Only Architecture Assessment  
**Report:** 6 of 6 — Implementation Roadmap  
**Status:** FINAL — PLANNING ONLY  
**Date:** 2026-11-26  

> [!IMPORTANT]
> This is a **planning document only**. No implementation has begun. Each stage requires explicit written authorization before work starts. The user must approve each stage before it proceeds.

---

## 1. STAGE OVERVIEW

```mermaid
flowchart LR
    A["Phase 2F.2A\nArchitecture Audit\n✅ COMPLETE"] --> B["Phase 2F.2B\nData Model Foundation\n🔒 AWAITING AUTH"]
    B --> C["Phase 2F.2C\nSales-to-GL Unification\n🔒 AWAITING AUTH"]
    C --> D["Phase 2F.2D\nPurchase-to-Pay Unification\n🔒 AWAITING AUTH"]
    D --> E["Phase 2F.2E\nReconciliation & Hardening\n🔒 AWAITING AUTH"]

    style A fill:#d4edda
    style B fill:#fff3cd
    style C fill:#fff3cd
    style D fill:#fff3cd
    style E fill:#fff3cd
```

---

## 2. PHASE 2F.2B — DATA MODEL FOUNDATION

### Objective
Create the missing database tables identified in the Migration Blueprint (Report 5). No service logic is changed in this stage — tables are created empty and ready for Phase 2F.2C/D wiring.

### Prerequisites
- Phase 2F.2A audit reports approved
- Explicit written authorization from owner
- Full pytest baseline re-confirmed: 869 passed, 15 skipped

### Scope

| Sub-task | Target DB | Migration File Location |
|----------|-----------|------------------------|
| Create Traditional `suppliers` table | Traditional DB | `traditional_migrations/versions/` (Alembic) |
| Create Traditional `purchase_vouchers` table | Traditional DB | `traditional_migrations/versions/` (Alembic) |
| Create Traditional `purchase_voucher_items` table | Traditional DB | `traditional_migrations/versions/` (Alembic) |
| Create Traditional `sale_returns` table | Traditional DB | `traditional_migrations/versions/` (Alembic) |
| Create Traditional `purchase_returns` table | Traditional DB | `traditional_migrations/versions/` (Alembic) |
| Create Traditional `sale_invoice_items` table | Traditional DB | `traditional_migrations/versions/` (Alembic) |
| Backfill `suppliers` from existing Creditor accounts | Traditional DB | Python backfill script |
| Backfill `sale_invoice_items` from `items_json` | Traditional DB | Python backfill script |

### Files to Create/Modify

| File | Change |
|------|--------|
| `traditional_migrations/versions/<hash>_add_suppliers_table.py` | New Alembic migration |
| `traditional_migrations/versions/<hash>_add_purchase_vouchers.py` | New Alembic migration |
| `traditional_migrations/versions/<hash>_add_return_tables.py` | New Alembic migration |
| `traditional_migrations/versions/<hash>_add_sale_invoice_items.py` | New Alembic migration |
| `scripts/backfill_traditional_suppliers.py` | New backfill script |
| `scripts/backfill_sale_invoice_items.py` | New backfill script |

### Test Acceptance Criteria
- All new Alembic migrations run without error on a test copy of `traditional_billing.db`
- All new tables confirmed by `sqlite3 / psql \dt` inspection
- Backfill scripts run; zero discrepancies in verification queries (see Report 5 §7)
- `pytest -q` result: ≥ 869 passed, ≤ 15 skipped, 0 errors
- Production databases SHA-256 unchanged (compare vs. `bdd99c65…` and `bd75b7ef…`)

### Complexity Estimate
**Medium** — Pure schema additions. No service logic changes. Risk is backfill parsing of `items_json` TEXT.

---

## 3. PHASE 2F.2C — SALES-TO-GL UNIFICATION

### Objective
Wire Traditional `save_sale_invoice` to post inventory deduction and accounting journal. Fix Fast billing credit sales to create AR entries instead of hardcoded `'PAID'` status.

### Prerequisites
- Phase 2F.2B complete and approved
- All 2F.2B acceptance criteria met

### Scope

#### Workstream C1 — Traditional Sales GL Posting
| Fix | File | Method | Action |
|-----|------|--------|--------|
| Call `TraditionalInventoryService` on save | `services/traditional_product_service.py` | `save_sale_invoice` | Add inventory deduction call after voucher insert, inside same `session_scope` |
| Call `TraditionalAccountingService.record_journal` on save | `services/traditional_product_service.py` | `save_sale_invoice` | Add DR Debtor/Cash CR Sales+GST journal inside same `session_scope` |
| Use `sale_invoice_items` rows | `services/traditional_product_service.py` | `save_sale_invoice` | Insert `SaleInvoiceItem` rows instead of / alongside `items_json` |

#### Workstream C2 — Traditional Sales Return
| Fix | File | Method | Action |
|-----|------|--------|--------|
| Implement `save_sale_return` | `services/traditional_product_service.py` | New method | Insert `sale_returns` row; call inventory reversal; post reversal journal |

#### Workstream C3 — Fast Billing AR for Credit Sales
| Fix | File | Method | Action |
|-----|------|--------|--------|
| Credit sales: set `payment_status='CREDIT'` | `services/billing_service.py` | `create_sale_invoice` | Conditional on `payment_mode='CREDIT'` |
| INSERT `accounts_receivable` row | `services/billing_service.py` | `create_sale_invoice` | For credit sales only; `outstanding = total_amount` |
| Post Debtor DR journal for credit sales | `services/billing_service.py` | `create_sale_invoice` | Replace Cash/Bank debit with Debtor account debit |

### Files to Create/Modify
| File | Change |
|------|--------|
| `services/traditional_product_service.py` | Modify `save_sale_invoice`; add `save_sale_return` |
| `services/billing_service.py` | Modify `create_sale_invoice` for AR |
| `tests/traditional/test_traditional_sales_gl.py` | New test: verify GL journal on Traditional sale |
| `tests/traditional/test_traditional_sales_return.py` | New test: verify Traditional sale return reversal |
| `tests/test_p2a_master_workspaces.py` | Verify existing tests still pass |

### Test Acceptance Criteria
- Traditional sale invoice: `journal_entries` row inserted with correct DR/CR
- Traditional sale invoice: `sale_invoice_items` rows match `items_json` items
- Traditional sale invoice: `stock_balances.current_stock` reduced by invoice qty
- Traditional sale return: `sale_returns` row created; stock restored; reversal journal posted
- Fast credit sale: `accounts_receivable` row with `outstanding = total_amount`; `payment_status = 'CREDIT'`
- Fast cash sale: behavior unchanged (`payment_status = 'PAID'`, no AR row)
- `pytest -q` result: ≥ 869 passed original tests, 0 regressions

### Complexity Estimate
**High** — Modifies core transaction logic. Atomicity must be maintained. Edge cases: partial items, zero-GST items, intra/inter-state calculation.

---

## 4. PHASE 2F.2D — PURCHASE-TO-PAY UNIFICATION

### Objective
Route Traditional company purchases to Traditional `purchase_vouchers` table. Fix Fast purchase journal `try/except` silent failure. Implement Fast bill-by-bill payment allocation.

### Prerequisites
- Phase 2F.2C complete and approved

### Scope

#### Workstream D1 — Fix Fast Purchase Journal Silent Failure
| Fix | File | Method | Action |
|-----|------|--------|--------|
| Remove journal `try/except` swallow | `services/purchase_service.py` | `create_purchase_voucher` Lines ~813–885 | Let journal exception propagate → rolls back entire transaction |

#### Workstream D2 — Traditional Purchase Voucher Routing
| Fix | File | Method | Action |
|-----|------|--------|--------|
| Detect Traditional company | `services/purchase_service.py` | `_get_db_and_company_id` | Add flag when company found in Traditional DB |
| Route Traditional purchases to Traditional tables | `services/purchase_service.py` | `create_purchase_voucher` | Write to `traditional_billing.db` `purchase_vouchers` when Traditional company |
| Traditional purchase GL posting | `services/purchase_service.py` | `create_purchase_voucher` | Call `TraditionalAccountingService.record_journal` for Traditional companies |

#### Workstream D3 — Align Routing Order
| Fix | File | Method | Action |
|-----|------|--------|--------|
| Align `SupplierService` routing to match `PurchaseService` | `services/supplier_service.py` | `_get_db_and_company_id` | Standardize to Fast-first OR Traditional-first consistently (both same order) |

#### Workstream D4 — Traditional Purchase Return
| Fix | File | Method | Action |
|-----|------|--------|--------|
| Implement Traditional `create_purchase_return` | `services/purchase_service.py` | New method (Traditional path) | Insert `purchase_returns` row; call inventory reversal; post reversal journal |

#### Workstream D5 — Fast AR Receipt Allocation
| Fix | File | Method | Action |
|-----|------|--------|--------|
| Customer receipt: reduce `accounts_receivable.outstanding` | `services/billing_service.py` | New/modified receipt method | INSERT `receipt_allocations`; UPDATE `accounts_receivable.outstanding` |

### Files to Create/Modify
| File | Change |
|------|--------|
| `services/purchase_service.py` | Fix try/except; Traditional routing; Traditional purchase return |
| `services/supplier_service.py` | Align routing order |
| `services/billing_service.py` | Receipt allocation |
| `tests/test_purchase_traditional_routing.py` | New tests |
| `tests/test_p2b_voucher_workspaces.py` | Verify existing tests still pass |

### Test Acceptance Criteria
- Fast purchase journal failure now triggers full transaction rollback (no orphaned voucher)
- Traditional company purchase: written to Traditional `purchase_vouchers`
- Traditional company purchase: `journal_entries` posted via `TraditionalAccountingService`
- Traditional company purchase return: `purchase_returns` row; stock reversed; GL reversed
- `SupplierService` and `PurchaseService` resolve same company to same DB
- Fast customer receipt: `receipt_allocations` row; `accounts_receivable.outstanding` reduced
- `pytest -q` result: ≥ 869 passed original tests, 0 regressions

### Complexity Estimate
**High** — Multi-service routing change. Highest regression risk of all stages.

---

## 5. PHASE 2F.2E — RECONCILIATION AND HARDENING

### Objective
Add DB-level journal balancing constraint (Fast), normalize Fast `journal_entry_lines.account_id`, and perform end-to-end reconciliation testing.

### Prerequisites
- Phase 2F.2D complete and approved

### Scope

| Task | Description |
|------|-------------|
| Fast `journal_entry_lines.account_id` backfill | Backfill 3,208 existing lines per Report 5 §4 |
| Fast system accounts creation | Create `accounts` rows for all hard-coded name strings |
| Supplier entity consolidation | Link Fast `suppliers.id` ↔ Traditional `accounts.id` via `fast_supplier_id` column |
| `accounts.current_balance` live update | Compute running balance from journal lines; update on each transaction |
| End-to-end reconciliation test | Sales → GL → AR → Receipt → AR closed; Purchase → GL → Supplier Balance → Payment → closed |
| Phase 2F regression report | Full pytest run; compare vs Phase 2E baseline |

### Test Acceptance Criteria
- All Fast `journal_entry_lines` have non-null `account_id`
- Trial Balance grouping by `account_id` matches grouping by `account_name` (zero discrepancy)
- End-to-end sales cycle test passes: invoice → AR → receipt → AR closed
- End-to-end purchase cycle test passes: voucher → GL → supplier balance → payment → settled
- `pytest -q` result: ≥ 869 passed original tests, 0 regressions
- Production DB SHA-256 matches approved post-migration baseline

### Complexity Estimate
**Medium** — Primarily data migration and test coverage. Core logic already in place from 2F.2C/D.

---

## 6. TEST COVERAGE MATRIX

| Workflow | Current Coverage | Target After 2F.2 | Priority Stage |
|----------|-----------------|-------------------|----------------|
| Fast sale — cash — journal posted | ✅ COVERED | Maintain | — |
| Fast sale — credit — AR created | ❌ MISSING | ✅ COVERED | 2F.2C |
| Fast sale return — stock + journal | ✅ COVERED | Maintain | — |
| Traditional sale — journal posted | ❌ MISSING | ✅ COVERED | 2F.2C |
| Traditional sale — stock deducted | ❌ MISSING | ✅ COVERED | 2F.2C |
| Traditional sale return | ❌ MISSING | ✅ COVERED | 2F.2C |
| Fast purchase — journal posted | ⚠️ PARTIAL (try/except masks) | ✅ COVERED | 2F.2D |
| Fast purchase return — stock + journal | ✅ COVERED | Maintain | — |
| Traditional purchase — voucher created | ❌ MISSING | ✅ COVERED | 2F.2D |
| Traditional purchase — journal posted | ❌ MISSING | ✅ COVERED | 2F.2D |
| Traditional purchase return | ❌ MISSING | ✅ COVERED | 2F.2D |
| Supplier ledger — Fast scalar balance | ⚠️ PARTIAL | ✅ COVERED | 2F.2D |
| Supplier ledger — Traditional GL balance | ⚠️ PARTIAL | ✅ COVERED | 2F.2D |
| Customer receipt — AR allocation | ❌ MISSING | ✅ COVERED | 2F.2D |
| Supplier payment — bill allocation | ⚠️ PARTIAL (Traditional only) | ✅ COVERED | 2F.2D |
| Fast Trial Balance — by account_id | ❌ MISSING | ✅ COVERED | 2F.2E |
| Traditional Trial Balance — by account_id | ⚠️ PARTIAL | ✅ COVERED | 2F.2E |
| Voucher sequence isolation (Fast/Trad) | ✅ COVERED | Maintain | — |
| DB cross-contamination proof | ✅ COVERED | Maintain | — |
| Negative stock guard | ⚠️ PARTIAL | Maintain + extend | 2F.2C |

**Legend:** ✅ COVERED | ⚠️ PARTIAL | ❌ MISSING

---

## 7. REGRESSION SUITE REQUIREMENT

After every future milestone, the following must pass before the milestone is closed:

```bash
cd "/Users/dhvira/Documents/ANTI - MATRIX/Billing"
pytest -q --tb=short 2>&1 | tail -5
```

**Required result:** `≥ 869 passed, 15 skipped, 0 errors`

**Standalone script verification (must run successfully):**
```bash
python tests/test_p215.py
python tests/test_p216.py
python tests/test_p29_gui_smoke.py
```

**DB integrity check (production DBs must remain unchanged until authorized migration):**
```bash
shasum -a 256 data/anti_matrix_billing.db data/traditional_billing.db
```
Expected: `bdd99c65…` (Fast) and `bd75b7ef…` (Traditional) — until Phase 2F.2B migration is explicitly approved.

---

## 8. APPROVALS REQUIRED

| Gate | Approval Required Before |
|------|--------------------------|
| 2F.2A → 2F.2B | Owner review of all 6 Phase 2F.2A audit reports |
| 2F.2B → 2F.2C | Confirmation that all 2F.2B acceptance criteria pass |
| 2F.2C → 2F.2D | Confirmation that Traditional sales GL tests pass and 0 regressions |
| 2F.2D → 2F.2E | Confirmation that all routing alignment tests pass and 0 regressions |
| 2F.2E → Production | Full end-to-end reconciliation test results approved |

---

## 9. PHASE 2F.2A DELIVERABLES CHECKLIST

| Report | File | Status |
|--------|------|--------|
| 1 — Database Architecture Audit | `PHASE_2F_2A_DATABASE_ARCHITECTURE_AUDIT.md` | ✅ COMPLETE |
| 2 — Sales-to-GL Workflow Audit | `PHASE_2F_2A_SALES_TO_GL_WORKFLOW_AUDIT.md` | ✅ COMPLETE |
| 3 — Purchase-to-Pay Workflow Audit | `PHASE_2F_2A_PURCHASE_TO_PAY_WORKFLOW_AUDIT.md` | ✅ COMPLETE |
| 4 — Accounting & Inventory Integration Audit | `PHASE_2F_2A_ACCOUNTING_AND_INVENTORY_INTEGRATION_AUDIT.md` | ✅ COMPLETE |
| 5 — Database Migration Blueprint | `PHASE_2F_2A_DATABASE_MIGRATION_BLUEPRINT.md` | ✅ COMPLETE |
| 6 — Implementation Roadmap | `PHASE_2F_2A_IMPLEMENTATION_ROADMAP.md` | ✅ COMPLETE |

---

*Report generated: Phase 2F.2A Read-Only Audit. No source files modified. Phase 2F.2B requires explicit authorization.*
