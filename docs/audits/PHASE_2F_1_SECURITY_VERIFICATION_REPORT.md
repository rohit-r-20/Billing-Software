# PHASE 2F.1 — SECURITY VERIFICATION REPORT

**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** 2F.1 — Configuration, IPC, Field Mapping & Security Hardening (Workstream D)  
**Date:** 2026-11-25  
**Closure Gate:** 2026-11-25 — All security tests re-executed and confirmed (126 passed, 0 failed)

---

## 1. Security Vulnerabilities Eliminated

1. **Unauthenticated Paper & Bill Layout Access (`desktop/web_bridge.py`):**
   - `getPaperConfig`, `savePaperConfig`, `resetPaperConfig`, `testPrintPaper`, `getBillLayoutConfig`, `saveBillLayoutConfig`, `resetBillLayoutConfig`, `duplicateBillLayoutConfig`, `getCompanyDetailsForBillLayout`, `renderInvoicePDF`, and `renderInvoiceThermal` lacked authentication and role validation.
2. **Unsafe Silent Tenant Fallbacks:**
   - `_resolve_company_and_branch`, `getPaperConfig`, `savePaperConfig`, and `resetPaperConfig` previously fell back to `Company.first()` in Traditional Billing and `"COMP0001"` in Fast Billing when no session matched.
   - `_require_authenticated` previously prioritized cached `_authenticated_session` even if `_traditional_session` changed to a different traditional token.
3. **Permissive Backup/Restore Access:**
   - `performBackup`, `listBackups`, and `restoreBackup` only called `_require_authenticated()`, permitting `Cashier` sessions to trigger system backup/restore.

---

## 2. Hardened Access Control Matrix (`desktop/web_bridge.py`)

| Config / Admin Area | Read / Preview Slots | Write / Reset / Admin Slots | Session & Tenant Enforcement |
| --- | --- | --- | --- |
| **Company Config** | `_require_authorized_company` | `saveCompanyConfig`: `_require_authorized_role` (`Administrator`, `Admin`, `System Administrator`, `Owner`, `Manager`, `Store Manager`, `Accountant`) + `_require_authorized_company` | Session-derived `company_code` |
| **Paper Config** | `getPaperConfig`, `testPrintPaper`: `_require_authenticated` | `savePaperConfig`, `resetPaperConfig`: `_require_authorized_role` (Config Write Roles) | `_resolve_company_and_branch(mode)` (zero fallback) |
| **Bill Layout Config** | `getBillLayoutConfig`, `getCompanyDetailsForBillLayout`, `renderInvoicePDF`, `renderInvoiceThermal`: `_require_authenticated` | `saveBillLayoutConfig`, `resetBillLayoutConfig`, `duplicateBillLayoutConfig`: `_require_authorized_role` (Config Write Roles) | `_resolve_company_and_branch(mode)` (zero fallback) |
| **Voucher Numbering** | `getVoucherNumberingConfig`, `previewVoucherNumber`, `getVoucherNumberingStatus`: `_require_authenticated` | `saveVoucherNumberingConfig`, `resetVoucherNumberingConfig`: `_require_authorized_role` (Config Write Roles) | `_resolve_company_and_branch(mode)` (zero fallback) |
| **GST & Tax Config** | `getGstTaxConfig`, `calculateTaxPreview`, `validateGstin`: `_require_authenticated` | `saveGstTaxConfig`, `resetGstTaxConfig`: `_require_authorized_role` (Config Write Roles) | `_resolve_company_and_branch(mode)` (zero fallback) |
| **Inventory Config** | `getInventoryConfig`, `simulateInventoryStock`: `_require_authenticated` | `saveInventoryConfig`, `resetInventoryConfig`: `_require_authorized_role` (Config Write Roles) | `_resolve_company_and_branch(mode)` (zero fallback) |
| **Backup & Restore** | `listBackups`: `_require_authorized_role` (`Administrator`, `Admin`, `System Administrator`, `Owner`) | `performBackup`, `preflightBackup`, `restoreBackup`: `_require_authorized_role` (`Administrator`, `Admin`, `System Administrator`, `Owner`) | Verified backend session role only |
| **Reports (`getReportFiltered`)** | `getReport`, `getReportFiltered`: `_require_authorized_company(company_id)` | N/A | Rejects cross-company requests |
| **Supplier Ledger** | `SupplierService.get_supplier_ledger` scopes SQL queries strictly to resolved `company_id` | N/A | Rejects invalid/missing company context |

---

## 3. Session Resolution Guarantees (`_resolve_company_and_branch`)

1. Unconditionally calls `self._require_authenticated()` first; unauthenticated callers always fail closed with `PermissionError("Authentication required: No active authenticated session.")`.
2. In `traditional` mode:
   - If `_traditional_session` exists, validates token freshness in `traditional_session_registry` and uses `(validated.company_id, validated.branch_id)`.
   - Otherwise, looks up `Company` strictly matching active authenticated session `company_id` or `company_code`; rejects with `PermissionError("Access denied: Authenticated company ... is not authorized in Traditional Billing.")` if unmatched.
3. In `fast_billing` mode:
   - Uses `session["company_id"]` strictly; rejects if missing (never defaults to `"COMP0001"`).

---

## 4. Automated Verification Results

Executed in `tests/test_p2f1_ipc_purchase_reports_security_backup.py` and `tests/test_phase4_security_and_authorization.py`:
- **`test_d1_unauthenticated_blocked_across_all_config_and_backup_slots`:** PASSED — Verified all 21 unauthenticated read, write, render, backup, preflight, and restore calls return `success=False` with `"Authentication required"`.
- **`test_d2_cashier_blocked_and_cross_tenant_blocked`:** PASSED — Verified `Cashier` reads succeed where appropriate while all config write/reset/duplicate and all backup/list/preflight/restore calls fail with `permission_denied=True`; verified forged tenant `FAKE999` is rejected in `traditional` mode (no `Company.first()` fallback) and cross-company `getReportFiltered("COMP0001", ...)` returns `"Access denied"`.
- **`test_phase4_security_and_authorization.py` & `test_gst_tax_configuration.py` & `test_inventory_configuration.py`:** ALL PASSED.
