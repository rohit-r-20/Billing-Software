# PHASE 2F.1 — IMPLEMENTATION REPORT

**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** 2F.1 — Configuration, IPC, Field Mapping & Security Hardening  
**Date:** 2026-11-25  
**Status:** Complete & Verified (Awaiting Review Before Phase 2F.2)  
**Closure Gate:** 2026-11-25 — All verification checks re-executed and confirmed

---

## 1. Executive Summary

Milestone 2F.1 repaired critical integration, field-mapping, date-normalization, security-boundary, and multi-asset backup/restore defects across configuration, Sales/Purchase workflows, Financial Reports, and system disaster recovery—while keeping Phase 2E.2 financial rounding arithmetic (`services/tax_service.py`, voucher/return monetary rounding paths) completely untouched.

---

## 2. Workstream A — QWebChannel IPC & Configuration Persistence

### Root Causes Fixed
1. `desktop/main_window.py` registers only `window.backend` (`self.channel.registerObject("backend", self.bridge)`). `BillLayoutConfigModule` previously checked `window.backendBridge`, while `VoucherNumberingConfigModule`, `GstTaxConfigModule`, and `InventoryConfigModule` fell back to synchronous calls against `window.backendBridge || window.backend` without QWebChannel async callbacks.
2. `GstTaxConfigModule.initScreen` and `InventoryConfigModule.initScreen` referenced an undefined variable (`currentCompany`).
3. `GstTaxConfigModule.verifyGstin` read `res.valid`, `res.state_code`, `res.pan`, `res.entity_number`, and `res.error`, whereas `BackendBridge.validateGstin` returns `is_valid`, `message`, and `components`.
4. `GstTaxConfigModule.saveConfiguration` and `InventoryConfigModule.saveConfiguration` masked failed or unavailable bridge saves with fake `"saved locally"` success notifications.
5. `InventoryConfigModule.populateForm` contained a stale non-existent checkbox ID `cfg-inv-low-stock-alert_enabled` alongside `cfg-inv-enable-low-stock-alert`.
6. `services/gst_tax_config_service.py` and `services/inventory_config_service.py` defaulted `_fast_storage_path` to relative `Path("data/fast_*.json")` rather than `config.DATA_DIR / ...`.

### Implemented Changes
- **`app.js`:**
  - Added shared helpers `invokeBackendAsync(methodName, args, onSuccess, onError)` and `getActiveConfigCompany()`.
  - Updated `BillLayoutConfigModule` (`loadCompanyDetails`, `loadPaperConfig`, `loadLayoutConfig`, `saveLayout`, `resetLayout`, `duplicateFrom`, `testPrintInvoice`), `VoucherNumberingConfigModule` (`loadConfiguration`, `refreshStatus`, `updateLivePreview`, `saveConfiguration`, `resetToDefault`), `GstTaxConfigModule` (`initScreen`, `loadConfiguration`, `verifyGstin`, `saveConfiguration`, `resetToDefault`), and `InventoryConfigModule` (`initScreen`, `loadConfiguration`, `populateForm`, `saveConfiguration`, `resetToDefault`) to communicate asynchronously via `window.backend` with explicit missing-bridge, malformed-JSON, and backend-error handling.
- **`services/gst_tax_config_service.py` & `services/inventory_config_service.py`:**
  - Changed default `fast_storage_path` resolution to `config.DATA_DIR / "fast_gst_tax_configurations.json"` and `config.DATA_DIR / "fast_inventory_configurations.json"`.

---

## 3. Workstream B — Purchase Workflows & Supplier Ledger Integrity

### Root Causes Fixed
1. **`openModifyPurchaseVoucher` (`app.js`):** Read non-existent keys `vch.voucher_date`, `vch.payment_mode`, `it.cost_rate`, `it.discount_pct` instead of backend fields (`vch_date`, `payment_type`, `purchase_rate`, `discount_percent`).
2. **`purchase_service.modify_purchase_voucher` & `postPurchaseVoucher` (`services/purchase_service.py`, `app.js`):** Modifying a `CREDIT` purchase voucher cleared `amount_paid` when `amount_paid` was omitted from the resubmitted payload.
3. **`renderPurchaseRegister` (`app.js`):** Read `vch.paid_amount` and `vch.voucher_date` instead of `vch.amount_paid`, `vch.outstanding_balance`, `vch.payment_status`, and `vch.vch_date`, collapsing partial payments cleanly into `PARTIALLY PAID` vs `PAID` vs `UNPAID`.
4. **`SupplierService.get_supplier_ledger` (`services/supplier_service.py`):** Subtracted immediate bill payments twice (`unpaid = amt - paid; running += unpaid` followed by `running -= paid`).
5. **`openSupplierLedgerModal` (`app.js`):** Read `data.current_balance`, `data.transactions`, `trItem.voucher_no`, and `trItem.particulars` instead of backend keys (`closing_balance`, `entries`, `type`, `ref_no`, `narration`).

### Implemented Changes
- **`services/supplier_service.py`:** Updated `get_supplier_ledger` so a `PURCHASE` entry adds full `amt` (`running = round_money(running + amt)`) and a `PAYMENT` entry subtracts `paid` once (`running = round_money(running - paid)`), sorted chronologically via canonical ISO dates.
- **`services/purchase_service.py`:** Updated `modify_purchase_voucher` to preserve `old_pv["amount_paid"]` on `CREDIT` vouchers unless an updated `amount_paid` / `paid_amount` is explicitly provided; updated `list_purchase_vouchers` date range filtering to normalize mixed `DD-MM-YYYY` and `YYYY-MM-DD` dates.
- **`app.js`:** Fixed `openModifyPurchaseVoucher` (with `currentModifyPurchaseAmountPaid` state retention and ISO date normalization for `<input type="date">`), `postPurchaseVoucher`, `renderSelectPurchaseModifyModal`, `renderPurchaseRegister`, and `openSupplierLedgerModal`.

---

## 4. Workstream C — Financial Reports Date Normalization & Unwrapping

### Root Causes Fixed
1. `generateActiveReport` (`app.js`) called `traditional_getCustomerOutstanding("", asOfDate)` and `traditional_getSupplierOutstanding("", asOfDate)` passing an empty party ID instead of the list-all slots `traditional_listCustomersOutstanding` and `traditional_listSuppliersOutstanding`.
2. `renderCustomerOutstandingReport` and `renderSupplierOutstandingReport` expected a flat array and `total_outstanding`, whereas the backend returns `{customers: [...], total_receivable: ...}` and `{suppliers: [...], total_payable: ...}` with `outstanding_amount`.
3. `renderDailySalesReport`, `ReportingService.get_daily_sales_report`, `AccountingService.get_day_book`, and `PurchaseService.list_purchase_vouchers` compared `DD-MM-YYYY` voucher dates against `<input type="date">` `YYYY-MM-DD` strings directly.

### Implemented Changes
- **`services/reporting_service.py`:** Added `normalize_to_iso_date(date_val)` (`YYYY-MM-DD`, `DD-MM-YYYY`, `DD/MM/YYYY`, `YYYY/MM/DD`, ISO timestamps → `YYYY-MM-DD`) and extended `get_daily_sales_report` to accept optional `from_date` / `to_date` filters and aggregate/sort by canonical ISO date.
- **`services/accounting_service.py`:** Updated `get_day_book` to compare and sort via `normalize_to_iso_date`.
- **`desktop/web_bridge.py`:** Added `getReportFiltered(company_id, report_type, from_date, to_date)` while preserving 2-argument `getReport`.
- **`app.js`:** Added `normalizeCanonicalIsoDate` / `formatDisplayDateFromIso`, routed `cust_outstanding` and `supp_outstanding` to `traditional_listCustomersOutstanding` / `traditional_listSuppliersOutstanding`, unwrapped `data.customers` / `data.suppliers`, surfaced backend errors cleanly without fabricating rows, and normalized date filters in `renderDailySalesReport`.

---

## 5. Modified Files Inventory (Milestone 2F.1 Scope)

| File | Scope |
| --- | --- |
| `app.js` | Workstreams A, B, C, D/E UI (`invokeBackendAsync`, Purchase, Reports, Backup modal) |
| `desktop/web_bridge.py` | Workstreams C, D, E (`_resolve_company_and_branch`, RBAC across Paper/BillLayout/Company/Backup, `preflightBackup`, `getReportFiltered`) |
| `services/gst_tax_config_service.py` | Workstream A (`config.DATA_DIR` storage path) |
| `services/inventory_config_service.py` | Workstream A (`config.DATA_DIR` storage path) |
| `services/supplier_service.py` | Workstream B (`get_supplier_ledger` double-subtraction fix & canonical date sort) |
| `services/purchase_service.py` | Workstreams B & C (`modify_purchase_voucher` `amount_paid` preservation, `list_purchase_vouchers` canonical date filter) |
| `services/reporting_service.py` | Workstream C (`normalize_to_iso_date`, `get_daily_sales_report` canonical aggregation & date filtering) |
| `services/accounting_service.py` | Workstream C (`get_day_book` canonical date matching & sort) |
| `services/backup_service.py` | Workstream E (multi-asset bundle archive, manifest/checksums, preflight, pre-restore snapshot, atomic restore + rollback) |
| `tests/test_p2f1_ipc_purchase_reports_security_backup.py` | Workstream F (12 new Milestone 2F.1 regression tests) |
