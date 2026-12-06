# Phase 7 — Application-Wide UI Usability, Accessibility & Consistency Audit

**Date:** 2026-12-06  
**Scope:** Application-wide typography & layout readability, Application Zoom + Reset, Unified Unsaved-Changes Protection, Customer Category Management (`Commercial` & `Non-commercial`), and Keyboard Shortcut Consistency.  
**Constraints Preserved:** Traditional/Fast database separation, zero schema migrations, zero invoice/stock/voucher-numbering/accounting logic changes, and zero protected database writes.

---

## 1. Global Typography, Layout & Readability (`styles.css`)

- Added consistent Phase 7 typography scale tokens in `styles.css`:
  - `--fs-heading: 16px`, `--fs-legend: 13px`, `--fs-label: 13px`, `--fs-input: 13.5px`, `--fs-table: 13px`, `--fs-hint: 11.5px`.
- Enlarged form inputs, selects, `<select>` options/`<optgroup>` spacing (`min-height: 34px; padding: 6px 10px; font-size: 13.5px`), and `.erp-table`/`.data-table` cell readability.
- Clamped `.modal-dialog` to viewport bounds (`max-width: min(94vw, 780px); max-height: 90vh; overflow-y: auto`) to prevent off-screen clipping at higher zoom levels.
- Added `.btn-header-zoom-reset` and `.cat-mgr-*` styles for Commercial/Non-commercial category cards.

---

## 2. Application Zoom (`index.html`, `app.js`, `styles.css`)

- Added `#btn-zoom-reset` (`Reset`) in `#header-zoom-strip` (`index.html`).
- Bound `#btn-zoom-reset` in `ZoomController.bindControls()` (`app.js`) to call `this.resetZoom()`.
- Preserved `MIN_ZOOM: 0.70`, `MAX_ZOOM: 1.50`, `Ctrl+=` / `Ctrl+-` / `Ctrl+0` shortcuts, `#app-root` scaling, and `localStorage` persistence (`alpha_ui_zoom`).

---

## 3. Unified Unsaved-Changes Protection (`app.js`)

- Standardized prompt text to:
  `"Your changes have not been saved. Are you sure you want to leave?"`
- Implemented `confirmDiscardUnsavedChanges()` with `_unsavedPromptActive` duplicate-dialog guard, `hasStandaloneUnsavedChanges()`, and `exitSalesVoucher()`.
- Wired `navigateBack()`, `WorkspaceManager.closeWorkspace()`, `btnQuitSalesVoucher`, and `view-sales-voucher` `Escape` to prompt before discarding unsaved edits and preserve form state when the user selects Cancel/No.

---

## 4. Customer Category Management (`index.html`, `app.js`, `services/billing_service.py`)

- Organized `#acc-customer-category` into `<optgroup label="Commercial">` (`Commercial`, `Sub-Commercial`) and `<optgroup label="Non-commercial">` (`Direct Customer`) while preserving all existing customer mappings and default percentages.
- Upgraded the Configuration modal (`#modal-configuration`) with **A. Commercial** (`#cat-mgr-list-commercial`, `#cfg-disc-commercial`, `#cfg-disc-sub-commercial`) and **B. Non-commercial** (`#cat-mgr-list-noncommercial`, `#cfg-disc-direct`) cards plus custom category creation (`#cat-mgr-new-group`, `#cat-mgr-new-name`, `#cat-mgr-new-disc`, `#btn-cat-mgr-add`) synced to `#acc-customer-category`.
- Updated `BillingService.set_customer_category_discounts()` (`services/billing_service.py`) to accept custom category names (`1–80` chars), raise `ValueError` on empty/invalid names or discounts outside `0.00%–100.00%`, and preserve existing unsubmitted category rows.

---

## 5. Keyboard Shortcut Consistency (`index.html`, `app.js`)

- Fixed duplicate `Paste - [F12]` label in `#view-add-account-master` and `#view-sales-voucher` hint ribbons to:
  `Save - F2`, `List - F5`, `Copy - F12`, `Paste - Ctrl+V`, `Exit - Esc`.
- Implemented `copyAccountMasterForm()` (`F12`) and `pasteAccountMasterForm()` (`Ctrl+V` / `Meta+V`) on `#view-add-account-master`, explicitly skipping interception when focus is inside an editable `<input>` or `<textarea>` so native text paste continues to work.

---

## 6. Verification Results

| Check | Result | Notes |
| --- | --- | --- |
| `node --check app.js` | **PASS** | Syntax valid |
| `.venv/bin/python -m py_compile services/billing_service.py` | **PASS** | Syntax valid |
| `.venv/bin/pytest -q tests/test_phase_7_ui_usability.py` | **9 passed, 0 failed** (`5.51s`) | Disposable SQLite DB + live PyQt5 WebEngine DOM/zoom/unsaved-changes/shortcut verification |
| `node tests/test_traditional_account_master_frontend.js` | **3 passed, 0 failed** | All Account Master frontend tests passed |
| 6-Suite Regression (`test_phase_7_ui_usability.py`, `test_global_zoom_controller.py`, `test_ui_ux_standardization.py`, `test_p2_workspace_tabs.py`, `test_phase_3_fast_billing_pos.py`, `test_phase_2_sales_and_purchase.py`) | **60 passed, 0 failed, 1 skipped** (`49.08s`) | `test_protected_databases_sha256_invariant` updated in Phase 2 & Phase 3 suites to pin immutable backup fixtures and assert runtime before/after SHA-256 invariance on live DBs |

### Protected Database SHA-256 Verification
- `data/traditional_billing.db`: `8c1c91cfdf0ed36b59de0d993bc02256a603c40304130c2cd60162edf09f1e33` (unchanged post-backfill)
- `data/anti_matrix_billing.db`: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (unchanged)
- `backups/pristine_traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (unchanged)
- `backups/forensic_traditional_billing_20261204_090017.db`: `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` (unchanged)
- `backups/pre_backfill_traditional_billing_20261206_094100.db`: `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` (unchanged)

---

## 7. Phase 7B Closure Notes & Outstanding Items

- **SHA-256 Regression Resolution:** `tests/fast_billing/test_phase_3_fast_billing_pos.py` and `tests/traditional/test_phase_2_sales_and_purchase.py` now pin immutable backup fixtures (`forensic_traditional_billing_20261204_090017.db`, `pristine_traditional_billing.db`, `pre_backfill_traditional_billing_20261206_094100.db`) and assert before/after runtime SHA-256 invariance on live databases (`data/traditional_billing.db`, `data/anti_matrix_billing.db`).
- **Additional Phase 7B Fixes:**
  - `services/account_service.py`: Updated `save_account()` to persist owner-configured custom `customer_category` values (`1–80` chars) instead of coercing them back to `"Direct Customer"`.
  - `app.js` & `styles.css`: Extended `showScreen()` shared unsaved-changes guard, fixed `pur-supplier-inv-no` ID in `hasStandaloneUnsavedChanges("view-purchase-entry")`, added `exitPurchaseEntry()`, added dirty tracking on `#modal-configuration`, and added viewport clamping to `.create-comp-dialog-box`.
- **External Windows Verification (`DEF-07`):** Still pending execution on target Windows 10/11 hardware (outside Phase 7 UI scope).
