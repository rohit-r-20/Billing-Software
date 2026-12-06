# Phase 2C — Standalone Full-Page Workspaces Architecture & Implementation

## Overview

Phase 2C completes the transformation of Traditional Billing in **Anti-Matrix Billing V2** from an inline-rendered dashboard form model into a **standalone full-page application experience**.

When users select operations such as Account Master → Add, Item Master → Modify, Sales Modify Selection, or Accounting Reports, the form is no longer cramped inside the ERP dashboard shell next to the left sidebar and top header. Instead, each operation takes over the entire viewport as a dedicated standalone screen with its own utility navbar, navigation stack, and multi-tasking workspace tabs.

---

## 1. Key Design & Technical Deliverables

### A. Full-Page Viewport Layout
- **Hidden Chrome**: When an operation screen is active (`STANDALONE_OPERATION_SCREENS`), `.in-standalone-page` is applied to `#alpha-app-shell`:
  - `#alpha-sidebar` is hidden (`display: none !important`).
  - `#alpha-top-header` is hidden (`display: none !important`).
  - `#alpha-tabs-bar` is hidden (`display: none !important`).
- **Expanded Main Viewport**: `.alpha-main-viewport.standalone-mode` expands to `width: 100% !important; height: calc(100% - 46px) !important; padding: 0 !important;` with vertical scrolling.
- **Responsive Zoom Containment**: Avoids fixed `100vw` declarations, ensuring complete containment without horizontal overflow across all zoom levels (0.7x to 1.5x) managed by `ZoomController`.

### B. Dedicated Standalone Page Navbar (`#standalone-page-navbar`)
A compact 46px utility bar placed at the top of standalone screens providing:
1. **Back Button (`#btn-standalone-back`)**:
   - Displays `← Dashboard` when returning directly to the main ERP dashboard, or `← Back` when navigating between stacked operations.
   - Guarded by unsaved-changes confirmation.
2. **Breadcrumb & Category Titles**:
   - Category badge (`#standalone-page-category`) indicating ERP module (e.g., `ACCOUNTS MASTER`, `INVENTORY MASTER`, `SALES`, `PURCHASE`).
   - Operation title (`#standalone-page-title`) showing the active screen name (e.g., `Add New Account`, `Modify Transaction`).
3. **Multi-Tasking Workspace Tabs (`#standalone-workspace-tabs`)**:
   - Integrated tab pills synchronized with `WorkspaceManager`.
   - Operators can seamlessly click between concurrent open forms (e.g., switching between an active Sales voucher, an Account Add form, and an Item Modify screen) without losing input state.
4. **Context Badge (`#standalone-context-pill`)**:
   - Displays the active company, branch, and financial year (e.g., `ANTI MATRIX | MAIN BRANCH | 2024-2025`).
5. **Close Button (`#btn-standalone-close`)**:
   - Closes the active workspace tab.
   - If unsaved changes are present, prompts the user before discarding.

### C. Navigation History Stack
- `standaloneNavHistory`: Array managing visited screen IDs.
- `navigateBack()`: Pops previous screen from history and navigates back. If the stack is empty, safely routes to `view-dashboard`.
- Loop Prevention: `isNavigatingBack` flag prevents circular re-entry into the history stack during backwards navigation.

### D. Unsaved Changes Guard
- `WorkspaceManager.hasUnsavedChanges(ws)`: Inspects active form inputs, selects, and textareas. If modified from initial values, warns the operator via `window.confirm`.
- Bound to `#btn-standalone-back`, `#btn-standalone-close`, `Escape`, `Alt+Left`, and in-page close/quit buttons.

### E. POS Mode Isolation
- Fast Billing POS (`#view-fast-billing`) remains completely isolated. Traditional Billing standalone navigation state has zero effect on the POS checkout screen.

---

## 2. Operation Screen Coverage (28 Screens)

1. **Accounts Master**: `view-add-account-master`, `view-modify-account-master`, `view-account-master-list`
2. **Item Master**: `view-add-item-master`, `view-modify-item-master`, `view-item-master-list`
3. **Supplier Master**: `view-supplier-master`
4. **Sales**: `view-sales-voucher`, `view-sales-modify-selection`, `view-sales-date-results`, `view-sales-voucher-details`, `view-sales-list`
5. **Purchase**: `view-purchase-entry`, `view-purchase-modify-selection`, `view-purchase-date-results`, `view-purchase-voucher-details`, `view-purchase-list`
6. **Customer Receipts**: `view-customer-receipt-entry`, `view-receipt-modify-selection`, `view-receipt-date-results`, `view-receipt-voucher-details`, `view-customer-receipt-list`
7. **Supplier Payments**: `view-supplier-payment-entry`, `view-payment-modify-selection`, `view-payment-date-results`, `view-payment-voucher-details`, `view-supplier-payment-list`
8. **Inventory & Accounting**: `view-stock-summary`, `view-stock-adjustments`, `view-day-book`, `view-accounts-receivable`, `view-accounts-payable`, `view-reconciliation`
9. **Configuration**: `view-paper-and-hardware-configuration`

---

## 3. Test & Verification Results

### Automated Test Suite
- `tests/test_p2c_standalone_workspaces.py`: **10 passed in 9.34s**
  - `test_01_standalone_mode_layout_and_elements`
  - `test_02_navbar_breadcrumbs_and_title`
  - `test_03_navigation_history_back_to_dashboard`
  - `test_04_navbar_close_button_closes_workspace`
  - `test_05_keyboard_escape_navigates_back`
  - `test_06_in_page_close_buttons_work`
  - `test_07_unsaved_changes_confirmation_guard`
  - `test_08_multitasking_standalone_tabs`
  - `test_09_all_operations_trigger_standalone_mode`
  - `test_10_fast_billing_isolation_intact`

### Full Phase 2 Regression Suites
- `tests/test_p2_workspace_tabs.py` (10 tests)
- `tests/test_p2a_master_workspaces.py` (11 tests)
- `tests/test_p2b_voucher_workspaces.py` (16 tests)
- `tests/test_p2c_standalone_workspaces.py` (10 tests)
- **Total: 47 passed in 24.37s**

### UI Zoom Containment & Standalone Validators
- `tests/test_audit_ui_rectifications.py` + `tests/test_global_zoom_controller.py`: **29 passed** (0.7x, 1.0x, 1.1x, 1.3x, 1.5x zoom containment confirmed without blowout).
- `tests/test_p29_gui_smoke.py`: **Passed** (disposable GUI isolation).
- `tests/test_p29a_stock_ledger_ui.py`: **Passed** (stock ledger modal & row verification).

### Database Hashes
```
bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd  data/anti_matrix_billing.db
bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3  data/traditional_billing.db
```
Both databases remained 100% read-only and unwritten throughout all tests and screenshot generation.
