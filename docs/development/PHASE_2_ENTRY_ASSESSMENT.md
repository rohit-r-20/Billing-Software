# Alpha Billing V2 — Phase 2 Entry Assessment

**Assessment Date:** `2026-12-04`  
**Audit Mode:** Strictly Read-Only Discovery & Architecture Assessment (zero source, test, config, schema, migration, Git, or protected database modifications)  
**Current Phase Status:** `PHASE 1 CLOSED — ACCEPTED` ([PHASE_1_FORMAL_CLOSURE.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FORMAL_CLOSURE.md))  
**Target Recommendation Status:** `PHASE 2 ENTRY ASSESSMENT COMPLETE — AWAITING APPROVAL`

---

## 1. Executive Summary

Alpha Billing V2 is a PyQt5 + `QtWebEngineView` (`QWebChannel`) desktop ERP running **two physically isolated SQLite/PostgreSQL database stacks** behind one monolithic frontend SPA (`index.html`, `app.js`, `js/*.js`) and one `5,071`-line IPC bridge ([desktop/web_bridge.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py)):

1. **Traditional Billing (`data/traditional_billing.db`):** SQLAlchemy 2 ORM (`47` domain tables + `traditional_alembic_version`), `Numeric` monetary columns, fixed-point `QTY_SCALE = 1000` inventory, Alembic `001`–`018_add_quotations`, separate SQLite write (`WAL` + `BEGIN IMMEDIATE`) and read (`PRAGMA query_only=ON`) engines.
2. **Fast Billing POS (`data/anti_matrix_billing.db`):** Raw `sqlite3` / `REAL` (`Float`) execution in core services alongside `40` SQLAlchemy `Base` tables in [db/models.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/models.py) and `001`–`008` `.sql` scripts in [db/migrations/](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/migrations).

Phase 1 (`DEF-01`, `DEF-02`, `DEF-03` Findings 1–3, `DEF-04` on macOS, `DEF-05`, `DEF-12`) has been independently verified (`ACCEPTED` in [PHASE_1_FINAL_INDEPENDENT_REAUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FINAL_INDEPENDENT_REAUDIT.md)) and formally closed. However, **overall release status remains `NO-GO / HOLD`**: static and tool verification against current source confirms **27 remaining open defects (`DEF-06`–`DEF-11`, `DEF-13`–`DEF-33`)**, unresolved split-brain Traditional-to-Fast UI/report/print routing, asymmetric Creditor (`"Sundry Creditors"`) rejection on Purchase/AP, Sales/Quotation tax and expiry gaps, unguarded legacy Fast Billing RBAC slots, N+1 reporting bottlenecks, broken frozen packaging specs, and unverified Windows and 2 GB RAM environments.

**Recommended Next Milestone:** **Phase 2 — Core MVP Accounting Parity, Quotation Guard & Workflow Boundary Isolation** (`DEF-09`, `DEF-08`, `DEF-20`, `DEF-15`, `DEF-16`, `DEF-17`, `DEF-18`, `DEF-21`, plus safe `DEF-19` HTML escaping & `DEF-22` ORM fixes) so all core Traditional Purchase, Sales, Returns/Credits, Quotation, Print, and Reporting workflows execute strictly inside Traditional Billing with financial parity before Security/RBAC (Phase 3), N+1/memory optimization (Phase 5), and Windows/2 GB/Packaging gates (Phases 6–7).

---

## 2. Verified Current Baseline

### Git & Workspace State
- **Branch / HEAD:** `main` @ `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`
- **Working Tree:** Dirty/uncommitted as intentional development baseline (`67` modified `M`, `262` untracked `??` entries — reflecting accumulated V2 MVP work, Phase 1 remediation, closure governance docs, and `DEF-33` hygiene backlog).
- **Host Environment:** macOS `arm64`, `.venv/bin/python -> python3.11` (`Python 3.11.15`), secondary `.venv/bin/python3.14` (`3.14.3`), `pytest 9.2.0`, Node runtime cleanly validating syntax (`node --check` exit `0`) and all `8` JS test suites.

### Protected Database & Migration State (`mode=ro&immutable=1` Read-Only Verified)
- **`data/traditional_billing.db`:** `1,110,016` bytes, SHA-256 `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae`, `traditional_alembic_version = [('018_add_quotations',)]`, `48` tables (`sales_invoices=1`, `sales_invoice_items=0`), `integrity=ok`, `fk=0`. Startup `ensure_initialized()` fails closed because `invoices_requiring_backfill > 0`.
- **`backups/forensic_traditional_billing_20261204_090017.db`:** `1,110,016` bytes, exact byte-for-byte match (`8d4ee9f2...`), `018_add_quotations`, `integrity=ok`, `fk=0`.
- **`backups/pristine_traditional_billing.db`:** `602,112` bytes, SHA-256 `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3`, `traditional_alembic_version = [('009_merge_config_and_payments',)]`, `31` tables (`sales_invoices=1`, pre-Purchase/pre-Sales-Lines), `integrity=ok`, `fk=0`. Restoration of `data/traditional_billing.db` from this pristine snapshot remains **unauthorized and separate** (`DEF-06`).
- **`data/anti_matrix_billing.db`:** `5,066,752` bytes, SHA-256 `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd`, `40` tables, `alembic_version = []`, SQLite `schema_migrations` at version `7` (`007_party_masters_enhanced_fields.sql`; script `008_add_purchase_price_history_and_landed_cost.sql` exists in `db/migrations/`), `integrity=ok`, `fk=0`.

---

## 3. Current Architecture Summary

- **Desktop Host (`app.py`, `desktop/main_window.py`, `core/configuration.py`):** Launches PyQt5 `MainWindow` wrapping `QWebEngineView` with `--js-flags=--max-old-space-size=192`, `--disk-cache-size=10485760`, `--media-cache-size=1048576`. `AppConfig` resolves frozen `BASE_DIR` / OS `DATA_DIR` / `BACKUP_DIR`. `MainWindow` enforces maximized lock with Qt platform-guarded native hooks (`DEF-04` resolved on macOS; `win32` untested).
- **IPC Layer (`desktop/web_bridge.py`):** Exposes `111` Fast Billing / shared slots (`L465–2840`) and Traditional slots (`L2848–5071`). `BackendBridge.__init__()` triggers zero migrations and lazy-loads `12` Traditional domain services via `@property`, while still eagerly importing all `23+` Fast Billing / shared services at module top (`L32–57`). `_parse_decimal_json()` (`L60–62`) preserves `Decimal` on Traditional JSON inputs (`DEF-01` resolved).
- **Frontend SPA (`index.html`, `styles.css`, `app.js`, `js/*.js`):** Monolithic `8,280`-line `index.html` (`33` `.screen-view` sections, `45` `modal-*` overlays) + `23,588`-line `app.js` + `7` `js/*.js` files (`4,528` lines) + `styles.css` (`7,640` lines importing `5` files in `css/`). `showScreen()` and `activateBillingTab()` toggle `activeBillingMode` (`"traditional"` vs `"fast_billing"`).

---

## 4. Module-by-Module Implementation Inventory

### A. Traditional Billing System (`data/traditional_billing.db` / `db/traditional_models.py`)

| Module | UI Entry Points | Backend Service(s) | DB Tables (`traditional_models.py`) | IPC (`web_bridge.py`) | Dependencies | Existing Tests | Verified Gaps & Completeness |
|---|---|---|---|---|---|---|---|
| **Company & Branch** | `#view-companies`, `#modal-traditional-setup` | `TraditionalCompanyService` | `companies`, `branches`, `financial_year_closings`, `accounting_periods` | `traditional_getSetupState`, `traditional_initialSetup`, `traditional_listCompanies`, `traditional_getCompany`, `traditional_updateCompany` | Setup token (`traditional_setup_token.py`), `TraditionalAccountingService` | `test_traditional_company_service.py`, `test_phase_1_rejection_remediation.py`, `test_mode_aware_company_loading.js` | **Nearly Complete (Auth Gap):** Headless `traditional_initialSetup` (`L2889`) self-reads token; `traditional_setup_token.py:80` lacks Windows `icacls` (`DEF-14`, `DEF-30`). |
| **User Auth & RBAC** | `#view-login`, `#modal-traditional-recovery` | `TraditionalAuthService`, `TraditionalUserService`, `TraditionalRecoveryService` | `users`, `roles`, `audit_logs` | `traditional_authenticateUser`, `traditional_logout`, `traditional_getAuthenticatedSession`, `traditional_listUsers`..`resetUserPassword`, `traditional_listRoles`, recovery slots | `bcrypt`, `traditional_recovery_token.py` | `test_traditional_auth.py`, `test_traditional_recovery.py`, `test_traditional_recovery_frontend.js`, `test_traditional_setup_token.py` | **Partial (Security Gap):** `_require_traditional_session()` (`L294–317`) still synthesizes a Traditional session from Fast `_authenticated_session`; `traditional_auth_service.py:66` uses `==` on legacy PBKDF2 (`DEF-14`, `DEF-32`). |
| **Product & Barcode Master** | `#view-add-item-master`, `#view-items-list` | `TraditionalProductService` (`list_products`, `save_product`, `generate_barcode`, `lookup_product`) | `items`, `item_barcodes`, `barcode_reservations`, `stock_balances` | `traditional_listProducts`, `traditional_getProduct`, `traditional_saveProduct`, `traditional_setProductActive`, `traditional_generateBarcode`, `traditional_findProductByBarcode`, `traditional_findProduct` | `TraditionalInventoryService` | `test_traditional_product_service.py`, `test_traditional_continuous_product_entry.py`, `test_traditional_continuous_product_entry.js`, `test_traditional_wide_autocomplete_frontend.js` | **Complete (`DEF-01` fixed):** Barcode arrays, HSN, COGS, company scope (`valid_items_by_company` has no `branch_id`). UI truncates at `limit=500` (`DEF-24`). |
| **Customer & Supplier Masters** | `#view-add-account-master`, `#view-account-list`, `#view-supplier-master` | `TraditionalCustomerService`, `TraditionalAccountingService` | `accounts`, `account_groups`, `account_group_mappings` | `traditional_listAccounts`, `traditional_listCustomers`, `traditional_getCustomer`, `traditional_saveCustomer`, `traditional_setCustomerActive`, `traditional_listSuppliers`, `traditional_saveSupplier` | `TraditionalAccountingService.create_account` | `test_traditional_customer_service.py`, `test_b24_account_classification_consistency.py`, `test_traditional_account_master_frontend.js` | **Partial (`DEF-09` Blocker):** Debtors canonicalized (`DEBTOR_ACCOUNT_TYPES`); Supplier lookup `list_customers(account_type="CREDITOR")` (`L188`) strictly rejects `"Sundry Creditors"`; `traditional_saveSupplier` creates accounts alongside legacy `SupplierService` risks. |
| **Inventory & WAC Ledger** | `#view-stock-summary`, `#view-stock-adjustments` | `TraditionalInventoryService` | `stock_balances`, `stock_movements`, `stock_adjustments`, `stock_transfers`, `inventory_configurations` | None under `traditional_*` (`getStockSummary`, `recordStockAdjustment`, `recordStockTransfer` call Fast DB!) | `TraditionalProductService` | `test_traditional_inventory.py`, `test_phase_2f2c2_sales_stock_integration.py`, `test_phase_2f2c5_sales_returns_b2_3_inventory.py` | **Backend Solid / UI & Check-Constraint Split:** `QTY_SCALE=1000`, `record_stock_inward/outward`, `record_sales_return`, `record_purchase_return`, `adjust_stock`, `transfer_stock` pass in backend, **but** UI routes Stock Summary/Ledger/Adjustments/Transfers to Fast DB (`app.js:10177, 14810, 15063`), `TraditionalInventoryService` lacks `get_stock_summary`/`get_low_stock_alerts`, `validate_stock_availability` (`L273`) queries in N+1 loop, `stock_balances` (`L334`) enforces `>= 0` constraint contradicting `allow_negative_stock=True`, and `Item.cogs_amount` (WAC) is company-scoped vs branch-scoped `StockBalance`. |
| **Purchase & Purchase Returns** | `#view-purchase-entry`, `#view-purchase-list`, `#view-purchase-return`, `#modal-select-purchase-modify` | `TraditionalProductService` (`save_purchase_voucher`, `list_purchase_vouchers`, `get_purchase_voucher_details`, `get_latest_purchase_rate`, `get_item_purchase_history`) | `purchase_vouchers`, `purchase_voucher_items`, `purchase_price_history`, `purchase_returns`, `purchase_return_items` | `traditional_getNextPurchaseVoucherNumber`, `traditional_createPurchaseVoucher`, `traditional_listPurchaseVouchers`, `traditional_getPurchaseVoucherDetails`, `traditional_getLatestPurchaseRate`, `traditional_getPurchasePriceHistory`, `traditional_getPurchaseVoucherPrintHtml` | `TraditionalInventoryService`, `TraditionalAccountingService` | `test_traditional_purchase_mvp.py`, `test_phase_2f2b2_migrations.py`, `test_phase_1_followup_remediation.py` | **Partial (`DEF-08`, `DEF-09`, `DEF-23`):** Entry/List/Rate/History/Print pass cleanly (`DEF-12` UI fixed), **but** `save_purchase_voucher()` rejects `"Sundry Creditors"` (`L3578`), `modify_purchase_voucher` & `create_purchase_return` do not exist in `TraditionalProductService` (UI routes Modify/Return to Fast DB!), and `list_purchase_vouchers(status=...)` drops `.limit()` (`L4138`). |
| **Traditional Sales & Sales Returns** | `#view-sales-voucher`, `#view-sales-list`, `#view-sales-return`, `#modal-select-sales-modify` | `TraditionalProductService` (`save_sale_invoice`, `get_sale_invoice`, `list_sale_invoices`, `get_sale_invoice_for_return`, `create_sales_return`, `get_sales_return`, `list_sales_returns`, `cancel_sale_invoice`, `cancel_sales_return`) | `sales_invoices`, `sales_invoice_items`, `sales_returns`, `sales_return_items`, `voucher_sequences` | `traditional_getNextVoucherNumber`, `traditional_saveSaleInvoice`, `traditional_getSaleInvoice`, `traditional_listSaleInvoices`, `traditional_getSaleInvoicePrintHtml` | `TraditionalInventoryService`, `TraditionalAccountingService`, `TraditionalPaymentService`, `TraditionalCustomerCreditService` | `test_traditional_sales_mvp.py`, `test_phase_2f2c1..4_*`, `test_phase_2f2c5_sales_returns_*` | **Partial (`DEF-08`, `DEF-15`, `DEF-16`, `DEF-18` + Reversal Gaps):** Entry/Register/Returns work in backend, **but** zero `traditional_*` IPC slots exist for Returns/Cancel/Modify; `#view-sales-return` & `openModifySaleInvoice()` call Fast DB `getVoucherDetails`; `get_sale_invoice()` omits `SaleReturn`/`CreditNoteAllocation`; `cancel_sale_invoice()` (`L2838`) & `cancel_sales_return()` (`L2965`) fail to reverse GL/Stock (`cancel_sale_invoice` marks `CANCELLED` without reversing journal or stock; `cancel_sales_return` leaves `STOCK_RET` increment unreversed); `create_sales_return()` (`L2490`) uses `COUNT(*)+1` instead of `VoucherSequence`; `calculate_invoice_totals()` rounds `cgst`/`sgst` independently and ignores `Item.tax_rate_percent`; UI `#vch-payment-method` lacks `UPI`/`CARD`. |
| **Quotations & Conversion** | `#view-quotation-entry`, `#view-quotation-list` | `TraditionalQuotationService` | `quotations`, `quotation_items` (`018_add_quotations`) | `traditional_getNextQuotationNumber`..`traditional_printQuotationPdf` (10 slots) | `TraditionalProductService.save_sale_invoice`, `PrintingService` | `test_traditional_quotations_mvp.py`, `test_phase_1_followup_remediation.py` | **Nearly Complete (`DEF-17`, `DEF-15`):** Atomic single-tx conversion (`6/6`) + Print (`DEF-02` fixed), **but** `traditional_acceptQuotation()` omits `acceptance_date` (bypassing `valid_until` expiry), `save_quotation()` checks manual number company-wide rather than `(company_id, branch_id, fy, series, no)`, and `cgst`/`sgst` round independently. |
| **AR, Receipts, Credits & Collections** | `#view-customer-receipt`, `#view-receipt-list`, `#view-customer-outstanding`, `#view-collections` | `TraditionalPaymentService`, `TraditionalARAgeingService`, `TraditionalARControlService`, `TraditionalCollectionsService`, `TraditionalCustomerCreditService` | `customer_receipts`, `receipt_allocations`, `credit_note_allocations`, `customer_refunds`, `customer_credit_profiles`, `collection_activities`, `promises_to_pay`, `promise_to_pay_invoices`, `promise_status_history` | Lines `3439–3549`, `3679–4607` (Receipts, Outstandings, AR Ageing, AR Control, Credit Policy, Collections) | `TraditionalAccountingService` | `test_traditional_customer_receipts.py`, `test_traditional_ar_remediation_mvp.py`, `test_b24_*`, `test_phase_2f2c4_*` | **Backend Verified (Credits IPC/N+1 Missing):** B2.4 AR & Receipt parity verified; **however** `apply_credit_to_invoice` / `create_customer_refund` have zero IPC/UI (`DEF-08`), `get_customer_outstanding()` omits `as_of_date` on advances (`DEF-29`), and `list_customer_receipts` / `get_invoice_wise_ageing` / `audit_*` suffer N+1 queries (`DEF-23`). |
| **AP & Supplier Payments** | `#view-supplier-payment`, `#view-payment-list`, `#view-supplier-outstanding` | `TraditionalPaymentService`, `TraditionalFinancialReconciliationService` | `supplier_payments`, `payment_allocations`, `purchase_vouchers` | `traditional_getNextPaymentNumber`, `traditional_listSuppliers`, `traditional_getSupplierBills`, `traditional_createSupplierPayment`, `traditional_getSupplierPayment`, `traditional_listSupplierPayments`, `traditional_reverseSupplierPayment`, `traditional_getSupplierOutstanding`, `traditional_listSuppliersOutstanding`, `traditional_reconcileSupplierAP` | `TraditionalAccountingService` | `test_traditional_supplier_payments.py`, `test_traditional_purchase_mvp.py` | **Partial (`DEF-09`, `DEF-22`, `DEF-23`):** Bill allocation works cleanly for `"Creditor"`/`"Both"`, **but** `_validate_supplier_account()`, `reconcile_supplier_ap()`, and `get_payables_report()` reject `"Sundry Creditors"`; `PaymentAllocation.purchase_voucher_id` ORM lacks FK (`DEF-22`); `get_supplier_bills_for_payment` (`28q/25`) & `reconcile_supplier_ap` have N+1 loops. |
| **General Ledger & Accounting** | Indirect via vouchers (`#view-day-book`, `#view-reports` route to Fast DB!) | `TraditionalAccountingService`, `TraditionalFinancialReconciliationService` | `account_groups`, `accounts`, `account_group_mappings`, `accounting_periods`, `journal_entries`, `journal_entry_lines`, `financial_year_closings` | Only `traditional_getFinancialReconciliationSummary`, `reconcileCustomerAR`, `reconcileSupplierAP`, `reconcileCashAndBank` (zero `traditional_getTrialBalance` / `DayBook` / `PL` / `BS`!) | `TraditionalDatabaseManager` | `test_traditional_accounting.py`, `test_traditional_closing_and_opening.py`, `test_traditional_financial_reconciliation.py`, `test_b24_followup_walkin_and_readonly_reports.py` | **Backend Solid / UI & Schema Gaps (`DEF-08`, `DEF-22`, `DEF-23`):** `DR == CR`, immutable ledger, period close, read-only reports (`PRAGMA query_only=ON`) pass cleanly; **but** UI routes Day Book/Trial Balance to Fast DB; `get_trial_balance` (`L2387`) filters `Account.is_active == True` while `get_balance_sheet` (`L2622`) / `get_profit_and_loss` (`L2521`) do not (deactivating non-zero accounts skews Trial Balance); `Account.opening_balance` misses `Decimal` import (`L228`); `chk_jlines_one_side_nonzero` uses `== 0` (`L887`); `reconcile_customer_ar` runs `277q/25 rows`; no `record_purchase_return_journal`. |
| **GST & Tax Config** | `#view-configuration` | `GstTaxConfigService`, `TraditionalProductService` | `gst_tax_configurations` (+ `fast_gst_tax_configurations.json`) | Shared `getGstTaxConfig`, `saveGstTaxConfig`, `resetGstTaxConfig`, `calculateTaxPreview`, `validateGstin` | `TraditionalDatabaseManager` | None in `tests/traditional/` (covered in root `tests/test_gst_tax_configuration.py`) | **Functional (Config) / Disconnected (Sales):** GST config & GSTIN validation work cleanly; Sales `calculate_invoice_totals` hardcodes slab lookup from header string (`L946–958`) ignoring `GstTaxConfiguration` (`is_gst_enabled`, `hsn_enforcement_mode`, `tax_rounding_rule`) and `Item.tax_rate_percent` (`DEF-15`). |
| **Reports & Dashboards** | `#view-dashboard`, `#view-reports`, `#view-reconciliation-dashboard` | `TraditionalDashboardService`, `TraditionalFinancialReconciliationService` | Read-only SQLite/ORM across `sales_invoices`, `purchase_vouchers`, `items`, `stock_balances` | `traditional_getDashboardMetrics`, `traditional_getFinancialReconciliationSummary` | `DashboardManager` (`js/dashboard.js`) | `test_traditional_dashboard.py`, `test_traditional_dashboard_frontend.js`, `test_traditional_performance_mvp.py` | **Partial (`DEF-08`, `DEF-13`, `DEF-21`):** Dashboard omits `branch_id` filter & `CANCELLED` invoice exclusion, queries nonexistent `payments` table (`L261–314`), hardcodes `receivables`/`payables`/`gross_margin` to `None`/`"Not available"`, and uses SQLite-only SQL (`DEF-21`); `DashboardManager` queries `traditional_getDashboardMetrics` even in Fast mode (`DEF-13`) and links quick tile `dash-btn-pos` to Fast POS (`js/dashboard.js:640`); `#view-reports` routes `8` of `11` reports to Fast DB (`app.js:10050–10189`). |

### B. Fast Billing System (`data/anti_matrix_billing.db` / `db/models.py`)

| Module | UI Entry Points | Backend Service(s) | DB Layer | IPC (`web_bridge.py`) | Known Defects & Completeness |
|---|---|---|---|---|---|
| **POS Billing, Discounts & Returns** | `#view-fast-billing`, `#view-fast-billing-history`, `#view-fast-billing-print`, `#view-sales-return` | `BillingService`, `TaxService`, `CatalogueService` | Raw `sqlite3` `get_connection()` + `sales_vouchers`, `sales_voucher_items`, `payments`, `sales_returns`, `sales_return_items` | `getNextVoucherNumber`, `createSaleInvoice`, `modifySaleInvoice`, `deleteSaleInvoice` (blocked), `createSalesReturn`, `listVouchers`, `getVoucherDetails`, discount slots | **Functional POS (`DEF-11`, `DEF-26`, `DEF-13`):** Works isolated from Traditional (`7/7` Fast QA), **but** lacks `idempotency_key` (`DEF-26`), persists `float` amounts, allows `Cashier` to invoke `modifySaleInvoice`/`createSalesReturn` without `_require_authorized_role`, and `get_today_sales_history` runs N+1 connections (`L1738`). |
| **Fast Purchase & Suppliers** | Shared `#view-purchase-entry`, `#view-purchase-list`, `#view-purchase-return`, `#view-supplier-master` (when in Fast mode) | `PurchaseService`, `SupplierService` | `purchase_vouchers`, `purchase_voucher_items`, `purchase_returns`, `purchase_return_items`, `suppliers`, `godowns`, `purchase_price_history` | `getNextPurchaseVoucherNumber`, `createPurchaseVoucher`, `modifyPurchaseVoucher`, `createPurchaseReturn`, `listPurchaseVouchers`, `listSuppliers`, `saveSupplier`, `getSupplierLedger` | **Containment Risk (`DEF-11`, `DEF-13`, `DEF-08`):** `PurchaseService._get_db_and_company_id()` falls back to Traditional DB and `SupplierService._get_db_and_company_id()` prioritizes Traditional DB! Mutating slots lack Manager/Admin role checks (`DEF-11`). `test_p2d3` & `test_p2f1` fail standalone (`DEF-13`). |
| **Fast Inventory, Accounting & Reporting** | `#view-stock-summary`, `#view-stock-adjustments`, `#view-day-book`, `#view-reports` | `InventoryService`, `AccountingService`, `ReportingService` | `stock_balances`, `stock_movements`, `stock_adjustments`, `stock_transfers`, `low_stock_alerts`, `journal_entries`, `journal_entry_lines` | `recordStockAdjustment`, `recordStockTransfer`, `getStockSummary`, `getLowStockAlerts`, `getDayBook`, `getTrialBalance`, `getReportFiltered` | **RBAC & SQLite Gaps (`DEF-11`, `DEF-26`):** `recordStockAdjustment`, `recordStockTransfer`, `getTrialBalance`, `getDayBook`, `getReportFiltered("gross_profit")`, `getLowStockAlerts` lack role guards (`Cashier` restricted only in `getLowStockNotifications`!). Raw `journal_entries` skip `DR == CR` and period checks. |
| **Company, Users & Auth (Fast)** | `#view-login` (Fast mode), `#view-companies` | `CompanyService`, `core/security.py` | `companies`, `branches`, `company_configs`, `roles`, `users`, `user_permissions` | `listCompanies`, `authenticateUser`, `logout`, `createCompany`, `getCompanyConfig`, `saveCompanyConfig` | **Security Gap (`DEF-11`, `DEF-32`):** `verify_password()` hardened (`DEF-05` closed), **but** `createCompany` (`L643`) has zero auth/role checks and `getCompanyConfig` (`L655`) indexes `_authenticated_session["company_code"]` unsafely under Traditional login. |
| **OCR & Mobile Barcode Scanner** | `#modal-invoice-ocr`, `#modal-mobile-scanner` | `OCRService`, `MobileScannerService`, `CertService`, `BarcodeService` | `ocr_invoice_drafts` + HTTPS `8990` / HTTP `8989` | `processInvoiceOcr`, `startMobileScanner`..`simulateScan` | **Packaging & Security Gaps (`DEF-25`, `DEF-30`):** Plaintext `self.current_token` logged (`L533, 593`); `pypdf` missing from `.venv`/`requirements.txt`; `CertService` writes certs to `<BASE>/data/certs` instead of `config.DATA_DIR`; `os.chmod(0o600)` is a no-op on Windows. |

### C. Shared Printing, Backup, Config & Startup Modules

- **Printing & PDF (`services/printing_service.py`, `services/voucher_print_service.py`, `services/paper_config_service.py`, `services/bill_layout_config_service.py`):**
  - *Status:* Traditional Quotations (`generate_pdf_quotation`, `"Rs."`), Traditional Invoices/Purchases (`PrintingService`), Paper Config (`paper_configurations`), and Bill Layout (`bill_layout_configurations`) are functional.
  - *Active Gaps (`DEF-19`, `DEF-20`, `DEF-08`):* `VoucherPrintService.get_voucher_record()` (`L162`) opens write `session_scope()` for reads, its `_get_sales_invoice_record()` (`L259–260`) omits returns/credit notes, and `_get_sales_return_record` / `_get_purchase_invoice_record` / `_get_purchase_return_record` query Fast DB only (`L286–576`). `format_purchase_voucher_html` & ReportLab `Paragraph()` builders omit `html.escape()`, `Helvetica` Type1 lacks `₹`, and `exportVoucherPdf` (`web_bridge.py:1906`) accepts raw JS `target_path`.
- **Backup & Restore (`services/backup_service.py`, `core/export_import_cli.py`):**
  - *Status:* Multi-asset ZIP bundle backup (`manifest.json` v2.0 + SHA-256 + pre-restore safety snapshot + rollback) and Traditional WAL-aware cutover backups (`db/traditional_database.py`) work cleanly on macOS.
  - *Active Gaps (`DEF-10`, `DEF-30`, `DEF-33`):* `restore_from_file()` (`L576–584`) omits `self.db.dispose()` (`WinError 32` risk on Windows); ZIP member check (`L152–159`) lacks drive-letter / `is_relative_to()` verification; `export_import_cli.py:43` exports `SELECT * FROM companies` (including `password_hash`).
- **Startup, Logging & Config (`app.py`, `core/configuration.py`, `core/logging_config.py`, `desktop/main_window.py`):**
  - *Status:* Fail-closed Traditional DB check at startup (`sys.exit(1)`), Chromium memory flags set, `BASE_DIR`-resolved migrations (`DEF-03`, `DEF-04` closed on macOS).
  - *Active Gaps (`DEF-24`, `DEF-29`, `DEF-30`, `DEF-31`):* `app.py` auto-re-exec targets `.venv/bin/python` (POSIX only); `core/logging_config.py` uses unbounded `FileHandler` and ignores `APP_LOG_LEVEL`; `MainWindow.closeEvent()` omits DB pool `.close()`/`.dispose()`.

---

## 5. MVP Requirement Classification

| MVP Requirement | Classification | Evidence & Concrete Gaps |
|---|---|---|
| **Traditional Purchase** | **Partially Implemented** | Entry (`save_purchase_voucher`), AP GL, WAC, List, Rate History, Print, and UI `Non-GST`/payment options pass (`10/10` + Phase 1). **Blocked for full parity** by `DEF-09` (`"Sundry Creditors"` rejected across 5 paths), missing Traditional `modify_purchase_voucher` / `create_purchase_return` (`DEF-08`), and `list_purchase_vouchers(status=...)` dropping `.limit()` (`DEF-23`). |
| **Traditional Sales** | **Partially Implemented** | Backend `save_sale_invoice`, Returns, Credit Allocations, Refunds, Cancel, B2.4 AR Receipts & Reconciliations work cleanly (`tests/traditional/test_phase_2f2c*`, `test_b24_*`). **Blocked** by split-brain UI (`view-sales-return` & Modify call Fast DB; `DEF-08`/`DEF-20`), `get_sale_invoice` omitting returns/credits (`DEF-16`), independent CGST/SGST rounding & header-only tax (`DEF-15`), missing `UPI`/`CARD` options in UI `#vch-payment-method` (`DEF-18`), and zero IPC/UI for credit-note/refund/cancel slots. |
| **Quotation Creation** | **Implemented, Insufficiently Verified on Edge/Release Gates** | `018_add_quotations`, `TraditionalQuotationService`, 10 IPC slots, `#view-quotation-entry/list`, Print (`DEF-02`), and `6/6` tests exist. Remaining code gaps: `save_quotation()` checks manual number uniqueness company-wide instead of `(company_id, branch_id, fy, series, no)` (`DEF-17`), independent CGST/SGST split (`DEF-15`), and UI lacks Expire action. |
| **Quotation Acceptance & Conversion to Traditional Sales Invoice** | **Partially Implemented** | Atomic single-tx conversion (`convert_quotation_to_sale_invoice` + conditional lock + `uq_quotations_conv_inv`) passes `6/6` backend tests. **Gap (`DEF-17`):** `desktop/web_bridge.py:4867` calls `accept_quotation()` without `acceptance_date`, silently bypassing `valid_until` expiry enforcement. |
| **Financial Correctness & Inventory Integrity** | **Partially Implemented** | Core Traditional services enforce `Decimal`/`ROUND_HALF_UP`, `QTY_SCALE=1000`, `DR == CR`, open-period checks before sequence mutation, idempotency keys, and read-only reports. **Gaps:** `DEF-09` (`"Sundry Creditors"` AP parity), `DEF-15` (Sales CGST/SGST 1-paisa / line-sum drift + item tax rate ignored), `DEF-16` (`get_sale_invoice` & status audit), `DEF-21` (Dashboard `branch_id` / `CANCELLED`), `DEF-22` (`Account.opening_balance` `Decimal` import, Postgres `== 0`), and `DEF-06` (production `009 -> 018` restoration/cutover decision). |
| **Reliable Operation on Low-Resource Systems (2 GB RAM / Windows)** | **Not Implemented / Not Tested** | Phase 1 lazy-loaded 12 Traditional services, set SQLite `cache_size=-4000` / `mmap_size=0`, and set Chromium 192 MB JS heap cap. **Remaining:** `web_bridge.py` still eagerly imports `23+` Fast services; N+1 loops remain (`277q` AR recon for 25 rows, `DEF-23`); `index.html` (`8,280` lines, `33` views, `45` modals) + `app.js` (`23,588` lines) stay mounted (`DEF-24`); **Windows runtime & physical/VM 2 GB RAM validation remain `NOT TESTED`**. |

*(Note: No MVP pillar requires an external business decision before Phase 2 starts, **except** (a) confirming whether unimplemented Traditional Purchase Modify / Purchase Return UI buttons should be implemented or hidden fail-closed in Traditional mode (`DEF-08`), and (b) separate explicit operational authorization later before any restore/cutover of `data/traditional_billing.db` (`DEF-06`).)*

---

## 6. Financial & Database Architecture Review

### Verified Strengths
- **Decimal & Fixed-Point Arithmetic:** Core Traditional transaction services use `Decimal` + `ROUND_HALF_UP` and `QTY_SCALE = 1000`. Phase 1 `_parse_decimal_json()` (`web_bridge.py:60–62`) prevents float drift on JSON bridge payloads.
- **GL & Period Enforcement:** `TraditionalAccountingService.post_journal_entry()` checks `len(lines) >= 2`, XOR `debit > 0`/`credit > 0`, tenant accounts, `DR == CR`, `> 0.00`, `(company_id, idempotency_key)` dedup, and open FY period before VoucherSequence/stock mutation.
- **SQLite Concurrency & Isolation:** `TraditionalDatabaseManager` separates `WAL` + `BEGIN IMMEDIATE` + `busy_timeout=30000` write engine from `PRAGMA query_only=ON` read engine and forbids `anti_matrix_billing.db`. WAL-aware backups and per-invoice backfill verification are closed under Phase 1.

### Active Architectural Gaps Creating Financial or Data Inconsistency Risk
1. **Asymmetric Creditor vs Debtor Validation (`DEF-09`):** Customer AR (`DEBTOR_ACCOUNT_TYPES`) handles aliases uniformly, while 5 Purchase/AP/Account paths reject `"Sundry Creditors"` / lowercase `"creditor"`.
2. **Sales/Quotation GST Rounding & Item-Rate Drift (`DEF-15`) & Non-Price `float` Coercion:** Purchase computes `l_sgst = line_tax - l_cgst`, whereas Sales (`L969–970`, `L1536–1537`, `L2448–2453`) and Quotations (`L562–563`) round `cgst` and `sgst` independently and ignore `Item.tax_rate_percent` on multi-rate invoices. `validate_invoice_items()` rejects `float` on `price` (`parse_decimal`) while coercing `qty`/`discount_*` via `Decimal(str(...))`.
3. **Inconsistent Invoice Outstanding & Return Credit Reporting (`DEF-16`, `DEF-29`):** `get_sale_invoice()` and `audit_sales_invoices_payment_status()` ignore `SaleReturn`/`CreditNoteAllocation`; `get_customer_outstanding()` omits `as_of_date` on `CustomerReceipt` advances; `get_customer_statement()` (`L651`) omits `total_unapplied_return_credits` from `net_subledger_ar`.
4. **Cancellation Reversal & Negative-Stock Gaps (`traditional_product_service.py`, `traditional_models.py`):** `cancel_sale_invoice()` (`L2838`) marks `CANCELLED` without reversing GL journal or `STOCK_OUT` stock, and `cancel_sales_return()` (`L2965`) reverses GL without reversing `STOCK_RET` restock; `stock_balances` (`L334`) enforces `>= 0` contradicting `allow_negative_stock=True`; `create_sales_return()` (`L2490`) uses `COUNT(*)+1` rather than `VoucherSequence`.
5. **Trial Balance vs Balance Sheet Filter Drift & Unpersisted Account Fields:** `get_trial_balance()` filters `Account.is_active == True` while `get_balance_sheet()`/`get_profit_and_loss()` do not; `TraditionalCustomerService.save_customer()` (`L130–134, 244–380`) echoes `opBal`/`opType` without persisting opening balance mappings; `StockBalance` is branch-scoped while `Item.cogs_amount` (WAC) is company-wide.
6. **Cross-DB Contamination Risk (`DEF-08`, `DEF-20`, Fast Services):** `SupplierService` and `PurchaseService` attempt fallback discovery across both DBs; `VoucherPrintService` queries Fast DB for Traditional returns/purchases and uses write locks for reads; UI routes Sales Return, Modify, Stock Summary/Adjustments, and 8/11 Reports to Fast DB.
7. **Dormant ORM / Postgres Drift (`DEF-22`):** `db/traditional_models.py:228` lacks `Decimal` import for `Account.opening_balance`; `PaymentAllocation.purchase_voucher_id` (`L1084`) omits ORM FK present in Migration `013`; `chk_jlines_one_side_nonzero` (`005` & ORM `L887`) uses SQLite-specific `== 0`; Fast SQLAlchemy engine (`db/database.py:298`) lacks WAL/FK event listeners.

---

## 7. Test & Operational Readiness

| Area | Current Verified State | Classification / Evidence Gaps |
|---|---|---|
| **Pytest Collection** | `1,449` collected (`813` Traditional, `7` Fast Billing, `17` Staging, `612` Root UI/Integration; `pytest.ini` ignores `5` scripts) | Active `.venv/bin/pytest` runs Python `3.14.3` while `.venv/bin/python` is `3.11.15` (`DEF-31`). |
| **Phase 1 & Core Suites (Last Audit Run)** | Targeted Phase 1 (`17/17` pass), Fast & Config (`55/55` pass), Migrations/Backup (`26/27`), Traditional MVP/AR/GL (`115/118`), All JS suites (`8/8` pass today), `node --check` (`OK` today) | Exact known failures: `4` historical DB hash-lock baseline mismatches (`8d4ee9f2... != bd75b7ef...` — fail, NOT newly passing), `4` legacy pre-010/013 `DEF-27` failures, `3` stale frontend `DEF-28` checks (`js/dashboard.js:637`), `2` standalone `DEF-13` Fast UI test failures (`test_p2d3`, `test_p2f1`). |
| **Missing Edge-Case Tests** | — | Missing tests for `"Sundry Creditors"` AP parity, Traditional Sales Return/Cancel/Report UI DB isolation (`zero Fast DB touch`), Quotation IPC `valid_until` expiry & multi-branch/FY numbering, Sales odd-paisa `cgst + sgst == tax`, and query-count ceilings on N+1 methods. |
| **Packaging & Dependencies (`DEF-07`)** | **Broken for frozen distribution** | `requirements.txt` omits `bcrypt==5.0.0` (while pinning Qt `5.15.2` vs `.venv` `5.15.19`); `packaging/pyinstaller.spec` omits `bcrypt`, `css/`, `desktop/static/`, `db/migrations/`, root `qwebchannel.js`, and `scripts/backfill_sales_invoice_items.py`; `anti_matrix_billing.spec` is stale. |
| **Windows Compatibility** | **`NOT TESTED` on Windows host** | Verified code hazards: `BackupService.restore_from_file()` omits `self.db.dispose()` (`WinError 32` risk, `DEF-10`), `db/database.py:595` lacks `.as_uri()` (`DEF-25`), `traditional_setup_token.py` & `cert_service.py` lack Windows `icacls` (`DEF-30`), `CertService` writes into bundle root `data/certs`, `app.py` Python fallback hardcodes POSIX `.venv/bin/python`. |
| **macOS Compatibility** | Partial | Headless/offscreen Qt & Cocoa maximize (`DEF-04`) pass on macOS `arm64`, **but** frozen `.app` PyInstaller build/launch on clean macOS has not been executed (`NOT TESTED`). |
| **2 GB RAM Hardware Validation** | **`NOT TESTED`** | Dev host is 16 GB macOS (`offscreen`); real 2 GB RAM VM soak testing (`G11`) remains completely unverified, with heavy `index.html`/`app.js` + N+1 queries (`DEF-23`, `DEF-24`) unresolved. |
| **Logging & Diagnostics (`DEF-30`, Phase 1 Note)** | Partial | Unbounded `FileHandler` in `core/logging_config.py`, `mobile_scanner_service.py:533, 593` logs tokens plaintext, `export_import_cli.py` dumps `password_hash`, and non-critical `_inspect_sales_invoice_backfill_sqlite()` telemetry omits `invoices_invalid_count` on `0`-line unbackfilled rows. |

---

## 8. Known Blockers & Unresolved Decisions

1. **Product Scope Decision (`DEF-08` Traditional Return/Modify UI):** Decide before Phase 2 coding whether Traditional mode should **(A)** cleanly expose only `traditional_*` Sales Return / Cancel / Print / Reports and hide/block unimplemented Purchase Modify / Purchase Return routes fail-closed, or **(B)** also implement `TraditionalProductService.modify_purchase_voucher` & `create_purchase_return` in Phase 2.
2. **Sales Tax Rule Decision (`DEF-15`):** Confirm whether Sales `calculate_invoice_totals()` keeps header-rate GST (`gst_tax_configurations` / `sale_type`) for MVP (fixing only `sgst = total_tax - cgst` + line-sum parity) or switches to per-item `Item.tax_rate_percent` (matching Purchase).
3. **Unauthorized Production DB Restoration (`DEF-06`):** `data/traditional_billing.db` (`8d4ee9f2...`) vs `backups/pristine_traditional_billing.db` (`bd75b7ef...`) restoration/cutover remains explicitly separate and unauthorized until scheduled operationally.
4. **Environment & Hardware Gates:** Windows host/VM access and constrained `2048 MB` RAM VM provisioning are required later before Phases 6–7 release sign-off.

---

## 9. Recommended Next Milestone (Single Milestone Proposal)

### **Milestone: Phase 2 — Core MVP Accounting Parity, Quotation Guard & Workflow Boundary Isolation**

1. **Why Next:**
   - Phase 1 stabilized DB startup/migrations and UI decimal parsing, **but** live Traditional Billing still rejects real Chart-of-Accounts suppliers (`"Sundry Creditors"`), leaks Returns/Modify/Reports/Printing into the Fast Billing database, under-reports Sales invoice settlement status when returns/credits exist, skips Quotation expiry validation at the IPC boundary, and carries a missing `Decimal` import in `db/traditional_models.py`. Resolving correctness and DB-boundary isolation now prevents downstream Security (Phase 3), Performance (Phase 5), and Packaging (Phase 7) work from hardening misrouted or financially skewed paths.

2. **Prerequisites / Dependencies Before Starting:**
   - Phase 1 Formal Closure (`ACCEPTED` — satisfied `2026-12-04`).
   - Explicit resolution of **Unresolved Decisions #1 and #2** above (`DEF-08` Purchase Modify/Return UI disposition & `DEF-15` header vs item GST rule).
   - Strict read-only preservation of all protected DBs (`data/traditional_billing.db`, `backups/forensic_*`, `backups/pristine_*`, `data/anti_matrix_billing.db`); all new work verified on disposable `tempfile` DBs.

3. **Existing Components Reused:**
   - Canonical `DEBTOR_ACCOUNT_TYPES` / `is_debtor_account_type` / `debtor_account_filter` (`services/traditional_accounting_service.py:62–72`) mirrored as Creditor helpers.
   - `TraditionalPaymentService.get_customer_invoice_outstanding()` (`services/traditional_payment_service.py:463–633`).
   - Purchase tax pattern `l_sgst = line_tax - l_cgst` (`services/traditional_product_service.py:3695–3696`).
   - Existing tested backend methods: `TraditionalProductService.cancel_sale_invoice`, `get_sale_invoice_for_return`, `create_sales_return`, `get_sales_return`, `list_sales_returns`; `TraditionalPaymentService.apply_credit_to_invoice`, `create_customer_refund`; `TraditionalAccountingService` report methods (`get_day_book`, `get_trial_balance`, `get_profit_and_loss`, `get_balance_sheet`); `TraditionalDatabaseManager.read_session_scope()`.

4. **Files & Services Expected to Change:**
   - `services/traditional_accounting_service.py` (canonical `CREDITOR_ACCOUNT_TYPES` helpers; payables filter)
   - `services/traditional_product_service.py` (Creditor filter in `save_purchase_voucher`; `sgst = total_tax - cgst` + line/header parity; `get_sale_invoice` delegating outstanding to `payment_service`)
   - `services/traditional_payment_service.py` (`_validate_supplier_account` Creditor parity; `get_customer_outstanding` `as_of_date` advance fix)
   - `services/traditional_financial_reconciliation_service.py` (`reconcile_supplier_ap` Creditor parity; `audit_sales_invoices_payment_status` delegating to `payment_service`)
   - `services/traditional_customer_service.py` (`list_customers(account_type="CREDITOR")` parity)
   - `services/traditional_quotation_service.py` (`accept_quotation` defaulting `acceptance_date` to today; manual number uniqueness scoped to `(company_id, branch_id, financial_year, series, quotation_number)`; `sgst = total_tax - cgst`)
   - `services/traditional_dashboard_service.py` (`branch_id` filter + exclude `CANCELLED`/`REVERSED` invoices)
   - `services/voucher_print_service.py` (`read_session_scope()`, Traditional Return/Purchase queries isolated from Fast DB, `get_customer_invoice_outstanding` parity)
   - `services/printing_service.py` (`html.escape()` in HTML/ReportLab builders & safe font/`₹` fallback `DEF-19`)
   - `db/traditional_models.py` (import `Decimal` for `Account.opening_balance`, align `PaymentAllocation.purchase_voucher_id` ORM FK with Migration `013`)
   - `desktop/web_bridge.py` (add missing `traditional_*` Sales Return / Cancel / Credit-Note / Accounting Report slots; pass `acceptance_date` in `traditional_acceptQuotation`; block unsafe arbitrary path in `exportVoucherPdf`)
   - `app.js` / `index.html` (stop calling Fast Billing slots in Traditional Sales Return, Modify, and Reports; add explicit `UPI`/`CARD` in `#vch-payment-method` and Expire button in Quotation UI; enforce agreed `DEF-08` boundary on Purchase Modify/Return)

5. **Database & Migration Implications:**
   - **No Alembic schema migration required** for core Phase 2 parity (keeps head cleanly at `018_add_quotations` and preserves the Phase 1 backfill/cutover contract; ORM-only FK & `Decimal` import match existing SQLite schema `013`).
   - *Optional additive Migration `019`* (`chk_jlines_one_side_nonzero` `==` -> `=`, missing `sales_invoices.account_id` index from `DEF-22`) should remain deferred unless PostgreSQL deployment or explicit migration `019` approval is added.

6. **Financial Risks to Guard Against:**
   - Dual `"Both"` party accounts double-appearing across Receivables and Payables summaries during Creditor canonicalization.
   - Odd-paisa `cgst`/`sgst` (`0.01`) parity changes breaking existing `test_phase_2f2c1_*` / quotation test exact-paisa assertions if not reconciled across line and header helpers together.
   - Accidental Fast Billing fallback (`window.backend.getVoucherDetails` / `getReportFiltered`) remaining reachable from any Traditional screen.

7. **Required Regression Tests:**
   - Parameterized disposable-DB test suite for `"Creditor"`, `"Both"`, `"CREDITOR"`, `"Sundry Creditors"`, `"Supplier"` across Purchase, Supplier Payment, Payables, and AP Reconciliation.
   - Strict DB-isolation tests verifying Traditional Sales Return, Cancel, Voucher Print, Dashboard, and Financial Reports never read or mutate `anti_matrix_billing.db` (SHA-256 unchanged).
   - Quotation expiry (`valid_until < today`) via IPC `traditional_acceptQuotation` and branch/FY-scoped duplicate manual numbering tests.
   - Odd-paisa Sales GST parity, `get_sale_invoice()` post-return/credit settlement parity, HTML escaping (`"A & B <Corp>"`), and `Account.opening_balance` unmapped-account test.
   - Full `tests/traditional/`, Phase 1 suites (`17/17`), `tests/fast_billing/`, `tests/staging/`, and `tests/*.js` with protected DB SHA-256 invariance.

8. **Proposed Milestone Acceptance Criteria:**
   - `DEF-09`, `DEF-08`, `DEF-15`, `DEF-16`, `DEF-17`, `DEF-18`, `DEF-20`, `DEF-21`, and ORM/HTML safety fixes (`DEF-19`, `DEF-22` Python parts, `DEF-29` `as_of_date`) pass all new and existing tests cleanly on disposable DBs.
   - Zero Traditional UI workflows route to Fast Billing slots or Fast SQLite DB.
   - Independent Phase 2 read-only audit confirms financial parity, `0` functional regressions, and bit-identical protected DB hashes.

9. **Explicit Exclusions (Out of Phase 2 Scope):**
   - **No** Fast Billing RBAC & cross-mode auth overhaul (`DEF-11`, `DEF-14`, `DEF-25`, `DEF-30`, `DEF-32`) — reserved for **Phase 3**.
   - **No** Fast Billing DB PRAGMA / idempotency refactor (`DEF-26`) or `PurchaseService` redesign.
   - **No** N+1 batch query optimization (`DEF-23`), eager Fast import trim (`DEF-24`), or DOM refactoring — reserved for **Phase 5**.
   - **No** legacy stub test rewrites (`DEF-27`), `js/dashboard.js` test-harness fixes (`DEF-13`/`DEF-28` unless trivially bundled under explicit approval), or `.venv` rebuild (`DEF-31`) — reserved for **Phase 4**.
   - **No** Windows packaging/runtime changes (`DEF-07`, `DEF-10`), 2 GB RAM VM execution (`G11`), Git commits (`DEF-33`), or restoration/cutover of `data/traditional_billing.db` (`DEF-06`).

---

## 10. Phase 2 Dependency Map

```
[Phase 1 CLOSED - ACCEPTED]
          |
          +--> Decision Gate: DEF-08 UI Boundary & DEF-15 GST Rule
          |
          v
[Phase 2: Accounting Parity, Quotation Guard & Workflow Boundary Isolation]  <-- RECOMMENDED NEXT
   |-- Fixes: DEF-09, DEF-08, DEF-15, DEF-16, DEF-17, DEF-18, DEF-20, DEF-21, DEF-19(HTML/Path), DEF-22(ORM), DEF-29
   v
[Phase 3: Security & RBAC Hardening (DEF-11, DEF-14, DEF-25, DEF-30, DEF-32)]
   v
[Phase 4: Test & .venv Hygiene (DEF-13, DEF-27, DEF-28, DEF-31)]
   v
[Phase 5: Low-Memory N+1 Batching & Service/DOM Optimization (DEF-23, DEF-24)]
   v
[Phase 6: Windows Runtime (DEF-10, DEF-25) & Real 2 GB RAM VM Stress Validation]
   v
[Phase 7: PyInstaller/Deps (DEF-07), Authorized Prod DB Cutover (DEF-06) & Release Tag (DEF-33)]
```
