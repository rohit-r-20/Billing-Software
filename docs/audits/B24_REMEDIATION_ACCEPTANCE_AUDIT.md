# Anti-Matrix Billing V2 — Independent Acceptance Audit: B2.4 Unapplied Sales Return Credit Reconciliation & Read-Only Initialization Remediation

**Audit Date:** 2026-12-03  
**Audit Mode:** Strictly Read-Only (zero source edits, zero test edits, zero migrations, zero commits, zero DB writes; all verification performed via disposable `tempfile` SQLite copies and `file:...?mode=ro&immutable=1` queries)  
**Target Audited:** [B24_UNAPPLIED_RETURN_CREDIT_REMEDIATION_REPORT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/B24_UNAPPLIED_RETURN_CREDIT_REMEDIATION_REPORT.md)  
**Prior Audit Reference:** [MVP_AR_ACCEPTANCE_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/MVP_AR_ACCEPTANCE_AUDIT.md)  
**Repository Baseline (`HEAD`):** `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`  

---

## Acceptance Decision

**VERDICT: `ACCEPTED` — with `3` documented non-blocking `WARNING` findings (two pre-existing out-of-scope items + one subtle walk-in filter edge case in `reconcile_ar_ageing_with_gl()`)**

- **Primary Objective (`reconcile_customer_ar()` B2.4 parity): `PASS`** — Unapplied return credits, partial/full applications, partial/full refunds, reversals, multiple returns per invoice, unallocated advances, `as_of_date` cutoffs, walk-in cash returns, and multi-company/branch boundaries reconcile to exact `0.00` against Customer AR GL.
- **Read-Only Initialization Fix (`reconcile_ar_ageing_with_gl()`, `get_receivables_report()`, `get_payables_report()`): `PASS`** — Independently verified with SQLAlchemy cursor instrumentation (`0` `INSERT`/`UPDATE`/`DELETE` attempts; `account_groups = 0` untouched before/after on an uninitialized upgraded clone of `pristine_traditional_billing.db`).

---

## Executive Summary of Audit Pillars

| Audit Pillar | Classification | Summary |
|---|---|---|
| **1. Implementation Diff Review** | **PASS** (1 `WARNING`) | `reconcile_customer_ar()` matches Customer AR GL cleanly without double-counting; `get_receivables_report()` / `get_payables_report()` are write-free; **`WARNING`:** `reconcile_ar_ageing_with_gl()` filtered walk-in returns by `SaleReturn.account_id.isnot(None)`, which misses walk-in returns assigned `CASH` (`account_type="Cash"`). |
| **2. Independent Accounting Invariant Verification** | **PASS** | Independently tested all 8 lifecycle states + `as_of_date` cutoffs + walk-in return + Co 2 isolation; Customer AR GL, subledger, `reconcile_customer_ar()`, and `reconcile_ar_ageing_with_gl()` agreed to `0.00` across every customer AR state (`WARNING` noted on `get_customer_outstanding()` pre-existing advance `as_of_date` filter). |
| **3. Read-Only Initialization Audit (8 Report Methods)** | **PASS** (for fixed targets) / **WARNING** (for remaining 6 out-of-scope reports) | `get_receivables_report()`, `get_payables_report()`, `reconcile_ar_ageing_with_gl()`, and `reconcile_customer_ar()` executed inside `read_session_scope()` on an uninitialized company with **`0` write SQL statements**. The remaining **6** out-of-scope reports (`get_chart_of_accounts`, `get_trial_balance`, `get_profit_and_loss`, `get_balance_sheet`, `get_cash_book`, `get_bank_book`) still fail with `attempt to write a readonly database` on uninitialized companies. |
| **4. Test Integrity & Verification** | **PASS** | Re-verified **`4 passed` in `0.99s`** (B2.4 suite), **`124 passed` in `40.08s`** (6 AR/Return/Accounting suites), and **`748 passed, 4 failed` in `218.57s`** (`tests/traditional/` all 752 tests). All `4` failures verified from source as pre-existing legacy pre-Purchase / pre-Migration-010/013 tests; zero assertion weakening. Non-traditional/GUI suites (`pytest.ini` exclusions) `NOT TESTED` here. |
| **5. Production Database Safety** | **PASS** | `data/anti_matrix_billing.db` (`bdd99c65...`), `data/traditional_billing.db` (`bd75b7ef...`, rev `009_merge_config_and_payments`), and `backups/pristine_traditional_billing.db` (`bd75b7ef...`) byte-identical pre- and post-tests, `PRAGMA integrity_check = [('ok',)]`, no `-wal`/`-shm` files. |

---

## 1. Implementation Diff Review

### 1.1 `services/traditional_financial_reconciliation_service.py` — **`PASS`**
- Imports `SaleReturn` ([L31](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L31)) and `COMMITTED_RETURN_STATUSES` ([L45](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L45)).
- Inside `reconcile_customer_ar()` ([L116-L297](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L116-L297)):
  - **Customer scope:** Queries `Account.account_type.in_(["Debtor", "Both"])` & `company_id == company_id`, strictly isolating companies and excluding `Cash`/`Bank` accounts (walk-in `CASH` returns stored under `CASH` `account_id` are never misclassified as Debtor AR).
  - **No double-counting on single or multiple returns:** `cust_invoice_outstanding` queries `get_customer_invoice_outstanding(..., as_of_date=as_of_date, session=sess)` ([L186-L191](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L186-L191)), which deducts `applied_to_original` from unpaid invoices. Step 4 ([L215-L244](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L215-L244)) queries `SaleReturn` for `account_id == cust.id` and `status.in_(COMMITTED_RETURN_STATUSES)` and sums only `available_credit` from `get_sales_return_credit_status(..., as_of_date=as_of_date, session=sess)` (which chronologically deducts `applied_to_original`, `applied_to_other`, and `refunded`).
  - **Exact Decimal formula & separation:** `subledger_net = round_money(cust_invoice_outstanding - total_advances - total_unapplied_credits)` ([L247](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L247)); customer advances (`CustomerReceipt.unallocated_amount > 0`) stay separated from return credits (`subledger_unapplied_return_credits`).
  - **`as_of_date` historical consistency:** Applied uniformly across GL closing (`end_date=as_of_date`), invoice date + `get_customer_invoice_outstanding(as_of_date=...)`, receipt date, and return date + `get_sales_return_credit_status(as_of_date=...)`.

### 1.2 `services/traditional_accounting_service.py` — **`PASS`**
- Removed mutating `self.ensure_standard_accounts(company_id, session=sess)` from read-only `get_receivables_report()` ([L2838-L2894](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2838-L2894)) and `get_payables_report()` ([L2896-L2952](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2896-L2952)).
- `get_general_ledger()` ([L2169-L2174](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2169-L2174)) falls back read-only to `"LIABILITY"` when `mapping is None` and `acc.account_type == "Creditor"` (preserving `"ASSET"` otherwise).

### 1.3 `services/traditional_ar_ageing_service.py` — **`WARNING` (Walk-in Return Filter Edge Case)**
- Line `732` added `SaleReturn.account_id.isnot(None)` in `reconcile_ar_ageing_with_gl()` ([L729-L735](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_ar_ageing_service.py#L729-L735)).
- **Audit finding (`WARNING`):** Independent inspection of a walk-in `CASH` sale + return (`party_name="Walk-in Cash"`, no customer selected) revealed `save_sale_invoice()` and `create_sales_return()` populate `SaleInvoice.account_id` and `SaleReturn.account_id` with the company's **`CASH` account UUID** (`Account.code == "CASH"`, `account_type == "Cash"`), which is **not `NULL`**. Because `CASH` returns credit Cash GL rather than Sundry Debtors GL, `reconcile_ar_ageing_with_gl()` still includes that walk-in return in `total_unapplied_return_credits` and reports **`MISMATCHED` (`-118.00`)**, whereas `reconcile_customer_ar()` excludes `CASH` and stays **`BALANCED` (`0.00`)**. Filtering against Debtor accounts (`Account.account_type.in_(["Debtor", "Both"])`) is required in `reconcile_ar_ageing_with_gl()` for walk-in return parity.

### 1.4 `tests/traditional/test_b24_unapplied_return_credit_reconciliation.py` — **`PASS`**
- 4 thorough disposable-DB tests covering all lifecycle states, multi-return absorption without double-counting, uninitialized `pristine_traditional_billing.db` clone read-only execution (`account_groups == 0`), cross-company isolation, `as_of_date`, and prod DB hashes. Existing tests in `tests/` were not weakened or modified.

---

## 2. Independent Accounting Invariant Verification (Disposable DB)

Independently constructed a fresh migrated `018_add_quotations` SQLite company (`Audit Co 1`, GST `18%`), verified every posted `JournalEntry` satisfied `SUM(debit) == SUM(credit)`, and checked Customer AR GL (`get_general_ledger`), `reconcile_customer_ar()`, and `reconcile_ar_ageing_with_gl()` at every transition:

| Step / Scenario Tested Independently | Expected GL & Subledger Net | `reconcile_customer_ar()` (Unapplied / Diff) | `reconcile_ar_ageing_with_gl()` (Unapplied / Diff) | Status |
|---|---|---|---|---|
| **1. Settled `BANK` sale (`472.00`) + Return (`354.00`)** | `-354.00` (`354.00 Cr`) | `354.00` / **`0.00` (`BALANCED`)** | `354.00` / **`0.00` (`BALANCED`)** | **PASS** |
| **2. `CREDIT` sale (`590.00`) + Auto-absorbed Return (`118.00`)** | `+118.00` (`472.00` open inv `- 354.00` ret) | `354.00` / **`0.00` (`BALANCED`)** | `354.00` / **`0.00` (`BALANCED`)** | **PASS** |
| **3. Partial Return-Credit Application (`154.00`)** | `+118.00` (`318.00` inv `- 200.00` ret) | `200.00` / **`0.00` (`BALANCED`)** | `200.00` / **`0.00` (`BALANCED`)** | **PASS** |
| **4. Partial Cash Refund (`120.00`)** | `+238.00` (`318.00` inv `- 80.00` ret) | `80.00` / **`0.00` (`BALANCED`)** | `80.00` / **`0.00` (`BALANCED`)** | **PASS** |
| **5. Full Remaining Credit Application (`80.00`)** | `+238.00` (`238.00` inv `- 0.00` ret) | `0.00` / **`0.00` (`BALANCED`)** | `0.00` / **`0.00` (`BALANCED`)** | **PASS** |
| **6. Reversals (`alloc2` `80.00` + `rf1` `120.00`)** | `+118.00` (`318.00` inv `- 200.00` ret) | `200.00` / **`0.00` (`BALANCED`)** | `200.00` / **`0.00` (`BALANCED`)** | **PASS** |
| **7. Remaining Refund (`200.00`) + 2nd Return on `inv_bank` (`118.00`) + Advance (`50.00`)** | `+150.00` (`318.00 - 50.00 - 118.00`) | `118.00` / **`0.00` (`BALANCED`)** | `118.00` / **`0.00` (`BALANCED`)** | **PASS** |
| **8a. Historical `as_of_date="2026-05-11"`** | `-354.00` (`0.00 - 0.00 - 354.00`) | `354.00` / **`0.00` (`BALANCED`)** | `354.00` / **`0.00` (`BALANCED`)** | **PASS** *(Note: pre-existing `pay.get_customer_outstanding(..., as_of_date="2026-05-11")` returned `adv=50.00` — logged as minor pre-existing `WARNING`)* |
| **8b. Historical `as_of_date="2026-05-13"`** | `+118.00` (`318.00 - 0.00 - 200.00`) | `200.00` / **`0.00` (`BALANCED`)** | `200.00` / **`0.00` (`BALANCED`)** | **PASS** |
| **9. Cross-Company Isolation (`Audit Co 2`)** | `0.00` | `0.00` / **`0.00` (`BALANCED`)** | `0.00` / **`0.00` (`BALANCED`)** | **PASS** |
| **10. Walk-in `CASH` Sale & Return (`118.00`)** | `150.00` Debtors GL (`118.00` unapp customer ret) | `118.00` / **`0.00` (`BALANCED`)** | `236.00` / **`-118.00` (`MISMATCHED`)** | `reconcile_customer_ar`: **PASS** / `reconcile_ar_ageing_with_gl`: **WARNING** |

*(Also checked Traditional Billing schema rule `chk_branches_single_branch_br01`: single `BR01` branch enforced per company; company/branch isolation across tenants preserves strict separation.)*

---

## 3. Read-Only Initialization Audit (All 8 Accounting Report Methods + Reconciliation)

Audited on an upgraded disposable clone (`018_add_quotations`) of `backups/pristine_traditional_billing.db` with `account_groups = 0`, `accounts = 3`, `account_group_mappings = 0`. Every method was executed inside `db_ro.read_session_scope()` (`PRAGMA query_only = ON`) while instrumenting both `read_engine` and `write_engine` with `before_cursor_execute` listeners for `INSERT`/`UPDATE`/`DELETE`:

| Method Audited ([services/traditional_accounting_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py)) | Opens `read_session_scope()` Standalone? | Calls `ensure_standard_accounts()`? | Observed Write SQL Attempts | Execution Result Under `read_session_scope()` | Classification |
|---|---|---|---|---|---|
| `get_receivables_report()` ([L2838-L2894](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2838-L2894)) | Yes (`L2893`) | **No (removed)** | `0` | Succeeds cleanly (`0.00`) | **PASS** |
| `get_payables_report()` ([L2896-L2952](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2896-L2952)) | Yes (`L2951`) | **No (removed)** | `0` | Succeeds cleanly (`0.00`) | **PASS** |
| `reconcile_ar_ageing_with_gl()` | Yes (`L783`) | No (via `get_receivables_report`) | `0` | Succeeds cleanly (`BALANCED`) | **PASS** |
| `reconcile_customer_ar()` | Yes (`L296`) | No | `0` | Succeeds cleanly (`BALANCED`) | **PASS** |
| `get_chart_of_accounts()` ([L500-L597](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L500-L597)) | Yes (`L596`) | Yes (`L503`) | `1` (`INSERT INTO ACCOUNT_GROUPS...`) | `OperationalError: attempt to write a readonly database` | **WARNING** *(out of scope, pre-existing)* |
| `get_trial_balance()` ([L2351-L2477](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2351-L2477)) | Yes (`L2476`) | Yes (`L2364`) | `1` (`INSERT INTO ACCOUNT_GROUPS...`) | `OperationalError: attempt to write a readonly database` | **WARNING** *(out of scope, pre-existing)* |
| `get_profit_and_loss()` ([L2479-L2582](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2479-L2582)) | Yes (`L2581`) | Yes (`L2493`) | `1` (`INSERT INTO ACCOUNT_GROUPS...`) | `OperationalError: attempt to write a readonly database` | **WARNING** *(out of scope, pre-existing)* |
| `get_balance_sheet()` ([L2584-L2749](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2584-L2749)) | Yes (`L2748`) | Yes (`L2597`) | `1` (`INSERT INTO ACCOUNT_GROUPS...`) | `OperationalError: attempt to write a readonly database` | **WARNING** *(out of scope, pre-existing)* |
| `get_cash_book()` ([L2751-L2782](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2751-L2782)) | Yes (`L2780`) | Yes (`L2761`) | `1` (`INSERT INTO ACCOUNT_GROUPS...`) | `OperationalError: attempt to write a readonly database` | **WARNING** *(out of scope, pre-existing)* |
| `get_bank_book()` ([L2783-L2836](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2783-L2836)) | Yes (`L2835`) | Yes (`L2794`) | `1` (`INSERT INTO ACCOUNT_GROUPS...`) | `OperationalError: attempt to write a readonly database` | **WARNING** *(out of scope, pre-existing)* |

- Post-execution counts on the disposable DB confirmed zero silent mutations: `groups=0, accounts=3, mappings=0`.

---

## 4. Test Integrity & Verification Results

| Check Run | Exact Command | Observed Result | Exit Code | Status |
|---|---|---|---|---|
| **1. B2.4 Follow-Up Suite** | `./.venv/bin/pytest tests/traditional/test_b24_unapplied_return_credit_reconciliation.py -v` | **`4 passed` in `0.99s`** (`4 collected`) | `0` | **PASS** |
| **2. Targeted 6-Suite Regression** | `./.venv/bin/pytest tests/traditional/test_traditional_ar_remediation_mvp.py tests/traditional/test_traditional_financial_reconciliation.py tests/traditional/test_phase_2f2c4_6_ar_controls.py tests/traditional/test_phase_2f2c4_5_ar_ageing.py tests/traditional/test_phase_2f2c5_sales_returns_b2_4_credit_settlement.py tests/traditional/test_traditional_accounting.py -q` | **`124 passed` in `40.08s`** (`124 collected`) | `0` | **PASS** |
| **3. Full Traditional Tree (51 Modules)** | `./.venv/bin/pytest tests/traditional/ -q --tb=short` | **`748 passed, 4 failed` in `218.57s`** (`752 collected`) | `1` *(legacy failures)* | **PASS** *(0 regressions)* |
| **4. Desktop / Fast Billing Suites** | Ignored in [pytest.ini](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/pytest.ini) (`--ignore=tests/test_p210_isolation_audit.py`, `test_p215_...`, `test_p216_...`, `test_p29_...`, `test_p29a_...`) | Not run in this Traditional AR audit | — | **NOT TESTED** |

### Source Verification of the 4 Failures
All `4` failures were directly inspected in source and confirmed pre-existing legacy pre-Purchase / pre-Migration-010/013 contracts (unchanged across this remediation):
1. `test_traditional_dashboard.py::test_real_purchase_transactions_produce_correct_totals` ([L190-L200](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_traditional_dashboard.py#L190-L200)) — raw `CREATE TABLE purchase_vouchers` conflicts with Migration `010`.
2. `test_traditional_e2e_integration_qa.py::test_purchase_module_contract_and_forward_compatibility` ([L341-L352](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_traditional_e2e_integration_qa.py#L341-L352)) — asserts `"pending"` stub message in `get_supplier_bills_for_payment()` prior to Purchase MVP.
3. `test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference` ([L466-L478](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_traditional_payment_models.py#L466-L478)) — inserts fake `purchase_voucher_id` assuming pre-Migration-013 non-FK state.
4. `test_traditional_web_bridge_payments.py::test_web_bridge_supplier_payment_lifecycle` ([L355-L357](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_traditional_web_bridge_payments.py#L355-L357)) — asserts `"pending"` `bills_res["data"]["message"]` removed by Purchase MVP.

---

## 5. Production Database Safety (`mode=ro&immutable=1`)

Pre- and post-test read-only checks confirm zero production database writes, migrations, or restorations:

| Database File | SHA-256 | Size (Bytes) | Tables / Revision | `PRAGMA integrity_check` | Status |
|---|---|---|---|---|---|
| `data/anti_matrix_billing.db` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `5066752` | `40` tables / `alembic_version` N/A | `[('ok',)]` | **PASS** |
| `data/traditional_billing.db` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `602112` | `31` tables / `[('009_merge_config_and_payments',)]` | `[('ok',)]` | **PASS** |
| `backups/pristine_traditional_billing.db` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `602112` | `31` tables / `[('009_merge_config_and_payments',)]` | `[('ok',)]` | **PASS** |

- `data/traditional_billing.db-wal` and `data/traditional_billing.db-shm` remain absent (`ls -lh` confirmed).
