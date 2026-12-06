# ALPHA BILLING V2 — PHASE 2E.0
# Test Failure & Defect Register

**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** Phase 2E — Financial Integrity & Regression Stabilization  
**Module:** Phase 2E.0 — Read-Only Regression Audit  
**Date of Audit:** November 23–24, 2026  
**Auditor:** Anti-Gravity Agent  
**Status:** **ACTIVE REGISTER — READ-ONLY BASELINE (ZERO CODE MODIFICATIONS APPLIED)**  

---

## 1. Register Overview

This document provides an exhaustive, itemized breakdown of every failure and collection error encountered during the Phase 2E.0 Full Application Regression Baseline Audit across all 96 test files (864 collected pytest items).

### Summary Statistics
- **Total Executed Tests:** 864
- **Passed Tests:** 832 (96.3%)
- **Failed Tests:** 17 (1.9%)
- **Skipped Tests:** 15 (1.7%)
- **Runtime Errors:** 0
- **Collection Conflicts (when un-ignored):** 2 files (`test_p215`, `test_p216`)

---

## 2. Itemized Failure Register

---

### Record #01: `tests/test_p2a_master_workspaces.py::test_02_account_modify_selection_workspace`
- **Affected Module:** Accounts Master (Phase 2A / Phase 2C)
- **Classification:** Category 4 — Missing HTML or UI Implementation (Obsoleted by Phase 2C Standalone Architecture)
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2a_master_workspaces.py:98: in test_02_account_modify_selection_workspace
      has_search = eval_js(view, 'Boolean(document.getElementById("acc-modify-ws-search"))')
  >   assert has_search is True
  E   assert False is True
  ```
- **Root Cause Analysis:** In Phase 2A, master modification was designed around an intermediate two-row card-search dialog (`#acc-modify-ws-search` in `view-select-account-modify`). In Phase 2C, the ERP master workflows were upgraded to full-page standalone workspaces (`view-modify-account-master` and `view-account-master-list`), and the intermediate selection card markup was superseded.
- **Recommended Remediation (Phase 2E.1):** Update `test_02` assertions to target the active Phase 2C standalone master search input (`#acc-mod-ws-search` or the list filter) rather than the obsolete selection card.

---

### Record #02: `tests/test_p2a_master_workspaces.py::test_05_item_modify_selection_workspace`
- **Affected Module:** Item Master (Phase 2A / Phase 2C)
- **Classification:** Category 4 — Missing HTML or UI Implementation (Obsoleted by Phase 2C Standalone Architecture)
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2a_master_workspaces.py:179: in test_05_item_modify_selection_workspace
      has_search = eval_js(view, 'Boolean(document.getElementById("item-modify-ws-search"))')
  >   assert has_search is True
  E   assert False is True
  ```
- **Root Cause Analysis:** Same as Record #01. The test asserts on `#item-modify-ws-search` in `view-select-item-modify`. Phase 2C evolved this workflow into standalone `view-modify-item-master` and `view-item-master-list`.
- **Recommended Remediation (Phase 2E.1):** Update test assertion to verify `view-modify-item-master` and the live catalogue search elements.

---

### Record #03: `tests/test_p2b_voucher_workspaces.py::test_01_sales_modify_selection_two_row_ui`
- **Affected Module:** Sales Transactions (Phase 2B / Phase 2C)
- **Classification:** Category 4 — Missing HTML or UI Implementation (Obsoleted by Phase 2C Standalone Architecture)
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2b_voucher_workspaces.py:67: in test_01_sales_modify_selection_two_row_ui
      has_row1 = eval_js(view, '!!document.getElementById("sales-mod-ws-vch-no") && !!document.getElementById("btn-sales-mod-ws-open")')
  >   assert has_row1 is True
  E   assert False is True
  ```
- **Root Cause Analysis:** In Phase 2B, an intermediate "two-row selection card" (`#sales-mod-ws-vch-no` and `#btn-sales-mod-ws-open`) was prototyped in `index.html`. During Phase 2C (Transcript Step 27289), this intermediate markup was removed when sales voucher modification transitioned to direct standalone workspaces (`view-sales-voucher` with bill parameter, and `view-sales-list`).
- **Recommended Remediation (Phase 2E.1):** Harmonize `test_p2b_voucher_workspaces.py` to assert on Phase 2C standalone workspace routing and voucher loading.

---

### Record #04: `tests/test_p2b_voucher_workspaces.py::test_02_purchase_modify_selection_two_row_ui`
- **Affected Module:** Purchase Transactions (Phase 2B / Phase 2C)
- **Classification:** Category 4 — Missing HTML or UI Implementation (Obsoleted by Phase 2C Standalone Architecture)
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2b_voucher_workspaces.py:91: in test_02_purchase_modify_selection_two_row_ui
      has_row1 = eval_js(view, '!!document.getElementById("pur-mod-ws-vch-no") && !!document.getElementById("btn-pur-mod-ws-open")')
  >   assert has_row1 is True
  E   assert False is True
  ```
- **Root Cause Analysis:** Same as Record #03. Expects `#pur-mod-ws-vch-no` and `#btn-pur-mod-ws-open`.
- **Recommended Remediation (Phase 2E.1):** Harmonize test to assert on Phase 2C standalone purchase workspace.

---

### Record #05: `tests/test_p2b_voucher_workspaces.py::test_03_customer_receipt_modify_selection_two_row_ui`
- **Affected Module:** Customer Receipts (Phase 2B / Phase 2C)
- **Classification:** Category 4 — Missing HTML or UI Implementation (Obsoleted by Phase 2C Standalone Architecture)
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2b_voucher_workspaces.py:115: in test_03_customer_receipt_modify_selection_two_row_ui
      has_row1 = eval_js(view, '!!document.getElementById("rec-mod-ws-vch-no") && !!document.getElementById("btn-rec-mod-ws-open")')
  >   assert has_row1 is True
  E   assert False is True
  ```
- **Root Cause Analysis:** Same as Record #03. Expects `#rec-mod-ws-vch-no` and `#btn-rec-mod-ws-open`.
- **Recommended Remediation (Phase 2E.1):** Harmonize test to assert on `view-customer-receipt-entry` standalone workspace.

---

### Record #06: `tests/test_p2b_voucher_workspaces.py::test_04_supplier_payment_modify_selection_two_row_ui`
- **Affected Module:** Supplier Payments (Phase 2B / Phase 2C)
- **Classification:** Category 4 — Missing HTML or UI Implementation (Obsoleted by Phase 2C Standalone Architecture)
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2b_voucher_workspaces.py:139: in test_04_supplier_payment_modify_selection_two_row_ui
      has_row1 = eval_js(view, '!!document.getElementById("pay-mod-ws-vch-no") && !!document.getElementById("btn-pay-mod-ws-open")')
  >   assert has_row1 is True
  E   assert False is True
  ```
- **Root Cause Analysis:** Same as Record #03. Expects `#pay-mod-ws-vch-no` and `#btn-pay-mod-ws-open`.
- **Recommended Remediation (Phase 2E.1):** Harmonize test to assert on `view-supplier-payment-entry` standalone workspace.

---

### Record #07: `tests/test_p2b_voucher_workspaces.py::test_06_sales_exact_lookup_not_found`
- **Affected Module:** Sales Transactions (Phase 2B)
- **Classification:** Category 4 — Missing HTML or UI Implementation
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2b_voucher_workspaces.py:186: in test_06_sales_exact_lookup_not_found
  >   assert has_msg is True
  E   assert False is True
  ```
- **Root Cause Analysis:** Looks for `#sales-mod-ws-msg` error banner inside obsolete selection card.
- **Recommended Remediation (Phase 2E.1):** Harmonize error reporting assertion with the standalone form toast notification mechanism.

---

### Record #08: `tests/test_p2b_voucher_workspaces.py::test_07_sales_date_lookup_backend_limitation`
- **Affected Module:** Sales Transactions (Phase 2B)
- **Classification:** Category 4 — Missing HTML or UI Implementation
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2b_voucher_workspaces.py:207: in test_07_sales_date_lookup_backend_limitation
  >   assert has_msg is True
  E   assert False is True
  ```
- **Root Cause Analysis:** Looks for `#btn-sales-mod-ws-find-date` and `#sales-mod-ws-msg`.
- **Recommended Remediation (Phase 2E.1):** Route date-lookup assertions through the Phase 2D.4 Reports Dashboard Daily Sales Register or Sales Register List.

---

### Record #09: `tests/test_p2b_voucher_workspaces.py::test_09_purchase_exact_lookup_not_found`
- **Affected Module:** Purchase Transactions (Phase 2B)
- **Classification:** Category 4 — Missing HTML or UI Implementation
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2b_voucher_workspaces.py:252: in test_09_purchase_exact_lookup_not_found
  >   assert has_msg is True
  E   assert False is True
  ```
- **Root Cause Analysis:** Looks for `#pur-mod-ws-msg` error banner inside obsolete selection card.
- **Recommended Remediation (Phase 2E.1):** Harmonize with standalone form error feedback.

---

### Record #10: `tests/test_p2b_voucher_workspaces.py::test_10_purchase_date_lookup_with_results`
- **Affected Module:** Purchase Transactions (Phase 2B)
- **Classification:** Category 4 — Missing HTML or UI Implementation
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2b_voucher_workspaces.py:276: in test_10_purchase_date_lookup_with_results
  >   assert has_table is True
  E   assert False is True
  ```
- **Root Cause Analysis:** Looks for `#pur-date-ws-results-tbody` table.
- **Recommended Remediation (Phase 2E.1):** Harmonize with `view-purchase-list` and Reports Dashboard.

---

### Record #11: `tests/test_p2b_voucher_workspaces.py::test_11_purchase_date_lookup_zero_results`
- **Affected Module:** Purchase Transactions (Phase 2B)
- **Classification:** Category 4 — Missing HTML or UI Implementation
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2b_voucher_workspaces.py:298: in test_11_purchase_date_lookup_zero_results
  >   assert has_empty is True
  E   assert False is True
  ```
- **Root Cause Analysis:** Looks for `#pur-date-ws-results-empty`.
- **Recommended Remediation (Phase 2E.1):** Harmonize with `view-purchase-list` empty state.

---

### Record #12: `tests/test_p2b_voucher_workspaces.py::test_12_purchase_date_result_opens_voucher`
- **Affected Module:** Purchase Transactions (Phase 2B)
- **Classification:** Category 4 — Missing HTML or UI Implementation
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2b_voucher_workspaces.py:321: in test_12_purchase_date_result_opens_voucher
  >   assert has_btn is True
  E   assert False is True
  ```
- **Root Cause Analysis:** Looks for `.btn-open-pur-result` in obsolete intermediate date results view.
- **Recommended Remediation (Phase 2E.1):** Harmonize with `view-purchase-list` row click opening `view-purchase-entry`.

---

### Record #13: `tests/test_p2b_voucher_workspaces.py::test_13_receipt_and_payment_exact_not_found`
- **Affected Module:** Customer Receipts & Payments (Phase 2B)
- **Classification:** Category 4 — Missing HTML or UI Implementation
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2b_voucher_workspaces.py:342: in test_13_receipt_and_payment_exact_not_found
  >   assert has_rec_msg is True
  E   assert False is True
  ```
- **Root Cause Analysis:** Looks for `#rec-mod-ws-msg` and `#pay-mod-ws-msg`.
- **Recommended Remediation (Phase 2E.1):** Harmonize with standalone payment/receipt feedback.

---

### Record #14: `tests/test_p2b_voucher_workspaces.py::test_14_receipt_and_payment_date_lookup_zero_results`
- **Affected Module:** Customer Receipts & Payments (Phase 2B)
- **Classification:** Category 4 — Missing HTML or UI Implementation
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert False is True`
- **Traceback:**
  ```python
  tests/test_p2b_voucher_workspaces.py:365: in test_14_receipt_and_payment_date_lookup_zero_results
  >   assert has_rec_empty is True
  E   assert False is True
  ```
- **Root Cause Analysis:** Looks for `#rec-date-ws-results-empty`.
- **Recommended Remediation (Phase 2E.1):** Harmonize with receipt list empty state.

---

### Record #15: `tests/test_p2b_voucher_workspaces.py::test_16_tab_switching_preserves_input_state`
- **Affected Module:** Transaction Multi-tasking (Phase 2B)
- **Classification:** Category 4 — Missing HTML or UI Implementation
- **Severity:** Low (Test artifact drift)
- **Error Message:** `AssertionError: assert '' == 'SEARCH-VAL-TEST-456'`
- **Traceback:**
  ```python
  tests/test_p2b_voucher_workspaces.py:402: in test_16_tab_switching_preserves_input_state
      val = eval_js(view, 'document.getElementById("sales-mod-ws-vch-no") ? document.getElementById("sales-mod-ws-vch-no").value : ""')
  >   assert val == "SEARCH-VAL-TEST-456"
  E   AssertionError: assert '' == 'SEARCH-VAL-TEST-456'
  ```
- **Root Cause Analysis:** Element `#sales-mod-ws-vch-no` is absent from DOM, returning empty string `""`. Note that `WorkspaceManager` tab state preservation itself is verified 100% passing in `test_p2_workspace_tabs.py` and `test_p2c_standalone_workspaces.py`.
- **Recommended Remediation (Phase 2E.1):** Point tab input preservation check to an existing input field in an active standalone form (e.g., `#sales-voucher-party` or `#pur-ws-supplier`).

---

### Record #16: `tests/test_separate_traditional_and_fast_billing.py::test_criterion_4_today_sales_history_server_enforced_date`
- **Affected Module:** Fast Billing Sales History
- **Classification:** Category 5 — Test Fixture / Session Order Dependency (Python 3.12+ Datetime Type Issue)
- **Severity:** Medium (Flaky under full test suite run; passes in isolation)
- **Error Message:** `TypeError: argument of type 'datetime.datetime' is not a container or iterable`
- **Traceback:**
  ```python
  tests/test_separate_traditional_and_fast_billing.py:149: in test_criterion_4_today_sales_history_server_enforced_date
      for vch in today_sales:
          vch_date = vch.get("vch_date") or ""
          created_at = vch.get("created_at") or ""
  >       assert (today_dash in vch_date or today_iso in vch_date or today_iso in created_at), (
  E       TypeError: argument of type 'datetime.datetime' is not a container or iterable
  ```
- **Root Cause Analysis:** When run in isolation, `today_sales` is empty, so the loop does not execute and the test passes. When run as part of the full 864-test suite, preceding sales tests populated vouchers created today. Under Python 3.12+, `vch.get("created_at")` is deserialized as a `datetime.datetime` object rather than a string. Performing `today_iso in created_at` fails with `TypeError`.
- **Recommended Remediation (Phase 2E.1):** In `test_separate_traditional_and_fast_billing.py` line 149, cast `str(created_at)` before string containment check: `today_iso in str(created_at)`.

---

### Record #17: `tests/test_separate_traditional_and_fast_billing.py::test_criterion_7_saving_creates_exactly_one_transaction`
- **Affected Module:** Fast Billing Voucher Numbering
- **Classification:** Category 5 — Test Fixture / Shared Session State Collision
- **Severity:** Medium (Fails only when run after full traditional voucher numbering suite; passes in isolation)
- **Error Message:** `AssertionError: assert '630' == '31516'`
- **Traceback:**
  ```python
  tests/test_separate_traditional_and_fast_billing.py:253: in test_criterion_7_saving_creates_exactly_one_transaction
      next_no_resp = json.loads(bridge.getNextVoucherNumber(COMPANY_ID, "Main"))
      expected_vch_no = next_no_resp["data"]
      ...
      create_resp = json.loads(bridge.createSaleInvoice(COMPANY_ID, json.dumps(payload)))
      created_vch = create_resp["data"]
  >   assert created_vch["vch_no"] == expected_vch_no
  E   AssertionError: assert '630' == '31516'
  ```
- **Root Cause Analysis:** Preceding traditional billing tests (`test_traditional_voucher_numbering.py`) allocated voucher numbers in the series `31516`. `bridge.getNextVoucherNumber(COMPANY_ID, "Main")` queried that traditional series, returning `"31516"`, while `bridge.createSaleInvoice` created a Fast Billing sales invoice with sequential number `"630"`. When run in isolation with fresh disposable database copies, both generators are in sync and the test passes.
- **Recommended Remediation (Phase 2E.1):** Ensure `test_criterion_7` specifies the exact voucher type or resets the voucher numbering sequence context between test suites.

---

### Record #18: `tests/test_p215_desktop_startup_validation.py` & `tests/test_p216_local_billing_workflow_validation.py`
- **Affected Module:** Desktop Startup & Runtime Validation
- **Classification:** Category 5 — Test Fixture Singleton Initialization Conflict (Collection-time)
- **Severity:** Low (Both files are standalone execution scripts correctly ignored in `pytest.ini`)
- **Error Message:** `AssertionError: assert str(disposable_trad) in traditional_db_manager.database_url`
- **Traceback:**
  ```python
  tests/test_p215_desktop_startup_validation.py:90: in <module>
      assert str(disposable_trad) in traditional_db_manager.database_url
  E   AssertionError: assert '.../amb_p215_disposable_.../disposable_traditional_billing.db' in 'sqlite:////.../amb_trad_test_.../traditional_billing_disposable.db'
  ```
- **Root Cause Analysis:** Both `test_p215` and `test_p216` were authored during Phase 2.15/2.16 as standalone procedural verification scripts. They contain top-level assertions at module load time. When collected by pytest, `tests/conftest.py` has already initialized `traditional_db_manager` as a module singleton pointing to its session disposable database, causing the top-level script assertion to fail. Both scripts execute and pass 100% when run directly with `python tests/test_p215...py`.
- **Recommended Remediation (Phase 2E.1):** Maintain `--ignore` in `pytest.ini` for these standalone verification scripts, or refactor their top-level script statements into standard `def test_*` functions that accept `session_web_view` and `pytest` fixtures.

---

## 3. Conclusion & Recommended Action Plan

All 17 failures and collection conflicts have known, verified root causes:
- **15 failures** are obsolete DOM assertions from early Phase 2A/2B prototypes that were superseded by Phase 2C standalone workspaces.
- **2 failures** are test session order/state dependencies that pass 100% in isolation.
- **2 collection errors** are standalone procedural scripts that execute and pass 100% when run via Python.

**Zero failures represent actual financial or transactional defects in the core application logic.**

Standing by for user authorization to proceed to Phase 2E.1.
