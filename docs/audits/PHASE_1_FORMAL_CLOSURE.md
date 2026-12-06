# Alpha Billing V2 — Phase 1 Formal Closure

**Final Status:** `PHASE 1 CLOSED — ACCEPTED`  
**Acceptance Date:** `2026-12-04`  
**Independent Audit Verdict:** **`ACCEPTED`** — [PHASE_1_FINAL_INDEPENDENT_REAUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FINAL_INDEPENDENT_REAUDIT.md)  
**Overall Application Release Status:** **`NO-GO / HOLD`** *(Phase 1 closure does not equal full product release readiness)*

---

## 1. Acceptance Decision & Scope

Phase 1 remediation is formally closed and accepted following independent read-only verification across Gates A–F in [PHASE_1_FINAL_INDEPENDENT_REAUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FINAL_INDEPENDENT_REAUDIT.md). Zero new critical or high-severity defects were identified.

Accepted Phase 1 deliverables (with historical remediation and evidence files preserved intact):
- **`DEF-01` (Decimal IPC):** Exact `Decimal` JSON deserialization/serialization across Traditional IPC slots and UI payloads.
- **`DEF-02` (Quotation Printing):** Quotation iframe targeting, isolated modal routing, dynamic `<title>`, and PDF generation.
- **`DEF-03` (Migration Safety & Backfill Hardening):** CWD-independent `BASE_DIR` Alembic resolution, `BackendBridge.__init__()` migration removal, WAL-aware online backup snapshots/verification, per-invoice backfill completeness parity, company-scoped item isolation, and fail-closed `ensure_initialized()` / `app.py` startup guards.
- **`DEF-04` (Window Handling):** Qt platform-guarded Cocoa maximize handling on macOS (`NOT TESTED` on Windows).
- **`DEF-05` (Password Security):** Fail-closed `verify_password()` with `hmac.compare_digest()` and strict PBKDF2 validation.
- **`DEF-12` (Purchase UI):** Immediate `Non-GST` row DOM refresh, `barcodes[]`/`sku` matching, payment mode options, and Fast Purchase mode isolation.

---

## 2. Previously Rejected Findings Marked Resolved

All three rejection findings raised in [PHASE_1_FINAL_CLOSURE_AUDIT.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FINAL_CLOSURE_AUDIT.md) are resolved and updated in [BILLING_DEFECT_REGISTER.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_DEFECT_REGISTER.md) (retaining original descriptions, evidence, and historical logs):

1. **Finding 1 (Critical — Financial-Contract Parity):** Resolved via post-discount `taxable_amount` precedence (`taxable_amount` → `amount` → `gross_amount - discount_amount`) and tax-exclusive live pre-tax `items_json` vs post-tax `SaleInvoiceItem` parity with fractional-rounding verification (`100%` preflight/dry-run agreement).
2. **Finding 2 (Critical — Cross-Company `Item.id` Linkage):** Resolved via `valid_items_by_company` (`Item.company_id -> Set[Item.id]`) quarantining cross-company references (`CROSS_COMPANY_ITEM_ID`) while preserving same-company active/inactive links and deleted/`UNKNOWN_ITEM_ID` soft links.
3. **Finding 3 (High — Half-Cutover Fail-Closed Startup):** Resolved in `ensure_initialized()` (`db/traditional_database.py`) and `app.py` (`sys.exit(1)`), failing closed whenever `invoices_requiring_backfill > 0` or `invoices_invalid_count > 0` even at `head_revision`.

---

## 3. Baseline Test Record & Non-Critical Follow-Ups

- **Verified Regression Evidence Preserved:**
  - Phase 1 rejection & final safety suites: `17 passed` (`exit 0`).
  - Fast Billing & shared config isolation suites: `55 passed` (`exit 0`).
- **Known Historical Baseline Hash-Lock Mismatches (`4` Failing Tests — Not Newly Passing):**
  - `test_production_database_isolation_check` (Suite 2: `26 passed, 1 failed`)
  - `test_web_bridge_traditional_sales_ipc_print_and_prod_isolation`, `test_classification_remediation_production_dbs_untouched`, `test_production_databases_unchanged_readonly` (Suite 4: `115 passed, 3 failed`)
  - Recorded accurately as known failures caused solely by `data/traditional_billing.db` retaining its post-incident SHA-256 (`8d4ee9f2...`) instead of the pre-incident baseline (`bd75b7ef...`).
- **Non-Critical Follow-Up (Invalid-JSON Diagnostic Limitation):**
  - On `0`-line unbackfilled invoices with invalid JSON lines (e.g., `CROSS_COMPANY_ITEM_ID`), `_inspect_sales_invoice_backfill_sqlite()` increments `invoices_requiring_backfill` without parsing lines into `invoices_invalid_count` (`0` until `backfill_sales_invoice_items(dry_run=True)` evaluates them and sets `quarantined=1`). Startup and cutover still fail closed reliably via `invoices_requiring_backfill > 0`.

---

## 4. Protected Databases & Unauthorized Restoration Boundary

Read-only verification (`mode=ro&immutable=1`, `integrity_check = ok`, `foreign_key_check = 0`) confirms zero modifications:

| Database Path | Revision | SHA-256 |
|---|---|---|
| `data/traditional_billing.db` | `018_add_quotations` | `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` |
| `backups/forensic_traditional_billing_20261204_090017.db` | `018_add_quotations` | `8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae` |
| `backups/pristine_traditional_billing.db` | `009_merge_config_and_payments` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` |
| `data/anti_matrix_billing.db` | `[]` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` |

> **Separation Notice:** Restoration of `data/traditional_billing.db` from `backups/pristine_traditional_billing.db` remains **unauthorized and strictly separate** from Phase 1 acceptance.

---

## 5. Open Release Gates & Next Milestone Entry Conditions

1. **Open Environment Release Gates (`NOT TESTED`):**
   - Windows desktop runtime, path/handle behavior (`DEF-10`, `DEF-25`), and frozen PyInstaller packaging (`G9`, `G13`).
   - Genuine 2 GB total system RAM hardware/VM validation (`G11`).
2. **Open Product Scope (`NO-GO / HOLD`):**
   - Remaining defects `DEF-06`–`DEF-11` and `DEF-13`–`DEF-33` across Phases 2–7 remain open in [BILLING_DEFECT_REGISTER.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_DEFECT_REGISTER.md) and [BILLING_RELEASE_ACCEPTANCE_MATRIX.md](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_RELEASE_ACCEPTANCE_MATRIX.md).
3. **Next Milestone Entry Conditions:**
   - Explicit authorization must be granted before initiating **Phase 2** implementation.
   - Separate explicit operational authorization is required before any restoration or controlled cutover of `data/traditional_billing.db`.
