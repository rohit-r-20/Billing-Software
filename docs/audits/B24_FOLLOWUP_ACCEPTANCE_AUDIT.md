# Independent Acceptance Audit — B2.4 Follow-Up Remediation

**Audit Date:** 2026-12-03  
**Audit Mode:** Strictly Read-Only (zero source edits, zero test edits, zero DB writes, zero migrations, zero commits; all verification conducted on disposable `tempfile` SQLite copies and via `file:...?mode=ro&immutable=1`)  
**Audited Deliverables:** [B24_FOLLOWUP_REMEDIATION_REPORT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/B24_FOLLOWUP_REMEDIATION_REPORT.md), [MVP_PROGRESS.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/MVP_PROGRESS.md)  
**Prior Audit Baseline:** [B24_REMEDIATION_ACCEPTANCE_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/B24_REMEDIATION_ACCEPTANCE_AUDIT.md)  

---

## Executive Summary & Acceptance Recommendation

**RECOMMENDATION: `ACCEPTED` (for B2.4 Follow-Up Scope, with `1` non-blocking `WARNING` defect documented below)**  
*(This audit covers only the B2.4 follow-up remediation scope and explicitly does **not** declare overall MVP production readiness.)*

| Audit Section | Verdict | Key Finding |
|---|---|---|
| **1. Walk-in Return Classification** | **PASS** *(with `1` `WARNING`)* | Walk-in `CASH` (`account_type='Cash'`) and `BANK` (`account_type='Bank'`) returns, standard `Debtor` & `Both` returns, foreign-company `account_id`, invalid `UnexpectedType`, `None`, and date cutoffs behave accurately. **`WARNING`:** `reconcile_ar_ageing_with_gl()` filters returns by `("DEBTOR", "BOTH", "SUNDRY DEBTORS", "CUSTOMER")`, whereas `get_receivables_report()` / `reconcile_customer_ar()` filter GL by `["Debtor", "Both"]`, causing a `-118.00` mismatch if non-standard raw `"DEBTOR"` / `"Sundry Debtors"` / `"Customer"` accounts exist. |
| **2. Read-Only Accounting Reports** | **PASS** | All `6` reports (`get_chart_of_accounts`, `get_trial_balance`, `get_profit_and_loss`, `get_balance_sheet`, `get_cash_book`, `get_bank_book`) + `get_receivables_report` / `get_payables_report` execute under `PRAGMA query_only = ON` with **`0` `INSERT`/`UPDATE`/`DELETE` SQL** across uninitialized pristine clone, bare company, initialized multi-module company, and cross-tenant/branch isolation checks. |
| **3. Financial Correctness** | **PASS** | Independently verified multi-module disposable DB (Purchase CREDIT + BANK AP payment, BANK sale + return, CREDIT sale + credit application + partial receipt with advance + cash refund + reversal): TB (`1544.00 == 1544.00`), P&L (`-200.00`), BS (`544.00 == 544.00`), Cash (`140.00 Dr`), Bank (`308.00 Dr`), Receivables (`96.00`), Payables (`600.00`), `reconcile_customer_ar()` (`BALANCED`, `0.00`), and `reconcile_ar_ageing_with_gl()` (`BALANCED`, `0.00`) all reconcile cleanly without double-counting. |
| **4. Test Integrity** | **PASS** | Re-verified **`8 passed in 1.91s`** (focused B2.4), **`152 passed in 46.94s`** (9 AR/return/accounting suites), and **`752 passed, 4 failed in 217.02s`** (`756` collected in `tests/traditional/`). `git diff --stat -- tests/traditional/` confirms zero edits/weakening to existing tests. Non-traditional & GUI suites (`pytest.ini` exclusions) **`NOT TESTED`**. |
| **5. Production Database Safety** | **PASS** | Fast Billing (`bdd99c65...`), Traditional Billing (`bd75b7ef...`, rev `009_merge_config_and_payments`), and pristine backup (`bd75b7ef...`) remain byte-identical with `PRAGMA integrity_check = [('ok',)]` and no `-wal`/`-shm` files. |

---

## 1. Walk-in Return Classification (`reconcile_ar_ageing_with_gl()`)

### Files & Methods Inspected
- `services/traditional_ar_ageing_service.py`: `reconcile_ar_ageing_with_gl()` ([L728-L780](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_ar_ageing_service.py#L728-L780))
- `services/traditional_product_service.py`: `save_sale_invoice()` ([L1458-L1489](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_product_service.py#L1458-L1489)), `create_sales_return()` ([L2519-L2539](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_product_service.py#L2519-L2539))
- `services/traditional_customer_service.py`: `resolve_account_type_and_prefix()` ([L45-L92](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_customer_service.py#L45-L92))
- `services/traditional_accounting_service.py`: `get_receivables_report()` ([L2847-L2855](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2847-L2855))
- `services/traditional_financial_reconciliation_service.py`: `reconcile_customer_ar()` ([L138-L144](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L138-L144))

### Independent Verification Results

| Scenario Verified Independently | Observed Output | Status |
|---|---|---|
| Walk-in `CASH` sale & return (`customer_account_id=None`, `account_id == CASH`, `Cash`) | `reconcile_ar_ageing_with_gl`: `BALANCED`, `discrepancy = 0.00`; `reconcile_customer_ar`: `BALANCED`, `total_difference = 0.00` | **PASS** |
| Walk-in `BANK` sale & return (`customer_account_id=None`, `account_id == BANK`, `Bank`) | `reconcile_ar_ageing_with_gl`: `BALANCED`, `unapplied = 0.00`, `discrepancy = 0.00`; `reconcile_customer_ar`: `BALANCED`, `0.00` | **PASS** |
| Standard `Debtor` & `Both` returns | Both `reconcile_ar_ageing_with_gl` and `reconcile_customer_ar` report `BALANCED` (`gl = -118.00`, `unapplied = 118.00`, `diff = 0.00`) | **PASS** |
| Foreign-company `account_id`, invalid `UnexpectedType`, and `account_id=None` `SaleReturn` rows | Excluded by `Account.company_id == company_id` join & type predicate (`unapplied = 0.00`, `BALANCED`, `0.00`) | **PASS** |
| Raw `Account.account_type` set to `"DEBTOR"`, `"Sundry Debtors"`, or `"Customer"` | `reconcile_ar_ageing_with_gl`: **`MISMATCHED`** (`gl = 0.00`, `unapp = 118.00`, `disc = -118.00`); `reconcile_customer_ar`: `BALANCED` (`0.00` vs `0.00`, omits party altogether) | **WARNING** *(Defect Note 1)* |

### Defect Note 1 (`WARNING`, Non-Blocking for Standard `TraditionalCustomerService` Paths)
- **Root Cause:** `reconcile_ar_ageing_with_gl()` ([L744-L746](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_ar_ageing_service.py#L744-L746)) accepts `("DEBTOR", "BOTH", "SUNDRY DEBTORS", "CUSTOMER")`, whereas `get_receivables_report()` ([L2851](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2851)) and `reconcile_customer_ar()` ([L141](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L141)) strictly query `Account.account_type.in_(["Debtor", "Both"])`.
- **Reproduction Steps:** Insert an `Account` with `account_type="DEBTOR"` (or `"Sundry Debtors"` / `"Customer"`, which `save_sale_invoice()` permits at [L1291](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_product_service.py#L1291)), post a `BANK` sale (`236.00`) and a `SaleReturn` (`118.00`), and run `reconcile_ar_ageing_with_gl(cid)`: the return query counts `118.00`, while `get_receivables_report()` returns `gl_receivable_total = "0.00"`, yielding `discrepancy = "-118.00"`. Standard `TraditionalCustomerService.save_customer()` normalizes customer types to `"Debtor"`/`"Both"`, so normal UI/service flows are unaffected.

---

## 2. Read-Only Accounting Reports (`TraditionalAccountingService`)

### Files & Methods Inspected
- `services/traditional_accounting_service.py`: `_infer_default_nature()` ([L501-L512](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L501-L512)), `get_chart_of_accounts()` ([L514-L610](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L514-L610)), `get_general_ledger()` ([L2177](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2177)), `get_trial_balance()` ([L2359-L2484](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2359-L2484)), `get_profit_and_loss()` ([L2486-L2586](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2486-L2586)), `get_balance_sheet()` ([L2588-L2755](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2588-L2755)), `get_cash_book()` ([L2757-L2796](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2757-L2796)), `get_bank_book()` ([L2798-L2850](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2798-L2850)).

### Independent Verification Findings — **`PASS`**
- Confirmed zero calls to `ensure_standard_accounts()` or `ensure_standard_account_groups()` remain in any read/report method (`ensure_standard_accounts()` is now strictly confined to writable helpers: lines `781, 1215, 1528, 1880, 2994, 3082, 3294, 3374, 3432`).
- With SQLAlchemy `before_cursor_execute` listeners attached to both `read_engine` and `write_engine` and `PRAGMA query_only == 1` confirmed inside `read_session_scope()`:
  - **`PRISTINE_UNINIT`** (upgraded disposable clone of `backups/pristine_traditional_billing.db`, `account_groups=0`, `mappings=0`, `accounts=3`): all 6 reports + receivables/payables executed with **`writes=0`**, `coa_cnt=3` (`CASH`, `SALES`, `Arasu Traders`), `tb_bal=True`, `pnl_np=0.00`, `bs_bal=True`, `cb=0.00`, `bb=0.00`.
  - **`BARE_UNINIT`** (`Company` with `0` accounts/groups/mappings): all 6 reports + receivables/payables executed with **`writes=0`**, `coa_cnt=0`, `tb_bal=True`, `pnl_np=0.00`, `bs_bal=True`, `cb=0.00`, `bb=0.00`.
- **Integrity & Isolation:** `AccountGroupMapping` remains authoritative when populated; only unmapped accounts fall back in-memory via `_infer_default_nature()`. Cross-company and branch filtering (`branch_id="non-existent-branch"` -> `net_profit = 0.00`, `Co 2 TB total_debit = 0.00`) remain strictly enforced.

---

## 3. Independent Multi-Module Financial Verification — **`PASS`**

Executed independently on a fresh migrated `018_add_quotations` disposable database combining Purchase (`10 * 100`, 18% GST), partial supplier AP payment (`400.00` BANK), immediate `BANK` sale (`3 * 200`, 18% = `708.00`), sales return (`1 * 200`, 18% = `236.00`), `CREDIT` sale (`2 * 200`, 18% = `472.00`), credit note application (`100.00`), customer receipt (`200.00` CASH = `150.00` allocated + `50.00` advance), customer refund (`50.00`), refund reversal (`50.00`), and replacement refund (`60.00` CASH), followed by executing all reports & reconcilers under SQL write listeners (`writes=0`):

- **Trial Balance:** `is_balanced = True`, `total_debit = 1544.00`, `total_credit = 1544.00`, `difference = 0.00`
- **Profit & Loss:** `total_income = 800.00`, `total_expense = 1000.00`, `net_profit = -200.00`
- **Balance Sheet:** `is_balanced = True`, `total_assets = 544.00` (`140.00` Cash + `308.00` Bank + `96.00` AR), `total_liabilities_and_equity = 544.00` (`600.00` AP + `144.00` Net GST - `200.00` Net Loss), `difference = 0.00`
- **Cash Book / Bank Book:** Cash = `140.00 Dr`; Bank = `308.00 Dr`
- **Receivables / Payables / Reconciliations:**
  - `get_receivables_report`: `96.00`; `get_payables_report`: `600.00` (`reconcile_supplier_ap`: `BALANCED`, `0.00`)
  - `reconcile_customer_ar()`: `BALANCED` (`gl=96.00`, `sub=96.00`, `unapp=76.00`, `diff=0.00`)
  - `reconcile_ar_ageing_with_gl()`: `BALANCED` (`gl=96.00`, `sub=96.00`, `unapp=76.00`, `disc=0.00`)

---

## 4. Test Integrity Verification — **`PASS`** *(Non-Traditional & GUI `NOT TESTED`)*

| Verification Run | Command Executed | Observed Output | Status |
|---|---|---|---|
| **1. Focused Task A & B + B2.4 Suites** | `./.venv/bin/pytest tests/traditional/test_b24_followup_walkin_and_readonly_reports.py tests/traditional/test_b24_unapplied_return_credit_reconciliation.py -v` | **`8 passed in 1.91s`** (`8 collected`) | **PASS** |
| **2. Targeted 9-Suite Regression** | `./.venv/bin/pytest tests/traditional/test_traditional_ar_remediation_mvp.py tests/traditional/test_traditional_financial_reconciliation.py tests/traditional/test_phase_2f2c4_6_ar_controls.py tests/traditional/test_phase_2f2c4_5_ar_ageing.py tests/traditional/test_phase_2f2c5_sales_returns_b2_4_credit_settlement.py tests/traditional/test_traditional_accounting.py tests/traditional/test_traditional_closing_and_opening.py tests/traditional/test_b24_followup_walkin_and_readonly_reports.py tests/traditional/test_b24_unapplied_return_credit_reconciliation.py -q` | **`152 passed in 46.94s`** (`152 collected`) | **PASS** |
| **3. Full `tests/traditional/` Tree (52 Modules)** | `./.venv/bin/pytest tests/traditional/ -q --tb=short` | **`752 passed, 4 failed in 217.02s`** (`756 collected`) | **PASS** *(0 regressions)* |
| **4. Non-Traditional & Desktop GUI Suites** | Ignored in `pytest.ini` (`test_p210_...`, `test_p215_...`, `test_p216_...`, `test_p29_...`, `test_p29a_...`) | Not executed in this Traditional B2.4 audit | **NOT TESTED** |

- `git diff --stat -- tests/traditional/` returned empty (confirming zero existing test files modified, weakened, skipped, or deleted).
- All `4` failures in `tests/traditional/` match the exact prior accepted baseline (`test_traditional_dashboard.py::test_real_purchase_transactions_produce_correct_totals`, `test_traditional_e2e_integration_qa.py::test_purchase_module_contract_and_forward_compatibility`, `test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference`, `test_traditional_web_bridge_payments.py::test_web_bridge_supplier_payment_lifecycle` — all pre-Purchase / pre-Migration-010/013 legacy contracts).

---

## 5. Production Database Safety (`mode=ro&immutable=1`) — **`PASS`**

| Database File | Observed SHA-256 | Size (Bytes) | Tables / Revision | `PRAGMA integrity_check` | Status |
|---|---|---|---|---|---|
| `data/anti_matrix_billing.db` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `5066752` | `40` tables / `None` | `[('ok',)]` | **PASS** |
| `data/traditional_billing.db` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `602112` | `31` tables / `[('009_merge_config_and_payments',)]` | `[('ok',)]` | **PASS** |
| `backups/pristine_traditional_billing.db` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `602112` | `31` tables / `[('009_merge_config_and_payments',)]` | `[('ok',)]` | **PASS** |

- `data/traditional_billing.db-wal` and `data/traditional_billing.db-shm` remain absent.

---

## 6. Remaining Limitations & Blockers
1. **Non-Standard Debtor `account_type` Asymmetry (`WARNING`, see Defect Note 1):** If raw SQL inserts `"DEBTOR"`, `"Sundry Debtors"`, or `"Customer"` accounts outside `TraditionalCustomerService`, `reconcile_ar_ageing_with_gl()` will include their returns while `get_receivables_report()` / `reconcile_customer_ar()` exclude them. Standard `Debtor`/`Both` flows are unaffected.
2. **Untested Non-Traditional / Desktop GUI Scope:** Fast Billing and GUI tests excluded in `pytest.ini` remain `NOT TESTED`, so overall MVP production readiness is **not** declared here.
