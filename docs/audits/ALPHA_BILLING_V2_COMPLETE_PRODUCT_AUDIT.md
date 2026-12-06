# ALPHA BILLING V2 — COMPLETE PRODUCT AUDIT & COMPLETION REGISTER

**Initiative:** Alpha Billing V2 Full Product Ownership & Completion  
**Report Date:** 2026-11-25  
**Git Baseline HEAD:** `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`  
**Phase 2E.2 Status:** Financial Rounding Standardization **Completed** (`857 passed, 15 skipped, 0 failed`; `5/5` standalone scripts passed)  
**Detailed Registers:**
- Sales: `ALPHA_BILLING_V2_SALES_COMPLETION_REGISTER.md`
- Purchase: `ALPHA_BILLING_V2_PURCHASE_COMPLETION_REGISTER.md`
- Configuration: `ALPHA_BILLING_V2_CONFIGURATION_COMPLETION_REGISTER.md`
- Financial Rounding: `PHASE_2E_2_FINANCIAL_ROUNDING_IMPLEMENTATION_REPORT.md`

---

## 1. Current Implementation & Product Readiness Verdict

Alpha Billing V2 implements a rich dual-engine desktop ERP (PyQt5 + QWebEngineView + `BackendBridge` over Python services and SQLite/PostgreSQL):
- **Fast Billing / POS Mode (`anti_matrix_billing.db`):** Operational POS checkout, barcode generation/scanning, category/daily discounts, cumulative return enforcement, landed-cost purchases, and financial rounding standardization are largely functional.
- **Traditional Billing Mode (`traditional_billing.db`):** Core double-entry GL (`TraditionalAccountingService`), Customer Receipts & Supplier Payments (`TraditionalPaymentService`), FY closing/opening, Company setup/recovery, Auth, and Paper/Layout PDF/Thermal config engines are well-tested in backend isolation—**however, multiple critical UI controllers and runtime bridges are disconnected, stubbed, or split-brained across the two databases.**

**Commercial Production Verdict:** **NOT YET COMMERCIAL-READY.** While automated regression stability (`857 passed, 15 skipped, 0 failed` + `5/5` standalone validators + pristine production DBs) is green, live end-to-end commercial use across Traditional Sales, Purchase-to-Pay reconciliation, Reports, Backup/Restore, and UI Configuration requires closing the **P0 architectural and UI-IPC defects** consolidated below.

---

## 2. Core Source Files, Backend Services & Database Dependencies

- **Desktop & IPC Shell:** `app.py`, `desktop/main_window.py`, `desktop/web_bridge.py` (`BackendBridge` registered as `window.backend`), `desktop/qwebchannel.js`, `core/configuration.py`, `core/security.py`.
- **Frontend SPA:** `index.html`, `app.js`, `styles.css`, `js/navigation.js`, `js/business_context.js`, `js/header.js`, `js/dashboard.js`, `js/global_search.js`.
- **Fast Billing Backend (`db/database.py`, `db/models.py`, `db/migrations/001`–`008`):** `services/billing_service.py`, `services/tax_service.py`, `services/purchase_service.py`, `services/supplier_service.py`, `services/account_service.py`, `services/inventory_service.py`, `services/catalogue_service.py`, `services/barcode_service.py`, `services/accounting_service.py`, `services/reporting_service.py`, `services/backup_service.py`.
- **Traditional Billing Backend (`db/traditional_database.py`, `db/traditional_models.py`, `traditional_migrations/versions/001`–`009`):** `services/traditional_product_service.py`, `services/traditional_customer_service.py`, `services/traditional_accounting_service.py`, `services/traditional_payment_service.py`, `services/traditional_financial_reconciliation_service.py`, `services/traditional_inventory_service.py`, `services/traditional_company_service.py`, `services/traditional_auth_service.py`, `services/traditional_user_service.py`, `services/traditional_dashboard_service.py`.
- **Shared Config & Print Services:** `services/gst_tax_config_service.py`, `services/voucher_numbering_service.py`, `services/paper_config_service.py`, `services/bill_layout_config_service.py`, `services/inventory_config_service.py`, `services/voucher_print_service.py`, `services/printing_service.py`.

---

## 3. Consolidated Domain Readiness & Existing Test Coverage

- **Verified Test Suites Passing After Phase 2E.2:**
  - Full Pytest Suite: **`857 passed, 15 skipped, 0 failed, 0 errors`** in `155.01s` (`pytest.ini` excludes the 5 standalone procedural scripts).
  - Phase 2E.2 Financial Rounding Suite (`tests/test_p2e2_financial_rounding_standardization.py`): **`8 passed in 0.45s`**.
  - Standalone Procedural Scripts (`test_p29_gui_smoke.py`, `test_p29a_stock_ledger_ui.py`, `test_p210_isolation_audit.py`, `test_p215_desktop_startup_validation.py`, `test_p216_local_billing_workflow_validation.py`): **`5/5 PASSED`** (`exit code 0`).
  - Database Baseline Integrity: `data/anti_matrix_billing.db` (`bdd99c65...`) and `data/traditional_billing.db` (`bd75b7ef...`) remain bit-for-bit unmodified.

### Cross-Domain Status Rollup (41 Audited Functional Areas)
- **Sales (16 areas):** `0 COMPLETE` | `13 PARTIALLY COMPLETE` | `2 BROKEN` *(Traditional Billing, Sales Reports)* | `1 MISSING` *(Quotations & Orders)*
- **Purchase (13 areas):** `0 COMPLETE` | `13 PARTIALLY COMPLETE` | `0 BROKEN` | `0 MISSING` *(several P0 sub-workflows broken/stubbed within partial areas)*
- **Configuration (12 areas):** `0 COMPLETE` | `8 PARTIALLY COMPLETE` | `3 BROKEN` *(GST Config, Voucher Numbering, Backup & Restore)* | `1 MISSING` *(User & Role Config UI)*

---

## 4. Critical Cross-Cutting Defects & Missing Functionality (Unified P0 Register)

### Group I — Split-Brain Dual-Database & Accounting Disconnection (P0)
1. **Traditional Sales Save Lacks Stock & GL Atomicity:** `TraditionalProductService.save_sale_invoice` (`services/traditional_product_service.py:1099-1129`) does not deduct stock (`StockBalance`/`StockMovement`), does not post `TraditionalAccountingService.record_sales_journal`, hardcodes `status="PAID"`, and rejects user price edits via `strict_price=True`.
2. **Traditional Purchase Migrations & Integration Missing:** `traditional_migrations/versions/` lacks migrations for purchase/return/godown/batch tables; `PurchaseService` runs Fast-shaped SQL into Traditional tables and swallows exceptions instead of calling `TraditionalAccountingService.record_purchase_journal` and `TraditionalInventoryService.record_stock_inward`.
3. **Disconnected Supplier Masters & AP Balances:** `SupplierService` writes `suppliers`, whereas `TraditionalPaymentService` writes Traditional `accounts` (`Creditor`/`Both`). `TraditionalPaymentService.get_supplier_bills_for_payment` is stubbed (`"Friend 2 pending"`), `#view-supplier-payment` hardcodes `allocations: []`, and Purchase bills never reconcile with `view-supplier-outstanding` or Supplier Payments.
4. **Mode Leakage in UI (`app.js`):** Traditional Sales Voucher, Product Search, Sales Register, Invoice Modify, Reports (`ReportingService`, `AccountingService`), Inventory (`InventoryService`), OCR, and Mobile Scanner call Fast-DB-only endpoints; POS customer dropdown in Traditional mode injects Traditional customer IDs into Fast `createSaleInvoice`.

### Group II — Broken UI IPC & Data Mapping Bugs (P0)
5. **Broken Configuration IPC (`app.js`):** `BillLayoutConfigModule` checks non-existent `window.backendBridge`; `VoucherNumberingConfigModule`, `GstTaxConfigModule`, and `InventoryConfigModule` call QWebChannel slots synchronously without callbacks (`undefined`), falling back to hardcoded defaults and `"saved locally"`. Only `PaperConfigModule` calls `window.backend` with callbacks properly.
6. **Company Edits Never Persist to DB:** `modal-edit-company` and `modal-configuration` write to `localStorage`; `traditional_updateCompany` is uncalled and Fast `updateCompany` is absent.
7. **Broken Purchase Modify / Register / Ledger Field Mappings (`app.js`):**
   - `openModifyPurchaseVoucher`: reads `cost_rate`, `discount_pct`, `voucher_date`, `payment_mode` instead of `purchase_rate`, `discount_percent`, `vch_date`, `payment_type` -> silently resets rates, discounts, dates, and payment types on edit!
   - `renderPurchaseRegister`: reads `paid_amount` / `voucher_date` instead of `amount_paid` / `vch_date` -> all bills show `UNPAID`.
   - `openSupplierLedgerModal`: reads `current_balance` / `transactions` instead of `closing_balance` / `entries` -> always shows ₹0.00 / empty.
   - `renderRatePrecedenceBanner` & `openItemPurchasePriceHistoryModal`: read mismatched keys (`source`, `last_purchase_date`, `voucher_no`, `discount_pct`).
8. **Broken Reports Execution (`app.js` & `ReportingService`):** `view-reports` passes empty `""` as `customer_id`/`supplier_id` to `traditional_getCustomerOutstanding` / `traditional_getSupplierOutstanding`; client-side date filter compares `YYYY-MM-DD` against `DD-MM-YYYY`; Purchase/ITC/Traditional Sales reports are missing from `ReportingService`.

### Group III — Security, Backup, Integrity & Validation Defects (P0)
9. **Backup & Restore Data Loss & Security Hazard:** `BackupService` backs up/restores **only** Fast DB (`anti_matrix_billing.db`), completely ignoring `traditional_billing.db` and `data/fast_*.json`; any `Cashier` can execute restore; `btn-nav-backup` uses `.active` instead of opening modal.
10. **Bridge Authorization & Multi-Tenant Gaps:**
    - Paper/BillLayout/Printer bridge slots (`desktop/web_bridge.py:1875-2124`) lack auth/role checks and fall back to `Company.first()` unauthenticated.
    - `BillingService.get_voucher_details` (`576-583`) has a fallback query missing `company_id` filter.
    - UI `RouteGuard` (`app.js:840-848`) checks login state only (zero role checks); `sub-admin-users` is a placeholder & `menuChangePassword` mutates RAM only.
11. **Purchase Modify & Return Integrity Gaps:**
    - `modify_purchase_voucher` wipes `amount_paid`, ignores linked `purchase_returns` (allowing qty reductions below returned qty), hard-deletes movements/journals instead of reversing, skips duplicate invoice check, and changes credit account name format (`"Supplier - name"` vs `"name"`).
    - `_allocate_purchase_voucher_number` ignores configured `voucher_numbering_service` custom format (`PUR-xxxxxx` hardcoded).
    - Duplicate Purchase Return journal bug was **resolved in Phase 2E.2**; remaining return gaps include Traditional `sales_returns`/`purchase_returns` schema absence and negative-stock checks on purchase returns.

---

## 5. Business Decisions Required Before Implementation

1. **Dual-Mode Product Strategy (`Fast Billing` vs `Traditional Billing`):** Confirm whether every ERP module (Purchases, Sales Invoices, Sales/Purchase Returns, Supplier Payments, Customer Receipts, Reports) must work seamlessly inside Traditional Billing DB OR whether specific modules are Fast-only / unified under clear login boundaries.
2. **Traditional Pricing & Tax Precedence:** Confirm whether cashiers may edit item prices on Traditional bills, whether multi-slab per-item tax overrides header `sale_type`, and how `GstTaxConfigService` (`inclusive`/`exclusive`, `nearest_rupee` vs exact paise) governs live bills.
3. **Cancellation, Modification & Credit/Debit Notes Policy:** Confirm rules for modifying/cancelling posted invoices that already have receipts, payments, or partial returns, and confirm scope of standalone financial Credit/Debit Notes (without items) & Quotations/Orders.
4. **RBAC & Hardware Printing Policy:** Approve unified role matrix (`Administrator`, `Store Manager`, `Manager`, `Accountant`, `Cashier`), multi-branch vs strict `BR01` single-branch enforcement, ZIP multi-DB backup bundle format, and physical raw ESC/POS/`QPrinter` spooling vs PDF export.

---

## 6. Recommended Product Completion Roadmap & Acceptance Criteria

### Execution Order Recommended
1. **Milestone 2F.1 — IPC, Field-Mapping & Security Hardening (Zero Schema Change):**
   - Fix QWebChannel `window.backend` async callbacks across `BillLayoutConfigModule`, `VoucherNumberingConfigModule`, `GstTaxConfigModule`, `InventoryConfigModule`, `config.DATA_DIR` relative paths.
   - Fix all `app.js` JSON key mismatches (`openModifyPurchaseVoucher`, `renderPurchaseRegister`, `openSupplierLedgerModal`, `renderRatePrecedenceBanner`, `openItemPurchasePriceHistoryModal`, `view-reports` outstanding calls & SQL date filtering, `sub-add-ocr` modal ID).
   - Remove `get_voucher_details` cross-company fallback, add auth/role checks to Paper/BillLayout/Backup/CompanyConfig bridge slots, add UI role `RouteGuard`, and extend `BackupService` to snapshot/restore BOTH DBs + JSON configs.
2. **Milestone 2F.2 — Purchase-to-Pay & Sales-to-GL Unification:**
   - Decide & execute Traditional DB migrations (`purchase_vouchers`, `purchase_returns`, `sales_returns`, `suppliers`/`accounts` unification, `companies` contact columns) with explicit migration approval.
   - Wire `TraditionalProductService.save_sale_invoice` -> stock + GL + PAID/UNPAID AR sync; wire `PurchaseService` -> `TraditionalAccountingService` + `TraditionalInventoryService` + configured `_allocate_purchase_voucher_number`; wire `TraditionalPaymentService.get_supplier_bills_for_payment` -> `purchase_vouchers`.
   - Fix `modify_purchase_voucher` (`amount_paid`, return floors, reversal journals, duplicate bill check) and wire `GstTaxConfigService` tax-inclusive/rounding/GSTIN rules across Sales & Purchase.
3. **Milestone 2F.3 — Missing Core Modules & Commercial Polish:**
   - Implement User & Role Management UI + real password change (`sub-admin-users`, `menuChangePassword`), Invoice Cancellation (`is_cancelled=1`), POS Split Payment tender modal, Purchase & GST ITC / GSTR-1 / Ageing reports, and Customer/Supplier Statement UIs.

### Product Release Acceptance Criteria (Commercial Gate)
- Zero broken buttons, placeholder admin flows, or `localStorage`-only business mutations.
- Strict mode isolation: logging into Traditional or Fast mode reads/writes only its own DB, reports, receipts, payments, and backups.
- End-to-end Accounting Invariant: Trial Balance, AR Control == Sum Customer Outstandings, AP Control == Sum Supplier Payables, Stock Ledger closing == Stock Balances, and GSTR-1/ITC summaries reconcile to `0.00` discrepancy.
- Complete UI-driven regression suite (extending Qt WebEngine integration coverage across all repaired IPC and modify flows) passes 100% with zero production DB mutation.
