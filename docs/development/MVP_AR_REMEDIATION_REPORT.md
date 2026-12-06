# Anti-Matrix Billing V2 — Customer AR Payment Status & Immediate Sales Remediation Report

**Date:** 2026-12-03  
**Source Defect:** `MVP_INDEPENDENT_AUDIT.md` (Pillars 3 & 8 — `FAIL` on Immediate `CASH`/`BANK` Sales AR Subledger & Reconciliation)  
**Environment Safety:** Zero production database writes, zero production migrations, zero commits; all tests executed against disposable SQLite DBs.  
**Production DB Integrity:**
- `data/anti_matrix_billing.db`: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (untouched)
- `data/traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (untouched, `009_merge_config_and_payments`)

---

## 1. Root Cause Analysis

1. **Authoritative Design Mismatch Between Sales Posting & AR Subledger Engine:**
   - When `TraditionalProductService.save_sale_invoice()` records an immediate settlement (`CASH`, `BANK`, `UPI`, `CARD`, `NEFT`, `RTGS`, `CHEQUE`) with a registered customer (`account_id = customer_id`), it sets `SaleInvoice.status = "PAID"`, preserves `SaleInvoice.account_id` on the invoice header, and debits the **Cash** or **Bank** GL account (leaving the customer's Sundry Debtors GL AR balance at `0.00`).
   - Similarly, legacy immediate-paid cash invoice `001` (`Arasu Traders`, `50.00`, `payment_method="CASH"`, `status="PAID"`) in `traditional_billing.db` represents a settled cash sale with zero AR GL debt.
   - `TraditionalProductService.get_sale_invoice()` (`services/traditional_product_service.py:1854`) already recognized `doc_status == "PAID" and pm_upper != "CREDIT"`, returning `"PAID"` / `"0.00"`.
   - **Defect:** Three AR/reconciliation paths in `TraditionalPaymentService` and `TraditionalFinancialReconciliationService` only subtracted `ReceiptAllocation`, `SaleReturn`, and `CreditNoteAllocation` from `SaleInvoice.grand_total` without recognizing immediate-paid non-`CREDIT` invoices:
     1. `TraditionalPaymentService.derive_invoice_payment_status()` (`services/traditional_payment_service.py:378-405`)
     2. `TraditionalPaymentService.get_customer_invoice_outstanding()` (`services/traditional_payment_service.py:451-617`, which also drives `get_customer_outstanding()`)
     3. `TraditionalPaymentService.get_sales_return_credit_status()` (`services/traditional_payment_service.py:2727-2771`, pre-return capacity treated paid `CASH`/`BANK` invoices as unpaid so returns were absorbed instead of unlocking `AVAILABLE` store credit)
     4. `TraditionalFinancialReconciliationService.audit_sales_invoices_payment_status()` (`services/traditional_financial_reconciliation_service.py:1074-1095`)

2. **Secondary Test-Fixture Oversight (`INV-FAKE-PAID`):**
   - `tests/traditional/test_phase_2f2c4_6_ar_controls.py::test_06_invoice_status_mismatch_paid_with_balance` constructed `SaleInvoice(..., voucher_number="INV-FAKE-PAID", status="PAID")` omitting `payment_method="CREDIT"` (causing SQLAlchemy's default `payment_method="CASH"` to turn the intended unsettled AR test invoice into a valid settled Cash sale).

---

## 2. Exact Code & Test Changes

### 2.1 `services/traditional_payment_service.py`
- Added `IMMEDIATE_PAYMENT_METHODS = frozenset({"CASH", "BANK", "UPI", "CARD", "NEFT", "RTGS", "CHEQUE"})` and shared helper `TraditionalPaymentService._is_immediate_paid_invoice(invoice)`:
  - Returns `True` iff `invoice.status == "PAID"` and `(invoice.payment_method or invoice.payment_mode)` (upper-cased) is in `IMMEDIATE_PAYMENT_METHODS`.
- Updated `derive_invoice_payment_status()` (`line 395`): returns `"PAID"` immediately when `_is_immediate_paid_invoice(invoice)` is `True` (while still rejecting `"CREDIT"` invoices with `status="PAID"` and zero settlements, preserving `test_30` & `test_06`).
- Updated `get_customer_invoice_outstanding()` (`line 593`): sets `outstanding = Decimal("0.00")` when `_is_immediate_paid_invoice(invoice)` is `True` (keeping `total_allocated = "0.00"` since no `CustomerReceipt` row exists, returning `is_settled=True` and `payment_status="PAID"`). `get_customer_outstanding()` automatically consumes this fixed outstanding, excluding `CASH`/`BANK` invoices from `unpaid_invoices` and `total_unpaid_invoices_amount`.
- Updated `get_sales_return_credit_status()` (`line 2773`): sets pre-return `remaining_capacity = Decimal("0.00")` when `_is_immediate_paid_invoice(orig_inv)` is `True`, so returns on `CASH`/`BANK` sales correctly produce `AVAILABLE` customer credit instead of being falsely absorbed.

### 2.2 `services/traditional_financial_reconciliation_service.py`
- Updated `audit_sales_invoices_payment_status()` (`lines 1074–1089`): delegates immediate-paid check to `self.payment_service._is_immediate_paid_invoice(inv)` instead of duplicating status derivation inline, returning `calculated_outstanding = Decimal("0.00")` and `expected_status = "PAID"`.

### 2.3 `tests/traditional/test_phase_2f2c4_6_ar_controls.py`
- Added `payment_method="CREDIT"` to the `INV-FAKE-PAID` fixture in `test_06_invoice_status_mismatch_paid_with_balance` (`line 413`).
- **Assertion Integrity Check:** Zero assertions modified or weakened (`assert any(e["code"] == "INV_STATUS_MISMATCH" and e["voucher_number"] == "INV-FAKE-PAID" for e in excs)` unchanged).

### 2.4 `tests/traditional/test_traditional_ar_remediation_mvp.py` (New)
- Added 6 end-to-end tests covering all required scenarios and GL/AR invariants on disposable SQLite DBs.

---

## 3. Before vs After Behaviour

| Scenario / Check | Before Remediation | After Remediation |
|---|---|---|
| Immediate `BANK` sale (`354.00`) with named customer (`status="PAID"`) | `get_customer_invoice_outstanding()` → `354.00` (`UNPAID`); `get_customer_outstanding()` → `total_unpaid_invoices_amount='354.00'`; GL AR = `0.00`. | `get_customer_invoice_outstanding()` → `0.00` (`PAID`, `is_settled=True`); `get_customer_outstanding()` → `total_unpaid_invoices_amount='0.00'`, `unpaid_invoices_count=0`; GL AR = `0.00`. |
| Immediate `CASH` invoice `'001'` (`50.00`, `Arasu Traders`) in upgraded `traditional_billing.db` clone | `reconcile_customer_ar()` → `MISMATCHED` (`-50.00`); `audit_sales_invoices_payment_status()` → `DISCREPANCIES_FOUND`. | `0.00` outstanding (`PAID`); `reconcile_customer_ar()` → `BALANCED` (`0.00`); `audit_sales_invoices_payment_status()` → `CLEAN`. |
| Combined upgraded clone + `BANK` sale (`reconcile_ar_ageing_with_gl` & `reconcile_customer_ar`) | `reconcile_ar_ageing_with_gl`: `MISMATCHED` (`404.00`); `reconcile_customer_ar`: `MISMATCHED` (`-354.00`, `-50.00`). | `reconcile_ar_ageing_with_gl`: **`BALANCED` (`discrepancy = 0.00`)**; `reconcile_customer_ar`: **`BALANCED` (`total_difference = 0.00`, `mismatched_count = 0`)**. |
| Return (`354.00`) against immediate `BANK` sale (`708.00`), followed by credit apply + cash refund | `available_credit = 0.00` (`AUTO_ABSORBED`), AR Ageing mismatched against GL `-354.00`. | `available_credit = 354.00` (`AVAILABLE`), credit application & cash refund settle cleanly, AR Ageing & Customer AR both **`BALANCED` (`0.00`)**. |

---

## 4. Test Execution & AR/GL Reconciliation Results

1. **AR Controls & Reconciliation Pre-Check:**
   - `./.venv/bin/pytest tests/traditional/test_traditional_financial_reconciliation.py tests/traditional/test_phase_2f2c4_6_ar_controls.py -q` → **45 passed in 14.36s**
2. **New AR Remediation Suite (`tests/traditional/test_traditional_ar_remediation_mvp.py -v`):** → **6 passed in 1.94s**
   - `test_immediate_cash_and_bank_sales_named_and_unnamed_reconcile_cleanly`: **PASSED**
   - `test_disposable_production_clone_with_immediate_cash_and_bank_reconciles`: **PASSED**
   - `test_credit_sale_partial_multiple_and_full_payments_with_gl_parity`: **PASSED**
   - `test_immediate_bank_return_credit_note_application_and_cash_refund`: **PASSED**
   - `test_duplicate_prevention_isolation_and_atomic_rollback`: **PASSED**
   - `test_production_databases_remain_untouched`: **PASSED**
3. **Full Regression Suite (`task-41979`, 33 test files across Remediation, Sales MVP, Purchase MVP, Quotations MVP, Performance MVP, Migrations `001`–`018`, Supplier Payments, Phase `2F.2C1..5`, Collections B1–R3, AR Controls/Ageing/Credit, Accounting, Inventory, Reconciliation & Fast Billing Isolation):**
   - **594 passed in 158.82s (0:02:38)**, **0 failed**.

---

## 5. Remaining Risks

1. **Unapplied Return Credit Timing Difference in `reconcile_customer_ar()`:** `reconcile_ar_ageing_with_gl()` subtracts unapplied sales return credits, whereas `TraditionalFinancialReconciliationService.reconcile_customer_ar()` (`services/traditional_financial_reconciliation_service.py:187-205`) checks `invoices - advances` vs GL (so an intermediate state *between* posting a return on a paid invoice and applying/refunding that return is tracked as balanced by `reconcile_ar_ageing_with_gl()`, and balances in both tools once applied or refunded). Left out of scope to avoid altering unrelated reconciliation formulas.
2. **Production DB Upgrade Pending Operator Cutover:** `data/traditional_billing.db` remains safely untouched at Alembic revision `009_merge_config_and_payments` until an authorized production deployment window upgrades it to `018_add_quotations` and executes `scripts/backfill_sales_invoice_items.py`.
