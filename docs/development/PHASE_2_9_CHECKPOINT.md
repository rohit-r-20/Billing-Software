# Phase 2.9 — Failure Checkpoint and Evidence Collection Report

**Execution Timestamp:** 2026-11-20T12:08:45+05:30  
**Repository Working Directory:** `/Users/dhvira/Documents/ANTI - MATRIX/Billing`  
**Current Git Commit:** `e63fa61` (with working tree modifications preserved)  
**Status:** READ-ONLY CHECKPOINT COMPLETE  

---

## 1. Executive Summary

As instructed, all GUI smoke-test execution was stopped without attempting any further full test runs or modifying any files. This document establishes an immutable checkpoint of the state of Phase 2.9, capturing the execution history, the exact reproducible failure, its root cause, the status of the repository, and live database integrity checks.

---

## 2. Completed Validation Steps

Prior to the failure at Section 5, all preceding validation stages ran end-to-end and succeeded completely against an isolated disposable SQLite database:

| Section | Target Area | Validation Details | Result |
| :--- | :--- | :--- | :--- |
| **Section 1** | **Database Isolation & Safety** | Disposable DB cloned to temp folder; resolved to SQLite; remote Supabase suppressed; Traditional DB target collision strictly rejected (`TraditionalConfigurationError`); SQLite migrations ran to v8. | **PASSED** |
| **Section 2** | **Desktop Startup & Engine** | `MainWindow` initialized; PyQt5 `QWebEngineView` rendered frontend without crashes; Chromium sandbox enabled; zero uncaught JavaScript console errors; `window.backend`, `window.qt`, `QWebChannel` active. | **PASSED** |
| **Section 3** | **Authentication & Navigation** | Invalid username rejected via visual alert; invalid password rejected via visual alert; valid login for `COMP0001` (`A`/`a`) authenticated; active company badge verified; screen switching between 5 primary views (`view-dashboard`, `view-purchase-entry`, `view-stock-summary`, `view-stock-adjustments`, `view-fast-billing`) verified; multi-tenant cross-company isolation verified; logout & re-authentication verified. | **PASSED** |
| **Section 4** | **Purchase & Landed-Cost Workflow** | Supplier and item registered; initial stock verified at `0.0`; purchase voucher posted via UI form (`view-purchase-entry`); confirmation modal displayed `PUR-000148` (₹2560.00); landed cost calculated in SQLite as ₹110.00; authoritative stock increased `0.0 -> 20.0`; print preview layout rendered in DOM (9,171 bytes); voucher and stock movement creation confirmed without duplication. | **PASSED** |
| **Section 5 (Part A)** | **Stock Summary Grid** | Navigated to `view-stock-summary`; `renderStockSummary()` executed; 919 items rendered; purchase item presence confirmed in DOM table. | **PASSED** |

---

## 3. Exact First Reproducible Failure

During the execution of **Section 5 (Inventory Workflow: Stock Item Ledger Modal)**, the test failed on line 335 with an `AssertionError`.

### Execution Log Reference
- **Task ID:** `09ba5738-f0ba-4bec-b71a-8b9e46f5c762/task-22580`
- **Command:** `./.venv/bin/python tests/test_p29_gui_smoke.py`
- **Exit Code:** `1`
- **Log Path:** `/Users/dhvira/.gemini/antigravity/brain/09ba5738-f0ba-4bec-b71a-8b9e46f5c762/.system_generated/tasks/task-22580.log`

### Terminal Output & Traceback
```text
SECTION_1_ISOLATION_OK: path= /var/folders/3h/bp9x43yx7zj1kwg7s05znpyh0000gn/T/amb_p29_gui_rztvemw9/disposable_gui_p29_anti_matrix_billing.db schema_ver= 8
SECTION_2_STARTUP_OK: sandbox= True js_errors= 0 backend= object
AUTH_INV_USER_UI: flex Invalid User ID or password. Please try again.
AUTH_INV_PWD_UI: flex Invalid User ID or password. Please try again.
AUTH_VALID_UI: True Screen: view-fast-billing Company: ANTI MATRIX Badge: ANTI MATRIX
NAV_SCREENS_UI: {'view-dashboard': True, 'view-purchase-entry': True, 'view-stock-summary': True, 'view-stock-adjustments': True, 'view-fast-billing': True}
BRIDGE_AUTH_CALL_OK: 384 accounts
BRIDGE_CROSS_COMPANY_BLOCKED: Access denied: Company context 'cd064e32-7201-4af5-9772-991447d06504' does not match authenticated company 'COMP0001'.
LOGOUT_UNAUTH_REJECTED: Authentication required: No active authenticated session.
SECTION_3_AUTH_OK: True
PURCHASE_STOCK_INITIAL: 0.0
PURCHASE_SAVED_UI: flex PUR-000148 ₹ 2560.00 0d23a029-edab-4b6e-96fc-3294fe37d9f0
LANDED_COST_SQLITE: 110.0
STOCK_AFTER_PURCHASE: 20.0
PURCHASE_PRINT_PREVIEW_UI: flex bytes= 9171
PURCHASE_NO_DUPLICATION_OK: vouchers=1, movements=1
SECTION_4_PURCHASE_OK: True
STOCK_SUMMARY_UI: 919 item present: True
STOCK_LEDGER_MODAL_UI: flex rows= 0
Traceback (most recent call last):
  File "/Users/dhvira/Documents/ANTI - MATRIX/Billing/tests/test_p29_gui_smoke.py", line 335, in <module>
    assert ledger_rows >= 1
           ^^^^^^^^^^^^^^^^
AssertionError
```

---

## 4. Root Cause Determination

The failure originates from **Application Code Contract Mismatch** between the frontend UI renderer and the Python backend service.

### Technical Analysis
1. **Frontend Call (`app.js:10199-10220`):**
   ```javascript
   function openStockItemLedgerModal(it) {
     ...
     const tbody = document.getElementById("stock-item-ledger-tbody");
     if (tbody) tbody.innerHTML = '<tr><td colspan="8"...>Loading item ledger movements...</td></tr>';

     window.backend.getStockItemLedger(activeCompany.id, it.id, "", (resp) => {
       const r = JSON.parse(resp);
       if (r.success && r.data) {
         const ledger = r.data;
         document.getElementById("stock-ledger-closing-bal").textContent = `${ledger.closing_stock || 0} ${it.unit || 'Pcs'}`;
         if (tbody) {
           tbody.innerHTML = "";
           (ledger.entries || []).forEach((row, idx) => {
             ...
           });
         }
       }
     });
   }
   ```
   Notice that `app.js` line 10219 expects `r.data` to contain `entries` (`ledger.entries`) and `closing_stock` (`ledger.closing_stock`).

2. **Backend Implementation (`services/inventory_service.py:686-690`):**
   ```python
   def get_stock_item_ledger(self, company_id: str, item_id: str, branch_id: Optional[str] = None) -> Dict[str, Any]:
       ...
       return {
           "item": dict(item_row),
           "ledger": ledger,
           "closing_balance": round(running_balance, 3)
       }
   ```
   The backend service returns `"ledger"` (a list of movement dictionaries) and `"closing_balance"`. It does not return `"entries"` or `"closing_stock"`.

3. **Result:**
   In JavaScript, `ledger.entries` evaluates to `undefined`. `(ledger.entries || [])` becomes an empty list `[]`. After clearing `tbody.innerHTML = ""`, zero rows are appended. When the test checks `document.getElementById("stock-item-ledger-tbody").children.length`, the count is `0`.

---

## 5. Current Test-Script State (`tests/test_p29_gui_smoke.py`)

- **Path:** `/Users/dhvira/Documents/ANTI - MATRIX/Billing/tests/test_p29_gui_smoke.py`
- **Total Lines:** 484 lines
- **Status:** Complete standalone test script containing all 7 phases:
  - Lines 1–48: Section 1 (Environment Isolation, Dialect Verification, Schema Migration to v8, Godown Seeding for legacy tenant).
  - Lines 49–98: Section 2 (Desktop GUI Startup, WebEngine initialization, QWebChannel IPC setup, Sandbox verification, Console error interception, Dialog alert interception).
  - Lines 99–188: Section 3 (Authentication flows: invalid user, invalid password, valid login, multi-screen navigation, cross-company security boundary check, logout, and re-login).
  - Lines 189–309: Section 4 (Purchase creation, landed cost computation ₹110.00, stock inward +20.0, print preview HTML generation, no voucher duplication).
  - Lines 310–355: Section 5 (Stock summary rendering, stock item ledger modal display, stock write-off adjustment -2.0, negative stock protection).
  - Lines 356–418: Section 6 (Fast Billing POS sales cart rendering, sale finalization ₹885.00, stock deduction -5.0, balanced accounting transaction).
  - Lines 419–484: Section 7 (Desktop restart persistence: `win` destruction, `win2` instantiation, re-authentication, persistence verification of 13.0 stock balance, purchase voucher, sales voucher, exactly 3 chronological stock movements, zero duplicate vouchers).

---

## 6. Modified and Untracked Files

### Modified Files (`git diff --stat`)
```text
app.js                                             |  1 -
db/migrations/008_add_purchase_price_history_and_landed_cost.sql |  6 ++
desktop/web_bridge.py                              |  2 +-
services/company_service.py                        |  7 +++
services/purchase_service.py                       | 64 +++++++++++++++++++---
tests/test_cross_module_stock_synchronisation.py   | 62 +++++++++++++++++----
tests/test_permanent_party_masters.py              | 34 ++++++++++--
7 files changed, 150 insertions(+), 26 deletions(-)
```

### Untracked Files (`git status -s`)
```text
?? tests/test_migration_008_and_godown_repair.py
?? tests/test_p29_gui_smoke.py
?? tests/test_phase_2_8_defect_repairs.py
```

All existing changes and new test files remain preserved in the local working directory. Nothing has been committed or pushed.

---

## 7. Live Database Checksums

The live database files were verified via SHA-256 and compared directly against baseline hashes recorded prior to Phase 2.9:

| Database File | Recorded Baseline Hash | Current Verified Hash | Status |
| :--- | :--- | :--- | :--- |
| `data/anti_matrix_billing.db` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | **EXACT MATCH** (Unmodified) |
| `data/traditional_billing.db` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | **EXACT MATCH** (Unmodified) |

Both live production databases remain completely untouched.

---

## 8. Recommended Next Actions

1. **Resolution of Contract Mismatch:**
   - In `app.js` (`openStockItemLedgerModal`), accept both `ledger.entries` and `ledger.ledger` (e.g. `(ledger.entries || ledger.ledger || [])`), and support both `row.voucher_type || row.transaction_type` and `row.balance || row.running_balance`.
   - Alternatively, in `services/inventory_service.py` (`get_stock_item_ledger`), alias the returned keys so that both `"entries"` and `"ledger"` are present in the response dictionary.
2. **Re-Run Validation:**
   - Once the contract alignment is approved and implemented, re-execute `tests/test_p29_gui_smoke.py` to confirm full pass through all 7 sections.
