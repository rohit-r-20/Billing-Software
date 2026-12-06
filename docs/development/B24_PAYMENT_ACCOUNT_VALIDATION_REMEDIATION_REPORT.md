# B2.4 Payment Account Validation Remediation Report

**Date:** 2026-12-03  
**Scope:** Canonical Customer Debtor classification inside `TraditionalPaymentService._validate_customer_account()`  
**Audit Reference:** [B24_PAYMENT_ACCOUNT_VALIDATION_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/B24_PAYMENT_ACCOUNT_VALIDATION_AUDIT.md)

---

## 1. Root Cause & Dependency Inspection

1. **Defect Corrected:**
   - [TraditionalPaymentService._validate_customer_account()](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L252-L275) previously checked `acc_type not in ("Debtor", "Both")` (`L269`).
   - As established in [B24_PAYMENT_ACCOUNT_VALIDATION_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/B24_PAYMENT_ACCOUNT_VALIDATION_AUDIT.md), legitimate Customer AR aliases (`DEBTOR`, `Sundry Debtors`, and `Customer`) were accepted by `save_sale_invoice()`, `TraditionalQuotationService`, `TraditionalAccountingService.create_account(..., group_code="GRP_SUNDRY_DEBTORS")`, `get_receivables_report()`, `reconcile_customer_ar()`, and `reconcile_ar_ageing_with_gl()`, yet blocked from `get_customer_outstanding()` (`L651`) and `create_customer_receipt()` (`L805`).

2. **Dependency Graph Check:**
   - `services/traditional_payment_service.py` already imports `TraditionalAccountingService`, `round_money`, and accounting exceptions directly from `services/traditional_accounting_service.py` ([L50-L58](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L50-L58)).
   - Verified via source search that `services/traditional_accounting_service.py` has zero imports of `services.traditional_payment_service`. Importing `is_debtor_account_type` directly avoids circular dependencies without introducing any extra module.

---

## 2. Exact Files & Methods Changed

1. **[services/traditional_payment_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py)**
   - **Imports ([L50-L58](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L50-L58)):** Imported canonical `is_debtor_account_type` from `services.traditional_accounting_service`.
   - **`TraditionalPaymentService._validate_customer_account()` ([L252-L275](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L252-L275)):** Replaced `if acc_type not in ("Debtor", "Both"):` with `if not is_debtor_account_type(acc.account_type):`, accepting `DEBTOR_ACCOUNT_TYPES = ("DEBTOR", "BOTH", "SUNDRY DEBTORS", "CUSTOMER")` (case-insensitive trimmed exact match) while preserving:
     - `InvalidCustomerAccountError`
     - Existing error message substring: `"Only 'Debtor' or 'Both' accounts can receive customer receipts"` (required by existing integration tests)
     - Company ownership validation (`Account.company_id == company_id`)
     - Active account validation (`acc.is_active`)
     - Existing single-session transaction atomicity

2. **[tests/traditional/test_b24_payment_account_validation.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_b24_payment_account_validation.py)** *(new isolated disposable-DB test file, 15 test cases)*
   - Parameterized settlement tests across `"Debtor"`, `"Both"`, `"DEBTOR"`, `"Sundry Debtors"`, `"Customer"`: `CREDIT` invoice -> `get_customer_outstanding()` -> partial `CASH` receipt + final `BANK` receipt -> invoice status transitions (`UNPAID` -> `PARTIALLY PAID` -> `PAID`) -> GL `DR == CR` check + customer GL balance + `reconcile_customer_ar()` (`BALANCED`) + `reconcile_ar_ageing_with_gl()` (`BALANCED`).
   - Parameterized atomic rejection tests across `"Cash"`, `"Bank"`, `"Creditor"`, `"UnexpectedType"`, and substring trap `"Customer Deposits"`: verifies `InvalidCustomerAccountError` with preserved message substring and identical pre/post row counts for `CustomerReceipt`, `ReceiptAllocation`, `JournalEntry`, `JournalEntryLine`, and `AuditLog`.
   - Inactive Debtor and Foreign-Company Debtor isolation tests verifying `is inactive` / `not found for company` rejections and zero side effects.
   - Advance-receipt -> `allocate_customer_receipt()` -> `reverse_customer_receipt()` full-lifecycle verification across `"DEBTOR"`, `"Sundry Debtors"`, and `"Customer"`.
   - Read-only production DB SHA-256 & `PRAGMA integrity_check` test.

*(No migrations, no Fast Billing edits, no existing test assertion weakening, no unrelated refactoring, and no Git commits were performed.)*

---

## 3. Financial Invariants Verified

- **AR Collectibility Parity:** All five canonical Customer Debtor types (`Debtor`, `Both`, `DEBTOR`, `Sundry Debtors`, `Customer`) accepted for `CREDIT` sales are now uniformly queryable via `get_customer_outstanding()` and settleable via `create_customer_receipt()`.
- **Strict Exact-Token Classification:** Substring labels such as `"Customer Deposits"` and non-Debtor types (`"Cash"`, `"Bank"`, `"Creditor"`, `"UnexpectedType"`) remain rejected cleanly without matching partial strings.
- **Double-Entry GL & Reconciliation Parity:** Cash/Bank debits equal Customer AR credits (`DR == CR`), partial/full settlements and advance allocations synchronize invoice statuses (`PARTIALLY PAID`, `PAID`), reversals restore `UNPAID` balances accurately, and both `reconcile_customer_ar()` and `reconcile_ar_ageing_with_gl()` report `"BALANCED"` with `0.00` discrepancy.
- **Atomicity & Isolation:** Failed validations leave zero orphan `CustomerReceipt`, `ReceiptAllocation`, `JournalEntry`, `JournalEntryLine`, or `AuditLog` rows and enforce strict company scoping.

---

## 4. Verification Gate Results

| Check | Exact Command | Observed Result | Exit Code |
|---|---|---|---|
| **1. New Focused Tests + Existing Receipt Accounting Suite** | `./.venv/bin/pytest tests/traditional/test_b24_payment_account_validation.py tests/traditional/test_phase_2f2c4_receipt_accounting_integration.py -v` | **`30 passed in 9.00s`** (`15` new + `15` existing) | `0` |
| **2. Targeted 9-Suite AR / Accounting Regression** | `./.venv/bin/pytest tests/traditional/test_traditional_ar_remediation_mvp.py tests/traditional/test_traditional_financial_reconciliation.py tests/traditional/test_phase_2f2c4_6_ar_controls.py tests/traditional/test_phase_2f2c4_5_ar_ageing.py tests/traditional/test_phase_2f2c5_sales_returns_b2_4_credit_settlement.py tests/traditional/test_traditional_accounting.py tests/traditional/test_traditional_closing_and_opening.py tests/traditional/test_b24_followup_walkin_and_readonly_reports.py tests/traditional/test_b24_unapplied_return_credit_reconciliation.py -q` | **`152 passed in 45.69s`** | `0` |
| **3. Full `tests/traditional/` Tree (`task-42493`)** | `./.venv/bin/pytest tests/traditional/ -q --tb=short` | **`775 passed, 4 failed in 215.03s`** (`779` collected, `0` regressions) | `1` *(legacy baseline failures)* |

### Baseline Comparison of the 4 Legacy Failures
Compared against the prior accepted baseline (`760 passed, 4 failed` -> `775 passed, 4 failed` with `+15` new tests), zero new failures occurred and the exact same 4 pre-existing pre-Purchase / pre-Migration-010/013 tests failed:
1. `tests/traditional/test_traditional_dashboard.py::test_real_purchase_transactions_produce_correct_totals`
2. `tests/traditional/test_traditional_e2e_integration_qa.py::test_purchase_module_contract_and_forward_compatibility`
3. `tests/traditional/test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference`
4. `tests/traditional/test_traditional_web_bridge_payments.py::test_web_bridge_supplier_payment_lifecycle`

### Production Database Safety Check (`mode=ro&immutable=1`)
- `data/anti_matrix_billing.db`: `5066752` bytes, SHA-256 `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd`, `40` tables, `alembic_version = []`, `PRAGMA integrity_check = [('ok',)]`, `wal_shm = [False, False]`.
- `data/traditional_billing.db`: `602112` bytes, SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3`, `31` tables, `traditional_alembic_version = [('009_merge_config_and_payments',)]`, `PRAGMA integrity_check = [('ok',)]`, `wal_shm = [False, False]`.
- `backups/pristine_traditional_billing.db`: `602112` bytes, SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3`, `31` tables, `traditional_alembic_version = [('009_merge_config_and_payments',)]`, `PRAGMA integrity_check = [('ok',)]`.

---

## 5. Remaining Limitations (Out of Scope)

1. **Supplier Account Validation (`_validate_supplier_account`):** [TraditionalPaymentService._validate_supplier_account()](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L1484-L1488) still checks `acc_type not in ("Creditor", "Both")`; left untouched per strict Customer Debtor remediation scope.
2. **Legacy Baseline & Excluded Suites:** The 4 pre-existing pre-Purchase/pre-Migration-010/013 test failures in `tests/traditional/` remain untouched, and non-Traditional / GUI suites (`pytest.ini` exclusions) were not executed. Overall MVP production readiness is not declared here.
