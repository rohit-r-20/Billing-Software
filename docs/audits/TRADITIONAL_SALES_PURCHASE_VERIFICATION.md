# Traditional Sales Billing & Purchase Entry Verification Report

## Scope
Phase 2 completion & closure audit for **Traditional Billing** (`TraditionalDatabaseManager` / SQLAlchemy / `Decimal`), preserving Traditional/Fast isolation, protected databases, and Alembic head `018_add_quotations` (zero schema migrations).

---

## 1. Remediations Implemented

### A. Canonical Creditor Parity (`DEF-09`)
- `services/traditional_accounting_service.py`: Added `CREDITOR_ACCOUNT_TYPES = ("CREDITOR", "BOTH", "SUNDRY CREDITORS", "SUPPLIER")`, `is_creditor_account_type()`, `creditor_account_filter()`, and updated `get_payables_report()`.
- `services/traditional_product_service.py`: Updated `save_purchase_voucher()` to validate suppliers with `is_creditor_account_type(supplier.account_type)`.
- `services/traditional_payment_service.py`: Updated `_validate_supplier_account()` to use `is_creditor_account_type(acc_type)`.
- `services/traditional_financial_reconciliation_service.py`: Updated `reconcile_supplier_ap()` to use `creditor_account_filter()`.
- `services/traditional_customer_service.py`: Updated `list_customers()` to use `debtor_account_filter()` and `creditor_account_filter()`.

### B. Sales & Return GST Parity, Outstanding Delegation & Purchase List Limit (`DEF-15`, `DEF-16`, `DEF-23`)
- `services/traditional_product_service.py`:
  - Updated `calculate_invoice_totals()`, `save_sale_invoice()` (`sgst = line_tax - cgst` + final-line delta sync so `SUM(SaleInvoiceItem) == Header`), and `create_sales_return()` (`line_sgst = line_tax - line_cgst`).
  - Updated `get_sale_invoice()` to delegate to `self.payment_service.get_customer_invoice_outstanding()`.
  - Fixed `list_purchase_vouchers()` so `.limit(limit).offset(offset)` always applies even when `status` is specified.
- `services/traditional_financial_reconciliation_service.py`: Updated `audit_sales_invoices_payment_status()` to delegate non-immediate/non-cancelled invoices to `self.payment_service.get_customer_invoice_outstanding()`.

### C. Traditional/Fast Isolation, UI Payment Methods & Print Service (`DEF-08`, `DEF-18`, `DEF-20`)
- `index.html`: Added explicit `BANK`, `UPI`, `CARD`, `NEFT`, `RTGS`, `CHEQUE` options to `#vch-payment-method`.
- `services/voucher_print_service.py`:
  - `get_voucher_record()` uses `self._db_manager.read_session_scope()`.
  - `_get_sales_invoice_record()` computes `amount_paid` / `balance_due` via `TraditionalPaymentService(self._db_manager).get_customer_invoice_outstanding()`.
  - `_get_sales_return_record()`, `_get_purchase_invoice_record()`, and `_get_purchase_return_record()` route `billing_mode="traditional"` to `TraditionalProductService(db_manager=self._db_manager)` (no Fast Billing fallback).
- `desktop/web_bridge.py`: Added RBAC & company-isolated slots for Traditional Sales Returns (`traditional_getSaleInvoiceForReturn`, `traditional_createSalesReturn`, `traditional_getSalesReturn`, `traditional_listSalesReturns`) and Traditional Purchase Returns (`traditional_getPurchaseVoucherForReturn`, `traditional_createPurchaseReturn`, `traditional_getPurchaseReturn`, `traditional_listPurchaseReturns`, `traditional_getPurchaseReturnPrintHtml`).
- `app.js`: Routed Sales Return and Purchase Return workspaces cleanly to Traditional IPC when `activeBillingMode === "traditional"`; kept `openModifySaleInvoice()`, `openModifyPurchaseWorkspace()`, and `openModifyPurchaseVoucher()` fail-closed in Traditional mode.

### D. Complete Traditional Purchase Return (Debit Note) Lifecycle
- `services/traditional_accounting_service.py`: Added `record_purchase_return_journal()` (DR `supplier_account_id`, CR `PURCHASE`, CR `INPUT_CGST`/`INPUT_SGST`/`INPUT_IGST`, CR/DR `ROUND_OFF`, idempotent via `PURCHASE_RETURN_JOURNAL:{return_id}`).
- `services/traditional_inventory_service.py`: Added optional `session: Optional[Session] = None` to `record_purchase_return()` so stock deduction (`StockMovement` `PURCHASE_RETURN`, `-qty_scaled`) runs inside the caller's atomic transaction.
- `services/traditional_product_service.py`: Added `get_purchase_voucher_for_return()`, `create_purchase_return()` (canonical creditor check, open period, available return qty check, `sgst = total_tax - cgst`, `VoucherSequence` `PR-`, `idempotency_key` replay, `AuditLog`), `get_purchase_return()`, and `list_purchase_returns()`.
- `services/traditional_payment_service.py`: Updated `get_supplier_bills_for_payment()` to subtract `POSTED` `PurchaseReturn` amounts linked to `original_voucher_id`.
- `services/traditional_financial_reconciliation_service.py`: Updated `reconcile_supplier_ap()` to subtract `POSTED` `PURCHASE_RETURN` GL debits from `bills_outstanding`, keeping `GL AP == Subledger Net AP` (`BALANCED`).

---

## 2. Cancellation & Reversal Specification (Fail-Closed / Owner Decisions Required)

1. **`cancel_sale_invoice()` (`services/traditional_product_service.py:2829`):**
   - **Verified Preconditions:** Requires `UNPAID`/`PENDING` status, zero committed `SaleReturn`s, zero `ReceiptAllocation`s, zero `POSTED` `CreditNoteAllocation`s, and open accounting period.
   - **Verified DB Mutations:** Sets `SaleInvoice.status = "CANCELLED"` and writes `AuditLog(SALES_INVOICE_CANCELLED)`.
   - **Gaps (Why Fail-Closed in UI/IPC):** Does **NOT** restore inventory (`StockBalance` / `StockMovement` `SALE_OUT` remains deducted) and does **NOT** reverse `inv.journal_id` in GL (leaving AR debits & Sales/GST credits posted while subledger excludes `CANCELLED` invoices, causing AR reconciliation mismatch).
   - **Owner Decision Required:** Specify whether `cancel_sale_invoice()` must atomically post `StockMovement` reversal + `reverse_journal_entry(inv.journal_id)`, or remain disallowed on posted invoices in favor of Sales Return (Credit Note).

2. **`cancel_sales_return()` (`services/traditional_product_service.py:2956`):**
   - **Verified Preconditions:** Requires zero `POSTED` `CreditNoteAllocation`s, zero `POSTED` `CustomerRefund`s, not already `CANCELLED`, and open accounting period.
   - **Verified DB Mutations:** Calls `accounting_service.reverse_journal_entry(sr.journal_id)`, sets `SaleReturn.status = "CANCELLED"`, calls `payment_service.synchronize_invoice_payment_status()`, and writes `AuditLog(SALES_RETURN_CANCELLED)`.
   - **Gap (Why Fail-Closed in UI/IPC):** Does **NOT** deduct back the inventory restored by `create_sales_return()` (`STOCK_RET`), leaving phantom stock on hand while reversing the customer credit.
   - **Owner Decision Required:** Specify whether `cancel_sales_return()` must atomically re-deduct `SaleReturnItem` quantities from `StockBalance` (rejecting if current stock is insufficient), or remain disallowed once posted.

3. **Traditional Purchase Modify (`openModifyPurchaseWorkspace` / `openModifyPurchaseVoucher` in `app.js`):**
   - Remains intentionally fail-closed in Traditional mode because in-place editing of posted purchase quantities/rates invalidates Weighted Average Cost (`Item.cogs_amount`), historical `PurchasePriceHistory`, and downstream `SaleInvoice` COGS. Use Purchase Return (Debit Note) or a new Purchase Voucher.

---

## 3. Verification Results (Post-Final-Edit)

- **Syntax & Compilation:**
  - `node --check app.js`: passed.
  - `.venv/bin/python -m py_compile` on all 7 modified Python services/bridge files: passed.
- **Dedicated Phase 2 E2E Suite (`tests/traditional/test_phase_2_sales_and_purchase.py`):**
  - **21 passed, 0 failed** in `6.60s` on isolated `tmp_path` SQLite DBs.
  - Verified persisted DB rows (`SaleInvoice`, `SaleInvoiceItem`, `SaleReturn`, `PurchaseVoucher`, `PurchaseReturn`, `PurchaseReturnItem`, `StockMovement`, `StockBalance`, `JournalEntry`, `JournalEntryLine`) and independent reconciliations (`reconcile_customer_ar() == BALANCED` with `0.00` diff; `reconcile_supplier_ap() == BALANCED` with `0.00` diff; `audit_sales_invoices_payment_status() == CLEAN`).
- **16-Suite Regression Run (`pytest`):**
  - **263 passed, 7 failed** in `82.86s`. Zero functional failures.
- **Protected Databases (Read-Only Check):**
  - `data/traditional_billing.db`: `sha256=8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae`, `integrity_check=ok`, `fk_violations=0`.
  - `backups/forensic_traditional_billing_20261204_090017.db`: `sha256=8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae`, `integrity_check=ok`, `fk_violations=0`.
  - `backups/pristine_traditional_billing.db`: `sha256=bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3`, `integrity_check=ok`, `fk_violations=0`.
  - `data/anti_matrix_billing.db`: `sha256=bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd`, `integrity_check=ok`, `fk_violations=0`.

---

## 4. Investigation of the 7 Hash-Lock Baseline Failures

All 7 failures in the 16-suite regression are **identical historical baseline hash assertions** on `data/traditional_billing.db`:
- **Expected in legacy tests:** `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (Alembic revision `009_merge_config_and_payments`, preserved in `backups/pristine_traditional_billing.db`).
- **Actual on disk:** `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` (Alembic revision `018_add_quotations`, resulting from the `2026-12-04 09:00:17` incident documented in `PHASE_1_FORMAL_CLOSURE.md`, preserved byte-for-byte in `backups/forensic_traditional_billing_20261204_090017.db`).

Exact failing assertions (preserved unmodified per audit policy):
1. `tests/traditional/test_traditional_sales_mvp.py:626` (`test_web_bridge_traditional_sales_ipc_print_and_prod_isolation`): `assert _sha256(TRAD_PROD_DB) == trad_before == TRAD_PROD_HASH`
2. `tests/traditional/test_traditional_purchase_mvp.py:995` (`test_web_bridge_traditional_purchase_ipc_and_prod_isolation`): `assert _sha256(TRAD_PROD_DB) == trad_before == TRAD_PROD_HASH`
3. `tests/traditional/test_b24_account_classification_consistency.py:345` (`test_classification_remediation_production_dbs_untouched`): `assert _sha256(Path("data/traditional_billing.db")) == "bd75b7ef..."`
4. `tests/traditional/test_b24_payment_account_validation.py:568` (`test_production_databases_unchanged_readonly`): `assert _sha256(db_path) == exp_hash`
5. `tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py:1298` (`test_production_database_hashes_and_alembic_revision_unchanged`): `assert tb_hash == TRADITIONAL_DB_HASH`
6. `tests/traditional/test_phase_2f2c5_sales_returns_b2_3_inventory.py:1301` (`test_production_database_hashes_and_alembic_revision_unchanged`): `assert trad_hash == TRADITIONAL_DB_HASH`
7. `tests/traditional/test_phase_2f2c5_sales_returns_b2_4_credit_settlement.py:1356` (`test_production_database_hashes_and_alembic_version`): `assert h_trad == TRADITIONAL_DB_HASH`
