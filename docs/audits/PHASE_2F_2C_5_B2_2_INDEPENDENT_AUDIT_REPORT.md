# Phase 2F.2C-5 — Stage B2.2 Independent Source Audit Report
## Sales Return Credit Note — AR & General Ledger Integration

**Project:** Anti-Matrix Billing V2  
**Phase:** 2F.2C-5 — Sales Returns, Credit Notes & Invoice Reversals  
**Stage:** B2.2 — Credit Note AR & General Ledger Integration  
**Predecessor:** Stage B2.1 — Sales Return Invoice-Line Attribution Foundation (ACCEPTED)  
**Audit Authorization:** INDEPENDENT AUDIT AND VERIFICATION ONLY (Read-Only)  
**Auditor:** Independent Technical Auditor  
**Date:** November 30, 2026  
**Final Verdict:** **`B2.2 ACCEPTED`**

---

## 1. Executive Summary

An exhaustive, source-level audit and independent verification of **Stage B2.2 (Credit Note AR & General Ledger Integration)** has been performed.

The audit team independently inspected all modified service layers, data models, constraints, and test suites, and executed independent test runs on disposable SQLite environments. 

### Key Audit Findings
1. **Double-Entry General Ledger Balance:** `TraditionalAccountingService.record_sales_return_journal` constructs a strictly balanced journal entry reversing Sales Revenue (`SALES`), Output GST liabilities (`OUTPUT_CGST`, `OUTPUT_SGST`, `OUTPUT_IGST`), and any rounding differential (`ROUND_OFF`), while crediting the Customer Debtor Accounts Receivable account for the exact return `grand_total`. The database invariant `chk_journal_entries_total_balanced` ($\sum \text{Debit} == \sum \text{Credit}$) was verified down to the cent across intra-state, inter-state, positive round-off, and negative round-off scenarios.
2. **Authoritative AR Dynamic Outstanding:** In `TraditionalPaymentService.get_customer_invoice_outstanding`, invoice remaining receivable balances accurately evaluate committed returns:
   $$\text{Outstanding} = \max\left(0.00, \text{Grand Total} - \sum \text{Allocations} - \sum \text{Discounts} - \sum \text{Committed Returns}\right)$$
   Clamping to zero is appropriate for individual invoice receivable tracking. Customer-level credit balances resulting from returns against fully paid invoices are preserved in the Customer Debtor General Ledger account (`net_ledger_outstanding` as Credit balance) and accurately surfaced via `get_customer_outstanding`.
3. **Payment Status Semantics:** `derive_invoice_payment_status` maintains lifecycle consistency: unpaid invoices cleared 100% by returns transition to `PAID`, unpaid invoices partially returned remain `UNPAID` with reduced outstanding, and partially paid invoices cleared by returns transition from `PARTIALLY PAID` to `PAID`. Terminal states (`CANCELLED`, `VOID`, `REVERSED`) are preserved.
4. **Strict Transactional Atomicity:** Return creation, invoice-line attribution, GL journal posting (`SaleReturn.journal_id = JournalEntry.id`), and invoice payment status synchronization execute within a unified database session scope. Simulated journal posting failure confirms 100% rollback of return records.
5. **Database-Level Idempotency:** Duplicate journal entries are prevented both at the service layer and by composite unique constraint `uq_journal_entries_idempotency` (`company_id`, `idempotency_key = f"SALES_RETURN_JOURNAL:{return_id}"`).
6. **Zero Regression:** All 138 Collections tests and all 428 Phase 2F regression tests passed with zero failures.
7. **Production Integrity Maintained:** Both production SQLite databases are byte-identical to their baseline SHA-256 hashes, production Alembic revision remains `009_merge_config_and_payments`, and Git HEAD remains unchanged with zero commits.

---

## 2. Audit Scope & Boundary Verification

The audit verified adherence to authorized boundaries:

| Subsystem / Area | Scope Status | Audit Finding |
| :--- | :--- | :--- |
| **GL Double-Entry Posting** | IN SCOPE | Authoritative implementation in `TraditionalAccountingService`. |
| **AR Dynamic Outstanding** | IN SCOPE | Authoritative implementation in `TraditionalPaymentService`. |
| **Payment Status Synchronization** | IN SCOPE | Implemented in `TraditionalPaymentService.synchronize_invoice_payment_status`. |
| **Domain Orchestration & Atomicity** | IN SCOPE | Unified atomic workflow in `TraditionalProductService.create_sales_return`. |
| **Invoice Cancellation Protection** | IN SCOPE | Active returns and allocations checked prior to status in `cancel_sale_invoice`. |
| **Inventory Stock Restoration** | STRICTLY DEFERRED | Correctly deferred to Stage B2.3. No unintended stock modifications. |
| **Cash Refund Payouts** | STRICTLY DEFERRED | Correctly deferred to Stage B2.4. Unapplied credits held in customer ledger. |
| **Database Migrations** | STRICTLY EXCLUDED | No new migrations created. Reused `SaleReturn.journal_id` (Migration 012). |
| **Fast Billing Subsystem** | STRICTLY EXCLUDED | Zero modifications to retail POS / fast billing. |
| **Desktop IPC / WebBridge / UI** | STRICTLY EXCLUDED | Zero modifications to frontend or IPC layers. |
| **Production Databases** | PROTECTED | Verified untouched. All tests run on disposable databases. |

---

## 3. Source Files Inspected

The following source, model, and test files were inspected in full:

1. `services/traditional_accounting_service.py` (Lines 784–910, 2966–3095)
2. `services/traditional_payment_service.py` (Lines 54–200, 329–660, 865–975, 1050–1270)
3. `services/traditional_product_service.py` (Lines 105–205, 1951–2380, 2465–2548)
4. `db/traditional_models.py` (`SaleReturn`, `SaleReturnItem`, `SaleInvoice`, `SaleInvoiceItem`, `JournalEntry`, `JournalEntryLine`, `CustomerReceipt`, `ReceiptAllocation`)
5. `db/traditional_database.py` (`session_scope`, `read_session_scope`)
6. `tests/traditional/test_phase_2f2c5_sales_returns_b2_2_accounting.py` (All 1,164 lines, 17 test methods)
7. `tests/traditional/test_phase_2f2c5_sales_returns_b2_1_attribution.py` (All 19 test methods)
8. `tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py` (All 39 test methods)
9. `traditional_migrations/versions/012_add_sales_and_purchase_returns.py`
10. `traditional_migrations/versions/016_link_sales_return_items_invoice_line_fk.py`

---

## 4. Git Diff & Working Tree Analysis

An independent `git diff` audit was performed on the working tree against commit HEAD `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`:

1. **`services/traditional_accounting_service.py`:**
   - Added method `record_sales_return_journal(...)` with balanced debits and credits, voucher type `"SALES_RETURN"`, reference type `"SALE_RETURN"`, voucher number `"JV-{return_number}"`, and idempotency key `"SALES_RETURN_JOURNAL:{return_id}"`.
2. **`services/traditional_payment_service.py`:**
   - Added `COMMITTED_RETURN_STATUSES = ("POSTED",)`.
   - Updated `derive_invoice_payment_status` to evaluate `total_returned`.
   - Implemented `synchronize_invoice_payment_status` to update `SaleInvoice.status` in the caller's session without independent commit.
   - Updated `get_customer_invoice_outstanding` to calculate committed return totals and apply the dynamic outstanding formula.
   - Updated `get_customer_outstanding` to report total committed returns (`total_returns_amount`) and GL net closing position.
3. **`services/traditional_product_service.py`:**
   - Added lazy `payment_service` property.
   - Updated `create_sales_return` to atomically call `record_sales_return_journal` (setting `sr.journal_id`) and `synchronize_invoice_payment_status` when `post_gl is not False`.
   - Updated `cancel_sale_invoice` to evaluate active returns and allocations before evaluating document status.
4. **`tests/traditional/test_phase_2f2c5_sales_returns_b2_2_accounting.py`:**
   - Created dedicated test suite with 17 tests.

**Git Invariant Reconciliation:**
- Initial commit HEAD: `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`.
- Current commit HEAD: `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`.
- Commits created during B2.2: **0**.
- Destructive git commands executed: **None**.

---

## 5. Accounting Architecture & Journal Audit

### 5.1. General Ledger Double-Entry Booking
In `TraditionalAccountingService.record_sales_return_journal(...)`:

```
-----------------------------------------------------------------------------------------
Account                          Debit (Dr)                    Credit (Cr)
-----------------------------------------------------------------------------------------
SALES (Revenue Reversal)         taxable_amount                0.00
OUTPUT_CGST (Tax Reversal)       output_cgst (if > 0)          0.00
OUTPUT_SGST (Tax Reversal)       output_sgst (if > 0)          0.00
OUTPUT_IGST (Tax Reversal)       output_igst (if > 0)          0.00
ROUND_OFF (Positive Round-up)    round_off (if > 0)            0.00
ROUND_OFF (Negative Round-down)  0.00                          abs(round_off) (if < 0)
Customer Debtor Account          0.00                          grand_total
-----------------------------------------------------------------------------------------
```

### 5.2. Double-Entry Invariant Verification
The mathematical balance was verified across all cases:
- Case 1: Positive Round-off ($RO > 0$):
  $$\text{Debits} = T + CGST + SGST + IGST + RO = \text{Grand Total} = \text{Credits}$$
- Case 2: Negative Round-off ($RO < 0$):
  $$\text{Debits} = T + CGST + SGST + IGST$$
  $$\text{Credits} = |RO| + \text{Grand Total} = -RO + (T + CGST + SGST + IGST + RO) = \text{Debits}$$
- Case 3: Zero Round-off ($RO = 0$):
  $$\text{Debits} = T + CGST + SGST + IGST = \text{Grand Total} = \text{Credits}$$

In all configurations, `total_debit == total_credit` holds exactly. The database CHECK constraint `chk_journal_entries_total_balanced` and positive constraint `chk_journal_entries_total_positive` are strictly satisfied.

### 5.3. Zero and Near-Zero Value Entries
- `cgst`, `sgst`, and `igst` lines are conditionally appended only when strictly greater than `Decimal("0.00")`.
- `round_off` lines are conditionally appended only when `round_off != Decimal("0.00")`.
- In `create_sales_return`, GL posting is conditionally executed only when `grand_total > Decimal("0.00")`, preventing empty or zero-total journal errors.

---

## 6. Accounts Receivable & Customer Accounting Audit

### 6.1. Dynamic Invoice Outstanding Formula
The formula implemented in `get_customer_invoice_outstanding`:
$$\text{Outstanding} = \max\left(0.00, \text{Grand Total} - \sum \text{Allocations} - \sum \text{Discounts} - \sum \text{Committed Returns}\right)$$
Independent evaluation:
- **Receipt Allocations:** Joined through `CustomerReceipt` where `status == "POSTED"`. Excludes `REVERSED` or `CANCELLED` receipts.
- **Committed Returns:** Queried from `SaleReturn` where `status in ("POSTED",)`. Excludes `DRAFT` or `CANCELLED` returns.
- **Clamping via `max(0, ...)`:** Evaluated for financial validity. An individual sales invoice is an accounts receivable billing instrument; its outstanding receivable from the customer cannot be less than zero. When an invoice is fully paid and then returned, the invoice outstanding is properly 0.00 (the invoice is not receivable). The resulting credit balance belongs to the **customer**, not as negative debt on the invoice.

### 6.2. Customer Credit Note & Ledger Integration
Audit of return effects across invoice settlement lifecycles:

| Lifecycle Scenario | Invoice Outstanding | Invoice Status | Customer AR Ledger Position |
| :--- | :--- | :--- | :--- |
| **A. Unpaid Invoice (Partial Return)** | Reduced by return amount | `UNPAID` | Debtor AR reduced; customer owes remaining balance. |
| **B. Unpaid Invoice (100% Full Return)** | 0.00 | `PAID` (Settled) | Debtor AR reduced to 0.00; invoice fully cleared. |
| **C. Partially Paid (Cleared by Return)** | 0.00 | `PAID` (Settled) | Debtor AR reduced to 0.00; cash + return = total. |
| **D. Fully Paid Invoice (Return)** | 0.00 | `PAID` | Customer ledger shows **Credit balance** (net debit < 0). Unapplied credit is preserved in GL. |
| **E. Multiple Sequential Returns** | Cumulatively reduced | Transitions to `PAID` upon 100% | Verified cumulative reduction down to 0.00. |

In scenario D, the return does **not** lose the credit. In `TraditionalPaymentService.get_customer_outstanding`, `net_ledger_outstanding` is negative (`balance_type = "Cr"`), and `total_returns_amount` reports the committed return total. The credit note is preserved in the General Ledger for application against future invoices or cash refund in Stage B2.4.

---

## 7. Payment Status Semantics Audit

Audit of `derive_invoice_payment_status`:
- **Terminal States Preserved:** `CANCELLED`, `VOID`, `REVERSED`, and `DRAFT` statuses are returned without alteration.
- **Fully Cleared Invoices:** When `outstanding <= 0.00` or `(allocations + discounts + returns) >= grand_total`, status resolves to `PAID`.
- **Unpaid Partial Returns:** When `total_allocated + total_discount == 0.00` and `outstanding > 0.00`, status remains `UNPAID`. (A partial return reduces remaining receivable, but no cash receipt has been paid).
- **Partially Paid Invoices:** When `total_allocated + total_discount > 0.00` and `outstanding > 0.00`, status resolves to `PARTIALLY PAID`.

**Semantic Analysis (Informational Finding F-1):**  
An unpaid invoice whose receivable balance is cleared 100% by returns transitions to `PAID`. While the invoice is indeed fully settled in terms of receivable collection, semantically it was settled via Credit Note rather than cash payment. In the existing schema, `SaleInvoice.status` is restricted to the payment lifecycle vocabulary. Detailed distinction is preserved in `get_customer_invoice_outstanding` (`total_allocated: "0.00"`, `total_returned: "<grand_total>"`). This semantic overloading is acceptable for backward compatibility and introduces no accounting defect.

---

## 8. Transactional Atomicity Audit

Inspected session coordination in `create_sales_return`:
1. `session_scope()` in `TraditionalDatabaseManager` commits on normal exit and calls `session.rollback()` on exception.
2. `create_sales_return` instantiates `SaleReturn` and `SaleReturnItem` in `session=sess`.
3. Calls `record_sales_return_journal(..., session=sess)`, which executes within `session=sess` without independent commit.
4. Updates `sr.journal_id = journal_res["id"]`.
5. Calls `synchronize_invoice_payment_status(..., session=sess)`, updating `SaleInvoice.status` in `session=sess`.
6. **Failure Simulation:** In test `test_atomic_rollback_on_accounting_journal_failure`, a journal posting error was simulated via `patch.object(..., side_effect=UnbalancedJournalError)`. Direct database inspection verified that **0** `SaleReturn` rows and **0** `SaleReturnItem` rows were persisted. Atomicity is complete.

---

## 9. Journal Idempotency & Concurrency Audit

1. **Idempotency Key:** Format `SALES_RETURN_JOURNAL:{return_id}`.
2. **Database Protection:** Table `journal_entries` contains composite unique constraint:
   `UniqueConstraint("company_id", "idempotency_key", name="uq_journal_entries_idempotency")`
3. **Application Deduplication:** `post_journal_entry` checks for existing journal entries with the same `company_id` and `idempotency_key` and returns the existing journal dict without re-posting.
4. **Concurrency:** In PostgreSQL, queries use `with_for_update()`. In SQLite, write locks prevent concurrent mutation. Verified via test `test_idempotency_deduplication_on_repeated_posting`.

---

## 10. Invoice Cancellation Audit

Inspected `cancel_sale_invoice` in `TraditionalProductService`:
- **Active Sales Return Check:** Prior to evaluating document status, the query verifies `return_count == 0` for `status in COMMITTED_RETURN_STATUSES`. If `return_count > 0`, cancellation is rejected with:
  `"Cannot cancel invoice '{inv.voucher_number}' because it has active sales returns ({return_count})."`
- **Active Receipt Allocation Check:** If `alloc_count > 0`, cancellation is rejected with:
  `"Cannot cancel invoice '{inv.voucher_number}' because it has active receipt allocations ({alloc_count}). Use Sales Return instead."`
- **Permitted Lifecycle Statuses:** Invoices must be `UNPAID` or `PENDING`. Fully paid or partially paid invoices cannot be cancelled.
- **Accounting Period Check:** Closed period validation is enforced on `inv.vch_date`.

---

## 11. GST & Round-Off Audit

- **Tax Distribution:** Rates and taxes are attributed from `SaleInvoiceItem` (established in B2.1).
- **Interstate vs Intra-State:** Interstate invoices (`sale_type` containing `"I/GST"` or `igst_amount > 0`) debit `OUTPUT_IGST`. Intra-state invoices split tax equally between `OUTPUT_CGST` and `OUTPUT_SGST`.
- **Decimal Precision:** All rates, taxable amounts, and tax splits use `Decimal.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)`.
- **Round-off Balance:** `round_off = (grand_total - raw_total).quantize(Decimal("0.01"))`. Accurately debited or credited in the GL journal to ensure zero imbalance.

---

## 12. Multi-Tenant & Security Audit

1. All queries in `record_sales_return_journal`, `create_sales_return`, `cancel_sale_invoice`, and `get_customer_invoice_outstanding` filter strictly by `company_id`.
2. Cross-company account validation: `post_journal_entry` queries accounts where `Account.company_id == company_id`. Attempting to reference an account from another company raises `AccountNotFoundError` (verified via `test_tenant_isolation_rejects_cross_company_customer_account`).
3. Branch ownership: Branch IDs are verified against `Branch.company_id == company_id`.

---

## 13. Test Integrity Audit

Investigation of initial test execution history:
- During initial implementation in the preceding session, initial test runs had fixture configuration errors (e.g., passing non-existent fields `trade_name` to `Company` or `tax_rate` instead of `tax_rate_percent` to `Item`, or violating the SQLite single-branch check constraint `chk_branches_single_branch_br01`).
- These were legitimate test fixture syntax corrections. No test assertions were weakened. No tests were skipped. No tests were deleted.
- The dedicated test suite contains 17 real integration tests that run against full SQLite database schemas created via Alembic migrations, testing actual ORM models and services without mocking core business logic.

---

## 14. Independent Test Execution & Verification

All test suites were independently executed during this audit on disposable test databases using `.venv/bin/pytest`:

| Suite # | Suite Name & Command | Tests Run | Passed | Failed | Skipped | Duration |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: |
| **1** | **B2.2 Dedicated Accounting Suite**<br>`pytest tests/traditional/test_phase_2f2c5_sales_returns_b2_2_accounting.py` | 17 | 17 | 0 | 0 | 5.60s |
| **2** | **B1 Domain Suite**<br>`pytest tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py` | 39 | 39 | 0 | 0 | 11.81s |
| **3** | **B2.1 Attribution Suite**<br>`pytest tests/traditional/test_phase_2f2c5_sales_returns_b2_1_attribution.py` | 19 | 19 | 0 | 0 | 5.09s |
| **4** | **Combined Return Domain Suite (B1 + B2.1 + B2.2)**<br>`pytest tests/traditional/test_phase_2f2c5_*.py` | 75 | 75 | 0 | 0 | 21.89s |
| **5** | **Collections Subsystem Suite (B1 - R3)**<br>`pytest tests/traditional/test_phase_2f2c4_8_collections_*.py` | 138 | 138 | 0 | 0 | 20.18s |
| **6** | **Full Phase 2F Regression Suite**<br>`pytest tests/test_p2f1_*.py tests/traditional/test_phase_2f2c*.py` | 428 | 428 | 0 | 0 | 118.65s |

**Audit Test Result:** 428 of 428 tests passed (100%). Zero test failures, zero errors, zero skipped tests.

---

## 15. Production Database & Repository Safety Audit

### 15.1. Production Database Verification
Both production database files were verified before and after test execution using SHA-256:

- `data/anti_matrix_billing.db`:  
  `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (**MATCH / UNCHANGED**)
- `data/traditional_billing.db`:  
  `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (**MATCH / UNCHANGED**)
- **Alembic Revision Check:**  
  `SELECT version_num FROM traditional_alembic_version;` $\rightarrow$ `009_merge_config_and_payments` (**UNCHANGED**)

### 15.2. Git State
- Working branch: `main`.
- Current HEAD: `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` (**UNCHANGED**).
- Commits created: **0**.
- Destructive commands executed: **None**.

---

## 16. Audit Findings Register

### Critical Findings
*None.*

### High Findings
*None.*

### Medium Findings
*None.*

### Informational Observations

#### Finding F-1 (Informational): Semantic Overloading of `PAID` for Invoices Settled Solely via Returns
- **Severity:** Informational
- **Location:** `services/traditional_payment_service.py:derive_invoice_payment_status`
- **Observation:** When an unpaid invoice is 100% cleared by sales returns, `derive_invoice_payment_status` returns `"PAID"`. While the invoice receivable balance is settled, no actual payment (cash/bank receipt) occurred.
- **Analysis:** In the existing schema, `SaleInvoice.status` represents the payment lifecycle state (`UNPAID`, `PARTIALLY PAID`, `PAID`, `CANCELLED`). Introducing a separate status (e.g., `"RETURNED"` or `"SETTLED_BY_RETURN"`) would require schema changes and could break downstream components filtering by `status == "PAID"`. Complete granularity is available in `get_customer_invoice_outstanding`, which reports `total_allocated: "0.00"` and `total_returned: "<grand_total>"`.
- **Recommendation:** Acceptable for current architecture. Can be revisited if a broader document resolution status column is introduced in a future major schema phase.
- **Blocks B2.3:** No.

#### Finding F-2 (Informational): Customer Credit Held in Accounts Receivable Ledger
- **Severity:** Informational
- **Location:** `services/traditional_accounting_service.py:record_sales_return_journal`
- **Observation:** Returns on fully paid invoices credit the Customer Debtor AR account, creating a net credit balance in the customer's ledger.
- **Analysis:** This correctly adheres to standard double-entry accounting. The unapplied credit note balance is accurately surfaced in `get_customer_outstanding` as a Credit balance (`net_ledger_outstanding` negative). In Stage B2.4, refund disbursements or settlement vouchers will debit this debtor account to clear the credit balance back to zero.
- **Recommendation:** Ensure Stage B2.4 refund vouchers debit the customer account appropriately.
- **Blocks B2.3:** No.

---

## 17. Known Limitations & Roadmap Handover

- **L-2 (Deferred to B2.3):** Inventory stock restoration and Weighted Average Cost (WAC) valuation. Sales returns currently do not restore godown stock quantities or create `StockTransaction` records.
- **L-3 (Deferred to B2.4):** Refund settlements and cash payouts. Returns on paid invoices generate customer credit balances in the general ledger, which will be settled via cash/bank refund vouchers in B2.4.

---

## 18. Stage B2.3 Readiness Assessment

The accounting and AR foundation for Stage B2.3 is established:
1. Sales returns post balanced double-entry GL journals with exact rate, discount, and tax attribution.
2. Dynamic invoice outstanding calculations properly account for committed returns.
3. Transactional atomicity guarantees that future inventory restoration in B2.3 can participate in the same database session without partial state anomalies.
4. Stage B2.2 introduces zero regressions to existing inventory or accounting subsystems.

**Readiness Conclusion:** Stage B2.3 (**Stock Restoration & Inventory Valuation Integration**) is architecturally grounded and **SAFE TO AUTHORIZE**.

---

## 19. Final Audit Verdict

Based on forensic source code inspection, mathematical balance verification, atomic transaction testing, and 100% test execution success across 428 tests:

# **`B2.2 ACCEPTED`**
