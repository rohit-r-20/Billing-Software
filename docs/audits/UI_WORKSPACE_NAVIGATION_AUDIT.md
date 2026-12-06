# UI Redesign — Phase 1: Navigation and Workspace Architecture Audit

**Project**: Anti-Matrix Billing V2  
**Date**: 2026-11-21  
**Audit Purpose**: Architectural analysis and technical blueprint for a dedicated desktop-style workspace for Add, Modify, and List operations for Masters and Transaction Vouchers.  
**Reference Design**: Legacy Item Master Add screen (`media_1793716702756_a9abcc0a.jpg`) and current Alpha Billing shell.  
**Execution Mode**: READ-ONLY Audit & Blueprint (Zero implementation modifications).  

---

## 1. Existing Tab and Workspace Architecture

### 1.1 Current Application Tab Strip (`#app-tabs-bar`)
The existing application tab bar is defined in `index.html` (lines 146–168) and managed in `app.js` (lines 1775–1840):
- **DOM Container**: `<nav class="alpha-app-tabs-bar" id="app-tabs-bar">` containing `<div class="alpha-tabs-list" id="alpha-tabs-list">`.
- **Current Limitation**: The tab strip is hardcoded to support only **two macro-billing modes**:
  1. `tab-btn-traditional` ("Traditional Billing", badge "Dashboard")
  2. `tab-btn-fast-billing` ("Fast Billing", badge "Cashier POS")
- **State Handling**: Managed by a simple JavaScript `Set` (`openTabs = new Set(["traditional"])`). Switching between tabs invokes `activateBillingTab(tabKey)` which restores the last known screen in that mode (`lastTraditionalScreen` or `lastFastBillingScreen`).
- **Styling (`styles.css` lines 4815–4920)**: High-quality desktop CSS already exists for `.alpha-tab-btn`, `.tab-icon`, `.tab-badge`, and `.tab-close`, but is presently constrained to the two static buttons.

### 1.2 Viewport & Screen Switching Mechanism (`showScreen`)
- **Container**: `<main class="main-content" id="main-content">` contains 27 static `<section class="screen-view">` elements.
- **Switching Logic**: `showScreen(screenId)` iterates over all 27 views, toggling `.classList.toggle("active", view.id === screenId)`.
- **Architectural Bottleneck**:
  - Navigation is **single-instance and viewport-destructive**.
  - Navigating to "Account Master Add", "Item Master Add", or "Sales Tax Invoice" completely replaces the active view in place.
  - If an operator is halfway through entering an Item Master or a 15-item Sales Voucher and clicks the menu to check an account balance or stock summary, the active form is hidden and often wiped by initialization routines upon return.
  - Forms are rendered inline in the single main view container rather than inside independent, state-preserving workspace tabs.

---

## 2. Current Add/Modify/List Navigation Flow

The primary sidebar and menu hierarchy is driven by `js/navigation.js` via `PRIMARY_NAV_CONFIG`:

```
1. Company (Edit Company, Close Company)
2. Administration
   ├── Masters (Accounts) ── [Add] | [Modify] | [List]
   ├── Item Master ────────── [Add] | [Modify] | [List]
   └── Configuration, Users, Mobile App, Utilities, etc.
3. Transaction
   ├── Sales ─────────────── [Add] | [Modify] | [List]
   ├── Purchase ──────────── [Add] | [Modify] | [List]
   ├── Payment ───────────── [Add] | [Modify] | [List]
   └── Receipt ───────────── [Add] | [Modify] | [List]
4. Display, 5. Printing, 6. Housekeeping, 7. Help, 8. Add-on
```

### Current Dispatch Behaviors:
1. **"Add" Operations**:
   - `sub-mast-add` -> `open-view` -> `view-add-account-master`
   - `sub-item-add` -> `open-view` -> `view-add-item-master`
   - `sub-sales-add` -> `open-view` -> `view-sales-voucher`
   - `sub-purchase-add` -> `open-view` -> `view-purchase-entry`
   - `sub-tx-receipt` -> `open-view` -> `view-customer-receipt`
   - `sub-tx-payment` -> `open-view` -> `view-supplier-payment`
   - *Flow*: Directly calls `showScreen(targetView)`, wiping whatever was previously displayed.
2. **"Modify" Operations**:
   - Currently dispatches `action: "open-modal"`:
     - `sub-mast-modify` -> `modal-select-account-modify`
     - `sub-item-modify` -> `modal-select-item-modify`
     - `sub-sales-modify` -> `modal-select-sales-modify`
     - `sub-purchase-modify` -> `modal-select-purchase-modify`
   - *Flow*: Pops up a floating modal overlay (`.modal-overlay`) with a search box and table, loads all records via backend list methods, filters in client-side memory, and upon selection, closes the modal and calls `showScreen()` to load the edit view.
   - *Limitation*: No dedicated 2-row selection screen (Voucher No / Date) exists for transactions; everything is loaded into an ad-hoc table dialog.
3. **"List" Operations**:
   - `sub-mast-list` -> `open-view` -> `view-account-list`
   - `sub-item-list` -> `open-view` -> `view-items-list`
   - `sub-sales-list` -> `open-view` -> `view-sales-list`
   - `sub-purchase-list` -> `open-view` -> `view-purchase-list`
   - *Flow*: Replaces the entire viewport with the list table.

---

## 3. Master Versus Transaction Workflow Differences

| Dimension | Master Workflows (Account / Item) | Transaction Voucher Workflows (Sales / Purchase / Receipt / Payment) |
|-----------|-----------------------------------|----------------------------------------------------------------------|
| **Entity Nature** | Static/Entity Master Records | Sequential Financial & Commercial Documents |
| **Primary Identifiers** | Account Name/Code; Item Name/Barcode/SKU | Sequential Voucher Number (`vch_no`, `voucher_number`) & Date |
| **Add Behavior** | Opens blank master card. Enforces non-duplicate name/code/barcode. | Previews next sequential voucher number; initializes document date to current system date. |
| **Modify Entry Behavior** | Search & select by Master Identifier (Code, Name, Barcode). Opens dedicated edit tab. | **Dedicated 2-Row Selection Workspace**:<br>• **Row 1**: Bill/Voucher No input.<br>• **Row 2**: Date input.<br>• Submitting Row 1 opens exact voucher tab.<br>• Submitting Row 2 opens date-results list tab. |
| **Visual Architecture (Screenshot 2 Reference)** | **Desktop Grouped Workspace**:<br>• Top Ribbon: `<- Back`, `Title: Edit Product: <Name>`, `View List (F5)`, `Save (F2)`.<br>• Grouped Box Sections: Identity, Unit & Stock Details, Taxes & HSN, Pricing & Costs, Discounts & Margin, Description, Notes.<br>• Bottom Toolbar: `+ New`, `List (F5)`, `Save (F2)`, `Cancel (Esc)`. | **Desktop Tabbed Voucher**:<br>• Header: Voucher No, Date, Series, Cash/Credit, Party Master.<br>• Line Items Grid: Item, Qty, Unit, Price, Discount, Tax, Total.<br>• Footer: Sundries, Round-off, Grand Total, Payment Tender, Print. |
| **Tab Multiplicity** | An operator may have multiple master tabs open simultaneously (e.g. Account Master "Bhavani Traders" and Item Master "Odonil 50g"). | Multiple voucher tabs can remain open concurrently (e.g. Sales Voucher #001, Purchase Voucher #PUR-004). |

---

## 4. Existing Bill-Number and Date Retrieval Capabilities

An inspection of the backend services and PyQt `BackendBridge` reveals the following capabilities:

### A. Sales Vouchers (`sales_vouchers`)
- **Exact Bill/Voucher Number Lookup**:
  - `desktop/web_bridge.py` method: `getVoucherDetails(company_id, vch_id)`.
  - Service method: `billing_service.get_voucher_details(auth_cid, voucher_id_or_no)` (Lines 564–574).
  - Implementation:
    ```sql
    SELECT v.*, c.name as company_name, c.gstin as company_gstin, c.state as company_state
    FROM sales_vouchers v
    LEFT JOIN companies c ON c.id = v.company_id
    WHERE (v.company_id = ? OR c.code = ?) AND (v.id = ? OR v.vch_no = ?);
    ```
  - **Verdict**: **100% Supported natively**. Passing `vch_no` (e.g. `"INV-2026-000001"` or `"001"`) directly retrieves the complete voucher and line items.
- **Date-Based Voucher Retrieval**:
  - `billing_service.list_vouchers(company_id, limit=100)` only retrieves the last 100 vouchers ordered by `created_at DESC`.
  - `billing_service.get_today_sales_history(company_id, branch_id)` is server-enforced to `CURRENT_DATE` only.
  - **Verdict**: **Partially Missing**. No backend method currently accepts an arbitrary historical `vch_date` parameter for Sales. Client-side filtering of the top 100 vouchers will miss older records.

### B. Purchase Vouchers (`purchase_vouchers`)
- **Exact Bill/Voucher Number Lookup**:
  - `desktop/web_bridge.py` method: `getPurchaseVoucherDetails(company_id, voucher_id)`.
  - Service method: `purchase_service.get_purchase_voucher_details(auth_cid, voucher_id)` (Lines 1611–1625).
  - Implementation:
    ```sql
    WHERE pv.company_id = ? AND (pv.id = ? OR pv.vch_no = ?);
    ```
  - **Verdict**: **100% Supported natively**. Passing `vch_no` (e.g. `"PUR-000001"`) retrieves the complete purchase voucher.
- **Date-Based Voucher Retrieval**:
  - `desktop/web_bridge.py` method: `listPurchaseVouchersFiltered(company_id, search, from_date, to_date, supplier_id, status)`.
  - Service method: `purchase_service.list_purchase_vouchers(company_id, from_date=..., to_date=...)`.
  - **Verdict**: **100% Supported natively**. Passing `from_date=target_date, to_date=target_date` returns all matching vouchers.

### C. Customer Receipts (`customer_receipts`)
- **Exact Voucher Number Lookup**:
  - `traditional_getCustomerReceipt(receipt_id)` queries strictly `CustomerReceipt.id == receipt_id` (UUID only).
  - However, `traditional_listCustomerReceipts(search=vch_no)` searches `CustomerReceipt.voucher_number.ilike(search)`.
  - **Verdict**: **Workable via search query**, but lacks single-record lookup by `voucher_number` on `traditional_getCustomerReceipt`.
- **Date-Based Voucher Retrieval**:
  - `traditional_listCustomerReceipts(from_date=target_date, to_date=target_date)` directly queries `CustomerReceipt.receipt_date`.
  - **Verdict**: **100% Supported natively**.

### D. Supplier Payments (`supplier_payments`)
- **Exact Voucher Number Lookup**:
  - `traditional_getSupplierPayment(payment_id)` queries strictly `SupplierPayment.id == payment_id` (UUID only).
  - However, `traditional_listSupplierPayments(search=vch_no)` searches `SupplierPayment.voucher_number.ilike(search)`.
  - **Verdict**: **Workable via search query**, but lacks single-record lookup by `voucher_number` on `traditional_getSupplierPayment`.
- **Date-Based Voucher Retrieval**:
  - `traditional_listSupplierPayments(from_date=target_date, to_date=target_date)` directly queries `SupplierPayment.payment_date`.
  - **Verdict**: **100% Supported natively**.

---

## 5. Missing Backend Methods

To provide rock-solid, production-grade exact lookup and date-filtered results without client-side pagination limits, the following backend methods should be added in a future implementation phase:

1. **Sales Vouchers by Date**:
   - Bridge Method: `listVouchersByDate(company_id: str, voucher_date: str) -> str`
   - Implementation: Queries `sales_vouchers WHERE company_id = ? AND vch_date = ? ORDER BY vch_no ASC`.
2. **Customer Receipt by Voucher Number**:
   - Update `traditional_getCustomerReceipt` to accept either UUID `receipt_id` or `voucher_number` (matching `select(CustomerReceipt).where(or_(id == val, voucher_number == val))`).
3. **Supplier Payment by Voucher Number**:
   - Update `traditional_getSupplierPayment` to accept either UUID `payment_id` or `voucher_number` (matching `select(SupplierPayment).where(or_(id == val, voucher_number == val))`).

---

## 6. Exact Files That Will Need Modification

When this redesign is implemented in subsequent phases, the following files will be modified:

1. **`index.html`**:
   - Replace static `<button id="tab-btn-traditional">` / `<button id="tab-btn-fast-billing">` with dynamic tab list markup in `#alpha-tabs-list`.
   - Update Master workspaces (`#view-add-item-master`, `#view-add-account-master`) to follow the visual layout of Screenshot 2.
   - Add dedicated 2-row Modify Selection views for Sales, Purchase, Receipt, and Payment (`view-sales-modify-selection`, `view-purchase-modify-selection`, `view-receipt-modify-selection`, `view-payment-modify-selection`).
   - Add Date Results List views for displaying multi-voucher search results.
2. **`app.js`**:
   - Implement `WorkspaceManager` class:
     - `openWorkspaceTab(tabConfig)`
     - `switchWorkspaceTab(tabId)`
     - `closeWorkspaceTab(tabId)`
     - Form state persistence across tab switches.
   - Event handlers for Modify Selection 2-row screens (Row 1: Voucher No -> open voucher tab; Row 2: Date -> open date results tab).
   - Validation & error banner handling for invalid identifiers.
3. **`styles.css`**:
   - Styling for dynamic workspace tabs, scrollable tab list, unsaved indicator dots (`●`), and active states.
   - Master workspace desktop layout matching Screenshot 2 (top ribbon, grouped card boxes, bottom hotkey bar).
   - 2-row Modify Selection card styling (large, keyboard-navigable inputs).
4. **`js/navigation.js`**:
   - Re-route `sub-*-add`, `sub-*-modify`, and `sub-*-list` menu clicks from legacy `open-modal` / `open-view` to the `WorkspaceManager`.
5. **`desktop/web_bridge.py`** *(In backend phase)*:
   - Add `listVouchersByDate()` slot.

---

## 7. Friend-Owned Files That Could Be Affected

To respect project ownership boundaries:
1. **Friend 1 — Sales (`services/billing_service.py`)**:
   - **Potential Impact**: If `list_vouchers_by_date` is added to `billing_service.py`.
   - **Mitigation / Strategy**: During UI Phase 1 and frontend implementation, date filtering can initially leverage the existing `list_vouchers()` response or be coordinated with Friend 1 as a formal approval packet.
2. **Friend 2 — Purchase (`services/purchase_service.py`)**:
   - **Potential Impact**: **Zero**. `purchase_service.py` already exposes `list_purchase_vouchers(..., from_date, to_date)` and `get_purchase_voucher_details(id_or_no)`. No modifications to Friend 2's service are required.
3. **Friend 3 — Configuration (`core/configuration.py`)**:
   - **Potential Impact**: **Zero**. Workspace navigation and UI tabs do not touch configuration loading or database resolution.

---

## 8. Recommended Implementation Architecture

### 8.1 Tab Data Model & Workspace Registry
```javascript
class WorkspaceTab {
  constructor({ id, title, icon, type, viewId, data = {}, isClosable = true }) {
    this.id = id;                    // e.g. "tab-item-add", "tab-sales-INV-001"
    this.title = title;              // e.g. "Edit Product: SPOON", "Sale #INV-001"
    this.icon = icon;                // SVG/Lucide icon identifier
    this.type = type;                // "master_add", "master_edit", "voucher_edit", "date_list"
    this.viewId = viewId;            // DOM section id
    this.data = data;                // Preserved form state or query payload
    this.isClosable = isClosable;
    this.isDirty = false;            // Unsaved changes tracking
  }
}
```

### 8.2 Two-Row Transaction Modify Selection Architecture
When the user selects **Transaction -> [Sales / Purchase / Receipt / Payment] -> Modify**:
1. Opens a dedicated workspace tab: `Modify <Type> Selection`.
2. Form layout:
   - **Row 1**: `<label>Bill / Voucher Number:</label> <input type="text" id="vch-lookup-num" placeholder="e.g. INV-2026-000001" autofocus>` + `<button id="btn-lookup-num">Open Voucher (Enter)</button>`
   - **Row 2**: `<label>Voucher Date:</label> <input type="date" id="vch-lookup-date">` + `<button id="btn-lookup-date">Find Vouchers by Date (Enter)</button>`
3. **Interaction Contract**:
   - **Enter in Row 1 (Voucher Number)**:
     - Dispatches backend query: `getVoucherDetails(company_id, input_no)`.
     - *If found*: Opens dedicated tab `Sale: <vch_no>` populated with exact data.
     - *If invalid/not found*: Renders red error banner: `"Voucher number '<input_no>' not found for company <active_company>."` Does NOT open unrelated voucher. Input remains focused for correction.
   - **Enter in Row 2 (Date)**:
     - Dispatches backend date query.
     - *If matches found*: Opens dedicated tab `<Type> on <Date> (<N> records)` displaying the list of vouchers.
     - Clicking any voucher row in the date results tab opens that specific voucher in another tab.
     - *If no matches*: Displays clear message: `"No <Type> vouchers found for date <Date>."`

### 8.3 Master Workspace Visual Architecture (Screenshot 2 Alignment)
Aligned with `media_1793716702756_a9abcc0a.jpg`:
- **Top Navigation Ribbon**:
  - Left: `[ ← Back to List (Esc) ]`
  - Center: Form Heading `Edit Product: <Item Name>` (or `Add New Item Master`)
  - Right: `[ View List (F5) ]` | `[ Save (F2) ]`
- **Body Layout**:
  - Two-column structured group boxes with distinct titles:
    - Box 1: Product Name, Barcode/SKU, Receipt Print Name, Category
    - Box 2: Unit & Stock Details (UOM, Opening Stock, Stock Value, Min Stock Alert, Enable Alert)
    - Box 3: GST Tax Category, HSN/SAC Code
    - Box 4: Pricing (Selling Price, Purchase Cost, M.R.P., Min Selling Price)
    - Box 5: Discounts & Margin (Sale %, Purc. %)
    - Box 6: Description & Stock Notes
- **Bottom Navigation & Hotkey Bar**:
  - Buttons: `[ + New ]` | `[ View List (F5) ]` | `[ Save (F2) ]` | `[ Close (Esc) ]`
  - Footer hotkey cheat-sheet: `[ Esc - Close ]  [ F2 - Save ]  [ F5 - Products List ]`

---

## 9. Phased Implementation Plan

- **Phase 1 (Completed)**: Architecture & Navigation Audit (`UI_WORKSPACE_NAVIGATION_AUDIT.md`).
- **Phase 2 — Tab Infrastructure & State Manager**:
  - Implement dynamic `WorkspaceManager` in `app.js`.
  - Wire dynamic tab rendering into `#alpha-tabs-list` with tab-switch, tab-close, and form state preservation.
- **Phase 2A — Master Workspaces (Item & Account Master)**:
  - Redesign Item Master Add/Modify workspace to match Screenshot 2.
  - Implement Account Master Add/Modify workspace.
  - Wire menu actions `Add`, `Modify`, and `List` to open dedicated workspace tabs.
- **Phase 2B — Transaction Modify Selection Workspaces**:
  - Implement 2-row selection workspaces for Sales, Purchase, Receipt, and Payment.
  - Implement exact Bill Number lookup and Date List search.
- **Phase 2C — Backend Query Enhancements (Friend 1 Approval)**:
  - Add `listVouchersByDate` to `web_bridge.py` and coordinate with Friend 1 for `billing_service.py`.
- **Phase 2D — Automated Verification & Regression Gate**:
  - Execute full test suite ensuring zero regressions, zero database contamination, and total Traditional/Fast separation.

---

## 10. Test Plan

| Test Category | Specific Assertion / Scenario | Expected Outcome |
|---------------|-------------------------------|------------------|
| **Tab Persistence** | 1. Open "Add Item Master", type "Test Item".<br>2. Open "Add Account Master", type "Test Customer".<br>3. Switch back to "Add Item Master" tab. | Typed text "Test Item" is completely preserved; no form wipe or re-initialization occurs. |
| **Exact Voucher Lookup** | 1. Open Sales Modify Selection.<br>2. Enter valid voucher number `INV-2026-000001`.<br>3. Submit. | Dedicated tab `Sale: INV-2026-000001` opens with exact items and party details populated. |
| **Invalid Identifier** | 1. Open Sales Modify Selection.<br>2. Enter nonexistent voucher `NONEXISTENT-999`.<br>3. Submit. | Clear error notification displayed; no new tab is opened; no silent fallback to default voucher occurs. |
| **Date-Based Voucher Search** | 1. Open Purchase Modify Selection.<br>2. Enter valid date `2026-11-17`.<br>3. Submit. | Opens tab `Purchase Vouchers: 2026-11-17` listing matching vouchers. Clicking a voucher opens that voucher in its own tab. |
| **Traditional vs Fast Separation** | 1. Open Fast Billing POS workspace.<br>2. Open Traditional Billing Item Master tab.<br>3. Switch between modes. | Fast Billing cashier cart and Traditional Billing tabs remain completely isolated. Zero cross-talk or shared state. |
| **Database Safety** | Automated test suite execution. | All automated tests run strictly against disposable copies. SHA-256 of production databases remains 100% identical. |

---

## 11. Final Audit Conclusion

The required desktop-style workspace redesign is architecturally sound and can be implemented with minimal backend friction. The existing CSS framework already contains necessary tab styling, and the backend already supports exact voucher lookup for both Sales and Purchase. 

By replacing the legacy inline modal dialogs with dedicated tabbed workspaces and 2-row selection screens, Anti-Matrix Billing V2 will achieve full parity with enterprise commercial ERP standards while preserving database isolation and friend-owned module boundaries.
