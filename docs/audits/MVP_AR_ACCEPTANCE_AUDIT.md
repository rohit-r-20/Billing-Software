# Anti-Matrix Billing V2 — Independent Acceptance Audit: Customer AR Remediation

**Audit Date:** 2026-12-03  
**Audit Mode:** Strictly Read-Only (zero source edits, zero test edits, zero commits, zero DB writes or migrations; all verification performed via disposable `tempfile` SQLite copies and `file:...?mode=ro&immutable=1` inspection)  
**Target Audited:** Customer AR Payment Status & Immediate `CASH`/`BANK` Sales Remediation (`MVP_AR_REMEDIATION_REPORT.md`)  
**Prior Audit Reference:** [MVP_INDEPENDENT_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/MVP_INDEPENDENT_AUDIT.md)  

---

## Acceptance Decision

**VERDICT: `ACCEPTED` (for Immediate `CASH`/`BANK` Customer AR Remediation, with `1` non-blocking `WARNING` logged for separate reconciliation parity follow-up)**

- The release-blocking `FAIL` defect from `MVP_INDEPENDENT_AUDIT.md` (immediate `CASH`/`BANK` customer invoices reporting as `UNPAID` receivables and breaking GL-vs-AR reconciliation by `-50.00` / `-354.00` / `404.00`) is **resolved cleanly** without duplicating journals, duplicating receipt allocations, breaking `CREDIT` allocation math, weakening AR control assertions, or touching production databases.
- One documented `WARNING` remains out-of-scope: `TraditionalFinancialReconciliationService.reconcile_customer_ar()` omits unapplied sales return credits that `TraditionalARAgeingService.reconcile_ar_ageing_with_gl()` subtracts, creating a transient discrepancy *only* while a return credit sits unapplied/unrefunded. Separate parity remediation is recommended before considering both AR reconciliation reports identical.

---

## Executive Summary of Audit Findings

| Audit Pillar | Rating | Summary |
|---|---|---|
| **1. Code & Diff Review** | **PASS** | `IMMEDIATE_PAYMENT_METHODS` and `_is_immediate_paid_invoice()` align `TraditionalPaymentService`, `TraditionalFinancialReconciliationService.audit_sales_invoices_payment_status()`, and `TraditionalProductService.save_sale_invoice()`. Zero assertion weakening in `test_phase_2f2c4_6_ar_controls.py`. |
| **2. Independent Disposable-DB Financial Verification** | **PASS** | Verified on fresh migrated DBs (`018_add_quotations`) and an upgraded disposable clone of `backups/pristine_traditional_billing.db`: invoice `'001'` (`50.00` `CASH`), named/unnamed `CASH`/`BANK`/`UPI`, `CREDIT` partial/multi/full receipts, return credits, refund settlement, and duplicate blocking (`InvoiceAlreadySettledError`) all reconcile `0.00` / `BALANCED`. |
| **3. Section 5 Unapplied Return Credit Investigation** | **WARNING** | Verified empirically: posting a `SaleReturn` (`354.00`) on a paid `BANK` sale immediately credits Customer AR GL (`354.00 Cr`). `reconcile_ar_ageing_with_gl()` subtracts `total_unapplied_return_credits` (`BALANCED`, `0.00`), whereas `reconcile_customer_ar()` omits them (`MISMATCHED`, `-354.00` until applied/refunded). Separate parity fix recommended. |
| **4. Test Integrity & Regression Verification** | **PASS** | Independently ran `test_traditional_ar_remediation_mvp.py` (`6 passed in 1.74s`), reconciliation + AR controls (`45 passed in 14.41s`), and the entire `tests/traditional/` tree (`744 passed, 4 failed in 216.55s` — all `4` failures are pre-existing legacy pre-Purchase/pre-Migration-010/013 stub tests). `5` desktop/GUI tests ignored via `pytest.ini`. |
| **5. Production Database Safety** | **PASS** | `data/anti_matrix_billing.db` (`bdd99c65...`), `data/traditional_billing.db` (`bd75b7ef...`, rev `009_merge_config_and_payments`), and `backups/pristine_traditional_billing.db` (`bd75b7ef...`) remain byte-identical with `PRAGMA integrity_check = [('ok',)]` and no `-wal`/`-shm` artifacts. |

---

## 1. Code Review

### 1.1 `services/traditional_payment_service.py` — **`PASS`**
- **Immediate-payment classification ([traditional_payment_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L73), [traditional_payment_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L379-L384)):**
  - `IMMEDIATE_PAYMENT_METHODS = frozenset({"CASH", "BANK", "UPI", "CARD", "NEFT", "RTGS", "CHEQUE"})` aligns with [traditional_product_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_product_service.py#L1421-L1428), which sets `inv_status = "UNPAID"` for credit sales and `"PAID"` for immediate sales, and with [traditional_accounting_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2985-L2999), which debits Cash/Bank GL instead of the customer receivable account when `is_cash_sale=True`.
  - `_is_immediate_paid_invoice(invoice)` strictly requires **both** `doc_status == "PAID"` and `pm_upper in IMMEDIATE_PAYMENT_METHODS`. Therefore:
    - Any `CREDIT` invoice (even if mistakenly persisted with `status="PAID"` without allocations) returns `False` and is still audited against allocations.
    - `CANCELLED`, `VOID`, `REVERSED`, `DRAFT`, or `UNPAID` invoices return `False`.
- **Consistent Status, Outstanding & Duplicate-Settlement Guards:**
  - `derive_invoice_payment_status()` ([traditional_payment_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L403)) returns `"PAID"` for `_is_immediate_paid_invoice(invoice)`.
  - `get_customer_invoice_outstanding()` ([traditional_payment_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L592-L600)) returns `outstanding = Decimal("0.00")` and `is_settled = True` for immediate-paid invoices while keeping `total_allocated` equal to actual `ReceiptAllocation` rows (preventing synthetic allocation inflation) and retaining exact `grand_total - total_allocated - total_discount - total_returned - total_credit_allocated` math for `CREDIT` invoices.
  - Because `get_customer_invoice_outstanding()` reports `0.00`, both `create_customer_receipt()` ([traditional_payment_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L870-L875)) and `apply_credit_to_invoice()` ([traditional_payment_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L2997-L3001)) reject duplicate receipts/credit applications onto immediate-paid invoices with `InvoiceAlreadySettledError` (zero duplicate `CustomerReceipt` or `JournalEntry` rows).
- **Sales Return Credit Interaction ([traditional_payment_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L2773-L2777)):**
  - `get_sales_return_credit_status()` checks `_is_immediate_paid_invoice(orig_inv)` and sets `remaining_capacity = Decimal("0.00")` instead of `inv_grand_total - tot_rcpts`, ensuring a sales return against a settled `CASH`/`BANK` invoice is not wrongly consumed as an invoice balance reduction and preserves full `AVAILABLE` credit for refund or cross-invoice application (consistent with `TraditionalProductService.get_sale_invoice` lines [1850-1857](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_product_service.py#L1850-L1857)).
- **Isolation & Atomicity — `PASS`:** Multi-company and branch ownership checks remain enforced in invoice/receipt/allocation paths (`create_customer_receipt` lines [850-859](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L850-L859); closed-period checks via `validate_period_is_open`).

### 1.2 `services/traditional_financial_reconciliation_service.py` — **`PASS` (with Section 3 `WARNING`)**
- `audit_sales_invoices_payment_status()` ([traditional_financial_reconciliation_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L1074-L1096)) calls `self.payment_service._is_immediate_paid_invoice(inv)` to treat immediate `CASH`/`BANK` `PAID` invoices as `calculated_outstanding = Decimal("0.00")` and `expected_status = "PAID"`, matching `TraditionalPaymentService`.
- **See Section 3 below** regarding `reconcile_customer_ar()` ([traditional_financial_reconciliation_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L114-L249)) and unapplied sales return credits.

### 1.3 `tests/traditional/test_phase_2f2c4_6_ar_controls.py` — **`PASS` (Zero Assertion Weakening)**
- Diff verification on `test_06_invoice_status_mismatch_paid_with_balance` ([test_phase_2f2c4_6_ar_controls.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_2f2c4_6_ar_controls.py#L395-L424)):
  - The fixture `INV-FAKE-PAID` previously omitted `payment_method` (which defaulted via SQLAlchemy to `"CASH"` with `status="PAID"`, simulating a legitimate immediate cash sale rather than a corrupt credit invoice).
  - The remediation strictly added `payment_method="CREDIT",` at line `412`. All assertions—specifically line `423`: `assert any(e["code"] == "INV_STATUS_MISMATCH" and e["voucher_number"] == "INV-FAKE-PAID" for e in excs)`—remain unmodified.

### 1.4 `tests/traditional/test_traditional_ar_remediation_mvp.py` — **`PASS` (with Observation Note)**
- Reviewed all 6 tests across 700 lines ([test_traditional_ar_remediation_mvp.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_traditional_ar_remediation_mvp.py#L195-L700)). Tests isolate all writes in `tmp_path`, verify GL debit separation, duplicate receipt rejection (`InvoiceAlreadySettledError`), idempotency replay, closed-period & crash rollback, tenant/branch isolation, and production DB SHA-256 hashes.
- **Observation Note:** In `test_immediate_bank_return_credit_note_application_and_cash_refund` ([lines 503-504](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_traditional_ar_remediation_mvp.py#L503-L504)), immediately after posting the `SaleReturn` and *before* refund/application, the test asserts `ageing.reconcile_ar_ageing_with_gl(cid)["status"] == "BALANCED"` but does not call `recon.reconcile_customer_ar(cid)` until line `536` (after refund & credit application settle the return). Independent probing in Section 2 & 3 confirms why.

---

## 2. Independent Disposable-DB Financial Verification

Independent Python verification probes were executed inside `tempfile.TemporaryDirectory()` against:
1. A disposable copy of `backups/pristine_traditional_billing.db` upgraded from `009_merge_config_and_payments` to `018_add_quotations`.
2. A fresh migrated `018_add_quotations` SQLite DB exercising immediate `BANK` sales, `CREDIT` sales, partial/multiple/full receipts, sales return *before* refund/application, partial credit note application, and cash refund settlement.

| Scenario Verified Independently | Observed Output / Accounting Values | Status |
|---|---|---|
| Upgraded `pristine_traditional_billing.db` clone — existing `CASH` `PAID` invoice `'001'` (`50.00`, `Arasu Traders`) | `get_customer_invoice_outstanding`: `0.00 PAID`; `reconcile_ar_ageing_with_gl`: `BALANCED` (`0.00`); `reconcile_customer_ar`: `BALANCED` (`0.00`) *(after `ensure_standard_accounts`)* | **PASS** |
| Upgraded clone + named `BANK` sale (`354.00`) + unnamed walk-in `CASH` sale (`118.00`) | Both `0.00 PAID`; `reconcile_ar_ageing_with_gl`: `BALANCED` (`0.00`); `reconcile_customer_ar`: `BALANCED` (`0.00`) | **PASS** |
| Immediate `CASH`/`BANK`/`UPI` sales (`test_immediate_cash_and_bank_sales_named_and_unnamed_reconcile_cleanly`) | `status='PAID'`, `outstanding='0.00'`, `total_allocated='0.00'`, Cash & Bank GL debited, Customer AR GL `'0.00'`, `audit_sales_invoices_payment_status` = `CLEAN` (`0` discrepancies) | **PASS** |
| `CREDIT` sale (`354.00`) -> partial receipt (`100.00` CASH) -> 2nd receipt (`254.00` BANK) | Mid: `PARTIALLY PAID`; Full: `0.00 PAID` (`total_allocated='354.00'`); both `reconcile_ar_ageing_with_gl` and `reconcile_customer_ar` `BALANCED` (`0.00`) at both steps | **PASS** |
| Duplicate receipt / credit allocation onto immediate `CASH` sale | Raises `InvoiceAlreadySettledError`; `0` extra `CustomerReceipt` or `JournalEntry` rows persisted | **PASS** |
| Pristine migrated DB before any write (`account_groups` empty) calling `reconcile_ar_ageing_with_gl(cid)` directly | Raises `sqlite3.OperationalError: attempt to write a readonly database` because `reconcile_ar_ageing_with_gl` opens `read_session_scope()` (`query_only=ON`) and calls `get_receivables_report` -> `ensure_standard_accounts` -> `INSERT INTO account_groups` | **WARNING** (pre-existing read-session edge case on uninitialized companies) |

---

## 3. Investigation: Section 5 / Unapplied Return Credit Discrepancy in `reconcile_customer_ar()`

### 3.1 Observed Behavior on Disposable DB
When a `SaleReturn` for `354.00` was posted against an already-settled `BANK` invoice (`708.00`) **before** any `CreditNoteAllocation` or `CustomerRefund`:
1. **`record_sales_return_journal()`** ([traditional_accounting_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L3038-L3135)) immediately **credited** the customer's Sundry Debtors ledger account (`Retail Alpha` GL = **`354.00 Cr`**, signed **`-354.00`**), reflecting the company's store-credit / refund liability to that customer.
2. **`reconcile_ar_ageing_with_gl()`** ([traditional_ar_ageing_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_ar_ageing_service.py#L739-L768)):
   - `total_invoice_outstanding = '0.00'`
   - `total_unallocated_advances = '0.00'`
   - `total_unapplied_return_credits = '354.00'`
   - `subledger_net_receivable = 0.00 - 0.00 - 354.00 = '-354.00'` vs `gl_receivable_total = '-354.00'` → **`BALANCED`** (`discrepancy = '0.00'`).
3. **`reconcile_customer_ar()`** ([traditional_financial_reconciliation_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L187-L205)):
   - Computes `subledger_net = cust_invoice_outstanding - total_advances = '0.00'` (omits unapplied return credits).
   - Compares against `net_gl_ar = '-354.00'` → **`MISMATCHED`** (`total_difference = '-354.00'`, `"GL AR (-354.00) differs from Subledger Net AR (0.00) by -354.00"`).
4. **After applying `154.00` to a `354.00` `CREDIT` invoice (leaving `200.00` unapplied credit):**
   - `reconcile_ar_ageing_with_gl()`: `subledger_net_receivable = 200.00 - 200.00 = '0.00'`, GL `'0.00'` → **`BALANCED`** (`'0.00'`).
   - `reconcile_customer_ar()`: `subledger_net = '200.00'`, GL `'0.00'` → **`MISMATCHED`** (`'-200.00'`).
5. **After refunding remaining `200.00` via `create_customer_refund()`:**
   - Both `reconcile_ar_ageing_with_gl()` and `reconcile_customer_ar()` report **`BALANCED`** (`'0.00'` difference).

### 3.2 Audit Ruling & Accounting Assessment — **`WARNING` (Genuine Reconciliation Asymmetry, Separate Parity Fix Needed)**
- **Is this a genuine defect vs intentional timing difference?** It is a **genuine reporting asymmetry (incomplete Phase B2.4 parity)** in `TraditionalFinancialReconciliationService.reconcile_customer_ar()`, not a GL posting bug and not an intentional accounting state.
- **Correct accounting treatment before refund/application:** Because `record_sales_return_journal()` posts the credit note to the Customer AR control account immediately upon return confirmation, the GL legitimately carries a credit (negative receivable) liability for the customer's unapplied return credit until refunded or applied. `reconcile_ar_ageing_with_gl()` captures this accurately.
- **Should both reconciliation services agree?** **Yes.** Both AR-to-GL reconciliation tools share the same mathematical invariant:
  $$\text{Subledger Net Receivable} = \text{Unpaid Invoices} - \text{Unallocated Advances} - \text{Unapplied Return Credits}$$
- **Does it block acceptance of the immediate `CASH`/`BANK` remediation?** **No.** The immediate-payment remediation fixed `CASH`/`BANK` invoices across `TraditionalPaymentService`, `audit_sales_invoices_payment_status`, `TraditionalARAgeingService`, and settled `reconcile_customer_ar()` workflows. Because `reconcile_customer_ar()` predates B2.4 `CreditNoteAllocation`/`CustomerRefund` integration, tracking this as a **separate bounded AR-reconciliation parity task** keeps scope discipline intact.

---

## 4. Test Integrity & Verification Results

All tests below were executed independently during this audit without modifying any source or test file:

| Verification Run | Command Executed | Collected / Observed Result | Exit Code | Status |
|---|---|---|---|---|
| **1. AR Remediation Suite** | `./.venv/bin/pytest tests/traditional/test_traditional_ar_remediation_mvp.py -v` | **`6 passed` in `1.74s`** (`6 collected`) | `0` | **PASS** |
| **2. Financial Reconciliation & AR Controls** | `./.venv/bin/pytest tests/traditional/test_traditional_financial_reconciliation.py tests/traditional/test_phase_2f2c4_6_ar_controls.py -v` | **`45 passed` in `14.41s`** (`45 collected`: `15` reconciliation + `30` AR controls) | `0` | **PASS** |
| **3. Full `tests/traditional/` Tree (All 50 Modules)** | `./.venv/bin/pytest tests/traditional/ -q --tb=short` | **`744 passed, 4 failed` in `216.55s`** (`748 collected`) | `1` (expected legacy failures) | **PASS** (zero regressions) |
| **4. Global Suite Discovery** | `./.venv/bin/pytest --collect-only -q` | **`1384 tests collected` in `0.58s`** (with `pytest.ini` exclusions) | `0` | **PASS** (inventory verified) |

### 4.1 Details of Observed Failures & `pytest.ini` Exclusions
- **`4` failures in full `tests/traditional/` run (100% pre-existing legacy pre-Purchase/pre-Migration-010/013 tests already logged in `MVP_INDEPENDENT_AUDIT.md` Section 5):**
  1. `tests/traditional/test_traditional_dashboard.py::test_real_purchase_transactions_produce_correct_totals` — legacy raw `CREATE TABLE purchase_vouchers` conflicts with Migration `010`.
  2. `tests/traditional/test_traditional_e2e_integration_qa.py::test_purchase_module_contract_and_forward_compatibility` — pre-Purchase contract test.
  3. `tests/traditional/test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference` — pre-Migration `013` nullable FK expectation.
  4. `tests/traditional/test_traditional_web_bridge_payments.py::test_web_bridge_supplier_payment_lifecycle` — legacy stub `"pending"` `KeyError: 'message'`.
- **`pytest.ini` (`addopts`) global exclusions (not run by default):**
  - `--ignore=tests/test_p210_isolation_audit.py`
  - `--ignore=tests/test_p215_desktop_startup_validation.py`
  - `--ignore=tests/test_p216_local_billing_workflow_validation.py`
  - `--ignore=tests/test_p29_gui_smoke.py`
  - `--ignore=tests/test_p29a_stock_ledger_ui.py`
- **Coverage note (`NOT TESTED` here):** Fast Billing / PyQt desktop UI tests outside `tests/traditional/` were not re-executed during this AR remediation audit.

---

## 5. Production Database Safety Verification (`mode=ro&immutable=1`)

Read-only filesystem and SQLite URI inspection performed before and after all test runs confirms zero production modifications:

| Database File | SHA-256 | Size (Bytes) | Tables / Revision | `PRAGMA integrity_check` | Status |
|---|---|---|---|---|---|
| `data/anti_matrix_billing.db` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `5066752` | `40` tables / `alembic_version = []` | `[('ok',)]` | **PASS** |
| `data/traditional_billing.db` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `602112` | `31` tables / `traditional_alembic_version = [('009_merge_config_and_payments',)]` | `[('ok',)]` | **PASS** |
| `backups/pristine_traditional_billing.db` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `602112` | `31` tables / `traditional_alembic_version = [('009_merge_config_and_payments',)]` | `[('ok',)]` | **PASS** |

- `data/traditional_billing.db-wal` and `data/traditional_billing.db-shm` were absent after all test runs.
