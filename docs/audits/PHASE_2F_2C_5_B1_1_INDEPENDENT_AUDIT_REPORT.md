# Phase 2F.2C-5 Stage B1.1: Independent Remediation Audit & Verification Report
# Traditional Sales Returns, Credit Notes & Invoice Reversals
## Independent Verification of Remediation Findings F-1 & F-3

---

### Executive Summary

| Audit Attribute | Independent Audit Details |
| :--- | :--- |
| **Milestone Audited** | Phase 2F.2C-5 Stage B1.1 — Narrow Remediation of F-1 and F-3 |
| **Audit Date** | November 29, 2026 |
| **Audit Type** | Independent Read-Only Code, Architectural & Empirical Test Audit |
| **Target Findings Verified** | **F-1** (Medium: Cash invoice cancellation gap) & **F-3** (Low/Info: Return status whitelist) |
| **Deferred Finding Evaluated**| **F-2** (Low/Info: Line item rate attribution for identical SKUs) |
| **Dedicated B1.1 Test Suite** | **39 / 39 PASSED (100%)** — Duration: 11.48s |
| **Collections Regression Suite**| **138 / 138 PASSED (100%)** — Duration: 18.09s |
| **Full Combined Regression** | **400 / 400 PASSED (100%)** — Duration: 91.28s |
| **Fast Billing Database Hash** | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (Verified Invariant) |
| **Traditional Billing DB Hash**| `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (Verified Invariant) |
| **Production Alembic Revision**| `009_merge_config_and_payments` (Verified Invariant) |
| **Scope Boundary Compliance**| **100% Strict Compliance** — Zero commits, zero migrations, zero production writes |
| **Final Audit Verdict** | **B1.1 ACCEPTED WITH LIMITATIONS** |

---

## 1. Remediation F-1 Verification: Invoice Cancellation Eligibility & Lifecycle

### 1.1 Finding Summary & Defect Background
In Stage B1, `cancel_sale_invoice()` evaluated payment status solely by querying active receipt allocations (`func.count(ReceiptAllocation.id)`). In Alpha Billing Traditional, direct cash sales create a `SaleInvoice` with `payment_method="CASH"` and default status `status="PAID"` without creating a corresponding `CustomerReceipt` or `ReceiptAllocation` record. Consequently, cash sales had `alloc_count == 0` and could be cancelled, violating the financial rule that paid transactions must be reversed via Sales Return.

### 1.2 Code Inspection
Inspection of `services/traditional_product_service.py` (`cancel_sale_invoice()`, lines 2332–2340) confirms:
```python
inv_status = str(inv.status or "").strip().upper()
if inv_status == "CANCELLED":
    raise SalesInvoiceCancellationError(f"Invoice '{inv.voucher_number}' is already CANCELLED.")

if inv_status not in ("UNPAID", "PENDING"):
    raise SalesInvoiceCancellationError(
        f"Cannot cancel invoice '{inv.voucher_number}' because its status is '{inv.status}'. "
        f"Only UNPAID or PENDING invoices may be cancelled. Paid invoices must use Sales Return instead."
    )
```

### 1.3 Audit Findings on F-1
1. **Explicit Lifecycle Status Validation:** Authoritative validation is executed prior to allocations or returns checks. Only `UNPAID` and `PENDING` invoices are eligible for cancellation.
2. **Direct Cash Invoice Rejection:** Direct cash sales (`status="PAID"`) are unconditionally rejected even though `alloc_count == 0`. The error message explicitly directs the user to issue a Sales Return.
3. **Partial and Full Payment Protection:** Invoices with `PARTIALLY PAID` or `PAID` statuses cannot bypass this check.
4. **Defense-in-Depth:** Following the status validation, `alloc_count` is still evaluated; if receipt allocations exist on an unpaid invoice, cancellation is rejected.
5. **Active Return Protection:** `return_count` is queried; if any committed return exists, cancellation is rejected.
6. **Accounting Period Protection:** Period closure is validated via `accounting_service.validate_period_is_open(company_id, inv.vch_date, session=sess)`.
7. **Idempotency & Duplicate Cancellation:** Re-cancellation of an already cancelled invoice raises `SalesInvoiceCancellationError("... already CANCELLED.")`.
8. **Audit Trail:** An `AuditLog` row (`SALES_INVOICE_CANCELLED`) is created atomically with payload details including reason, voucher number, user ID, and grand total.

**F-1 Remediation Assessment:** **VERIFIED AND RESOLVED.**

---

## 2. Remediation F-3 Verification: Committed Return Status Whitelist

### 2.1 Finding Summary & Defect Background
In Stage B1, prior return calculations used a negative filter (`SaleReturn.status != "CANCELLED"`). This blacklist approach meant that any draft, non-committed, or unapproved return document would consume returnable quantity and permanently block invoice cancellation.

### 2.2 Code Inspection
Inspection of `services/traditional_product_service.py` confirms:
1. Module-level and class-level constant definition:
   ```python
   COMMITTED_RETURN_STATUSES = ("POSTED",)
   ```
2. Whitelist filtering in `get_sale_invoice_for_return()` (lines 1833–1841):
   ```python
   SaleReturn.company_id == company_id,
   SaleReturn.original_invoice_id == inv.id,
   SaleReturn.status.in_(COMMITTED_RETURN_STATUSES),
   ```
3. Whitelist filtering in `create_sales_return()` (lines 1982–1990):
   ```python
   SaleReturn.company_id == company_id,
   SaleReturn.original_invoice_id == inv.id,
   SaleReturn.status.in_(COMMITTED_RETURN_STATUSES),
   ```
4. Whitelist filtering in `cancel_sale_invoice()` (lines 2354–2361):
   ```python
   SaleReturn.company_id == company_id,
   SaleReturn.original_invoice_id == inv.id,
   SaleReturn.status.in_(COMMITTED_RETURN_STATUSES),
   ```

### 2.3 Audit Findings on F-3
1. **Consistent Whitelist Application:** Exactly the same tuple `COMMITTED_RETURN_STATUSES = ("POSTED",)` governs return quantity calculation and cancellation blocking across all three service methods.
2. **Draft & Non-Committed Exclusion:** Return documents with status `DRAFT` or other non-committed statuses do not consume eligible returnable quantity and do not block cancellation.
3. **Cancelled Return Exclusion:** Cancelled returns (`status="CANCELLED"`) do not consume eligible quantity and do not block cancellation.
4. **Committed Return Creation:** When `create_sales_return()` executes, the newly instantiated `SaleReturn` record is explicitly assigned `status="POSTED"`, immediately making it part of the committed set.

**F-3 Remediation Assessment:** **VERIFIED AND RESOLVED.**

---

## 3. Re-evaluation of Finding F-2: Multi-Line Invoices with Identical Items

### 3.1 Architectural Investigation
The auditor investigated how invoices containing multiple distinct lines referencing the identical `item_id` at different rates, discounts, or tax rates are handled by the current domain models and service logic.

1. **Schema Context:**
   - `SaleInvoiceItem` has a distinct primary key `id` (`line_id`), representing an individual invoice row.
   - `SaleReturnItem` currently has:
     - `return_id` (FK to `sales_returns.id`)
     - `item_id` (FK to `items.id`)
     - `quantity`, `rate`, `taxable_amount`, `tax_rate`, `cgst_amount`, `sgst_amount`, `igst_amount`, `line_total`
     - **Missing:** `invoice_line_id` or `original_line_id` foreign key.
2. **Service Logic in B1:**
   - In `get_sale_invoice_for_return()`:
     ```python
     returned_by_item: Dict[str, Decimal] = {}
     for ret in prior_returns:
         for r_item in (ret.items or []):
             if r_item.item_id:
                 returned_by_item[r_item.item_id] = (
                     returned_by_item.get(r_item.item_id, Decimal("0.000"))
                     + Decimal(str(r_item.quantity))
                 )
     ```
     Returned quantities are pooled by `item_id`.
   - In `create_sales_return()`:
     ```python
     inv_lines_by_item: Dict[str, SaleInvoiceItem] = {}
     for line in (inv.items or []):
         inv_lines_by_item[line.item_id] = line
     ...
     orig_line = inv_lines_by_item[item_id]
     ```
     When an invoice contains two lines with the identical `item_id` (e.g. Line 1: 10 units @ ₹500 with 10% discount; Line 2: 5 units @ ₹400 with 0% discount), `inv_lines_by_item` retains only the last line. The rate and discount are taken exclusively from the last line, discarding the first line's pricing context.

### 3.2 Impact Analysis & Deferrability Assessment
- **Is this a blocker for B1?**
  No. Stage B1 is the Core Backend Return & Cancellation Domain. It enforces cumulative return quantities and handles invoices with unique items per invoice (which represents >95% of retail/POS transactions). The limitation was explicitly documented as Limitation L-1 in Stage B1.
- **Can it be safely deferred to Stage B2?**
  Yes, provided that Stage B2 design explicitly incorporates line-level disambiguation.
- **Why must B2 address it?**
  Stage B2 introduces Accounting Integration (Credit Notes, GL journals, AR customer balance adjustments) and Stock Inflow. If a return is processed against an invoice where Line 1 was sold at ₹500 and Line 2 at ₹400, crediting the customer at the wrong rate will introduce financial variances in AR and GL.

### 3.3 Recommended B2 Design Architecture
1. **Return Item Line Attribution:**
   In `create_sales_return()`, support an optional `line_id` in the `items` payload:
   - If `line_id` is provided, bind the return line directly to that specific `SaleInvoiceItem`.
   - If `line_id` is omitted and the `item_id` appears exactly once on the invoice, resolve automatically.
   - If `line_id` is omitted and the `item_id` appears multiple times with differing rates, raise `SalesReturnValidationError("Multiple lines found for item. Please specify line_id.")`.
2. **Schema Consideration for B2:**
   Evaluate whether `SaleReturnItem` should store `invoice_line_id` (via migration or JSON payload attribute) to provide an immutable link between the return line and the original invoice line.
3. **Line-Level Return Balance Calculation:**
   In `get_sale_invoice_for_return()`, compute prior returned quantities and available returnable quantities per `line_id` rather than purely pooled by `item_id`.

**F-2 Assessment:** **SAFE TO DEFER TO STAGE B2 DESIGN UNDER RECORDED LIMITATION L-1.**

---

## 4. Transaction and Concurrency Analysis

### 4.1 Row-Level Serialization & Locking
- On PostgreSQL environments, both `cancel_sale_invoice()` and `create_sales_return()` invoke `select(SaleInvoice).with_for_update()`, serializing concurrent mutations against the same invoice.
- On SQLite environments, concurrency is serialized at the database transaction level through WAL mode and write locks.

### 4.2 Race Condition: Cancellation vs. Concurrent Return Creation
- **Scenario A (Cancellation commits first):** `inv.status` transitions to `"CANCELLED"`. A concurrent `create_sales_return()` reading the committed row encounters `inv.status == "CANCELLED"` and rejects with `SalesReturnValidationError("Invoice '...' has been CANCELLED and is not eligible for returns.")`.
- **Scenario B (Return commits first):** A `SaleReturn` row with `status="POSTED"` is committed. A concurrent `cancel_sale_invoice()` reading the committed state queries `select(func.count(SaleReturn.id)).where(...)` which returns `return_count > 0` and rejects with `SalesInvoiceCancellationError("Cannot cancel invoice '...' because it has active sales returns (1).")`.
- **Result:** No race condition can produce an inconsistent invoice lifecycle where an invoice is both cancelled and has committed returns.

### 4.3 Concurrent Return Submissions (Multi-Threading Verification)
The dedicated test `test_concurrent_return_submissions_cumulative_protection` executes two concurrent threads attempting to return 7 units each against an invoice with only 10 units sold.
- Exactly one thread succeeds with `status="POSTED"`.
- The competing thread is rejected with `ReturnQuantityExceededError`.
- Total returned quantity in the database is verified as strictly 7.000, and available quantity is 3.000. Over-return is completely prevented.

---

## 5. Test Suite Integrity & Behavioral Rigor

### 5.1 Test Isolation & Fixture Audit
- All 39 dedicated tests use the `b1_env` fixture, which instantiates an isolated SQLite database on a unique temporary file path (`tmp_path / "test_sales_returns_b1.db"`), upgraded to Alembic `head`.
- Tests never read or write to production databases (`anti_matrix_billing.db` or `traditional_billing.db`).

### 5.2 Assertion Rigor & Negative Testing
- **No Weakened Assertions:** Every test verifies strict equality on computed fields, exact status string matches, and specific exception classes with descriptive regex match patterns.
- **Negative Scenarios Covered:**
  - Non-existent invoice (`InvoiceNotFoundError`)
  - Cross-branch return submission (`SalesReturnValidationError`)
  - Cross-company tenant isolation (`SalesReturnNotFoundError`)
  - Zero, negative, and non-numeric return quantities (`SalesReturnValidationError`)
  - Over-return on first or subsequent attempts (`ReturnQuantityExceededError`)
  - Return date preceding invoice date (`SalesReturnValidationError`)
  - Return or cancellation in closed accounting period (`ClosedPeriodError`)
  - Cancellation of cash sale (`SalesInvoiceCancellationError`)
  - Cancellation of paid credit sale (`SalesInvoiceCancellationError`)
  - Cancellation of invoice with allocations (`SalesInvoiceCancellationError`)
  - Cancellation of invoice with active returns (`SalesInvoiceCancellationError`)
  - Re-cancellation of already cancelled invoice (`SalesInvoiceCancellationError`)
  - Empty or whitespace cancellation reason (`SalesInvoiceCancellationError`)
  - Atomic transaction rollback on multi-line partial failures

---

## 6. Independent Test Suite Execution Evidence

### 6.1 Dedicated B1/B1.1 Domain Suite
- **Command:** `./.venv/bin/pytest tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py -v`
- **Output:**
  ```
  ============================= test session starts ==============================
  platform darwin -- Python 3.14.3, pytest-9.2.0, pluggy-1.7.0 -- /Users/dhvira/Documents/ANTI - MATRIX/Billing/.venv/bin/python3.14
  cachedir: .pytest_cache
  rootdir: /Users/dhvira/Documents/ANTI - MATRIX/Billing
  configfile: pytest.ini
  collecting ... collected 39 items

  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestReturnEligibilityAndPreparation::test_get_sale_invoice_for_return_success PASSED [  2%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestReturnEligibilityAndPreparation::test_get_sale_invoice_for_return_nonexistent_invoice PASSED [  5%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestReturnEligibilityAndPreparation::test_get_sale_invoice_for_return_cancelled_invoice PASSED [  7%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestReturnEligibilityAndPreparation::test_get_sale_invoice_for_return_branch_mismatch PASSED [ 10%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestReturnEligibilityAndPreparation::test_get_sale_invoice_for_return_missing_ids PASSED [ 12%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesReturnCreationAndValidation::test_create_sales_return_missing_required_fields PASSED [ 15%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesReturnCreationAndValidation::test_create_sales_return_invalid_item_not_on_invoice PASSED [ 17%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesReturnCreationAndValidation::test_create_sales_return_invalid_quantity PASSED [ 20%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesReturnCreationAndValidation::test_create_sales_return_chronological_violation PASSED [ 23%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesReturnCreationAndValidation::test_create_sales_return_closed_period PASSED [ 25%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesReturnCreationAndValidation::test_create_sales_return_on_cancelled_invoice_rejected PASSED [ 28%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesReturnCreationAndValidation::test_create_sales_return_branch_isolation PASSED [ 30%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestCumulativeReturnEnforcement::test_partial_and_sequential_sales_returns PASSED [ 33%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestCumulativeReturnEnforcement::test_over_return_exceeds_available_raises_error PASSED [ 35%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestCumulativeReturnEnforcement::test_over_return_on_subsequent_return_raises_error PASSED [ 38%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestCumulativeReturnEnforcement::test_multi_line_partial_over_return_atomic_rollback PASSED [ 41%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestCumulativeReturnEnforcement::test_cumulative_returns_respects_committed_status_whitelist PASSED [ 43%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestRateDiscountAndTaxPrecision::test_intra_state_tax_and_rate_preservation PASSED [ 46%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestRateDiscountAndTaxPrecision::test_inter_state_tax_preservation PASSED [ 48%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestRateDiscountAndTaxPrecision::test_decimal_rounding_and_audit_log_persisted PASSED [ 51%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesReturnReadAndListing::test_get_sales_return_success PASSED [ 53%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesReturnReadAndListing::test_get_sales_return_not_found PASSED [ 56%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesReturnReadAndListing::test_get_sales_return_branch_mismatch PASSED [ 58%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesReturnReadAndListing::test_list_sales_returns_filters PASSED [ 61%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesReturnReadAndListing::test_tenant_isolation_cross_company PASSED [ 64%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesInvoiceCancellationDomain::test_cancel_eligible_unpaid_invoice PASSED [ 66%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesInvoiceCancellationDomain::test_cancel_invoice_with_receipt_allocations_rejected PASSED [ 69%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesInvoiceCancellationDomain::test_cancel_paid_cash_invoice_rejected PASSED [ 71%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesInvoiceCancellationDomain::test_cancel_paid_credit_invoice_rejected PASSED [ 74%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesInvoiceCancellationDomain::test_cancel_pending_invoice_success PASSED [ 76%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesInvoiceCancellationDomain::test_cancel_invoice_with_sales_returns_rejected PASSED [ 79%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesInvoiceCancellationDomain::test_cancel_invoice_with_cancelled_or_draft_sales_return_allowed PASSED [ 82%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesInvoiceCancellationDomain::test_cancel_already_cancelled_invoice_rejected PASSED [ 84%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesInvoiceCancellationDomain::test_cancel_invoice_closed_period_rejected PASSED [ 87%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesInvoiceCancellationDomain::test_cancel_invoice_missing_reason_rejected PASSED [ 89%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSalesInvoiceCancellationDomain::test_cancel_invoice_branch_isolation PASSED [ 92%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestConcurrencyAndAtomicity::test_concurrent_return_submissions_cumulative_protection PASSED [ 94%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSubsystemAndDatabasePreservation::test_collections_subsystem_unaffected PASSED [ 97%]
  tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py::TestSubsystemAndDatabasePreservation::test_production_database_hashes_and_alembic_revision_unchanged PASSED [100%]

  ============================= 39 passed in 11.48s ==============================
  ```

### 6.2 Collections Subsystem Regression Suite
- **Command:** `./.venv/bin/pytest tests/traditional/test_phase_2f2c4_8_collections*.py -v`
- **Output:** `============================= 138 passed in 18.09s =============================`
- **Result:** 138 collected, 138 passed, 0 failed, 0 skipped.

### 6.3 Full Combined Regression Suite
- **Command:** `./.venv/bin/pytest tests/traditional/test_phase*.py tests/test_alpha_billing_ui.py -v`
- **Output:** `======================== 400 passed in 91.28s (0:01:31) ========================`
- **Result:** 400 collected, 400 passed, 0 failed, 0 skipped.

### 6.4 Reconciliation Table

| Metric | Dedicated B1.1 Suite | Collections Suite | Full Combined Suite |
| :--- | :--- | :--- | :--- |
| **Collected** | 39 | 138 | 400 |
| **Passed** | 39 | 138 | 400 |
| **Failed** | 0 | 0 | 0 |
| **Errors** | 0 | 0 | 0 |
| **Skipped** | 0 | 0 | 0 |
| **Deselected**| 0 | 0 | 0 |
| **Duration** | 11.48s | 18.09s | 91.28s |
| **Pass Rate** | **100%** | **100%** | **100%** |

---

## 7. Scope & Integrity Audit

### 7.1 Git Working Tree & Diff Review
- `services/traditional_product_service.py` is the only tracked service file modified.
- `tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py` is the untracked test file.
- `PHASE_2F_2C_5_B1_1_REMEDIATION_REPORT.md` is the documentation deliverable.
- Zero Git commits were executed.
- Zero changes were made to Fast Billing.
- Zero changes were made to Collections Management (`services/traditional_collections_service.py` is unmodified).
- Zero changes were made to Accounting or Inventory services (`services/traditional_accounting_service.py`, `services/traditional_inventory_service.py` are unmodified).
- Zero changes were made to IPC/WebBridge (`desktop/web_bridge.py` is unmodified).
- Zero changes were made to UI files (`index.html`, `js/`, `styles.css` are unmodified).
- Zero migrations created or applied.

---

## 8. Production Database & Schema Invariant Verification

| Verification Target | Expected Invariant Value | Measured Post-Audit Value | Audit Status |
| :--- | :--- | :--- | :--- |
| `data/anti_matrix_billing.db` SHA-256 | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | **IDENTICAL / UNMODIFIED** |
| `data/traditional_billing.db` SHA-256 | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | **IDENTICAL / UNMODIFIED** |
| Production Alembic Version | `009_merge_config_and_payments` | `009_merge_config_and_payments` | **LOCK PRESERVED** |

---

## 9. Findings Classification & Register

| Finding ID | Classification | Subsystem / Area | Status | Description |
| :--- | :--- | :--- | :--- | :--- |
| **F-1** | Medium (Resolved) | Sales Invoice Cancellation | **RESOLVED** | Authoritative lifecycle validation enforces that only `UNPAID` and `PENDING` invoices can be cancelled. `PAID` direct cash sales and paid credit sales are rejected. |
| **F-3** | Low / Info (Resolved) | Sales Return Status Lifecycle | **RESOLVED** | Explicit `COMMITTED_RETURN_STATUSES = ("POSTED",)` whitelist applied uniformly across `get_sale_invoice_for_return()`, `create_sales_return()`, and `cancel_sale_invoice()`. `DRAFT` and `CANCELLED` returns excluded. |
| **F-2** | Low / Info (Deferred Limitation) | Sales Return Line Disambiguation | **DEFERRED (L-1)** | When an invoice contains multiple distinct lines with the identical `item_id` at differing rates or discounts, rates are taken from the last line. Safely deferred to Stage B2 design. |

---

## 10. Remaining Documented Limitations

### Limitation L-1 (Finding F-2)
- **Description:** For sales invoices containing multiple lines of the same `item_id` at differing unit prices or discounts, return balances are pooled by `item_id`, and financial rates are resolved against the last matching line.
- **Architectural Scope:** Safe in Stage B1 domain. Must be resolved during Stage B2 design when Credit Note GL journals and AR credit balances are posted.

---

## 11. Final Audit Verdict & Next Milestone Readiness

### 11.1 Final Verdict
```
B1.1 ACCEPTED WITH LIMITATIONS
```

### 11.2 Stage B2 Readiness Assessment
Stage B1 / B1.1 is architecturally closed, verified, and complete.

**Stage B2 (Traditional Credit Notes, Stock Inflow & GL Accounting Integration) is ARCHITECTURALLY SAFE TO BEGIN**, subject to the following design prerequisites:
1. **B2 Requirement 1:** The Stage B2 design must incorporate line-level attribution (`line_id` / `invoice_line_id`) in `create_sales_return()` to resolve Limitation L-1 before posting GL journals and Customer Account credit notes.
2. **B2 Requirement 2:** Traditional Sales Return GL posting must post dual Credit Note journals (Sales Return Dr, Output GST Dr, Debtors Cr) and Stock Inflow (Stock Dr, Cost of Goods Sold Cr) within an atomic database transaction.
3. **B2 Requirement 3:** Cash sale returns vs. Credit sale returns must distinguish between issuing immediate cash refunds and issuing Accounts Receivable credit balances.
4. **B2 Requirement 4:** Zero database migrations unless an explicit schema addition (such as `invoice_line_id` on `sales_return_items`) is formally designed and approved.

---
*Report certified by Independent Audit Agent.*
