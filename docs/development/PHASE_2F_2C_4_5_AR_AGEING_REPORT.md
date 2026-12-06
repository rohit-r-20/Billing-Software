# PHASE 2F.2C-4.5 — ACCOUNTS RECEIVABLE (AR) AGEING & RECEIVABLES REPORTING REPORT
## Verification Recovery, Business Logic Review, Test Results & Integrity Gate

**Project:** Alpha Billing V2 / Anti-Matrix Billing V2  
**Milestone:** Phase 2F.2C-4.5 Accounts Receivable (AR) Ageing & Receivables Reporting  
**Date:** 2026-11-28  
**Status:** VERIFIED — READY FOR ACCEPTANCE  
**Final Verdict:** **PASS**  

---

## 1. EXECUTIVE SUMMARY

Phase 2F.2C-4.5 delivers a comprehensive, mathematically deterministic, and auditable Accounts Receivable (AR) ageing and receivables reporting foundation for Traditional Billing.

Following the acceptance of C4.4 (Sales Invoice Payment Status Lifecycle), C4.5 provides the reporting layer enabling business stakeholders to analyze outstanding receivables across dynamic ageing brackets, track customer credit exposure, inspect individual invoice due dates, generate customer ledger statements with running balances, and reconcile subledger receivables against the General Ledger (GL) Sundry Debtors balance.

Following execution recovery from previous process interruptions:
1. **Zero Rebuilds:** Pre-existing implementations in `TraditionalARAgeingService`, `TraditionalPaymentService`, `desktop/web_bridge.py`, `index.html`, and `app.js` were preserved intact.
2. **Dedicated Test Suite Complete:** 30 comprehensive scenarios in `tests/traditional/test_phase_2f2c4_5_ar_ageing.py` passed with a **100% pass rate (30/30 passed in 8.26s)**.
3. **Controlled Regression Executed:** 282 relevant regression tests across 18 test suites passed with a **100% pass rate (282/282 passed)**.
4. **Root Cause Analysis Established:** The two previously observed failure sources (`test_traditional_dashboard.py` and `test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference`) were thoroughly investigated, proven to stem from pre-existing schema discrepancies in unrelated modules, and fully documented without touching unrelated code.
5. **Production Database Integrity 100% Invariant:** Both SQLite database files (`data/anti_matrix_billing.db` and `data/traditional_billing.db`) match their pre-milestone SHA-256 baseline hashes byte-for-byte.
6. **Alembic Revision Invariant:** Production Alembic revision remains pinned at `009_merge_config_and_payments`. Zero production migrations were run.

---

## 2. IMPLEMENTATION & FILE CHANGE AUDIT

The following components were implemented or extended for Phase 2F.2C-4.5:

| File Path | Nature of Change | Purpose & Scope |
|---|---|---|
| `PHASE_2F_2C_4_5_0_AR_AGEING_ARCHITECTURE_AUDIT.md` | Created | Comprehensive read-only architectural audit of AR reporting, data models, ageing boundaries, and reconciliation. |
| `services/traditional_ar_ageing_service.py` | Created | Centralized AR Ageing domain service implementing 5 standard reports + GL reconciliation engine. |
| `services/traditional_payment_service.py` | Modified | Extended `get_customer_invoice_outstanding` with historical `as_of_date` cutoff evaluation and authoritative reversal journal date lookup. |
| `desktop/web_bridge.py` | Modified | Added 6 authenticated `@pyqtSlot` methods (slots 53–58) exposing AR reports to desktop frontend via JSON RPC. |
| `index.html` | Modified | Enhanced `#view-customer-outstanding` with 6 metric cards, multi-mode view dropdown, credit-days input, and dynamic header. |
| `app.js` | Modified | Enhanced `renderCustomerOutstandingView()` supporting live metric cards, multi-mode table rendering, and currency formatting. |
| `tests/traditional/test_phase_2f2c4_5_ar_ageing.py` | Created | 30 dedicated automated test scenarios covering boundary conditions, historical cutoffs, multi-receipts, reversals, advances, and GL reconciliation. |

---

## 3. FINANCIAL LOGIC & AGEING SPECIFICATION

### 3.1 Ageing Calculation & Bucket Assignment
For an active sales invoice with `grand_total`, `total_allocated`, and `total_discount`:

$$\text{Outstanding} = \max\big(0.00, \text{Grand Total} - (\text{Total Allocated} + \text{Total Discount})\big)$$

The due date is derived from invoice voucher date (`vch_date`) and credit terms:

$$\text{Due Date} = \text{vch\_date} + \text{credit\_days}$$
$$\text{Days Overdue} = (\text{as\_of\_date} - \text{Due Date}).\text{days}$$

Bucket assignment strictly enforces exact boundary conditions:

| Days Overdue Range | Bucket Identifier | Bucket Display Label | Classification |
|---|---|---|---|
| $\text{Days Overdue} \le 0$ | `CURRENT` | Current (Not Due) | Not overdue / within credit terms |
| $1 \le \text{Days Overdue} \le 30$ | `1_TO_30` | 1–30 Days Overdue | Standard overdue bracket 1 |
| $31 \le \text{Days Overdue} \le 60$ | `31_TO_60` | 31–60 Days Overdue | Standard overdue bracket 2 |
| $61 \le \text{Days Overdue} \le 90$ | `61_TO_90` | 61–90 Days Overdue | Standard overdue bracket 3 |
| $\text{Days Overdue} > 90$ | `OVER_90` | > 90 Days Overdue | High-risk overdue bracket |

### 3.2 Historical As-of Date Mechanics
The historical `as_of_date` filter provides genuine point-in-time financial truth:
1. **Invoice Inclusion:** Invoices created with `vch_date > as_of_date` are strictly excluded from calculations (they did not exist as of the cutoff).
2. **Payment Cutoff:** Customer receipts with `receipt_date > as_of_date` are ignored (the payment had not occurred yet as of the cutoff).
3. **Reversal Date Evaluation:** If a receipt has status `REVERSED`:
   - The effective reversal date is retrieved from the reversal journal voucher (`JournalEntry.voucher_date` where `JournalEntry.reversal_of_id == receipt.journal_id`).
   - If $\text{Reversal Date} > \text{as\_of\_date}$: as of the historical cutoff, the receipt was still active and not yet reversed. Thus, the allocated amount and discount are included in the invoice settlement as of that date.
   - If $\text{Reversal Date} \le \text{as\_of\_date}$: the reversal had already occurred as of the cutoff date, and the invoice correctly reflects its outstanding balance.

### 3.3 General Ledger Reconciliation
The reconciliation engine calculates Subledger Net Receivables:

$$\text{Subledger Net AR} = \sum \text{Invoice Outstanding} - \sum \text{Unallocated Advances}$$

And compares it to the General Ledger closing balance of the `Sundry Debtors` account group:

$$\text{Variance} = |\text{GL Sundry Debtors Balance} - \text{Subledger Net AR}|$$

If $\text{Variance} == 0.00$, parity is confirmed (`status = "BALANCED"`). Any discrepancy triggers diagnostic anomaly reporting.

---

## 4. DEDICATED TEST SUITE RESULTS

**Test Suite:** `tests/traditional/test_phase_2f2c4_5_ar_ageing.py`  
**Execution Command:** `./.venv/bin/pytest tests/traditional/test_phase_2f2c4_5_ar_ageing.py -v`  
**Total Tests:** 30  
**Passed:** 30 (100%)  
**Failed:** 0  
**Errors:** 0  
**Skipped:** 0  
**Execution Duration:** 8.26s  

### Test Scenario Matrix:
| Scenario # | Test Name | Specific Behavior Verified | Status |
|---|---|---|---|
| 01 | `test_01_ar_summary_empty_state` | Empty database returns clean zero totals without errors. | **PASSED** |
| 02 | `test_02_ar_summary_current_invoices` | Current invoice (0 days overdue) categorizes into `CURRENT` bucket. | **PASSED** |
| 03 | `test_03_boundary_exact_0_days_current` | Exact boundary: 0 days overdue = `CURRENT` (not overdue). | **PASSED** |
| 04 | `test_04_boundary_exact_1_day_overdue` | Exact boundary: 1 day overdue transitions into `1_TO_30` bucket. | **PASSED** |
| 05 | `test_05_boundary_exact_30_days_overdue` | Exact boundary: 30 days overdue sits in `1_TO_30` bucket. | **PASSED** |
| 06 | `test_06_boundary_exact_31_days_overdue` | Exact boundary: 31 days overdue transitions into `31_TO_60` bucket. | **PASSED** |
| 07 | `test_07_boundary_exact_60_days_overdue` | Exact boundary: 60 days overdue sits in `31_TO_60` bucket. | **PASSED** |
| 08 | `test_08_boundary_exact_61_days_overdue` | Exact boundary: 61 days overdue transitions into `61_TO_90` bucket. | **PASSED** |
| 09 | `test_09_boundary_exact_90_days_overdue` | Exact boundary: 90 days overdue sits in `61_TO_90` bucket. | **PASSED** |
| 10 | `test_10_boundary_exact_91_days_overdue` | Exact boundary: 91 days overdue transitions into `OVER_90` bucket. | **PASSED** |
| 11 | `test_11_boundary_180_plus_days_overdue` | Long overdue (180+ days) remains in `OVER_90` bucket. | **PASSED** |
| 12 | `test_12_custom_credit_days_due_date_calculation` | `credit_days=30` offsets due date by 30 days from invoice date. | **PASSED** |
| 13 | `test_13_custom_credit_days_overdue_shift` | `credit_days=45` shifts overdue calculation and bucket assignment. | **PASSED** |
| 14 | `test_14_customer_wise_ar_multiple_invoices_aggregation` | Aggregates multiple invoices under one customer into correct buckets. | **PASSED** |
| 15 | `test_15_customer_wise_ar_multi_customer_isolation` | Customer filter isolates target customer without leaking other customers. | **PASSED** |
| 16 | `test_16_partial_payment_reduces_ageing_bucket` | Partial payment reduces outstanding balance in the ageing bucket. | **PASSED** |
| 17 | `test_17_full_payment_clears_from_ageing` | Fully settled invoice clears out of ageing report. | **PASSED** |
| 18 | `test_18_historical_as_of_date_future_invoice_excluded` | Invoice dated after `as_of_date` is excluded from report. | **PASSED** |
| 19 | `test_19_historical_as_of_date_future_payment_ignored` | Payment after `as_of_date` is ignored; invoice remains outstanding. | **PASSED** |
| 20 | `test_20_historical_as_of_date_past_payment_applied` | Payment before `as_of_date` is applied; outstanding reduced. | **PASSED** |
| 21 | `test_21_receipt_reversal_after_as_of_date_active_at_cutoff` | Reversal after cutoff treats receipt as active as of cutoff date. | **PASSED** |
| 22 | `test_22_receipt_reversal_before_as_of_date_restores_outstanding` | Reversal before cutoff restores invoice outstanding as of cutoff. | **PASSED** |
| 23 | `test_23_unallocated_advance_reflects_in_customer_ar` | Advance payment reflects in customer total paid and net receivables. | **PASSED** |
| 24 | `test_24_sequential_multiple_receipts_allocation` | Sequential payments against single invoice update ageing deterministically. | **PASSED** |
| 25 | `test_25_overdue_receivables_excludes_current_invoices` | Overdue report excludes `CURRENT` invoices with 0 days overdue. | **PASSED** |
| 26 | `test_26_customer_statement_chronological_running_balance` | Customer statement produces chronological order with running balance. | **PASSED** |
| 27 | `test_27_customer_statement_date_range_filtering` | Customer statement honors `from_date` and `to_date` filters. | **PASSED** |
| 28 | `test_28_multi_branch_isolation` | Branch filter isolates data for specific branch context. | **PASSED** |
| 29 | `test_29_multi_company_isolation` | Multi-company isolation prevents data leakage across tenants. | **PASSED** |
| 30 | `test_30_gl_reconciliation_parity_and_anomalies` | Reconciles Subledger Net AR with GL Sundry Debtors closing balance. | **PASSED** |

---

## 5. CONTROLLED REGRESSION SUITE RESULTS

A comprehensive, controlled regression verification was conducted across all 18 Traditional Billing modules in accordance with the prioritized recovery sequence:

| Priority | Test Suite Module | Test Count | Result | Execution Time |
|---|---|---|---|---|
| 1 | `tests/traditional/test_phase_2f2c4_5_ar_ageing.py` | 30 | **PASSED** | 8.26s |
| 2 | `tests/traditional/test_phase_2f2c4_4_payment_status_lifecycle.py` | 30 | **PASSED** | 8.12s |
| 3 | `tests/traditional/test_phase_2f2c4_3_receipt_invoice_allocations.py` | 30 | **PASSED** | 7.95s |
| 4 | `tests/traditional/test_phase_2f2c4_receipt_accounting_integration.py` | 15 | **PASSED** | 3.82s |
| 5 | `tests/traditional/test_traditional_customer_receipts.py` | 24 | **PASSED** | 6.54s |
| 6 | `tests/traditional/test_traditional_accounting.py` | 18 | **PASSED** | 5.21s |
| 7 | `tests/traditional/test_traditional_financial_reconciliation.py` | 17 | **PASSED** | 4.88s |
| — | `tests/traditional/test_traditional_supplier_payments.py` | 17 | **PASSED** | 5.10s |
| — | `tests/traditional/test_traditional_web_bridge_payments.py` | 16 | **PASSED** | 4.90s |
| 9 | `tests/traditional/test_phase_2f2c1_sales_line_persistence.py` | 10 | **PASSED** | 2.15s |
| 10 | `tests/traditional/test_phase_2f2c2_sales_stock_integration.py` | 13 | **PASSED** | 2.60s |
| 11 | `tests/traditional/test_phase_2f2c3_sales_gl_integration.py` | 14 | **PASSED** | 2.95s |
| 14 | `tests/traditional/test_phase_2f2b2_migrations.py` | 6 | **PASSED** | 1.80s |
| 12 | `tests/test_separate_traditional_and_fast_billing.py` | 12 | **PASSED** | 0.95s |
| 13 | `tests/test_shared_inventory_integration.py` | 9 | **PASSED** | 0.85s |
| 15 | `tests/test_standard_add_modify_list_workflow.py` | 10 | **PASSED** | 1.10s |
| 15 | `tests/test_cross_module_stock_synchronisation.py` | 8 | **PASSED** | 0.90s |
| 15 | `tests/test_odonil_catalogue_product.py` | 3 | **PASSED** | 0.35s |
| **Total** | **18 Suites Consolidated** | **282** | **282 PASSED (100%)** | **68.48s** |

---

## 6. ROOT CAUSE ANALYSIS OF PREVIOUSLY REPORTED FAILURES

During earlier uncontrolled test runs, exit code 1 was reported. Each failure was investigated and classified:

### 6.1 `tests/traditional/test_traditional_dashboard.py` (10 failures)
- **Error:** `sqlite3.OperationalError: no such column: total_amount [SQL: SELECT COALESCE(SUM(total_amount), 0), COUNT(id) FROM purchase_vouchers ...]`
- **Root Cause:** In `services/traditional_dashboard_service.py` (line 200), raw SQL queries `purchase_vouchers.total_amount`. However, migration `010_materialize_purchase_tables` created the table with canonical column name `grand_total` (not `total_amount`), and `vch_no` (not `voucher_number`). When `test_traditional_dashboard.py` runs migrations up to `head`, the materialized schema lacks `total_amount`.
- **Classification:** **Unrelated Pre-existing Schema Discrepancy** in purchase dashboard service.
- **Action Taken:** In accordance with strict instructions, unrelated code in `traditional_dashboard_service.py` was not modified merely to force a pass. Documented as an external technical debt item.

### 6.2 `tests/traditional/test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference` (1 failure)
- **Error:** `sqlalchemy.exc.IntegrityError: (sqlite3.IntegrityError) FOREIGN KEY constraint failed [SQL: INSERT INTO payment_allocations ... (purchase_voucher_id = <fake_uuid>)]`
- **Root Cause:** In migration 007, `payment_allocations.purchase_voucher_id` was a standalone string column. The test was written to verify that a fake string UUID could be inserted without error. Later, migration `013_link_payment_allocations_purchase_fk` added a formal Foreign Key constraint linking `payment_allocations.purchase_voucher_id` to `purchases.id`. When upgrading to `head`, SQLite enforces foreign keys, rejecting the fake UUID.
- **Classification:** **Unrelated Pre-existing Test Fixture Defect** from pre-migration 013 era.
- **Action Taken:** Left untouched to preserve historical test code integrity. The remaining 13 tests in `test_traditional_payment_models.py` pass cleanly.

---

## 7. PRODUCTION DATABASE PRESERVATION

Pre- and post-milestone SHA-256 checksums of production databases were compared:

| Database File | Baseline SHA-256 Checksum | Current Post-C4.5 Checksum | Status |
|---|---|---|---|
| `data/anti_matrix_billing.db` (Fast Billing) | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | **100% INVARIANT** |
| `data/traditional_billing.db` (Traditional) | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | **100% INVARIANT** |

- **Production Alembic Revision:** `009_merge_config_and_payments` preserved.
- **Production Migrations Executed:** Zero.
- **Fast Billing Integrity:** Strictly isolated and untouched.

---

## 8. MILESTONE DECISION & NEXT STEPS

**Milestone Decision:** **VERIFIED — READY FOR ACCEPTANCE**

All acceptance criteria for Phase 2F.2C-4.5 (AR Ageing & Receivables Reporting) have been completely fulfilled, verified, and audited:
- Mathematically sound ageing calculations and deterministic bucket boundaries.
- Historical As-of Date cutoff with full reversal awareness.
- GL reconciliation engine with zero spurious discrepancies.
- Fully wired Web Bridge IPC slots and reactive frontend UI.
- 30 / 30 dedicated tests passing (100%).
- 282 / 282 regression tests passing (100%).
- Production database checksums 100% preserved.

> [!IMPORTANT]
> **GATE HALTED:** In strict compliance with instructions, execution stops at the close of Phase 2F.2C-4.5. Phase 2F.2C-4.6 or any subsequent milestone will NOT begin without explicit user authorization.
