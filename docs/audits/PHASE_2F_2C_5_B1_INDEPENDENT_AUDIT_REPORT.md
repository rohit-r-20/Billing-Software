# PHASE 2F.2C-5 — B1 INDEPENDENT IMPLEMENTATION AUDIT & VERIFICATION REPORT
# CORE BACKEND RETURN & CANCELLATION DOMAIN

**Audit Timestamp:** 2026-11-29T10:14:00+05:30  
**Auditor:** Independent Quality & Systems Audit Agent  
**Milestone:** Phase 2F.2C-5 Stage B1 — Core Backend Return & Cancellation Domain  
**Audit Decision:** **B1 ACCEPTED WITH LIMITATIONS**  

---

## 1. Executive Summary

This independent audit evaluated Stage B1 (Core Backend Return & Cancellation Domain) of Phase 2F.2C-5 (Traditional Sales Returns, Credit Notes & Invoice Reversals) following reported implementation completion.

The audit was conducted strictly under an **AUDIT-ONLY** mandate: zero source code edits, zero test edits, zero migrations, zero database modifications, and zero Git commits.

### Key Audit Findings & Determinations:
1. **Core Domain Implemented & Functioning:** The backend domain for sales returns, cumulative return controls, tax/rate preservation, and invoice cancellation is implemented in `TraditionalProductService` and verified against disposable SQLite databases.
2. **Schema Invariance:** Zero database migrations were created. The implementation strictly reused tables `sales_returns` and `sales_return_items` from Migration 012.
3. **Cryptographic Production Database Immutability:** Both production databases remain byte-for-byte SHA-256 identical to their pre-milestone baselines. The Traditional database Alembic revision remains locked to `009_merge_config_and_payments`.
4. **Test Count Discrepancy Resolved (383 vs 395):** The apparent discrepancy between 383 and 395 tests is completely reconciled with empirical evidence: `tests/traditional/test_phase*.py` collects 383 tests across 18 test files; adding the 12 UI shell tests from `tests/test_alpha_billing_ui.py` (which were included in the C4.8 R4 baseline) produces exactly 395 tests. All 395 tests pass 100%.
5. **Initial Test Failures Fully Explained:** The initial test errors during test file authoring were entirely due to test fixture parameter naming mismatches (`role` vs `role_name`, `deposit_account_id` vs `cash_bank_account_id`, single-branch constraint `chk_branches_single_branch_br01`, and checksum validation on demo barcodes). No test assertions were relaxed, and no production or service validations were bypassed.
6. **Identified Limitations (F-1, F-2, F-3):**
   - **F-1 (Medium):** `cancel_sale_invoice()` checks that `receipt_allocations == 0`, but does not reject direct cash invoices where `status == 'PAID'`.
   - **F-2 (Low/Informational):** Invoices with multiple lines sharing the same `item_id` at different rates default to the last-seen line's rate/discount due to Migration 012 schema lacking an `invoice_line_id` column.
   - **F-3 (Low/Informational):** Active returns are filtered via blacklist (`status != 'CANCELLED'`) rather than an explicit whitelist (`status == 'POSTED'`).

---

## 2. Gate A — Source & Git Inspection

### 2.1 File Changes
Inspection of `git status` and `git diff` confirms that Stage B1 strictly modified:
- **Modified Source File:** `services/traditional_product_service.py` (+689 lines added, including domain exceptions, return methods, and cancellation methods).
- **Untracked Test File:** `tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py` (34 test cases).
- **Untracked Implementation Report:** `PHASE_2F_2C_5_B1_CORE_BACKEND_IMPLEMENTATION_REPORT.md`.

No changes were introduced to:
- `desktop/web_bridge.py` (Stage B3 boundary strictly respected).
- `js/` or UI templates (Stage B4 boundary strictly respected).
- `traditional_migrations/` (Zero new migrations created).
- `data/anti_matrix_billing.db` (Fast Billing database untouched).
- `data/traditional_billing.db` (Traditional Billing production DB untouched).

### 2.2 Scope Compliance
The implementation touched only `services/traditional_product_service.py`, adding methods specifically authorized for Stage B1. No unauthorized refactoring or scope expansion occurred.

---

## 3. Gate B — Sales Return Domain Audit

### 3.1 `get_sale_invoice_for_return()`
- **Company & Branch Isolation:** Enforces `SaleInvoice.company_id == company_id` and checks `inv.branch_id == branch_id`. Rejects mismatches with `SalesReturnValidationError`.
- **Cancelled Invoice Rejection:** Strictly rejects invoices with `status == 'CANCELLED'` (`SalesReturnValidationError`).
- **Cumulative Calculation:** Queries active `SaleReturn` rows (`status != 'CANCELLED'`), sums returned quantities by `item_id`, and calculates:
  $$\text{available\_return\_quantity} = \max(0, \text{sold\_quantity} - \text{prior\_returned\_quantity})$$
- **Item Breakdown:** Accurately surfaces `sold_quantity`, `prior_returned_quantity`, `available_return_quantity`, and `is_returnable`.

### 3.2 `create_sales_return()`
- **Mandatory Field Validation:** Validates `company_id`, `user_id`, `original_invoice_id`, `reason`, and non-empty `items`.
- **Parent Invoice Validation:** Rejects non-existent invoices (`InvoiceNotFoundError`), branch mismatches (`SalesReturnValidationError`), and cancelled invoices.
- **Chronological Rule:** Enforces $\text{return\_date} \ge \text{invoice.vch\_date}$. Rejects backdated returns.
- **Fiscal Period Check:** Enforces `accounting_service.validate_period_is_open(company_id, return_date)`. Rejects returns in closed periods with `ClosedPeriodError`.
- **Item-Level Validation:** Confirms each returned item exists on the parent invoice. Rejects invalid items, zero quantities, and negative quantities.
- **Cumulative Quantity Enforcement:** Enforces $\text{req\_qty} \le \text{available\_return\_quantity}$. Rejects any over-return with `ReturnQuantityExceededError`. Tracks batch quantities across multiple lines of the same return request.
- **Status Handling:** Sets created return voucher status to `'POSTED'`. Queries active returns with `SaleReturn.status != 'CANCELLED'`.
- **Document & Line Persistence:** Inserts `SaleReturn` header and `SaleReturnItem` relational rows inside a single atomic transaction.
- **Audit Trail:** Persists an `AuditLog` entry with `event_type="SALES_RETURN_CREATED"` and complete payload metadata.

---

## 4. Gate C — Concurrency & Over-Return Protection

### 4.1 Locking Architecture
1. **PostgreSQL Support:**
   - Lines 1943, 1989: `if not self.db.is_sqlite: inv_query = inv_query.with_for_update()`.
   - Explicitly locks the parent `SaleInvoice` and prior `SaleReturn` rows at the database engine level.
2. **SQLite Support:**
   - In `db/traditional_database.py` (lines 139–143), an engine event listener intercepts transaction begins:
     ```python
     @event.listens_for(self._write_engine, "begin")
     def _sqlite_begin_immediate(conn):
         conn.execute(text("BEGIN IMMEDIATE"))
     ```
   - Every write transaction in SQLite starts with `BEGIN IMMEDIATE`, acquiring the reserved write lock immediately to prevent concurrent writers from executing overlapping read-validate-write cycles.
   - Database connection pragma `PRAGMA busy_timeout = 30000;` ensures concurrent threads wait up to 30 seconds rather than failing with immediate `SQLITE_BUSY`.

### 4.2 Concurrency Verification
- `TestConcurrencyAndAtomicity::test_concurrent_return_submissions_cumulative_protection` verified concurrent multi-threaded submissions via `ThreadPoolExecutor(max_workers=2)`.
- When two threads attempted to return 7 units each on an invoice with 10 units available (total 14 > 10):
  - Exactly one thread succeeded (`SUCCESS`).
  - The second thread failed with `ReturnQuantityExceededError` (`EXCEEDED`).
  - Total cumulative returns in the database strictly equalled 7 units, preserving balance integrity.

---

## 5. Gate D — Financial Calculation Audit

### 5.1 Decimal Precision & Arithmetic
- Uses Python `Decimal` across all financial calculations.
- Quantizes quantities to scale 3 (`0.001`) and monetary amounts to scale 2 (`0.01`) using `ROUND_HALF_UP`.
- Line taxable calculation:
  $$\text{net\_rate} = \text{rate} \times \left(1 - \frac{\text{discount\_percent}}{100}\right)$$
  $$\text{line\_taxable} = \left(\text{quantity} \times \text{net\_rate}\right).\text{quantize}\left(\text{Decimal}("0.01"), \text{ROUND\_HALF\_UP}\right)$$

### 5.2 Tax Split Preservation
- Accurately checks whether the parent invoice was inter-state (`is_interstate = bool(inv.sale_type and "I/GST" in str(inv.sale_type)) or (inv.igst_amount > 0)`).
- Intra-state invoices: Calculates symmetric 50/50 split for `line_cgst` and `line_sgst`:
  $$\text{line\_cgst} = \left(\text{line\_taxable} \times \frac{\text{tax\_rate} / 2}{100}\right).\text{quantize}\left(\text{Decimal}("0.01"), \text{ROUND\_HALF\_UP}\right)$$
  $$\text{line\_sgst} = \text{line\_cgst}$$
  $$\text{line\_igst} = 0.00$$
- Inter-state invoices: Assigns 100% of tax to `line_igst` and sets CGST/SGST to 0.00.

### 5.3 Round-Off & Invariant Verification
- Grand total rounds raw total to the nearest integer:
  $$\text{grand\_total} = \text{raw\_total}.\text{quantize}(\text{Decimal}("1"), \text{ROUND\_HALF\_UP})$$
  $$\text{round\_off} = \text{grand\_total} - \text{raw\_total}$$
- Satisfies the fundamental voucher balancing invariant:
  $$\text{taxable\_amount} + \text{cgst\_amount} + \text{sgst\_amount} + \text{igst\_amount} + \text{round\_off} = \text{grand\_total}$$
- Multi-return rounding behavior: Each Credit Note is an independent legal accounting voucher and independently balances its own round-off line.

---

## 6. Gate E — Cancellation Domain Audit

### 6.1 `cancel_sale_invoice()` Workflow
- **Invoice Retrieval & Scoping:** Queries invoice by `company_id` and `id`, enforcing branch isolation.
- **Already Cancelled Check:** Rejects if `status == 'CANCELLED'`.
- **Receipt Allocation Check:** Queries `ReceiptAllocation` count on `invoice_id`. If count $> 0$, raises `SalesInvoiceCancellationError("Cannot cancel invoice... because it has active receipt allocations... Use Sales Return instead.")`.
- **Sales Return Check:** Queries active `SaleReturn` count on `original_invoice_id`. If count $> 0$, raises `SalesInvoiceCancellationError`.
- **Accounting Period Check:** Calls `accounting_service.validate_period_is_open()`.
- **Status Transition:** Atomically updates `SaleInvoice.status = 'CANCELLED'`.
- **Audit Logging:** Inserts `AuditLog` record with `event_type="SALES_INVOICE_CANCELLED"`.
- **Immutability:** The invoice row is preserved and never deleted from the database.

### 6.2 Finding F-1 (Cancellation of Direct Cash Invoices)
`cancel_sale_invoice()` checks `ReceiptAllocation` count, which correctly catches credit sales that have payments allocated. However, direct retail cash sales in Traditional Billing set `status = "PAID"` directly without a `ReceiptAllocation` row. The method does not check `inv.status in ('UNPAID', 'PENDING')`, allowing a cash invoice to be cancelled directly. This is classified as Finding F-1.

---

## 7. Gate F — Transaction Atomicity

- **No Premature Commits:** Neither `create_sales_return()` nor `cancel_sale_invoice()` calls `sess.commit()`. Both rely on `sess.flush()` during execution.
- **Atomic Scope:** When invoked without an external session, `session_scope()` wraps the entire operation in a single atomic transaction. If any validation fails (e.g. over-return on line 2 of a multi-line return), `session_scope()` rolls back all pending inserts.
- **Tested Verification:** `test_multi_line_partial_over_return_atomic_rollback` verified that when a multi-line return fails on one item, zero `SaleReturn` or `SaleReturnItem` rows are persisted.

---

## 8. Gate G — Test Quality & Coverage Audit

### 8.1 Dedicated B1 Test Suite Analysis
**Location:** `tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py`  
**Total Tests:** 34  
**Passing:** 34 (100%)  

The test suite thoroughly exercises:
1. Return preparation balances (`sold_qty`, `prior_returned_qty`, `avail_qty`, `is_returnable`).
2. Input validation (missing IDs, missing reason, empty items, invalid items, non-positive quantities).
3. Chronological enforcement (return date preceding invoice date).
4. Closed accounting period rejection.
5. Sequential partial returns (returns 1, 2, and exact full return).
6. Over-return rejection on first return and subsequent returns.
7. Multi-line return atomic transaction rollback.
8. Intra-state vs inter-state tax split precision.
9. Decimal rounding and audit log persistence.
10. Sales return get and list querying with multi-criteria filters.
11. Multi-tenant company and branch isolation.
12. Invoice cancellation: eligible unpaid invoice, rejection on receipt allocations, rejection on sales returns, double cancellation rejection, closed period rejection, missing reason, and branch isolation.
13. Multi-threaded concurrency testing (`ThreadPoolExecutor`).
14. Collections subsystem non-mutation verification.
15. Production database hash and Alembic revision invariance.

The tests run against real, fully-migrated disposable SQLite databases using real SQLAlchemy sessions; no service logic is mocked away.

---

## 9. Gate H — Test Count Discrepancy Resolution (383 vs 395)

### 9.1 Background
The execution history showed:
- In C4.8 R4: 361 regression tests reported.
- Dedicated B1 added: 34 tests.
- Theoretical expected sum: $361 + 34 = 395$ tests.
- When running `tests/traditional/test_phase*.py`: Pytest collected and ran **383 tests**.

### 9.2 Reconciliation Evidence
An independent inspection of the test suite structure revealed:
1. In C4.8 R4, the regression suite command was:
   ```bash
   ./.venv/bin/pytest tests/traditional/test_phase_2f2c4_8_collections_*.py \
     tests/traditional/test_phase_2f2c4_7_customer_credit.py \
     tests/traditional/test_phase_2f2c4_6_ar_controls.py \
     tests/traditional/test_phase_2f2c4_5_ar_ageing.py \
     tests/traditional/test_phase_2f2c4_4_payment_status_lifecycle.py \
     tests/traditional/test_phase_2f2c4_3_receipt_invoice_allocations.py \
     tests/traditional/test_phase_2f2c4_receipt_accounting_integration.py \
     tests/traditional/test_phase_2f2c1_sales_line_persistence.py \
     tests/traditional/test_phase_2f2c2_sales_stock_integration.py \
     tests/traditional/test_phase_2f2c3_sales_gl_integration.py \
     tests/traditional/test_phase_2f2b2_migrations.py \
     tests/test_alpha_billing_ui.py
   ```
2. Notice the last argument: `tests/test_alpha_billing_ui.py`.
   - Running `./.venv/bin/pytest tests/test_alpha_billing_ui.py --collect-only -q` confirms it contains **exactly 12 tests**.
   - These 12 tests are located in `tests/`, NOT `tests/traditional/`.
3. In Stage B1:
   - The command executed was `./.venv/bin/pytest tests/traditional/test_phase*.py`.
   - The shell glob `tests/traditional/test_phase*.py` only matched test files inside `tests/traditional/`. It did not match `tests/test_alpha_billing_ui.py`.
   - Tests in `tests/traditional/test_phase*.py`: **383 tests**.
   - Adding `tests/test_alpha_billing_ui.py` (12 tests): $383 + 12 = \mathbf{395\text{ tests}}$.
4. Direct verification run:
   ```bash
   $ ./.venv/bin/pytest tests/traditional/test_phase*.py tests/test_alpha_billing_ui.py -v
   ...
   ======================== 395 passed in 90.25s (0:01:30) ========================
   ```

### 9.3 Determination
- **Reconciliation Status:** **RESOLVED & PROVEN.**
- 383 is the exact count of tests in `tests/traditional/test_phase*.py`.
- 395 is the exact count of tests when including `tests/test_alpha_billing_ui.py`.
- Zero tests were skipped, deselected, omitted, or lost.

---

## 10. Gate I — Initial Test Failures & Fixture Analysis

The initial execution failures during B1 test authoring were reviewed:
1. `role` vs `role_name` on `User` model: `User` model in `db/traditional_models.py` defines `role_name`. Test fixture was corrected to use `role_name`.
2. Company B setup: Attempting to insert a user without seeded roles failed foreign key constraints. Replaced with clean `Company` and `Branch` setup aligned with `test_phase_2f2c1`.
3. `chk_branches_single_branch_br01`: Alpha Billing V2 enforces single-branch per company (`code == 'BR01'`). Attempting to add `BR02` to Company A failed the check constraint. Fixed by using a random UUID for branch mismatch testing.
4. `group_id` on `Account`: In `Account`, `group_id` is a property without a setter. Removed from keyword arguments.
5. Barcode checksum: EAN-13 barcodes are checksum-validated. Replaced with valid EAN-13 barcode `8909876543210`.
6. Product return dict: `save_product()` returns product dict directly; corrected fixture unpacking.
7. `financial_year` on `AccountingPeriod`: Added required `financial_year="2026-2027"`.
8. `CustomerReceipt` columns: Corrected parameter names to `deposit_account_id` and `total_amount`.
9. `ClosedPeriodError` regex: Changed regex from `closed accounting period` to `is CLOSED` to match the exact exception message.

**Audit Determination:**
All initial failures were strictly fixture construction adjustments. No assertions were relaxed, no validation rules were bypassed, and no tests were weakened.

---

## 11. Gate J — Scope & Integration Boundary Verification

| Subsystem / Layer | Boundary Status | Verification Evidence |
| :--- | :---: | :--- |
| **B2 GL Integration** | **NOT IMPLEMENTED** | `create_sales_return()` lines 2201–2202: `if post_gl: pass` (placeholder only). No journals created. |
| **B2 Inventory Restocking** | **NOT IMPLEMENTED** | `create_sales_return()` lines 2199–2200: `if restock_inventory: pass` (placeholder only). No stock movements created. |
| **B3 WebBridge RPC** | **NOT IMPLEMENTED** | `desktop/web_bridge.py` untouched; no RPC slots added. |
| **B4 UI Workspaces** | **NOT IMPLEMENTED** | No UI files modified. |
| **C4.8 Collections** | **STRICTLY ISOLATED** | 138/138 Collections tests passing; zero table modifications. |
| **Fast Billing** | **STRICTLY ISOLATED** | Fast Billing DB hash untouched. |
| **Alembic Migrations** | **ZERO MIGRATIONS** | Zero migration scripts created. Revision remains `009_merge_config_and_payments`. |

---

## 12. Gate K — Independent Regression Verification

All regression suites were rerun during this audit on disposable SQLite databases:

| Suite | Command | Collected | Passed | Failed | Errors | Duration |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Dedicated B1** | `pytest tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py -v` | 34 | 34 | 0 | 0 | 9.46s |
| **Collections** | `pytest tests/traditional/test_phase_2f2c4_8_collections*.py -v` | 138 | 138 | 0 | 0 | 18.38s |
| **Traditional Phase 2F** | `pytest tests/traditional/test_phase*.py -v` | 383 | 383 | 0 | 0 | 88.18s |
| **Full Combined Regression** | `pytest tests/traditional/test_phase*.py tests/test_alpha_billing_ui.py -v` | 395 | 395 | 0 | 0 | 90.25s |

All suites execute cleanly with **100% pass rate**.

---

## 13. Gate L — Production Database Integrity

Cryptographic verification of production databases and Alembic metadata:

```bash
$ shasum -a 256 data/anti_matrix_billing.db data/traditional_billing.db
bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd  data/anti_matrix_billing.db
bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3  data/traditional_billing.db

$ sqlite3 data/traditional_billing.db "SELECT version_num FROM traditional_alembic_version;"
009_merge_config_and_payments
```

- Fast Billing DB: Hash identical to reference (`bdd99c65...`).
- Traditional Billing DB: Hash identical to reference (`bd75b7ef...`).
- Traditional Alembic Revision: Locked to `009_merge_config_and_payments`.

---

## 14. Audit Findings Register

### Finding F-1: `cancel_sale_invoice()` Permits Cancellation of Direct CASH Invoices
- **Severity:** Medium
- **Source:** `services/traditional_product_service.py:2332-2340`
- **Description:** In `cancel_sale_invoice()`, the eligibility check verifies that `ReceiptAllocation` count is 0. However, in Traditional Billing, direct cash sales set `status = "PAID"` without creating a `ReceiptAllocation` record. The method does not check `if str(inv.status or '').upper() not in ('UNPAID', 'PENDING')`.
- **Impact:** A cash sales invoice (`status == 'PAID'`) can currently be cancelled directly via `cancel_sale_invoice()`, bypassing the requirement that paid sales must be returned/refunded via Sales Return (Credit Note).
- **Recommendation:** In Stage B2 or a dedicated remediation step, add:
  ```python
  if str(inv.status or "").upper() not in ("UNPAID", "PENDING"):
      raise SalesInvoiceCancellationError(
          f"Cannot cancel invoice '{inv.voucher_number}' because its status is '{inv.status}'. "
          f"Only UNPAID invoices may be cancelled. Use Sales Return instead."
      )
  ```
- **Remediation Authorization Required:** Yes.

### Finding F-2: Multi-Line Duplicate Item Rate Mapping Limitation
- **Severity:** Low / Informational
- **Source:** `services/traditional_product_service.py:1968-1975, 2023-2050`
- **Description:** `inv_lines_by_item` maps lines by `item_id`. If an original invoice has multiple lines containing the same `item_id` at different rates, the return defaults to the last-seen line's rate and discount.
- **Root Cause:** Migration 012 (`sales_return_items`) only has an `item_id` foreign key, without an `invoice_line_id` column.
- **Impact:** No impact for standard invoices with unique line items. Minor rate selection discrepancy if an invoice has duplicate item lines with differing rates.
- **Recommendation:** Document as an existing schema limitation of Migration 012.

### Finding F-3: Active Return Query Uses Blacklist Rather than Whitelist
- **Severity:** Low / Informational
- **Source:** `services/traditional_product_service.py:1835, 1984, 2347`
- **Description:** Active returns are queried with `SaleReturn.status != 'CANCELLED'`.
- **Impact:** Currently safe because only `'POSTED'` and `'CANCELLED'` statuses exist. If draft returns are introduced in future stages, draft returns would be counted against returnable balance.
- **Recommendation:** In Stage B2, refine the status filter to `SaleReturn.status == 'POSTED'` or `SaleReturn.status.in_(['POSTED', 'COMMITTED'])`.

### Finding F-4: Test Count Discrepancy Reconciled
- **Severity:** Informational
- **Source:** Execution history & test arguments
- **Description:** 383 tests correspond to `tests/traditional/test_phase*.py`; 395 tests correspond to `tests/traditional/test_phase*.py` plus `tests/test_alpha_billing_ui.py` (12 tests).
- **Impact:** None. All 395 tests are 100% passing.

---

## 15. Acceptance Recommendation & Final Decision

### Decision: **B1 ACCEPTED WITH LIMITATIONS**

**Rationale for Acceptance with Limitations:**
1. **Core Domain Complete:** The core business domain for Sales Returns (Credit Notes) and Sales Invoice Cancellation is solidly implemented and functionally complete.
2. **Cumulative Return Invariant Enforced:** Cumulative quantity tracking ($\sum \text{Returns} \le \text{Sold Qty}$) is strictly enforced with transactional and row-level locking, preventing over-returns.
3. **Financial Precision Verified:** Unit rate, discount percentage, and intra/inter-state tax breakdown are preserved with exact `ROUND_HALF_UP` Decimal arithmetic.
4. **Zero Production Mutation:** Zero migrations were created; production databases and Alembic revisions are cryptographically unchanged.
5. **Regression Greenness:** All 34 B1 tests, 138 Collections tests, and 395 full regression tests pass 100%.
6. **Documented Limitations:** Finding F-1 (`cancel_sale_invoice` status check for cash sales), Finding F-2 (Migration 012 item-level schema limitation), and Finding F-3 (return status whitelist) are clearly documented and recommended for resolution during Stage B2 integration.

---

## 16. Stop Condition & Next Steps

Audit complete. Execution is stopped in accordance with the audit mandate.
Awaiting user authorization to proceed with Stage B2 (AR Subledger, Inventory Restocking & GL Journal Posting Integration).
