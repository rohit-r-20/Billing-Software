# Data Import & Migration Centre — Complete Remediation Report (`MIG-F01` to `MIG-F06`)

**Date:** `2026-12-05`  
**Scope:** Completed remediation of `MIG-F01` through `MIG-F06` identified in [PHASE_2_MIGRATION_INDEPENDENT_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_2_MIGRATION_INDEPENDENT_AUDIT.md).  
**Schema Migrations Added:** `0` (`018_add_quotations` & Fast DB schema untouched).  
**Protected Databases:** Untouched (`integrity_check=ok`, `fk_violations=0`).  
**Certification Status:** **Real anonymised BUSY & Tally/TallyPrime export certification remains PENDING** (see [BUSY_TALLY_SAMPLE_EXPORT_REQUIREMENTS.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BUSY_TALLY_SAMPLE_EXPORT_REQUIREMENTS.md)).

---

## 1. Defect Status Summary (`MIG-F01` to `MIG-F06`)

| Finding ID | Defect Description | Final Status | Changed File(s) |
|---|---|---|---|
| **`MIG-F01`** | Independent Source-vs-Destination Reconciliation | **FIXED AND VERIFIED** | [data_import_engine.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/data_import_engine.py), [test_data_import_migration_centre.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/test_data_import_migration_centre.py) |
| **`MIG-F02`** | Source Voucher Identity & Same-Batch Dependent Returns/Allocations | **FIXED AND VERIFIED** | [data_import_engine.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/data_import_engine.py), [test_data_import_migration_centre.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/test_data_import_migration_centre.py) |
| **`MIG-F03`** | Persistent Cross-Batch Idempotency, Existing Master Dedup & Cut-Off Consistency | **FIXED AND VERIFIED** | [data_import_engine.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/data_import_engine.py), [test_data_import_migration_centre.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/test_data_import_migration_centre.py) |
| **`MIG-F04`** | Fast Billing `branches_godowns` & `tax_config` Handlers | **FIXED AND VERIFIED** | [data_import_engine.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/data_import_engine.py), [test_data_import_migration_centre.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/test_data_import_migration_centre.py) |
| **`MIG-F05`** | Complete Field Persistence & Explicit Unsupported Field Reporting | **FIXED AND VERIFIED** | [data_import_engine.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/data_import_engine.py), [test_data_import_migration_centre.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/test_data_import_migration_centre.py) |
| **`MIG-F06`** | UI Template Loader / Sheet Selector, Pre-Decode Base64 Limit & Nested Tally XML | **FIXED AND VERIFIED** | [data_import_parsers.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/data_import_parsers.py), [web_bridge.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/desktop/web_bridge.py), [index.html](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/index.html), [migration_centre.js](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/js/migration_centre.js), [test_data_import_migration_centre.py](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/test_data_import_migration_centre.py) |

---

## 2. Technical Summary of `MIG-F04`–`MIG-F06` Changes

### A. `MIG-F04` — Fast Billing `branches_godowns` & `tax_config`
- Implemented `branches_godowns` inside `_execute_fast_billing()` (inserting/updating Fast DB `branches` table cleanly isolated from Traditional DB).
- Implemented `tax_config` inside `_execute_fast_billing()` validating and saving via `GstTaxConfigService(fast_storage_path=self.fast_gst_config_path).save_fast_config(...)` and updating `company_configs.default_tax`.

### B. `MIG-F05` — Complete Field Persistence & Unsupported Field Reporting
- **Traditional Billing:** Persists `credit_limit` & `credit_days` via `TraditionalCustomerCreditService.set_customer_credit_profile()`, queues and posts party `opening_balance` via `TraditionalAccountingService.post_opening_balances(..., authorization_confirmed=True)`, and resolves supplier `PAYMENT` allocations (`purchase_voucher_id`, `bill_number`, `allocated_amount`) via `voucher_map` / `PurchaseVoucher` lookup in `TraditionalPaymentService.create_supplier_payment()`.
- **Fast Billing:** Persists customer `credit_days` (`payment_terms`) and `op_bal`/`op_type`; supplier `code`, `contact_person`, `pan`, `opening_balance`, `credit_limit`, `payment_terms` (plus `payment_terms` synonyms in `FIELD_SYNONYMS`); product `min_stock` (`min_stock_alert_level`) and `reorder_level`.
- **Explicit Unsupported Reporting:** Added `UNSUPPORTED_FIELDS_BY_ENGINE` check in `validate_and_preview()` surfacing `UNSUPPORTED_FIELD_FOR_ENGINE:<field>` row warnings and `validation_report["unsupported_fields"]` counts instead of silently dropping mapped values (`customers.pan`, `products.min_stock`/`reorder_level` in Traditional, etc.).

### C. `MIG-F06` — Nested Tally XML, Pre-Decode Base64 Guard & UI Controls
- **Nested Tally XML (`services/data_import_parsers.py`):** Added `_expand_xml_record()` to expand nested `<VOUCHER>` child lists (`ALLINVENTORYENTRIES.LIST`, `INVENTORYENTRIES.LIST`, `ALLLEDGERENTRIES.LIST`, `LEDGERENTRIES.LIST`, `LINE`, `ITEM`) into tabular line rows inheriting voucher header fields cleanly instead of JSON-stringifying repeated children.
- **Pre-Decode Base64 Cap (`desktop/web_bridge.py`):** Rejected oversized `file_b64` payloads (`> ((25 MB + 2) // 3) * 4 + 64`) prior to `base64.b64decode(...)`.
- **UI Controls (`index.html`, `js/migration_centre.js`):** Replaced free-text `#mig-sheet-select` with a populated `<select>` across parsed workbook sheets, added `#mig-template-select` + `#btn-mig-load-template` wired to `migration_listMappingTemplates`.

---

## 3. Remaining Limitations & Pending Gates
1. **Live BUSY & Tally/TallyPrime Certification Pending:** No real anonymised BUSY/Tally export samples exist in the repository yet; vendor-specific export testing remains pending.
2. **Legacy Pre-Existing UI Tests (`DEF-28`):** The 3 pre-existing root UI test failures (`test_transaction_navigation_exactly_thirteen_entries`, `test_startup_app_js_routes_to_login`, `test_dashboard_initializes_after_authentication`) remain outside Migration Centre scope.
