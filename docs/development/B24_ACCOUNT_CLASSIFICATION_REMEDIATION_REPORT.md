# Final B2.4 Account Classification Consistency Remediation Report

**Date:** 2026-12-03  
**Scope:** Canonical, company-scoped Customer Debtor account-type classification across `reconcile_ar_ageing_with_gl()`, `get_receivables_report()`, and `reconcile_customer_ar()`  
**Prior Audit Reference:** [B24_FOLLOWUP_ACCEPTANCE_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/B24_FOLLOWUP_ACCEPTANCE_AUDIT.md)  

---

## 1. Investigation Findings & Account Classification Decision

### 1.1 Root Cause
- Prior to this remediation, `TraditionalARAgeingService.reconcile_ar_ageing_with_gl()` matched `SaleReturn` accounts using `("DEBTOR", "BOTH", "SUNDRY DEBTORS", "CUSTOMER")`, whereas `TraditionalAccountingService.get_receivables_report()` and `TraditionalFinancialReconciliationService.reconcile_customer_ar()` filtered `Account.account_type.in_(["Debtor", "Both"])`.
- When raw or legacy accounts used `"DEBTOR"`, `"Sundry Debtors"`, or `"Customer"`, `reconcile_ar_ageing_with_gl()` counted their unapplied sales-return credits while `get_receivables_report()` omitted their Customer GL balances — creating a spurious `-₹118` discrepancy.

### 1.2 Account-Type Semantics & Boundary
Inspection of `Account` (`db/traditional_models.py:200`), `TraditionalCustomerService.resolve_account_type_and_prefix()` (`L45-L92`), `TraditionalAccountingService.create_account()` (`L455`: defaults `account_type = grp.name = "Sundry Debtors"` for `GRP_SUNDRY_DEBTORS`), `TraditionalProductService.save_sale_invoice()` (`L1291`), and `TraditionalQuotationService` (`L48, L385`) established:
1. **Canonical Customer Debtor Receivables Types (`DEBTOR_ACCOUNT_TYPES = ("DEBTOR", "BOTH", "SUNDRY DEBTORS", "CUSTOMER")`):**
   - `Debtor` / `DEBTOR`: Standard Customer AR ledger (`Asset`, Sundry Debtors).
   - `Both`: Dual Customer & Supplier ledger (`GRP_SUNDRY_DEBTORS`); holds net AR/AP party balance and is legitimately evaluated on the AR side by all customer receivables workflows.
   - `Sundry Debtors`: Group-named Customer AR account created directly via `create_account(..., group_code="GRP_SUNDRY_DEBTORS")` and existing Phase `2F.2C-3` fixtures.
   - `Customer`: Recognized customer Debtor alias in Sales & Quotation modules.
2. **Strict Exact-Token Rule (No Substring Matching):**
   - Classification trims whitespace and compares uppercase exact tokens via `is_debtor_account_type()` and SQLAlchemy `debtor_account_filter()`, rejecting `"Cash"`, `"Bank"`, `"Creditor"`, `"Sales"`, `"Purchase"`, arbitrary labels that merely *contain* customer/debtor substrings (`"Customer Deposits"`, `"Customer Advance"`, `"Doubtful Debtors Reserve"`), `UnexpectedType`, inactive accounts (`is_active == False`), and foreign-company IDs.

---

## 2. Exact Files & Methods Changed

1. **[services/traditional_accounting_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py)**
   - Added canonical shared constant & helpers ([L62-L72](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L62-L72)): `DEBTOR_ACCOUNT_TYPES`, `is_debtor_account_type()`, and `debtor_account_filter()`.
   - Updated `get_receivables_report()` ([L2869-L2877](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2869-L2877)) to filter with `debtor_account_filter()`.

2. **[services/traditional_financial_reconciliation_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py)**
   - Imported `debtor_account_filter` ([L42](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L42)) and applied it inside `reconcile_customer_ar()` ([L140-L145](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L140-L145)), preserving company scoping (`Account.company_id == company_id`) and active status (`Account.is_active == True`).

3. **[services/traditional_ar_ageing_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_ar_ageing_service.py)**
   - Imported `debtor_account_filter` ([L34](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_ar_ageing_service.py#L34)) and aligned `reconcile_ar_ageing_with_gl()` ([L736-L750](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_ar_ageing_service.py#L736-L750)) with `debtor_account_filter()` and `Account.is_active == True` under the `Account.company_id == company_id` join.

4. **[tests/traditional/test_b24_account_classification_consistency.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_b24_account_classification_consistency.py)** *(new file, 8 parameterized/isolated tests)*
   - Covers `Debtor`, `Both`, `DEBTOR`, `Sundry Debtors`, `Customer`, `Cash`, `Bank`, `"Customer Deposits"` substring trap, invalid `UnexpectedType`, foreign-company isolation, walk-in vs named-customer returns, partial credit application without double-counting, and production DB SHA-256 verification.

*(Accepted B2.4 formulas, immediate-payment remediation, Fast Billing, schema/migrations, and existing tests remain untouched.)*

---

## 3. Verification Results

| Check | Exact Command | Observed Result | Exit Code |
|---|---|---|---|
| **1. New Classification Consistency Tests** | `./.venv/bin/pytest tests/traditional/test_b24_account_classification_consistency.py -v` | **`8 passed in 2.37s`** | `0` |
| **2. Targeted 9-Suite Regression** | `./.venv/bin/pytest tests/traditional/test_traditional_ar_remediation_mvp.py tests/traditional/test_traditional_financial_reconciliation.py tests/traditional/test_phase_2f2c4_6_ar_controls.py tests/traditional/test_phase_2f2c4_5_ar_ageing.py tests/traditional/test_phase_2f2c5_sales_returns_b2_4_credit_settlement.py tests/traditional/test_traditional_accounting.py tests/traditional/test_traditional_closing_and_opening.py tests/traditional/test_b24_followup_walkin_and_readonly_reports.py tests/traditional/test_b24_unapplied_return_credit_reconciliation.py -q` | **`152 passed in 47.13s`** | `0` |
| **3. Full `tests/traditional/` Tree (53 Modules)** | `./.venv/bin/pytest tests/traditional/ -q --tb=short` | **`760 passed, 4 failed in 218.60s`** (`764` collected, `0` regressions) | `1` *(legacy failures)* |

### Baseline Comparison of the 4 Legacy Failures
Exact same `4` pre-existing legacy pre-Purchase / pre-Migration-010/013 failures vs accepted baseline (`752 passed, 4 failed` -> `760 passed, 4 failed` with `+8` new tests):
1. `tests/traditional/test_traditional_dashboard.py::test_real_purchase_transactions_produce_correct_totals`
2. `tests/traditional/test_traditional_e2e_integration_qa.py::test_purchase_module_contract_and_forward_compatibility`
3. `tests/traditional/test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference`
4. `tests/traditional/test_traditional_web_bridge_payments.py::test_web_bridge_supplier_payment_lifecycle`

### Production Database Hash & Integrity Verification (`mode=ro&immutable=1`)
- `data/anti_matrix_billing.db`: SHA-256 `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (`5066752` bytes, `40` tables, `PRAGMA integrity_check = [('ok',)]`)
- `data/traditional_billing.db`: SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (`602112` bytes, `31` tables, rev `[('009_merge_config_and_payments',)]`, `PRAGMA integrity_check = [('ok',)]`, no `-wal`/`-shm` files)
- `backups/pristine_traditional_billing.db`: SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (`602112` bytes, `31` tables, rev `[('009_merge_config_and_payments',)]`, `PRAGMA integrity_check = [('ok',)]`)

---

## 4. Remaining Limitations (Out of Scope)
1. **Receipt Allocation Validation (`_validate_customer_account`):** `TraditionalPaymentService._validate_customer_account()` (`L268`) still checks exact `("Debtor", "Both")` when posting `CustomerReceipt` rows; left untouched to avoid altering existing receipt error contracts outside the 3 AR reporting/reconciliation methods.
2. **Untested Non-Traditional / GUI Scope:** Fast Billing & GUI suites (`pytest.ini` exclusions) were not executed; overall MVP production readiness is not declared here.
