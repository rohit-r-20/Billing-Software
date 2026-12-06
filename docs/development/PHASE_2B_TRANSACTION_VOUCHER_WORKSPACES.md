# Phase 2B — Transaction Voucher Modify Selection Workspaces: Technical Documentation

**Anti-Matrix Billing V2**  
**Component**: Traditional Billing Workspace Subsystem  
**Phase**: 2B  
**Date**: November 2026  

---

## 1. Overview

Phase 2B completes the implementation of dedicated, desktop-style Modify Selection Workspaces for all four primary Traditional Billing transaction modules:
- **Sales Invoicing** (`view-select-sales-modify` / `ws-select-sales-modify`)
- **Purchase Entry** (`view-select-purchase-modify` / `ws-select-purchase-modify`)
- **Customer Receipt** (`view-select-receipt-modify` / `ws-select-receipt-modify`)
- **Supplier Payment** (`view-select-payment-modify` / `ws-select-payment-modify`)

The implementation builds on the Phase 2 `WorkspaceManager` dynamic multi-tab architecture and adheres to the classic desktop ERP interaction paradigm established in Phase 2A.

---

## 2. The Two-Row ERP Layout Specification

Each Modify Selection screen contains an exact two-row card designed for rapid keyboard-driven operation:

1. **Row 1 — Exact Voucher / Bill Number Lookup**:
   - Label: `Bill / Voucher Number` (or module equivalent e.g., `Invoice / Bill Number` / `Purchase Voucher Number`).
   - Input: Text input field styled with `.two-row-input`.
   - Action Button: `Open Voucher` (`.two-row-btn-primary`).
   - Behavior:
     - Pressing `Enter` in the text field or clicking the button triggers exact voucher retrieval.
     - Automatically trims leading/trailing whitespace and performs case-insensitive resolution.
     - On successful retrieval, opens the voucher in a dedicated tab (`[Edit Sale: <VchNo>]`, `[Edit Purchase: <VchNo>]`, `[View Receipt: <VchNo>]`, `[View Payment: <VchNo>]`).
     - The selection workspace tab remains open so the user can easily return and open or search for another voucher.
     - If not found, renders a visible inline `.selection-feedback-banner.selection-feedback-error` (`Voucher '<VchNo>' not found. Please verify the number and try again.`). No intrusive alert popups.

2. **Row 2 — Date-Based Voucher Lookup**:
   - Label: `Voucher Date` (or `Bill Date`).
   - Input: Date picker (`type="date"`) styled with `.two-row-date`. Defaults to current date (`yyyy-mm-dd`).
   - Action Button: `Find All` (`.two-row-btn-secondary`).
   - Behavior:
     - Pressing `Enter` in the date field or clicking the button queries all vouchers matching the selected date.
     - Opens a dedicated date results tab (`[Sales: <Date>]`, `[Purchases: <Date>]`, `[Receipts: <Date>]`, `[Payments: <Date>]`).
     - Displays an ERP tabular list: Voucher Number, Date, Party Name, Amount (₹), Payment Status / Method, and an `Open Voucher` action button.
     - Clicking `Open Voucher` on any row opens that specific voucher in its dedicated workspace tab.
     - If no vouchers exist for the date, displays a clear `.date-results-empty-state` message.

---

## 3. Strict Boundary Rules & Friend Ownership Compliance

- **Friend 1 (Sales Backend)**:
  `services/billing_service.py` currently features `list_vouchers` with a fixed `LIMIT 100` and no date filter parameters. In strict compliance with change-control boundaries, no fake latest-100 data was returned and Friend 1's backend was not edited. Instead, the UI displays an informational banner explaining the backend requirement: `billing_service.list_vouchers_filtered(company_id, from_date, to_date)`.
- **Friend 2 (Purchase Backend)**:
  `services/purchase_service.py` was preserved untouched.
- **Friend 3 (Configuration)**:
  `core/configuration.py` was preserved untouched.
- **Fast Billing**:
  Fast Billing POS screen layouts and workflows were not modified.
- **Database Safety**:
  Live databases (`data/anti_matrix_billing.db`, `data/traditional_billing.db`) were never touched during testing; all test and capture workflows run against disposable temporary SQLite copies.

---

## 4. Key Functions and View Mappings

### View Identifiers and Default Metadata
- `view-select-sales-modify`: `ws-select-sales-modify` ("Modify Sales Voucher")
- `view-select-purchase-modify`: `ws-select-purchase-modify` ("Modify Purchase Voucher")
- `view-select-receipt-modify`: `ws-select-receipt-modify` ("Modify Customer Receipt")
- `view-select-payment-modify`: `ws-select-payment-modify` ("Modify Supplier Payment")
- `view-date-results`: `ws-date-results` ("Transaction Date Results")
- `view-voucher-detail-workspace`: `ws-voucher-detail` ("Voucher Detail")

### Core Navigation and Lookup APIs (Exposed on `window`)
- `openModifySalesWorkspace()`
- `openModifyPurchaseWorkspace()`
- `openModifyCustomerReceipt()`
- `openModifySupplierPayment()`
- `lookupExactSalesInvoice(vchNo)`
- `lookupExactPurchaseVoucher(vchNo)`
- `lookupExactCustomerReceipt(vchNo)`
- `lookupExactSupplierPayment(vchNo)`
- `lookupDateSalesInvoices(targetDate)`
- `lookupDatePurchaseVouchers(targetDate)`
- `lookupDateCustomerReceipts(targetDate)`
- `lookupDateSupplierPayments(targetDate)`
- `openDateResultsWorkspace(records, title, type, date)`
- `openVoucherDetailWorkspace(voucherData, voucherType)`

---

## 5. Verification Assets

- **Integration Test Suite**: `tests/test_p2b_voucher_workspaces.py` (17 tests, 100% pass rate).
- **Screenshots**:
  - `docs/screenshots/screenshot_sales_modify_selection.png`
  - `docs/screenshots/screenshot_purchase_modify_selection.png`
  - `docs/screenshots/screenshot_receipt_modify_selection.png`
  - `docs/screenshots/screenshot_payment_modify_selection.png`
  - `docs/screenshots/screenshot_date_results_vouchers.png`
  - `docs/screenshots/screenshot_date_results_empty.png`
  - `docs/screenshots/screenshot_opened_voucher_tab.png`
  - `docs/screenshots/screenshot_multiple_transaction_tabs.png`
