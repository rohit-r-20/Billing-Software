# ALPHA BILLING V2 — SALES COMPLETION REGISTER

**Document:** Workstream 2 Deliverable (Product Ownership & Completion Initiative)  
**Audit Mode:** Strictly Read-Only Code & Test Inspection  
**Baseline HEAD Commit:** `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`  
**Audit Date:** 2026-11-25  

---

## 1. Executive Architectural Overview

The Sales subsystem spans **two physically isolated persistence and service stacks**:
1. **Fast Billing / ERP Stack** (`db/database.py`, `db/models.py`, `db/migrations/001`–`008`): Stores `sales_vouchers`, `sales_voucher_items`, `payments`, `sales_returns`, `sales_return_items`, `accounts`, `items`, `item_barcodes`, `stock_balances`, `stock_movements`, `journal_entries`, `journal_entry_lines`, `customer_category_discounts`, and `daily_discount_configs`.
2. **Traditional Billing Stack** (`db/traditional_database.py`, `db/traditional_models.py`, `traditional_migrations/versions/001`–`009`): Stores `sales_invoices`, `voucher_sequences`, `accounts`, `items`, `item_barcodes`, `stock_balances`, `stock_movements`, `journal_entries`, `journal_entry_lines`, `customer_receipts`, `receipt_allocations`, and configuration tables.

While Fast POS checkout (`BillingService`) and Traditional Customer Receipts (`TraditionalPaymentService`) have strong isolated backends, **Traditional Sales Billing (`TraditionalProductService.save_sale_invoice`) is incomplete** (no stock deduction or GL journal posting) and **most Sales UI controllers in `app.js` route Traditional mode requests to Fast DB bridge endpoints**.

---

## 2. Classification Matrix (All 16 Sales Functional Areas)

| # | Functional Area | Status | Priority | Primary Blocker / Gap |
| :-: | :--- | :--- | :---: | :--- |
| 1 | Traditional Billing | `BROKEN` | **P0** | `save_sale_invoice` skips stock deduction & GL posting; hardcodes `PAID`; UI routes customer/list/modify to Fast DB |
| 2 | Fast Billing (POS) | `PARTIALLY COMPLETE` | **P0/P1** | `SPLIT` tender breakdown modal missing; POS hardcodes `L/GST-18%`; Traditional mode leaks customer IDs into Fast POS; held bills in RAM only |
| 3 | Sales Invoices (Create/View/List) | `PARTIALLY COMPLETE` | **P0** | Traditional invoices absent from list/view (`renderSalesRegister` queries Fast DB); `lookupDateSalesInvoices` stubbed; `get_voucher_details` fallback lacks `company_id` filter |
| 4 | Invoice Modification & Cancellation | `PARTIALLY COMPLETE` | **P0** | Invoice cancellation (`is_cancelled`) is unimplemented (`MISSING`); Traditional Modify absent; `ReceiptAllocation` conflict rules undefined |
| 5 | Quotations & Orders | `MISSING` | **P2** | No Quoting / Proforma / Sales Order module in UI, Bridge, Services, or Schema |
| 6 | Customer Selection | `PARTIALLY COMPLETE` | **P0** | `view-sales-voucher` (`setupPartyAutocomplete`) calls Fast DB `searchCustomers` in Traditional mode; POS customer mode leakage |
| 7 | Product Selection | `PARTIALLY COMPLETE` | **P1** | Price override rejected by `validate_invoice_items(strict_price=True)`; multi-UOM `unit_conversions` not wired |
| 8 | Barcode Scanning | `PARTIALLY COMPLETE` | **P1** | Fast POS barcode works cleanly; `MobileScannerService` ignores Traditional mode lookup |
| 9 | Pricing & Discounts | `PARTIALLY COMPLETE` | **P0/P1** | Traditional ignores `is_tax_inclusive` & per-item tax rates; no Traditional discount tiers; `handleSaveSalesVoucher` drops `discount_percent`; dead `Update Discount` button |
| 10 | GST & Non-GST Billing | `PARTIALLY COMPLETE` | **P0** | Traditional `calculate_invoice_totals` ignores per-item `tax_rate_percent` (forces header `sale_type`); POS hardcodes `L/GST-18%`; Fast item lines lack per-line CGST/SGST/IGST columns |
| 11 | Sales Returns | `PARTIALLY COMPLETE` | **P0** | Fast DB cumulative enforcement works & IGST now preserved (Phase 2E.2), but Traditional DB lacks `sales_returns` schema & bridge endpoint |
| 12 | Credit Notes | `PARTIALLY COMPLETE` | **P1** | Standalone `Cr. Note (w/o Items)` is placeholder; `_get_sales_return_record` ignores Traditional mode & IGST; no AR knock-off |
| 13 | Customer Receipts | `PARTIALLY COMPLETE` | **P0** | Traditional allocation/reversal strong; `SaleInvoice.status='PAID'` vs `ReceiptAllocation` balance double-counts cash bills; Fast DB receipt settlement missing |
| 14 | Outstanding Balances | `PARTIALLY COMPLETE` | **P0/P1** | Reports view calls `traditional_getCustomerOutstanding("", ...)` causing failure; no 0-30/60/90+ ageing report |
| 15 | Invoice Printing & PDF | `PARTIALLY COMPLETE` | **P1** | POS PDF export calls legacy `PrintingService` bypassing `BillLayoutConfigService`; `_get_sales_return_record` Fast-only |
| 16 | Sales Reports | `BROKEN` | **P0** | `ReportingService` reads Fast DB only (no Traditional sales); client date filter compares `YYYY-MM-DD` vs `DD-MM-YYYY`; `customer_id=""` bug |

---

## 3. Detailed Register by Area

### 3.1 Traditional Billing (`BROKEN` — **P0**)
- **Current Implementation:** `#view-sales-voucher` (`index.html:1330-1555`) supports entering line items, computing totals client-side (`recalculateVoucherTotals`), and saving via `traditional_saveSaleInvoice` (`desktop/web_bridge.py:2952`) -> `TraditionalProductService.save_sale_invoice` (`services/traditional_product_service.py:1099-1129`).
- **Source Files & Functions:** `index.html:1330-1555`, `app.js:6744, 6850-6929, 7390, 7676-7817, 12667-12681`, `desktop/web_bridge.py:2933, 2952`, `services/traditional_product_service.py:686-691, 734-790, 1099-1129`.
- **Backend & DB Dependencies:** Traditional DB tables `sales_invoices`, `voucher_sequences`, `items`, `item_barcodes`, `accounts`, `companies`, `branches`, `audit_logs`, `voucher_numbering_configurations`.
- **Existing Tests:** `tests/traditional/test_traditional_sales_pricing.py`, `tests/traditional/test_traditional_e2e_integration_qa.py`, `tests/traditional/test_traditional_voucher_numbering.py`, `tests/test_traditional_sales_pricing_frontend.js`, `tests/test_separate_traditional_and_fast_billing.py`.
- **Missing Functionality & Defects:**
  1. `save_sale_invoice` never deducts stock (`StockBalance` / `StockMovement`) and never posts double-entry accounting journals (`TraditionalAccountingService.record_sales_journal`). (`test_traditional_sales_and_inventory_e2e` bypasses `save_sale_invoice` directly!)
  2. `save_sale_invoice:1116` hardcodes `status="PAID"` even on credit sales.
  3. Frontend `app.js:7390` allows price edits while `validate_invoice_items(strict_price=True)` (`686-691`) rejects any edited price.
  4. `handleSaveSalesVoucher` hardcodes `payment_method="CASH"` and drops `discount_percent` on new line arrays.
  5. `initSalesVoucherScreen` / `setupPartyAutocomplete` (`app.js:6744, 6929`) call Fast DB `searchCustomers`; `renderSalesRegister` (`7995`) & `openModifySaleInvoice` (`7741, 7954`) call Fast DB endpoints.
  6. Bottom toolbar buttons (`index.html:1534-1538`: `Vch. Detail`, `Master Detail`, `Party Dash Board`, `Hold Vch.`, `Update Discount`) have no element IDs or click handlers.
- **Business Decisions Required:** Permit price overrides on Traditional bills (role/range rules)? Default payment mode (`CASH` vs `CREDIT`)? Mandatory GL + stock atomicity on every saved `SaleInvoice`?
- **Acceptance Criteria:** Saving a Traditional `SaleInvoice` atomically allocates configured voucher number, deducts branch `stock_balances` & creates `SALE` `stock_movements`, posts balanced `SALE` journal in `journal_entries`, sets accurate `PAID`/`UNPAID` status & due balance, and lists/views cleanly in `#view-sales-list`.

### 3.2 Fast Billing (POS) (`PARTIALLY COMPLETE` — **P0/P1**)
- **Current Implementation:** Standalone POS viewport (`#view-fast-billing`) with barcode scan/debounce, qty steppers, line discount %, tender calc, cash modal, print/reprint, and today's history (`BillingService.create_sale_invoice` + `TaxService`).
- **Source Files & Functions:** `index.html:1560+`, `app.js:8346-9350, 11545-11640, 12018-12057, 12682-12716`, `desktop/web_bridge.py`, `services/billing_service.py`, `services/catalogue_service.py`, `services/inventory_service.py`.
- **Backend & DB Dependencies:** Fast DB `sales_vouchers`, `sales_voucher_items`, `payments`, `items`, `item_barcodes`, `stock_balances`, `stock_movements`, `company_configs`, `voucher_sequences`, `accounts`, `customer_category_discounts`, `daily_discount_configs`.
- **Existing Tests:** `tests/fast_billing/test_fast_billing_e2e_integration_qa.py`, `tests/test_fast_billing_ui_enhancements.py`, `tests/test_live_payment_and_discounts.py`, `tests/test_barcode_fast_billing.py`, `tests/test_separate_traditional_and_fast_billing.py`, `tests/test_p2e2_financial_rounding_standardization.py`.
- **Missing Functionality & Defects:**
  1. `triggerPosCheckout("SPLIT")` (`app.js:9207-9261`) immediately calls `finalizePosSale("SPLIT", payable, 0)` without opening a split-tender breakdown modal.
  2. `finalizePosSale` (`8432, 9336`) hardcodes `sale_type: "L/GST-18%"` and `series: "POS"`.
  3. `initPosCustomerSelector` (`8346-8348`) loads Traditional customers if `activeLoginMode === "traditional"` then submits their UUID into Fast DB `createSaleInvoice`.
  4. `heldBills` (`11607-11640`) is RAM-only (lost on restart/refresh) and drops customer/discount selection.
  5. `BillingService` queries (`billing_service.py:207, 222, 670, 675, 702, 705, 758, 772, 845, 900, 917, 932, 991`) mix raw `company_id` vs `actual_company_id` UUID.
- **Business Decisions Required:** Split-tender rules (cash+UPI/card combination & ref numbers), persistent vs session held bills, and whether POS must enforce strict `fast_billing` mode boundary.
- **Acceptance Criteria:** Split checkout records multi-row `payments` summing to `grand_total`; POS respects GST registration/tax config and customer mode isolation; all queries use `actual_company_id`.

### 3.3 Sales Invoices (Create, View, List) (`PARTIALLY COMPLETE` — **P0**)
- **Current Implementation:** Fast DB invoice CRUD/listing works (`create_sale_invoice`, `get_voucher_details`, `list_vouchers`); Traditional DB has `save_sale_invoice` only.
- **Source Files & Functions:** `app.js:5633-5645, 5874-5893, 6488-6508, 7676-8080`, `desktop/web_bridge.py:2933, 2952`, `services/billing_service.py:114-630`, `services/traditional_product_service.py:1099-1129`.
- **Existing Tests:** `tests/test_sales_invoice_rebuild.py`, `tests/test_p2b_voucher_workspaces.py`, `tests/test_p216_local_billing_workflow_validation.py`.
- **Missing Functionality & Defects:**
  1. Missing Traditional `listSalesInvoices` / `getSaleInvoice` bridge slots and UI routing (`renderSalesRegister` queries Fast DB only).
  2. `lookupDateSalesInvoices` (`app.js:5874-5893`) displays a hardcoded limitation placeholder instead of querying backend date range.
  3. `BillingService.get_voucher_details` (`billing_service.py:576-583`) falls back to querying `WHERE v.id = ? OR v.vch_no = ?` **without `company_id`** — tenant data leak risk!
  4. `sales_voucher_items` insert (`billing_service.py:381-403`) omits per-line CGST/SGST/IGST storage.
- **Business Decisions Required:** Confirm unified Sales Register schema/filters across Traditional and Fast modes.
- **Acceptance Criteria:** `get_voucher_details` strictly enforces `company_id` isolation; Traditional invoices appear in register, exact lookup, and date-range lookup; date queries work without placeholder errors.

### 3.4 Invoice Modification & Cancellation (`PARTIALLY COMPLETE` — **P0**)
- **Current Implementation:** Fast DB supports `modify_sale_invoice` (`billing_service.py:640-1013`) and explicitly forbids `delete_sale_invoice` (`1015-1024`).
- **Source Files & Functions:** `app.js:7741, 7954, 17224-17250`, `desktop/web_bridge.py:807-818`, `services/billing_service.py:640-1024`.
- **Existing Tests:** `tests/test_sales_invoice_rebuild.py` (`test_09`), `tests/test_p2b_voucher_workspaces.py`. Zero cancellation tests.
- **Missing Functionality & Defects:**
  1. No invoice cancellation (`sales_vouchers.is_cancelled` / `sales_invoices.status = 'CANCELLED'`) exists anywhere in services, bridge, or UI.
  2. Traditional Invoice Modification is missing (`openModifySaleInvoice` calls Fast DB).
  3. No guard preventing modification/cancellation when `ReceiptAllocation` or linked `SalesReturn` records already exist.
- **Business Decisions Required:** Define GST cancellation policy (void with `is_cancelled=1` + stock/GL reversal vs credit note only) and lock rules when receipts/returns exist.
- **Acceptance Criteria:** Cancelled invoices are marked `is_cancelled=1`, excluded from revenue/GST/returns, reverse stock & GL journals cleanly, preserve sequential numbering gaps, and block invalid edits after receipt allocation or full return.

### 3.5 Quotations & Orders (`MISSING` — **P2**)
- **Current Implementation:** Not implemented anywhere in UI, navigation, bridge, services, or DB schemas.
- **Business Decisions Required:** Confirm whether Quotations / Estimates / Proforma Invoices / Sales Orders (with or without stock reservation) are part of V2 launch or V3 roadmap.
- **Acceptance Criteria:** (If in scope) Quote/Order CRUD, optional stock reservation toggle, and one-click conversion into Sales Invoice preserving customer/pricing/line items.

### 3.6 Customer Selection (`PARTIALLY COMPLETE` — **P0**)
- **Current Implementation:** Fast DB `accounts` managed by `AccountService`; Traditional DB `accounts` managed by `TraditionalCustomerService`; `setupPartyAutocomplete` (`app.js:6744`) and `initPosCustomerSelector` (`8346`).
- **Existing Tests:** `tests/traditional/test_traditional_customer_service.py`, `tests/test_permanent_party_masters.py`, `tests/test_sales_invoice_rebuild.py` (`test_01`–`test_05`).
- **Missing Functionality & Defects:** `view-sales-voucher` queries Fast DB `searchCustomers` even in Traditional mode; POS populates Traditional IDs into Fast checkout; Interstate vs Walk-in Cash rejection differs between modes.
- **Business Decisions Required:** Confirm walk-in Cash vs mandatory customer master thresholds (e.g., ₹50,000+ B2C / all I/GST invoices).
- **Acceptance Criteria:** Both Traditional Sales and Fast POS query their respective active database customer masters cleanly and enforce identical unregistered/inter-state party rules.

### 3.7 Product Selection (`PARTIALLY COMPLETE` — **P1**)
- **Current Implementation:** Voucher item autocomplete (`app.js:7151`) and POS search modal (`11545, 12008`) backed by `CatalogueService` (Fast) and `TraditionalProductService` (Traditional).
- **Existing Tests:** `tests/test_product_selection_and_management.py`, `tests/traditional/test_traditional_product_service.py`, `tests/traditional/test_traditional_sales_pricing.py`.
- **Missing Functionality & Defects:** `validate_invoice_items` (`strict_price=True`) contradicts editable `.vch-price-input`; `unit_conversions` table (`db/migrations/003:270`) is unused during sales line entry; Traditional `view-sales-voucher` autocomplete alignment needs mode verification.
- **Business Decisions Required:** Multi-UOM selling units vs base unit only in V2; price edit policy per role.
- **Acceptance Criteria:** Mode-isolated product search shows live stock, HSN, and authoritative price; optional UOM conversion accurately scales stock deduction.

### 3.8 Barcode Scanning (`PARTIALLY COMPLETE` — **P1**)
- **Current Implementation:** Complete in Fast POS (`BarcodeService` for `AB` internal Code-128 & EAN-13/UPC-A/EAN-8 validation + `MobileScannerService` with 800ms debounce + `CatalogueService.get_cashier_item_by_barcode`); Traditional backend has `TraditionalProductService.generate_barcode` (`AM` format) & `lookup_product`.
- **Existing Tests:** `tests/test_barcode_fast_billing.py`, `tests/test_automatic_barcode_generator.py`, `tests/test_mobile_scanner_and_demo_products.py`, `tests/traditional/test_traditional_product_service.py`.
- **Missing Functionality & Defects:** `MobileScannerService.handle_barcode_received` (`662-663`) only queries Fast DB `catalogue_service.find_by_barcode`.
- **Business Decisions Required:** Confirm if LAN mobile barcode scanning must support Traditional Sales Voucher entry.
- **Acceptance Criteria:** Mobile and HID scanners route cleanly to active DB lookup (`Fast` vs `Traditional`).

### 3.9 Pricing & Discounts (`PARTIALLY COMPLETE` — **P0/P1**)
- **Current Implementation:** Fast DB computes line discounts (`customer_category_discounts`, `daily_discount_configs`, manual override via `calculate_authoritative_discount`) and inclusive/exclusive GST (`TaxService`). Traditional DB has flat item `selling_price`, `mrp`, `min_sales_price`.
- **Existing Tests:** `tests/test_live_payment_and_discounts.py`, `tests/test_low_stock_and_customer_discounts.py`, `tests/test_tax_service.py`.
- **Missing Functionality & Defects:** Traditional `calculate_invoice_totals` ignores `is_tax_inclusive` and per-item tax rates; Traditional lacks `customer_category_discounts` & `daily_discount_configs`; `handleSaveSalesVoucher` drops `discount_percent`; `Update Discount` button (`index.html:1538`) has no listener; `is_tax_inclusive` flag not sent by JS UI.
- **Business Decisions Required:** Enable customer-tier/daily/bill-level discounts in Traditional Billing? Enforce `min_sales_price <= rate <= mrp` warnings/blocks? Wire `default_tax_mode` (`inclusive`/`exclusive`) across UI & backends?
- **Acceptance Criteria:** Sales UI reflects configured tax-inclusive/exclusive pricing accurately, submits line discounts without dropping them, and matches backend `TaxService` / `TraditionalProductService` totals down to the paise.

### 3.10 GST & Non-GST Billing (`PARTIALLY COMPLETE` — **P0**)
- **Current Implementation:** Fast DB supports Intra-state CGST+SGST, Inter-state IGST, Exempt `0%` via `TaxService`. Traditional DB parses header `sale_type` string only.
- **Existing Tests:** `tests/test_gst_tax_configuration.py`, `tests/test_tax_service.py`, `tests/traditional/test_traditional_sales_pricing.py`.
- **Missing Functionality & Defects:** Traditional `calculate_invoice_totals` overrides individual item tax slabs with header `sale_type`; POS hardcodes `sale_type: "L/GST-18%"`; `sales_voucher_items` lacks explicit CGST/SGST/IGST columns; `enforce_hsn` and Registration Type (`Composition` / `Unregistered` -> "Bill of Supply") are not enforced on invoice save.
- **Business Decisions Required:** Multi-slab mixed-tax invoices on Traditional bills vs single header tax rate; Composition / Bill of Supply rules; HSN enforcement thresholds.
- **Acceptance Criteria:** Mixed tax-rate items (0%/5%/12%/18%/28%) compute and store accurate per-line CGST/SGST/IGST in both modes, and Registration Type controls tax suppression and invoice title.

### 3.11 Sales Returns (`PARTIALLY COMPLETE` — **P0**)
- **Current Implementation:** Fast DB `#view-sales-return` & `BillingService.create_sales_return` enforce invoice/company/branch/cancelled checks, cumulative line quota validation (`audit_logs` + `sales_return_items`), manager-authorized ad-hoc returns, saleable stock restoration, double-entry journal reversal, and (as of Phase 2E.2) `Decimal` `ROUND_HALF_UP` + `IGST` preservation.
- **Source Files & Functions:** `app.js:14695-15310`, `services/billing_service.py:1048-1457`, `services/traditional_inventory_service.py:846-960`.
- **Existing Tests:** `tests/test_p2d3_sales_return_workspace.py`, `tests/test_p2d3_cumulative_return_enforcement.py`, `tests/test_p2e2_financial_rounding_standardization.py`.
- **Missing Functionality & Defects:** Traditional DB has **no `sales_returns`/`sales_return_items` schema** or bridge endpoint (`TraditionalInventoryService.record_sales_return` is isolated & unexposed); Fast DB Sales Return does not reduce unpaid receivable balance / link refund payout in `payments`.
- **Business Decisions Required:** Cash refund payout vs credit-balance adjustment for credit bills; Traditional Sales Return schema & migration approval.
- **Acceptance Criteria:** Both Fast and Traditional modes support invoice-linked & authorized ad-hoc returns with cumulative quota enforcement, accurate CGST/SGST/IGST reversal, stock restoration, and AR credit note ledger impact.

### 3.12 Credit Notes (`PARTIALLY COMPLETE` — **P1**)
- **Current Implementation:** Inventory sales returns are formatted and printed as `"CREDIT NOTE"` (`services/voucher_print_service.py:286-382`). Standalone `Cr. Note (w/o Items)` (`js/navigation.js:221-233`) is a placeholder.
- **Missing Functionality & Defects:** Non-inventory Credit Note (price diff / volume rebate) is `MISSING`; `_get_sales_return_record` ignores Traditional DB & IGST (`igst = 0.0`); Credit Notes cannot be knocked off in Customer Receipts.
- **Business Decisions Required:** Scope & GST rules for financial Credit Notes without stock movement and AR settlement knock-off.
- **Acceptance Criteria:** Credit Note print supports IGST & Traditional DB; (if approved) financial Cr. Note creates GST-compliant AR credit applicable in `CustomerReceipt`.

### 3.13 Customer Receipts (`PARTIALLY COMPLETE` — **P0**)
- **Current Implementation:** Traditional DB `TraditionalPaymentService` + `#view-customer-receipt` supports bill-by-bill allocations, over-allocation blocking, idempotency, closed-period lock, on-account advances, and managerial reversal.
- **Source Files & Functions:** `app.js:17495-18000`, `desktop/web_bridge.py`, `services/traditional_payment_service.py`, `services/traditional_accounting_service.py`.
- **Existing Tests:** `tests/traditional/test_traditional_customer_receipts.py`, `tests/traditional/test_traditional_web_bridge_payments.py`, `tests/traditional/test_traditional_e2e_integration_qa.py`.
- **Missing Functionality & Defects:** `TraditionalProductService.save_sale_invoice` sets `status="PAID"` without creating a `CustomerReceipt`/`ReceiptAllocation` or GL entry, causing `get_customer_outstanding` (`grand_total - ReceiptAllocation`) to treat linked cash bills as unpaid! Fast DB lacks post-sale receipt recovery for `CREDIT` invoices.
- **Business Decisions Required:** Auto-create settled receipt or exclude `CASH` bills from open AR allocations in `TraditionalPaymentService`; add Fast DB receipt collection workflow.
- **Acceptance Criteria:** `CASH` Traditional sales auto-settle GL & AR (`outstanding=0.00`), `CREDIT` sales appear open for receipt allocation, and Fast DB `CREDIT` bills support receipt collection.

### 3.14 Outstanding Balances (`PARTIALLY COMPLETE` — **P0/P1**)
- **Current Implementation:** Traditional `#view-customer-outstanding` (`traditional_listCustomersOutstanding` / `get_receivables_report`) & `TraditionalAccountingService.get_general_ledger` work when called directly.
- **Missing Functionality & Defects:** Broken call in `#view-reports` (`app.js:9713-9714` calls `traditional_getCustomerOutstanding("", asOfDate, ...)` which fails validation); zero `0-30 / 31-60 / 61-90 / 90+` ageing buckets; no Customer Statement UI for Fast DB `CREDIT` sales.
- **Business Decisions Required:** Ageing bucket thresholds (invoice date vs `payment_terms` due date).
- **Acceptance Criteria:** `#view-reports` calls `traditional_listCustomersOutstanding`, ageing analysis accurately buckets open invoices, and party statement drill-down renders chronological invoice/return/receipt rows.

### 3.15 Invoice Printing & PDF (`PARTIALLY COMPLETE` — **P1**)
- **Current Implementation:** `VoucherPrintService` + `BillLayoutConfigService` + `PaperConfigService` render configurable A4/A5/58mm/80mm PDFs & thermal text; legacy POS print uses `PrintingService` & browser `window.print()`.
- **Existing Tests:** `tests/test_sales_purchase_print.py`, `tests/test_paper_configuration.py`, `tests/test_bill_layout_configuration.py`, `tests/test_invoice_alignment_and_print_layout.py`, `tests/test_pdf_generation_authentication.py`.
- **Missing Functionality & Defects:** POS PDF export (`app.js:11471, 12072`) calls legacy `generatePdfInvoice` bypassing configured layouts; `_get_sales_return_record` (`voucher_print_service.py:286-382`) ignores Traditional mode and IGST; direct OS raw printer spooling absent.
- **Acceptance Criteria:** All sales & return print/PDF flows honor saved Paper + Bill Layout configurations in both modes and display CGST/SGST/IGST accurately.

### 3.16 Sales Reports (`BROKEN` — **P0**)
- **Current Implementation:** `#view-reports` (`app.js:9461-9850`) + `ReportingService` (`services/reporting_service.py:11-102`) provide `daily_sales`, `payment_summary`, `gst_summary`, `gross_profit`, and Customer Outstanding.
- **Existing Tests:** `tests/test_p2d4_reports_dashboard.py`, `tests/traditional/test_traditional_dashboard.py`.
- **Missing Functionality & Defects:**
  1. `ReportingService` ONLY queries Fast DB `sales_vouchers` — Traditional `sales_invoices` are completely invisible!
  2. `ReportingService` ignores `fromDate`/`toDate`; `app.js:9820-9821` compares `<input type="date">` `YYYY-MM-DD` strings lexicographically against `DD-MM-YYYY` strings!
  3. `#view-reports` calls `traditional_getCustomerOutstanding("", ...)` (`app.js:9713-9714`).
  4. Missing GSTR-1 (B2B / B2C / HSN summary), item-wise sales, and ageing reports.
- **Business Decisions Required:** Required GST GSTR-1 export formats (JSON/CSV) and Traditional vs Fast unified reporting schema.
- **Acceptance Criteria:** Reports are mode-aware (`Fast` vs `Traditional`), SQL date-range filtering normalizes dates accurately, Customer Outstanding report loads cleanly, and GSTR-1 B2B/B2C/HSN breakdown matches invoice totals to 0.00.
