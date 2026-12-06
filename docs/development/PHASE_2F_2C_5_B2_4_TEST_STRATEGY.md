# PHASE 2F.2C-5 — STAGE B2.4 TEST STRATEGY
## Customer Credit Application & Refund Settlement

**Project:** Anti-Matrix Billing V2  
**Subsystem:** Traditional Billing (`tests/traditional/test_phase_2f2c5_sales_returns_b2_4_credit_settlement.py`)  
**Phase:** 2F.2C-5 — Sales Returns, Credit Notes & Invoice Reversals  
**Stage:** B2.4 — Customer Credit Application & Refund Settlement  
**Document:** Deliverable 4 of 4 — Comprehensive Test Architecture & Verification Matrix  
**Status:** DESIGN READY FOR IMPLEMENTATION

---

## 1. Test Strategy Overview

The test architecture for Stage B2.4 establishes rigorous automated verification across five distinct dimensions:
1. **Functional Coverage:** Exhaustive testing of Scenarios A through G for credit applications, alongside partial and full cash/bank refunds.
2. **Double-Entry & AR Reconciliation:** Verification of mathematical GL balance ($\sum \text{Debits} == \sum \text{Credits}$) and subledger reconciliation balance (`reconcile_ar_ageing_with_gl`).
3. **Financial Invariants & Safety Gates:** Strict rejection of over-allocation, over-refund, cross-customer transfers, cross-company access, and closed-period operations.
4. **Concurrency & Race Conditions:** Multithreaded execution testing simultaneous credit applications, concurrent application vs. refund, and idempotency deduplication.
5. **Regression Reconciliation:** 100% preservation of all prior accepted test baselines (94 Phase 2F.2C-5 tests, 138 Collections tests, 447 full Phase 2F tests).

All tests execute on disposable, isolated in-memory or temporary SQLite test databases. Zero writes to production databases (`data/anti_matrix_billing.db`, `data/traditional_billing.db`).

---

## 2. Planned Test Suite Structure

A dedicated test file will be created in `tests/traditional/`:
`tests/traditional/test_phase_2f2c5_sales_returns_b2_4_credit_settlement.py`

### Organized Test Classes:
1. `TestCreditBifurcationAndAvailability`: Verification of $C_{applied\_orig}$ vs $C_{unapplied}$ calculation across unpaid, partially paid, and fully paid invoices.
2. `TestCreditApplicationWorkflows`: Execution of Scenarios A, B, C, D, E, F, and G.
3. `TestCustomerRefundWorkflows`: Cash and Bank refund settlements (full, partial, multiple tranches, bounced/reversed refunds).
4. `TestAccountingAndReconciliationIntegration`: Verification of journal entries, debtor balances, cash/bank balances, and zero-discrepancy AR reconciliation.
5. `TestFinancialInvariantsAndSafetyGates`: Negative testing for over-allocation, over-refund, customer mismatch, invalid invoice status, and closed accounting periods.
6. `TestConcurrencyAndIdempotency`: Multithreaded race-condition tests, row-locking verification, and idempotency replay.
7. `TestAtomicityAndRollback`: Simulated failures during allocation or refund proving all-or-nothing rollback.
8. `TestTenantAndBranchIsolation`: Multi-tenant isolation between Company A and Company B.
9. `TestInvariantSafetyGates`: Production database SHA-256 and Alembic revision immutability tests.

---

## 3. Detailed Test Matrix

### 3.1. Credit Bifurcation & Availability

| Test Case ID | Test Method Name | Scenario / Pre-Condition | Expected Outcome |
| :--- | :--- | :--- | :--- |
| **B24-BIF-01** | `test_unpaid_invoice_return_auto_absorbed` | Return $\le$ Unpaid Invoice Grand Total | $C_{applied\_orig} == G_{ret}$, $C_{unapplied} == 0.00$, Status = `AUTO_ABSORBED` |
| **B24-BIF-02** | `test_fully_paid_invoice_return_generates_full_credit` | Invoice paid 100% prior to return | $C_{applied\_orig} == 0.00$, $C_{unapplied} == G_{ret}$, Status = `AVAILABLE` |
| **B24-BIF-03** | `test_partially_paid_invoice_return_bifurcated` | Invoice partially paid, Return > Outstanding | $C_{applied\_orig} == \text{Outstanding}$, $C_{unapplied} == G_{ret} - \text{Outstanding}$ |
| **B24-BIF-04** | `test_customer_available_credits_query` | Customer has multiple returns with mixed credit states | Returns only returns where available balance $> 0.00$ |

---

### 3.2. Credit Application Workflows (Scenarios A through G)

| Test Case ID | Test Method Name | Scenario / Pre-Condition | Expected Outcome |
| :--- | :--- | :--- | :--- |
| **B24-APP-01** | `test_scenario_a_full_credit_application` | Return credit ₹5,000 applied to Invoice of ₹5,000 | Invoice outstanding = 0 (`PAID`), Return credit = 0 (`FULLY_APPLIED`), No GL journal |
| **B24-APP-02** | `test_scenario_b_partial_credit_application` | Return credit ₹2,000 applied to Invoice of ₹10,000 | Invoice outstanding = ₹8,000 (`PARTIALLY PAID`), Return credit = 0 (`FULLY_APPLIED`) |
| **B24-APP-03** | `test_scenario_c_partial_invoice_credit_application` | Return credit ₹10,000 applied to Invoice of ₹3,500 | Invoice outstanding = 0 (`PAID`), Return credit = ₹6,500 (`PARTIALLY_APPLIED`) |
| **B24-APP-04** | `test_scenario_d_multiple_invoices_settled` | Return credit ₹12,000 applied across 3 invoices | All 3 invoices settled proportionally, 3 `CreditNoteAllocation` rows created |
| **B24-APP-05** | `test_scenario_e_multiple_credit_notes_to_single_invoice` | 2 credit notes (₹6,000 + ₹4,000) applied to ₹15,000 invoice | Invoice outstanding = ₹5,000, both returns reflect exact consumed portions |
| **B24-APP-06** | `test_scenario_f_coexistence_with_receipt_allocations` | Invoice has ₹12,000 cash receipt, receives ₹5,000 credit | Receipt allocation unchanged, Invoice outstanding = ₹3,000 (`PARTIALLY PAID`) |
| **B24-APP-07** | `test_scenario_g_reversal_of_credit_application` | Reversing ₹5,000 allocation on settled invoice | Invoice outstanding returns to ₹5,000 (`UNPAID`), Return credit restored |

---

### 3.3. Customer Refund Workflows

| Test Case ID | Test Method Name | Scenario / Pre-Condition | Expected Outcome |
| :--- | :--- | :--- | :--- |
| **B24-REF-01** | `test_full_cash_refund_settlement` | Available credit ₹5,000 refunded in full via `CASH` | `CustomerRefund` created, GL: Dr Customer ₹5k, Cr Cash ₹5k, Credit = 0 |
| **B24-REF-02** | `test_full_bank_refund_settlement` | Available credit ₹10,000 refunded via `BANK` | GL: Dr Customer ₹10k, Cr Bank ₹10k, UTR reference captured |
| **B24-REF-03** | `test_partial_and_multi_tranche_refund` | Credit ₹8,000 refunded in two tranches (₹3k then ₹5k) | Two `CustomerRefund` vouchers, credit decrements sequentially to 0 |
| **B24-REF-04** | `test_refund_of_remaining_credit_after_application` | Credit ₹10k: ₹4k applied to invoice, remaining ₹6k refunded | Allocation + Refund coexist; total consumed = ₹10k |
| **B24-REF-05** | `test_reversal_of_customer_refund` | Reversing ₹4,000 bank refund | Refund marked `REVERSED`, GL: Dr Bank, Cr Customer, credit restored |

---

### 3.4. Accounting & AR Reconciliation Integration

| Test Case ID | Test Method Name | Verification Target | Expected Outcome |
| :--- | :--- | :--- | :--- |
| **B24-ACC-01** | `test_gl_balance_across_all_refund_types` | Debits == Credits on all refund vouchers | Zero imbalance across `journal_entries` |
| **B24-ACC-02** | `test_reconcile_ar_ageing_balanced_with_unapplied_credits` | AR Reconciliation with unapplied return credit | `reconcile_ar_ageing_with_gl` reports `BALANCED` (0.00 discrepancy) |
| **B24-ACC-03** | `test_reconcile_ar_ageing_balanced_post_credit_application` | AR Reconciliation after applying credit to invoice | `reconcile_ar_ageing_with_gl` reports `BALANCED` (0.00 discrepancy) |
| **B24-ACC-04** | `test_reconcile_ar_ageing_balanced_post_refund` | AR Reconciliation after disbursing cash/bank refund | `reconcile_ar_ageing_with_gl` reports `BALANCED` (0.00 discrepancy) |
| **B24-ACC-05** | `test_zero_cogs_gl_entries_invariant` | Periodic inventory model verification | Zero entries for COGS or Inventory in any B2.4 operation |

---

### 3.5. Financial Invariants, Concurrency & Security

| Test Case ID | Test Method Name | Target Invariant | Expected Outcome |
| :--- | :--- | :--- | :--- |
| **B24-SEC-01** | `test_over_allocation_beyond_invoice_outstanding_rejected` | Allocation amount > Invoice outstanding | Raises `OverAllocationError` |
| **B24-SEC-02** | `test_over_allocation_beyond_available_credit_rejected` | Allocation amount > Available credit | Raises `InsufficientCreditError` |
| **B24-SEC-03** | `test_over_refund_beyond_available_credit_rejected` | Refund amount > Available credit | Raises `InsufficientCreditError` |
| **B24-SEC-04** | `test_cross_customer_credit_application_rejected` | Return belongs to Cust A, Invoice to Cust B | Raises `CustomerMismatchError` |
| **B24-SEC-05** | `test_cross_company_credit_application_rejected` | Return in Comp A, Invoice in Comp B | Raises `CompanyMismatchError` |
| **B24-SEC-06** | `test_application_to_cancelled_or_void_invoice_rejected` | Invoice status is `CANCELLED` | Raises `InvoiceIneligibleError` |
| **B24-SEC-07** | `test_concurrency_protection_on_competing_credit_applications`| Two threads competing for same credit | Exactly 1 succeeds, 1 fails with `InsufficientCreditError` |
| **B24-SEC-08** | `test_concurrency_protection_application_vs_refund` | Thread 1 applies credit, Thread 2 refunds | Strict race protection, available balance never negative |
| **B24-SEC-09** | `test_idempotency_deduplication_on_refund` | Replaying refund with same `idempotency_key` | Returns existing record without duplicate payout |
| **B24-SEC-10** | `test_atomic_rollback_on_refund_gl_failure` | Simulated GL posting failure on refund | Zero `CustomerRefund` vouchers or balances persist |

---

## 4. Regression Execution Protocol

Upon completing Stage B2.4 implementation, the test execution sequence must follow this exact order:
1. **Dedicated B2.4 Test Suite:** `pytest tests/traditional/test_phase_2f2c5_sales_returns_b2_4_credit_settlement.py -v` (Target: ~22 tests).
2. **Cumulative Phase 2F.2C-5 Suite:** `pytest tests/traditional/test_phase_2f2c5_*.py -q` (Target: 94 existing + 22 = ~116 tests).
3. **Collections Regression Suite:** `pytest tests/traditional/test_phase_2f2c4_8_collections_*.py -q` (Target: 138 tests).
4. **Full Phase 2F Regression Suite:** `pytest tests/test_p2f1_*.py tests/traditional/test_phase_2f2c*.py -q` (Target: 447 existing + 22 = ~469 tests).
5. **Production Integrity Check:** SHA-256 and Alembic verification.
