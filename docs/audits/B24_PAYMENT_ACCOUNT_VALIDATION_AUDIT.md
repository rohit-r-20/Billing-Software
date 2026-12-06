# B2.4 Final Payment Account Classification Audit (`TraditionalPaymentService._validate_customer_account()`)

**Audit Date:** 2026-12-03  
**Audit Mode:** Strictly Read-Only (zero source edits, zero test edits, zero migrations, zero commits, zero DB writes; all verification performed on disposable `tempfile` SQLite copies and via `file:...?mode=ro&immutable=1`)  
**Target Audited:** `TraditionalPaymentService._validate_customer_account()` ([services/traditional_payment_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L252-L274))  

---

## Audit Decision

**VERDICT: `Inconsistent and requires a narrowly scoped fix.`**

- `TraditionalPaymentService._validate_customer_account()` (`L268-L272`) enforces strict case-sensitive equality `acc_type not in ("Debtor", "Both")`, whereas Sales (`save_sale_invoice()`), Quotations (`TraditionalQuotationService`), Account Creation (`create_account(..., group_code="GRP_SUNDRY_DEBTORS")`), Customer Credit (`_is_debtor_account()`), and all three AR reporting/reconciliation engines (`get_receivables_report()`, `reconcile_customer_ar()`, `reconcile_ar_ageing_with_gl()`) recognize the canonical set `DEBTOR_ACCOUNT_TYPES = ("DEBTOR", "BOTH", "SUNDRY DEBTORS", "CUSTOMER")`.
- Consequently, customers created with legitimate aliases (`DEBTOR`, `Sundry Debtors`, or `Customer`) can be billed on `CREDIT` and appear in AR Receivables / Ageing reports, yet are **blocked from settling their invoices via `create_customer_receipt()` or viewing `get_customer_outstanding()`**.

---

## 1. Codebase & Workflow Inspection Findings

### 1.1 `Account` Model & Normalization Workflows
- **`Account` ([db/traditional_models.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_models.py#L200)):** Stores `account_type = Column(String(30), nullable=False)`.
- **`TraditionalCustomerService.resolve_account_type_and_prefix()` ([L45-L92](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_customer_service.py#L45-L92)):** Normalizes service-saved customers to `"Debtor"` or `"Both"`.
- **`TraditionalAccountingService.create_account()` ([L455](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L455)):** Sets `account_type = account_type or grp.name`; when creating a ledger under `GRP_SUNDRY_DEBTORS` without overriding `account_type`, it persists `account_type = "Sundry Debtors"`.
- **Canonical Debtor Classification Helpers ([services/traditional_accounting_service.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L62-L72)):** Defines `DEBTOR_ACCOUNT_TYPES = ("DEBTOR", "BOTH", "SUNDRY DEBTORS", "CUSTOMER")` and `is_debtor_account_type()` / `debtor_account_filter()` (exact trimmed uppercase match — never substring matching), already adopted uniformly by:
  - `get_receivables_report()` ([L2873](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_accounting_service.py#L2873))
  - `reconcile_customer_ar()` ([L142](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_financial_reconciliation_service.py#L142))
  - `reconcile_ar_ageing_with_gl()` ([L745](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_ar_ageing_service.py#L745))
  - `TraditionalProductService.save_sale_invoice()` ([L1291](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_product_service.py#L1291)) & `TraditionalQuotationService` ([L48, L385](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_quotation_service.py#L385)).

### 1.2 `CustomerReceipt` Creation & Allocation Workflows
- `TraditionalPaymentService._validate_customer_account()` ([L252-L274](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L252-L274)) is called by:
  1. `get_customer_outstanding()` ([L651](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L651))
  2. `create_customer_receipt()` ([L805](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L805))
- `allocate_customer_receipt()` ([L1125-L1195](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L1125-L1195)) allocates existing posted receipts onto invoices matching `inv.account_id == receipt.customer_account_id`, so the customer gate resides at receipt creation (`create_customer_receipt()`).
- **Are `DEBTOR`, `Sundry Debtors`, and `Customer` legitimate customer receipt types?** **Yes.** They map to Sundry Debtors AR control ledgers (`Asset`), are permitted on `CREDIT` sales (`save_sale_invoice`), appear in AR reports and GL reconciliations, and already exist in Phase `2F.2C-3` (`account_type="Sundry Debtors"`) and `2F.2C-5` (`account_type="DEBTOR"`) integration workflows.

### 1.3 Existing Test Expectations
- `tests/traditional/test_phase_2f2c4_receipt_accounting_integration.py` ([L415-L470](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_2f2c4_receipt_accounting_integration.py#L415-L470)) explicitly asserts:
  - Inactive customer -> `pytest.raises(InvalidCustomerAccountError, match="is inactive")` (`L423`)
  - Creditor as customer -> `pytest.raises(InvalidCustomerAccountError, match="Only 'Debtor' or 'Both' accounts can receive customer receipts")` (`L442`)
  - Cross-company ID -> `pytest.raises(InvalidCustomerAccountError, match="not found for company")` (`L461`)
- Any future fix must preserve the `"Only 'Debtor' or 'Both' accounts can receive customer receipts"` regex substring in `InvalidCustomerAccountError` so `L442` remains valid without modifying existing assertions.

---

## 2. Independent Disposable-DB Verification Results

Executed an isolated migrated `018_add_quotations` verification script testing `save_sale_invoice(payment_method="CREDIT")`, `get_customer_outstanding()`, `create_customer_receipt()` (with `ReceiptAllocation`), GL closing balances, and receipt/allocation/journal row counts across all 11 cases:

| Account Case | Canonical `is_debtor_account_type()` | `CREDIT` Sale Allowed? | `get_customer_outstanding()` | `create_customer_receipt()` | Atomicity / Post-State | Audit Observation |
|---|---|---|---|---|---|---|
| `Debtor` | `True` | Allowed | Allowed | **COMMITTED** | Settled cleanly (`0.00`) | Consistent |
| `Both` | `True` | Allowed | Allowed | **COMMITTED** | Settled cleanly (`0.00`) | Consistent |
| `DEBTOR` | `True` | Allowed | **Rejected** | **REJECTED** (`InvalidCustomerAccountError`) | Unchanged (`0` partial rows) | **Inconsistent (`FAIL` gap)** — credit invoice becomes uncollectible |
| `Sundry Debtors` | `True` | Allowed | **Rejected** | **REJECTED** (`InvalidCustomerAccountError`) | Unchanged (`0` partial rows) | **Inconsistent (`FAIL` gap)** — default `GRP_SUNDRY_DEBTORS` type blocked |
| `Customer` | `True` | Allowed | **Rejected** | **REJECTED** (`InvalidCustomerAccountError`) | Unchanged (`0` partial rows) | **Inconsistent (`FAIL` gap)** — valid Sales alias blocked from receipt |
| `Cash` | `False` | Rejected | Rejected | Rejected (`InvalidCustomerAccountError`) | Unchanged (`0` partial rows) | Correct |
| `Bank` | `False` | Rejected | Rejected | Rejected (`InvalidCustomerAccountError`) | Unchanged (`0` partial rows) | Correct |
| `Creditor` | `False` | Rejected | Rejected | Rejected (`InvalidCustomerAccountError`) | Unchanged (`0` partial rows) | Correct |
| `InvalidType` (`UnexpectedType`) | `False` | Rejected | Rejected | Rejected (`InvalidCustomerAccountError`) | Unchanged (`0` partial rows) | Correct |
| `InactiveDebtor` | `True` (`is_active=False`) | Rejected | Rejected | Rejected (`InvalidCustomerAccountError`: inactive) | Unchanged (`0` partial rows) | Correct |
| `ForeignDebtor` | `True` (Co 2) | — | Rejected | Rejected (`InvalidCustomerAccountError`: not found) | Unchanged (`0` partial rows) | Correct |

*(Note: All rejections rolled back cleanly with identical `CustomerReceipt`, `ReceiptAllocation`, `JournalEntry` counts and unchanged GL balances.)*

---

## 3. Recommended Narrowly Scoped Fix (For Subsequent Implementation Gate Only)

1. Import `is_debtor_account_type` from `services.traditional_accounting_service` in `services/traditional_payment_service.py`.
2. In `_validate_customer_account()` ([L268-L272](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L268-L272)), replace:
   ```python
   if acc_type not in ("Debtor", "Both"):
   ```
   with:
   ```python
   if not is_debtor_account_type(acc.account_type):
   ```
   while preserving the exception type (`InvalidCustomerAccountError`) and message prefix `"Only 'Debtor' or 'Both' accounts can receive customer receipts"` (so `test_creditor_account_as_customer_rejection` continues to match verbatim without changing existing tests).
3. *(Optional parity note)* Also inspect `_validate_supplier_account()` ([L1484-L1488](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_payment_service.py#L1484-L1488)) separately if supplier aliases (`"CREDITOR"`, `"Sundry Creditors"`, `"Supplier"`) exist.

---

## 4. Production Database Safety (`mode=ro&immutable=1`)
- `data/anti_matrix_billing.db`: SHA-256 `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd`, `PRAGMA integrity_check = [('ok',)]`.
- `data/traditional_billing.db` & `backups/pristine_traditional_billing.db`: SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3`, `PRAGMA integrity_check = [('ok',)]`.
