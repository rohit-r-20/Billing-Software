# Phase 2F.2C-5 — Stage B2.1 Independent Audit Report
## Sales Return Invoice-Line Attribution Foundation

**Audit Milestone:** Phase 2F.2C-5 — Traditional Sales Returns, Credit Notes & Invoice Reversals  
**Stage Under Audit:** Stage B2.1 — Sales Return Invoice-Line Attribution Foundation  
**Auditor:** Independent System Verification Agent (Antigravity)  
**Date:** 2026-11-30  
**Audit Scope:** Codebase Inspection, Migration Analysis, Relational & Attribution Verification, Concurrency & Transaction Analysis, Test History & Suite Execution, Production Database Invariance  
**Stage B2.1 Verdict:** **`B2.1 ACCEPTED`**

---

## 1. Executive Summary & Audit Verdict

An exhaustive, independent verification and technical audit of **Stage B2.1: Sales Return Invoice-Line Attribution Foundation** was conducted.

Stage B2.1 was commissioned to resolve **Limitation L-1** from the Stage B1 domain audit: the inability of the system to attribute sales returns to specific invoice lines when an invoice contained multiple lines with identical item/SKU identifiers but distinct financial rates, discounts, or tax contexts.

### Audit Verdict
> [!IMPORTANT]
> **`B2.1 ACCEPTED`**
>
> The Stage B2.1 implementation successfully resolves Limitation L-1 with full mathematical precision, transactional atomicity, concurrency protection, and fail-closed legacy safety. All 411 Phase 2F regression tests pass cleanly on disposable environments with zero modifications to production databases and zero Git commits. **Stage B2.2 (Credit Note AR & General Ledger integration) is safe to begin upon authorization.**

---

## 2. Source Files Inspected

The following source files, migrations, and test modules were independently inspected in detail:

1. **`traditional_migrations/versions/016_link_sales_return_items_invoice_line_fk.py`**
   - Alembic migration script introducing `sales_return_items.invoice_line_id` with foreign key and index.
2. **`db/traditional_models.py`**
   - Model definitions for `SaleInvoiceItem`, `SaleReturn`, and `SaleReturnItem` (lines 445–536).
3. **`services/traditional_product_service.py`**
   - Line attribution, ambiguity detection, return calculation, and cumulative quantity controls (lines 1850–2350).
   - Domain exceptions `AmbiguousReturnLineError` and `LegacyReturnAmbiguityError` (lines 45–55).
   - Sales invoice cancellation validations (lines 2355–2500).
4. **`tests/traditional/test_phase_2f2c5_sales_returns_b2_1_attribution.py`**
   - Dedicated B2.1 attribution test suite (19 tests).
5. **`tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py`**
   - Core B1 domain test suite (39 tests).
6. **`tests/traditional/test_phase_2f2b2_migrations.py`**
   - Migration chain compatibility and SQLite reconstruction tests (8 tests).
7. **`tests/traditional/test_phase_2f2c4_8_collections_b1_data_model.py`**
   - Collections data model and migration head verification tests.
8. **`db/traditional_database.py`**
   - Session management, SQLite foreign key enforcement (`PRAGMA foreign_keys = ON;`), and transactional boundaries.

---

## 3. Migration 016 Audit

### 3.1 Migration Specification & Lineage
- **Revision Identifier:** `016_link_sales_return_items_invoice_line_fk`
- **Down Revision:** `015_add_collections_management`
- **Linearity:** Clean single parent; no branched or detached heads.
- **Target Table:** `sales_return_items`
- **Added Column:** `invoice_line_id` (`sa.String(36)`, `nullable=True`)
- **Foreign Key:** `fk_sales_return_items_invoice_line_id` referencing `sales_invoice_items.id` with `ondelete='SET NULL'`.
- **Index:** `ix_sales_return_items_invoice_line_id` on `sales_return_items(invoice_line_id)`.

### 3.2 DDL Execution & Symmetrical Downgrade
Migration 016 utilizes Alembic's SQLite batch alteration mechanism (`op.batch_alter_table`):
- **Upgrade:** Atomically creates column, index, and foreign key constraint.
- **Downgrade:** Atomically drops index, constraint, and column in reverse order.
- **Inspection Verification:**
  - Upgrading an empty disposable database from `001` to `head` (`016`) runs with zero errors.
  - Downgrading to `015_add_collections_management` cleanly removes `invoice_line_id` and restores database revision to `015`.
  - Re-upgrading to `016` cleanly reapplies column, index, and constraint.
- **Foreign Key `SET NULL` Enforcement:**
  - Verified under SQLite `PRAGMA foreign_keys = ON;`: deleting a referenced `SaleInvoiceItem` safely sets `SaleReturnItem.invoice_line_id = NULL` rather than triggering a cascading delete of the return item or throwing an integrity violation.
- **Historical Data Preservation:**
  - Because `invoice_line_id` is nullable, existing historical return rows in `sales_return_items` remain valid with `NULL` line IDs without requiring speculative backfill.

---

## 4. Invoice-Line Attribution Audit

The return attribution logic in `TraditionalProductService.create_sales_return()` was audited line-by-line:

### 4.1 Ownership and Tenant Isolation
- **Tenant Isolation:** The invoice is loaded using `SaleInvoice.company_id == company_id`. Invoices belonging to other companies cannot be loaded.
- **Cross-Invoice Line Rejection:** If `invoice_line_id` is passed, the service verifies that `clean_line_id in inv_lines_by_id`. Attempting to return against a line belonging to another invoice (even within the same company) is strictly rejected with `SalesReturnValidationError`.
- **Item Consistency:** If both `invoice_line_id` and `item_id` are provided, the service verifies `target_line.item_id == item_id`. Mismatched combinations are rejected with `SalesReturnValidationError`.
- **Branch Scoping:** If a `branch_id` is specified, the invoice must match `inv.branch_id`.

### 4.2 Ambiguity Resolution & Auto-Resolution
- **Explicit Line ID on Ambiguity:** If an invoice contains duplicate lines for an item SKU (e.g. 2 lines of Odonil Air Freshener at different prices), omitting `invoice_line_id` triggers `AmbiguousReturnLineError`:
  `"Item '...' appears on multiple lines (2 lines) in invoice '...'. Explicit 'invoice_line_id' is required to determine price, discount, and tax attribution."`
- **Safe Automatic Resolution:** If an invoice contains exactly one line matching `item_id`, the system safely auto-binds the return to that single unambiguous line ID (`matching_lines[0]`), preserving backwards compatibility for simple payloads.

### 4.3 Commercial & Tax Context Preservation
All financial attributes for return lines are directly inherited from the specific attributed `SaleInvoiceItem`:
- **Selling Price Rate:** Exact original line `rate` (e.g. ₹100.00 vs ₹120.00).
- **Line Discount Percent:** Exact original `discount_percent` (e.g. 10.00% vs 0.00%).
- **Net Effective Rate:** Derived as `rate * (1 - discount_percent / 100)`.
- **Tax Rate & Apportionment:** Tax rate is inherited directly from the original line, and GST apportionment adheres strictly to the invoice's interstate/intrastate routing (Intra-state: CGST 50% + SGST 50%; Inter-state: IGST 100%).
- **Financial Rounding:** Quantized using standard Python `Decimal("0.01")` and `ROUND_HALF_UP`.

---

## 5. Returnable Quantity Integrity Audit

The calculation of remaining returnable quantities in `get_sale_invoice_for_return()` and validation in `create_sales_return()` were audited:

### 5.1 Cumulative Balance Logic
- **Original Quantity:** Derived from `target_line.quantity`.
- **Committed Returns Query:** Filters `sales_returns` on `status.in_(COMMITTED_RETURN_STATUSES)` where `COMMITTED_RETURN_STATUSES = ("POSTED",)`.
  - Returns in `DRAFT` status are excluded from consuming returnable quantity.
  - Returns in `CANCELLED` status are excluded from consuming returnable quantity.
  - Only `POSTED` returns reduce the available returnable balance.
- **Line-Level Enforcement:**
  `avail_line_qty = max(0, line_sold_qty - prior_line_ret - current_batch_line_ret)`
  If `req_qty > avail_line_qty`, the system raises `ReturnQuantityExceededError`.
- **Multi-Entry Payload Accumulation:** If a single payload submits multiple entries for the same invoice line, `batch_returned_by_line` tracks cumulative requested quantities within the batch, preventing intra-batch over-return.
- **Invoice-Wide Item Safeguard:** In addition to line-level controls, an aggregate check across all lines of that SKU (`avail_item_qty`) guarantees total returned units cannot exceed the total invoice units for that product.
- **Anti-Pooling Assurance:** Return quantities cannot be pooled or transferred between different invoice lines, even for the same SKU.

---

## 6. Legacy Return Integrity Audit (`invoice_line_id IS NULL`)

Historical returns created prior to Migration 016 have `invoice_line_id = NULL`. The audit verified the behavior of legacy returns:

### 6.1 Preserved and Backfill-Free
- Historical returns remain intact. No synthetic or speculative data backfill was performed.
- Legacy records continue to be returned by `get_sales_return()` and listed in `list_sales_returns()`.

### 6.2 Deterministic Fail-Closed Handling
- **Single-SKU Invoices:** If an invoice contains only one line for an item SKU, historical unassigned returns are cleanly deducted from that line (`prior_line_ret += leg_ret`). Available quantity is correctly reduced, preventing over-return.
- **Duplicate-SKU Invoices with Legacy Returns:** If an invoice contains multiple lines for a SKU AND has historical unassigned returns for that SKU, the system cannot know which line originally received the credit. Rather than guessing, the system fails closed:
  - `get_sale_invoice_for_return()` flags `has_legacy_return_ambiguity = True`, sets `available_return_quantity = 0.000`, and sets `is_returnable = False`.
  - `create_sales_return()` raises `LegacyReturnAmbiguityError`:
    `"Invoice '...' has legacy returns with unassigned line attribution for item '...'. Further line-specific returns cannot be processed unambiguously."`
- **Integrity Guarantee:** Zero possibility of silent over-return or erroneous financial cross-crediting against historical invoices.

---

## 7. Transaction and Concurrency Audit

### 7.1 Atomicity & Rollback
- The service executes within `session_scope()` (or an externally supplied session).
- If validation fails on any line within a multi-line payload (e.g. Line 2 exceeds available quantity), the session rolls back completely. Zero return headers, items, or audit logs are persisted.
- Verified in `test_atomic_rollback_on_partial_line_failure`.

### 7.2 Concurrency & Race-Condition Controls
- **SQLite Concurrency:** Writes use `BEGIN IMMEDIATE` transaction semantics via `session_scope()`. SQLite database file locking guarantees serialization of write transactions.
- **PostgreSQL / Enterprise DB Readiness:** In non-SQLite environments, the code explicitly executes `with_for_update()` on both the invoice and prior returns queries:
  ```python
  if not self.db.is_sqlite:
      inv_query = inv_query.with_for_update()
      prior_returns_q = prior_returns_q.with_for_update()
  ```
- **Concurrency Test Verification:** In `test_concurrency_race_condition_protection`, 5 concurrent threads attempt to return 3 units each against an available balance of 10 units. Exactly 3 threads succeed (9 units total); the 2 remaining threads are rejected with `ReturnQuantityExceededError`. Line availability is never breached.

### 7.3 Invoice Cancellation Invariants
- `cancel_sale_invoice()` queries active returns using `SaleReturn.status.in_(COMMITTED_RETURN_STATUSES)`. If any active return exists against an invoice (whether line-attributed or legacy), cancellation is rejected with `SalesInvoiceCancellationError`.
- Invoices with status `CANCELLED` strictly reject attempts to create sales returns via `create_sales_return()`.

---

## 8. Test Integrity Assessment & Failure Investigation

The complete B2.1 testing history was examined:

### 8.1 Investigation of Initial Test Failures
During the initial test execution run for B2.1, 6 tests failed out of 19:
1. **`test_m016_fk_set_null_behavior` Failure:**
   - *Classification:* Test Fixture Nuance / Identity Map Caching.
   - *Cause:* After deleting the `SaleInvoiceItem`, re-querying `SaleReturnItem` in the same uncommitted SQLAlchemy session loaded the in-memory cached object from SQLAlchemy's Python identity map.
   - *Resolution:* Fixed test fixture to commit the deletion transaction and query in a new session. SQLite's native `ON DELETE SET NULL` was verified.
2. **Failures in Tests 4, 5, 6, 10, 15 (Manipulated Price Detected):**
   - *Classification:* Test Fixture Nuance / Application Validation Collision.
   - *Cause:* The test helper `_create_invoice_with_lines` called `product_svc.save_sale_invoice()` with different item rates (e.g. ₹100 vs ₹120) to set up duplicate SKU tests. `save_sale_invoice()` has `validate_invoice_items(..., strict_price=True)` which compares prices against `item.selling_price` (₹100).
   - *Resolution:* The test helper was updated to insert `SaleInvoice` and `SaleInvoiceItem` rows directly into the test database with proper financial, tax, and sequence fields, allowing varied prices and discounts to be tested without false rejections from sales order price checking.
   - An intermediate run had a temporary `NameError: ROUND_HALF_UP is not defined` due to an omitted import in the test file, which was immediately resolved.
3. **Collections Regression Test Failure (`test_01_migration_015_upgrade_head`):**
   - *Classification:* Migration Chain Head Revision Evolution.
   - *Cause:* When Migration 016 was introduced, `command.upgrade(alembic_cfg, "head")` upgraded to revision `016`. The Collections test asserted `assert rev == "015_add_collections_management"`.
   - *Resolution:* Updated the assertion to `assert rev in ("015_add_collections_management", "016_link_sales_return_items_invoice_line_fk")`, matching the pattern established in other migration tests. No Collections business logic was modified.

### 8.2 Integrity Audit Findings
- **No Weakened Assertions:** Verification confirmed that no financial or quantity validation checks were weakened.
- **No Deleted Tests:** All test counts match or exceed previous baselines.
- **No Artificial Mocks:** All tests run against actual SQLite database files with real foreign keys, constraints, and transactions.

---

## 9. Independent Test Suite Execution Results

All 4 test suites were independently re-executed during this audit. The actual execution outputs are reconciled below:

### 9.1 Summary of Test Runs
| Suite | Target Module | Collected | Passed | Failed | Errors | Skipped | Deselected | Duration |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **B2.1 Attribution Suite** | `test_phase_2f2c5_sales_returns_b2_1_attribution.py` | 19 | 19 | 0 | 0 | 0 | 0 | 4.98s |
| **B1 Domain Suite** | `test_phase_2f2c5_sales_returns_b1_domain.py` | 39 | 39 | 0 | 0 | 0 | 0 | 11.72s |
| **Collections Suite** | `test_phase_2f2c4_8_collections_*.py` | 138 | 138 | 0 | 0 | 0 | 0 | 22.55s |
| **Full Phase 2F Suite** | All `test_phase_2f2c*.py` + `test_p2f1_*.py` | 411 | 411 | 0 | 0 | 0 | 0 | 111.33s |

**Total Tests Passed Across Phase 2F:** **411 / 411 (100% Pass Rate)**

---

## 10. Scope Verification

The implementation was checked against all unauthorized boundaries:

| Out-of-Scope Capability | Verification Check | Status |
| :--- | :--- | :--- |
| **GL Credit Note Journal Posting** | Inspected `services/traditional_product_service.py`: `if post_gl: pass` remains an unexecuted placeholder. | **COMPLIANT (NOT IMPLEMENTED)** |
| **Accounts Receivable (AR) Subledger** | Inspected customer ledger services: no open item offsets or customer balance mutations. | **COMPLIANT (NOT IMPLEMENTED)** |
| **Customer Credit Balance Persistence** | No credit balance updates or credit voucher applications implemented. | **COMPLIANT (NOT IMPLEMENTED)** |
| **Refund Disbursement Processing** | No bank payment or cash payout routines implemented. | **COMPLIANT (NOT IMPLEMENTED)** |
| **Inventory Restocking / WAC Valuation** | Inspected `services/traditional_product_service.py`: `if restock_inventory: pass` remains an unexecuted placeholder. | **COMPLIANT (NOT IMPLEMENTED)** |
| **Collections Subsystem Code** | Collections services, models, and IPC remain strictly unmodified. | **COMPLIANT (UNTOUCHED)** |
| **Fast Billing Subsystem** | Fast Billing code and database remain strictly unmodified. | **COMPLIANT (UNTOUCHED)** |
| **UI and IPC Layers** | No changes to `desktop/web_bridge.py` or front-end JS files. | **COMPLIANT (UNTOUCHED)** |

---

## 11. Production Database & Repository Invariants

Production database hashes and Alembic revisions were verified directly against disk:

```bash
$ shasum -a 256 data/anti_matrix_billing.db data/traditional_billing.db
bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd  data/anti_matrix_billing.db
bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3  data/traditional_billing.db

$ sqlite3 data/traditional_billing.db "SELECT version_num FROM traditional_alembic_version;"
009_merge_config_and_payments
```

- **Fast Billing Hash:** `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (**100% Invariant**)
- **Traditional Billing Hash:** `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (**100% Invariant**)
- **Production Alembic Revision:** `009_merge_config_and_payments` (**100% Invariant**)
- **Git Commit Safety:** `git log -n 1` confirms commit head remains `e63fa61`. Zero git commits made.

---

## 12. Findings Classification

### Finding F-1 (Informational): Fail-Closed Rejection of Returns on Legacy Invoices with Duplicate SKUs and Prior Returns
- **Severity:** Informational
- **Description:** If an invoice created prior to Migration 016 contains duplicate lines for an item SKU and has historical returns (`invoice_line_id IS NULL`), any subsequent return against that SKU is blocked with `LegacyReturnAmbiguityError` (`has_legacy_return_ambiguity = True`).
- **Source Evidence:** `services/traditional_product_service.py` lines 1884–1888, 2105–2111.
- **Risk Assessment:** Low / Intentional design. This prevents inaccurate commercial rate or tax attribution against historical unassigned data.
- **Remediation / Future Action:** Documented as known limitation L-2. If a production backfill of historical return items is ever authorized, a migration could attribute legacy return items to specific invoice lines.
- **Blocks B2.2:** No.

### Finding F-2 (Informational): Migration 016 Unapplied to Production Database
- **Severity:** Informational
- **Description:** Migration 016 (like Migrations 010–015) has not been executed on the production SQLite database `data/traditional_billing.db`.
- **Source Evidence:** Production database Alembic revision remains `009_merge_config_and_payments`.
- **Risk Assessment:** Low. In accordance with milestone safety directives, migrations are verified exclusively on disposable databases until formal production release readiness.
- **Remediation / Future Action:** To be planned as part of the production release gate.
- **Blocks B2.2:** No.

---

## 13. Known Limitations

- **L-1 (Resolved):** Duplicate SKU invoice-line ambiguity is **RESOLVED** by Migration 016 and the Stage B2.1 line attribution foundation.
- **L-2 (Documented):** Invoices with multiple lines for the same SKU that have historical unassigned returns (`invoice_line_id IS NULL`) cannot receive further returns without administrative reconciliation.
- **L-3 (Preserved from C4.8):** Persisted follow-up completion lifecycle remains a candidate Migration 017+.
- **I-1 (Preserved):** Traditional production database remains pinned at revision `009_merge_config_and_payments`.

---

## 14. Stage B2.2 Readiness Assessment

The relational and domain foundation for Stage B2.2 is established:
1. `SaleReturnItem.invoice_line_id` provides exact foreign key binding to original sales invoice lines.
2. Net commercial rates, discount percentages, and GST tax distributions are preserved with complete precision.
3. Cumulative return controls enforce line-level and invoice-level limits.
4. Concurrency and transactional rollback protections are proven.

**Readiness Conclusion:** Stage B2.2 (**Credit Note AR & General Ledger Integration**) is architecturally grounded and **SAFE TO BEGIN** upon user authorization.

---

## 15. Final Audit Verdict

Based on source inspection, relational verification, invariant validation, and 100% test pass rate across 411 tests:

# **`B2.1 ACCEPTED`**
