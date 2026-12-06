# B2.4 Follow-Up Remediation Report: Walk-in CASH Return Classification & Strictly Read-Only Accounting Reports

**Date:** 2026-12-03  
**Scope:** Task A (walk-in `CASH` sales-return classification in `TraditionalARAgeingService.reconcile_ar_ageing_with_gl()`) and Task B (strict read-only safety across the six `TraditionalAccountingService` reports)  
**Prior Audit Reference:** [B24_REMEDIATION_ACCEPTANCE_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/B24_REMEDIATION_ACCEPTANCE_AUDIT.md)  

---

## 1. Root Cause Analysis

### 1.1 Task A — Walk-in `CASH` Return Misclassification
- In `TraditionalProductService.save_sale_invoice()`, walk-in cash sales (`customer_account_id=None`, `party_name="Walk-in ..."`) persist `SaleInvoice.account_id` pointing to the company's **`CASH`** ledger (`Account.code == "CASH"`, `Account.account_type == "Cash"`). `create_sales_return()` copies `inv.account_id` onto `SaleReturn.account_id`, and `TraditionalAccountingService.record_sales_return_journal()` credits the **`CASH`** GL account rather than any Sundry Debtors ledger.
- Prior `SaleReturn.account_id.isnot(None)` filtering in `TraditionalARAgeingService.reconcile_ar_ageing_with_gl()` failed to exclude walk-in returns because `CASH`'s `Account.id` is non-null (`account_type="Cash"`), causing `reconcile_ar_ageing_with_gl()` to deduct walk-in return amounts from Debtor receivables (`-118.00` mismatch) while `reconcile_customer_ar()` (scoped to Debtor accounts) reported `BALANCED` (`0.00`).

### 1.2 Task B — Uninitialized Company Read-Only Failure Across Six Accounting Reports
- Calling `get_chart_of_accounts()`, `get_trial_balance()`, `get_profit_and_loss()`, `get_balance_sheet()`, `get_cash_book()`, or `get_bank_book()` on an uninitialized company (`account_groups = 0` / `account_group_mappings = 0`, such as an upgraded `pristine_traditional_billing.db` clone or bare company) opens `db.read_session_scope()` (`PRAGMA query_only = ON`) and unconditionally invoked `self.ensure_standard_accounts(company_id, session=sess)`.
- Because `ensure_standard_accounts()` inserts missing `AccountGroup`, `Account`, and `AccountGroupMapping` rows, SQLite rejected the write with `sqlite3.OperationalError: attempt to write a readonly database`.

---

## 2. Architectural Decision for Read-Only Reports

1. **Strict Read/Write Separation:**
   - Explicit writable initialization (`ensure_standard_accounts()` / `ensure_standard_account_groups()` / `session_scope()`) remains strictly within setup and voucher-posting workflows (`record_opening_balances`, `close_financial_year`, `record_sales_journal`, `ensure_default_bank_account`, etc.).
   - All six read-only reporting endpoints operate strictly inside `read_session_scope()` (`PRAGMA query_only = ON`) with **zero `INSERT`/`UPDATE`/`DELETE` SQL**.
2. **In-Memory Nature Resolution Without Silent Persistence:**
   - Added pure helper `_infer_default_nature(account_type)` inside `TraditionalAccountingService`: when an account already has an `AccountGroupMapping` row (all initialized companies), its mapped `account_nature` remains 100% authoritative; for unmapped accounts on uninitialized companies, default nature (`ASSET` / `LIABILITY` / `INCOME` / `EXPENSE` / `EQUITY`) is derived in-memory without writing to the DB.
3. **Deliberate Uninitialized Return Contract:**
   - `get_chart_of_accounts()`: returns only persisted accounts actually present for that company (`[]` on a bare company; real `CASH`/`SALES`/party accounts on a partial/pristine setup).
   - `get_trial_balance()`, `get_profit_and_loss()`, `get_balance_sheet()`: evaluate active persisted accounts/journals accurately (`0.00`, `is_balanced=True` when no journals exist).
   - `get_cash_book()` & `get_bank_book()`: when `"CASH"` / Bank account does not yet exist on an uninitialized company, both return a structured zeroed ledger dictionary (`opening_balance="0.00"`, `closing_balance="0.00"`, `entries=[]`) symmetrically rather than mutating master tables or crashing.

---

## 3. Exact Files & Methods Changed

1. **[services/traditional_ar_ageing_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_ar_ageing_service.py)**
   - Updated `reconcile_ar_ageing_with_gl()` ([L728-L750](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_ar_ageing_service.py#L728-L750)) to inner-join `SaleReturn` with `Account` (`Account.id == SaleReturn.account_id` and `Account.company_id == company_id`) filtered by `func.upper(func.trim(Account.account_type)).in_(("DEBTOR", "BOTH", "SUNDRY DEBTORS", "CUSTOMER"))` — excluding walk-in `Cash`/`Bank` accounts while preserving all genuine customer/Debtor returns.

2. **[services/traditional_accounting_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py)**
   - Added pure helper `_infer_default_nature()` ([L501-L512](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L501-L512)).
   - Updated `get_chart_of_accounts()` ([L514-L610](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L514-L610)), `get_trial_balance()` ([L2359-L2484](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2359-L2484)), `get_profit_and_loss()` ([L2486-L2586](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2486-L2586)), `get_balance_sheet()` ([L2588-L2755](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2588-L2755)), `get_cash_book()` ([L2757-L2796](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2757-L2796)), `get_bank_book()` ([L2798-L2850](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2798-L2850)), and `get_general_ledger()` nature fallback ([L2177](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2177)) to execute strictly read-only with zero `ensure_standard_accounts()` writes.

3. **[tests/traditional/test_b24_followup_walkin_and_readonly_reports.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_b24_followup_walkin_and_readonly_reports.py)** *(new file, 4 disposable-DB tests)*
   - `test_task_a_walkin_cash_named_cash_bank_credit_returns_and_multiple_partial_applications`
   - `test_task_b_six_accounting_reports_readonly_uninitialized_bare_and_pristine_clone` (with SQLAlchemy `before_cursor_execute` listener + `PRAGMA query_only=1` verification)
   - `test_task_b_six_reports_initialized_with_transactions_and_cross_company_isolation`
   - `test_followup_production_databases_remain_untouched`

*(Immediate-payment logic, B2.4 credit formula, Fast Billing, Purchase, Sales MVP, Quotation, and existing tests remain untouched.)*

---

## 4. Before / After Reconciliation & Report Results

| Scenario | Before Follow-Up | After Follow-Up |
|---|---|---|
| Walk-in `CASH` sale (`236.00`) + return (`118.00`) | `reconcile_customer_ar`: `0.00` (`BALANCED`); `reconcile_ar_ageing_with_gl`: `-118.00` (`MISMATCHED`) | Both `reconcile_ar_ageing_with_gl` & `reconcile_customer_ar`: **`BALANCED` (`unapplied = 0.00`, `gl = 0.00`, `diff = 0.00`)** |
| Walk-in `CASH` return (`118.00`) + Named Debtor `CASH` return (`118.00`) | Walk-in return inflated unapplied credits to `236.00` | Both reconcilers: **`BALANCED` (`unapplied = 118.00`, `gl = -118.00`, `diff = 0.00`)** |
| Six accounting reports on uninitialized company (`account_groups = 0`) | Raised `sqlite3.OperationalError: attempt to write a readonly database` | All `6` succeed under `PRAGMA query_only = ON` with **`0` INSERT/UPDATE/DELETE SQL statements** |

---

## 5. Verification Gates & Command Outputs

| Gate | Exact Command | Observed Result | Exit Code |
|---|---|---|---|
| **1. Focused Task A & B + B2.4 Suites** | `./.venv/bin/pytest tests/traditional/test_b24_followup_walkin_and_readonly_reports.py tests/traditional/test_b24_unapplied_return_credit_reconciliation.py -v` | **`8 passed in 1.90s`** | `0` |
| **2. Relevant AR, Return & Accounting Regression (9 Suites)** | `./.venv/bin/pytest tests/traditional/test_traditional_ar_remediation_mvp.py tests/traditional/test_traditional_financial_reconciliation.py tests/traditional/test_phase_2f2c4_6_ar_controls.py tests/traditional/test_phase_2f2c4_5_ar_ageing.py tests/traditional/test_phase_2f2c5_sales_returns_b2_4_credit_settlement.py tests/traditional/test_traditional_accounting.py tests/traditional/test_traditional_closing_and_opening.py tests/traditional/test_b24_followup_walkin_and_readonly_reports.py tests/traditional/test_b24_unapplied_return_credit_reconciliation.py -q` | **`152 passed in 47.02s`** | `0` |
| **3. Full `tests/traditional/` Suite (52 Modules)** | `./.venv/bin/pytest tests/traditional/ -q --tb=short` | **`752 passed, 4 failed in 218.58s`** *(0 regressions)* | `1` *(legacy failures)* |

### Baseline Comparison of the 4 Legacy Failures
Identical `4` pre-existing legacy pre-Purchase / pre-Migration-010/013 failures already recorded in prior baseline (`748 passed, 4 failed` -> now `752 passed, 4 failed` with `+4` new tests):
1. `tests/traditional/test_traditional_dashboard.py::test_real_purchase_transactions_produce_correct_totals` — pre-Migration-010 raw `CREATE TABLE purchase_vouchers`.
2. `tests/traditional/test_traditional_e2e_integration_qa.py::test_purchase_module_contract_and_forward_compatibility` — pre-Purchase `"pending"` stub contract assertion.
3. `tests/traditional/test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference` — pre-Migration-013 non-FK `purchase_voucher_id` expectation.
4. `tests/traditional/test_traditional_web_bridge_payments.py::test_web_bridge_supplier_payment_lifecycle` — pre-Purchase `"pending"` stub message `KeyError: 'message'`.

### Production Database Hash & Integrity Verification (`mode=ro&immutable=1`)
- `data/anti_matrix_billing.db`: SHA-256 `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (`5066752` bytes, `PRAGMA integrity_check = [('ok',)]`)
- `data/traditional_billing.db`: SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (`602112` bytes, `PRAGMA integrity_check = [('ok',)]`, no `-wal`/`-shm` files)
- `backups/pristine_traditional_billing.db`: SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (`602112` bytes, `PRAGMA integrity_check = [('ok',)]`)

---

## 6. Remaining Risks & Limitations

1. **Case-Sensitivity in `get_receivables_report()` / `reconcile_customer_ar()`:** `reconcile_ar_ageing_with_gl()` now accepts case-insensitive `Debtor`/`Both`/`Sundry Debtors`/`Customer` return accounts, whereas `get_receivables_report()` and `reconcile_customer_ar()` still filter `Account.account_type.in_(["Debtor", "Both"])`. Standard `TraditionalCustomerService` writes `"Debtor"`/`"Both"`, so standard workflows match cleanly; any raw-SQL `"DEBTOR"` account would need case normalization in GL receivables if used in production.
2. **Pre-existing `get_customer_outstanding(..., as_of_date=...)` advance filter & non-traditional tests:** `TraditionalPaymentService.get_customer_outstanding()` still omits a `receipt_date <= as_of_date` filter on unallocated advances (already noted in prior audit), and Fast Billing / GUI tests excluded in `pytest.ini` were not executed in this Traditional-only follow-up.
