# B2.4 Follow-Up Remediation Report: Unapplied Sales Return Credit Reconciliation Parity & Read-Only Initialization Safety

**Date:** 2026-12-03  
**Scope:** Bounded B2.4 AR reconciliation parity (`TraditionalFinancialReconciliationService.reconcile_customer_ar()`) and read-only initialization warning (`TraditionalARAgeingService.reconcile_ar_ageing_with_gl()` -> `TraditionalAccountingService.get_receivables_report()`)  
**Prior Audit Reference:** [MVP_AR_ACCEPTANCE_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/MVP_AR_ACCEPTANCE_AUDIT.md)  

---

## 1. Root Cause Analysis

### 1.1 `TraditionalFinancialReconciliationService.reconcile_customer_ar()` Parity Gap
- When a `SaleReturn` is posted against a settled invoice (`CASH`/`BANK` immediate sale or paid `CREDIT` sale), `TraditionalAccountingService.record_sales_return_journal()` immediately credits the customer's Sundry Debtors ledger (`net_gl_ar` decreases / becomes negative `Cr`).
- `TraditionalARAgeingService.reconcile_ar_ageing_with_gl()` ([traditional_ar_ageing_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_ar_ageing_service.py#L728-L750)) accounts for remaining unapplied return credits using `get_sales_return_credit_status()["available_credit"]`:
  $$\text{Subledger Net AR} = \text{Unpaid Invoices} - \text{Unallocated Advances} - \text{Unapplied Return Credits}$$
- `TraditionalFinancialReconciliationService.reconcile_customer_ar()` ([traditional_financial_reconciliation_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L114-L295)) omitted unapplied return credits and computed `subledger_net = cust_invoice_outstanding - total_advances`, reporting a spurious `-available_credit` mismatch whenever a committed return credit had not yet been applied or refunded. Additionally, `reconcile_customer_ar()` did not pass `as_of_date=as_of_date` into `get_customer_invoice_outstanding()`.

### 1.2 Separate Read-Only Initialization Warning (`attempt to write a readonly database`)
- Calling `reconcile_ar_ageing_with_gl(company_id)` on a freshly migrated company *before* any write creates `account_groups` opens a strict read-only session (`db.read_session_scope()`, `PRAGMA query_only = ON`) and calls `TraditionalAccountingService.get_receivables_report()`.
- `get_receivables_report()` ([traditional_accounting_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2833-L2889))—and its sibling `get_payables_report()`—unconditionally called `self.ensure_standard_accounts(company_id, session=sess)` inside `read_session_scope()`. Because `ensure_standard_accounts()` inserts missing `AccountGroup`, `Account`, and `AccountGroupMapping` rows via `sess.flush()`, SQLite rejected the write with `sqlite3.OperationalError: attempt to write a readonly database`.
- Neither report requires standard core accounts (`CASH`, `SALES`, etc.); both only read party accounts (`Debtor`/`Both` or `Creditor`/`Both`) and call `get_general_ledger()`.

---

## 2. Intended Accounting Treatment & Parity Invariants

1. **Unapplied sales-return credit** (`AVAILABLE`): Customer AR GL reflects a `Cr` credit (`-credit_amount`); `available_credit == unapplied_credit`; subledger net receivable subtracts `available_credit` -> exact `0.00` GL match.
2. **Partially applied return credit** (`PARTIALLY_APPLIED`): `CreditNoteAllocation` posts no GL journal; target invoice outstanding drops by `applied_amount` while `available_credit` drops by `applied_amount` -> net difference cancels cleanly (`0.00`).
3. **Fully applied return credit** (`FULLY_APPLIED`): `available_credit == 0.00`; target invoice reflects remaining balance (if any) matching Customer AR GL.
4. **Refunded return credit** (`PARTIALLY_REFUNDED` / `FULLY_REFUNDED`): `CustomerRefund` debits Customer AR GL and credits Cash/Bank GL while reducing `available_credit` by the refunded amount; reversals restore both GL and `available_credit` symmetrically.
5. **Multiple returns against one invoice**: `get_sales_return_credit_status()` distributes remaining unpaid invoice capacity chronologically (`return_date, created_at, id`), classifying absorbed portions under `applied_to_original` (deducted from invoice outstanding, `available_credit` excluded) and excess/post-settlement portions under `available_credit` — preventing double-counting between `subledger_invoices_outstanding` and `subledger_unapplied_return_credits`.

---

## 3. Exact Files Modified & Added

1. **[services/traditional_financial_reconciliation_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py)**
   - Imported `SaleReturn` ([L31](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L31)) and `COMMITTED_RETURN_STATUSES` ([L45](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L45)).
   - Updated `reconcile_customer_ar()` ([L114-L295](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L114-L295)):
     - Passes `as_of_date=as_of_date` into `get_customer_invoice_outstanding()`.
     - Queries committed `SaleReturn` rows scoped strictly to `(company_id, account_id == cust.id)` matching `as_of_date`, sums `available_credit` via `get_sales_return_credit_status(..., as_of_date=as_of_date, session=sess)`, rounds with `round_money()`, and computes `subledger_net = round_money(cust_invoice_outstanding - total_advances - total_unapplied_credits)`.
     - Adds `subledger_unapplied_return_credits`, `unapplied_returns_count`, and top-level `total_unapplied_return_credits` while preserving all existing response keys.

2. **[services/traditional_accounting_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py)**
   - Removed mutating `self.ensure_standard_accounts(company_id, session=sess)` calls from strictly read-only `get_receivables_report()` ([L2837-L2892](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2837-L2892)) and `get_payables_report()` ([L2895-L2950](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2895-L2950)).
   - Updated `get_general_ledger()` default `nature` fallback ([L2169-L2174](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2169-L2174)) to treat unmapped `"Creditor"` accounts as `"LIABILITY"` without writing `AccountGroupMapping`.

3. **[services/traditional_ar_ageing_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_ar_ageing_service.py)**
   - Scoped the return-credit query in `reconcile_ar_ageing_with_gl()` with `SaleReturn.account_id.isnot(None)` ([L732](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_ar_ageing_service.py#L732)) so non-Debtor walk-in returns are never offset against Sundry Debtors GL.

4. **[tests/traditional/test_b24_unapplied_return_credit_reconciliation.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_b24_unapplied_return_credit_reconciliation.py)** *(new file, 4 disposable-DB tests)*
   - Covers unapplied `₹354` BANK return credit, partial credit application (`₹154`), full application (`₹200`), application reversal, partial/full refunds (`₹120` CASH + `₹80` BANK), refund reversal, `as_of_date` historical cutoff, multiple returns on settled BANK & partial CREDIT invoices (auto-absorbed vs excess unapplied), unallocated customer advance coexistence, cross-company isolation, read-only execution on uninitialized `pristine_traditional_billing.db` clone (`account_groups == 0`), and production DB SHA-256 verification.

*(Fast Billing, Traditional Purchase, Sales MVP, Quotation, and existing tests remain untouched.)*

---

## 4. Test & Verification Evidence

| Check Command | Observed Result | Exit Code |
|---|---|---|
| `./.venv/bin/pytest tests/traditional/test_b24_unapplied_return_credit_reconciliation.py -v` | **`4 passed` in `1.03s`** | `0` |
| `./.venv/bin/pytest tests/traditional/test_traditional_ar_remediation_mvp.py tests/traditional/test_traditional_financial_reconciliation.py tests/traditional/test_phase_2f2c4_6_ar_controls.py tests/traditional/test_phase_2f2c4_5_ar_ageing.py tests/traditional/test_phase_2f2c5_sales_returns_b2_4_credit_settlement.py tests/traditional/test_traditional_accounting.py -q` | **`124 passed` in `39.35s`** | `0` |
| `./.venv/bin/pytest tests/traditional/ -q --tb=short` *(all 51 traditional modules, 752 collected)* | **`748 passed, 4 failed` in `209.23s`** *(all 4 failures are the pre-existing pre-Purchase/pre-Migration-010/013 legacy tests; 0 regressions)* | `1` |

### Production Database Safety (`mode=ro&immutable=1`)
- `data/anti_matrix_billing.db`: SHA-256 `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (`5066752` bytes, `PRAGMA integrity_check = [('ok',)]`)
- `data/traditional_billing.db`: SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (`602112` bytes, rev `009_merge_config_and_payments`, `PRAGMA integrity_check = [('ok',)]`, no `-wal`/`-shm` files)
- `backups/pristine_traditional_billing.db`: SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (`602112` bytes, `PRAGMA integrity_check = [('ok',)]`)

---

## 5. Remaining Risks

1. **Other Read Methods Calling `ensure_standard_accounts()` (`out of scope`):** `get_chart_of_accounts()`, `get_trial_balance()`, `get_profit_and_loss()`, `get_balance_sheet()`, `get_cash_book()`, and `get_bank_book()` in `services/traditional_accounting_service.py` still invoke `self.ensure_standard_accounts(company_id, session=sess)` inside `read_session_scope()`, which would raise the same read-only write error if called before company account initialization completes. Left untouched to respect strict B2.4 follow-up scope.
2. **Untested Non-Traditional Suites Here:** Non-traditional Fast Billing and PyQt desktop UI tests (`pytest.ini` exclusions) were not re-executed in this follow-up.
