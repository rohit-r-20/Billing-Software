# Phase 1 — Final Rejection Remediation Report (`DEF-03` / Invoice Backfill)

**Date:** 2026-12-04  
**Status:** `READY FOR FINAL INDEPENDENT RE-AUDIT` *(Phase 1 NOT self-approved; Phase 2 NOT started; protected databases untouched)*  

---

## 1. Scope & Remediated Findings

This remediation addresses strictly the three confirmed findings from [`PHASE_1_FINAL_CLOSURE_AUDIT.md`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_FINAL_CLOSURE_AUDIT.md):

1. **Finding 1 (CRITICAL — Live `TraditionalProductService.save_sale_invoice()` Financial Contract Mismatch)**
   - **Root Cause:**
     1. [`services/traditional_product_service.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_product_service.py#L874-L923) calculates strictly **tax-exclusive** line items and writes `"gross_amount"` (**pre-discount** `qty * price`), `"amount"` (**post-discount taxable base** `gross_amount - discount_amount`), and `"line_total": str(line_amount)` (**pre-tax** equal to `"amount"`) into `SaleInvoice.items_json`. `save_sale_invoice()` ([`L1522-L1545`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/services/traditional_product_service.py#L1522-L1545)) then applies voucher-level `L/GST` (`CGST+SGST`), `I/GST` (`IGST`), or `Exempt` (`0%`) rates and stores **post-tax** `SaleInvoiceItem.line_total = taxable + cgst + sgst + igst`, while invoice `round_off_amount` lives strictly at the header level (`SaleInvoice`).
     2. `_extract_expected_line_specs()` in [`scripts/backfill_sales_invoice_items.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/scripts/backfill_sales_invoice_items.py#L165-L185) and `_inspect_sales_invoice_backfill_sqlite()` in [`db/traditional_database.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_database.py#L588-L600) prioritized `gross_amount` ahead of `amount` (picking pre-discount `100.00` instead of post-discount `90.00`) and rejected valid post-tax normalized rows (`118.00` / `106.20`) whose source JSON had pre-tax `line_total == amount`.
   - **Before / After Financial Examples (Verified via real `TraditionalProductService.save_sale_invoice()`):**
     - *Discounted `I/GST-18%` (`price=100, qty=1, disc=10%`):* JSON `gross_amount=100.00`, `amount=90.00`, `line_total=90.00`; DB row `taxable=90.00`, `igst=16.20`, `line_total=106.20`.
       - Before fix: `LINE_TAXABLE_MISMATCH`; backfill replaced UUID and wrote `taxable=100.00`, `igst=0.00`, `line_total=90.00`.
       - After fix: `invoices_already_complete=1`, `rows_created=0`, UUID / `taxable=90.00` / `igst=16.20` / `line_total=106.20` preserved 100%.
     - *Undiscounted `L/GST-18%` (`price=100, qty=1`):* JSON `amount=100.00`, `line_total=100.00`; DB row `taxable=100.00`, `cgst=9.00`, `sgst=9.00`, `line_total=118.00`.
       - Before fix: `LINE_TOTAL_MISMATCH`; backfill replaced UUID and overwrote `line_total=100.00`.
       - After fix: `invoices_already_complete=1`, `rows_created=0`, UUID / `cgst=9.00` / `sgst=9.00` / `line_total=118.00` preserved 100%.
     - *Corrupted rows still rejected cleanly:* Explicit `line_total=118.00` vs normalized `0.00` -> fails `LINE_TOTAL_MISMATCH`; live pre-tax JSON with corrupted DB `line_total=50.00` (while `taxable=100, cgst=9, sgst=9`) -> fails `LINE_TOTAL_MISMATCH`.
   - **Functions Changed:**
     - [`scripts/backfill_sales_invoice_items.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/scripts/backfill_sales_invoice_items.py): `_extract_expected_line_specs()`, `_is_invoice_backfill_complete()`.
     - [`db/traditional_database.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_database.py): `_inspect_sales_invoice_backfill_sqlite()`.

2. **Finding 2 (CRITICAL — Cross-Company `Item.id` Linkage)**
   - **Root Cause:** `valid_item_ids` loaded `Item.id` globally without filtering by `inv.company_id`, allowing an invoice in Company B referencing an `Item.id` owned by Company A to link across tenants. (`Item` is company-scoped in `db/traditional_models.py` with no `branch_id` column.)
   - **Fix Applied:** Built `valid_items_by_company` (`Item.company_id -> Set[Item.id]`) and `all_catalog_item_ids` in both [`scripts/backfill_sales_invoice_items.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/scripts/backfill_sales_invoice_items.py#L462-L490) (`backfill_sales_invoice_items()`, `_extract_expected_line_specs()`) and [`db/traditional_database.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_database.py#L487-L500) (`_inspect_sales_invoice_backfill_sqlite()`):
     - Same-company active & inactive items retain `item_id`.
     - Absent/deleted `item_id` or omitted `item_id` preserves `UNKNOWN_ITEM_ID` / `None` soft-link behavior.
     - Cross-company `Item.id` quarantines & fails closed (`CROSS_COMPANY_ITEM_ID`) without relinking by name across companies.

3. **Finding 3 (HIGH — Half-Cutover Startup Did Not Fail Closed in `ensure_initialized()`)**
   - **Root Cause:** `ensure_initialized()` (`db/traditional_database.py`) only raised `TraditionalMigrationRequiredError` when `state["needs_upgrade"]` (`current_revision != head_revision`) was `True`. After an interrupted cutover where Alembic committed `018_add_quotations` before backfill failed/rolled back, startup returned cleanly onto unbackfilled data.
   - **Fix Applied:** Updated [`db/traditional_database.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_database.py) (`ensure_initialized()`) to require BOTH `not state["needs_upgrade"]` **AND** `invoices_requiring_backfill == 0` **AND** `invoices_invalid_count == 0` before allowing startup. Incomplete/invalid `018` DBs raise `TraditionalMigrationRequiredError` with exact counts (`invoices_requiring_backfill`, `invoices_invalid_count`, `sales_invoices_count`, `sales_invoice_items_count`) and manual verified-backup recovery instructions, with zero automatic backfill/restore or file deletion.

---

## 2. Files Added / Modified

- [`scripts/backfill_sales_invoice_items.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/scripts/backfill_sales_invoice_items.py)
- [`db/traditional_database.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/db/traditional_database.py)
- [`tests/traditional/test_phase_1_rejection_remediation.py`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/tests/traditional/test_phase_1_rejection_remediation.py) *(new)*
- Documentation: [`MVP_PROGRESS.md`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/MVP_PROGRESS.md), [`BILLING_DEFECT_REGISTER.md`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_DEFECT_REGISTER.md), [`BILLING_RELEASE_ACCEPTANCE_MATRIX.md`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/BILLING_RELEASE_ACCEPTANCE_MATRIX.md), this report, and [`PHASE_1_REJECTION_TEST_EVIDENCE.md`](file:///Users/dhvira/Documents/ANTI%20-%20MATRIX/Billing/PHASE_1_REJECTION_TEST_EVIDENCE.md).

---

## 3. Remaining Limitations & Handoff

- **Non-Transactional DDL Separation:** Alembic still commits DDL prior to `session_scope()` backfill DML during `run_controlled_cutover()`; a failed backfill rolls back DML cleanly and `ensure_initialized()` now blocks startup until manual verified-backup restoration per `recovery_steps` is performed.
- **Environment Scope:** Windows runtime (`win32`) and genuine 2 GB RAM hardware benchmarks remain `NOT TESTED` on this macOS host.
- **Protected DB Restoration:** `data/traditional_billing.db` (`8d4ee9f2...`) and forensic/pristine backups remain untouched pending independent audit acceptance and explicit restoration authorization.

**FINAL STATUS: `READY FOR FINAL INDEPENDENT RE-AUDIT`**
