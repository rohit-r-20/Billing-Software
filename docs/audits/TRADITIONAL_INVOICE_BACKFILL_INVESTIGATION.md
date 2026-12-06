# Traditional Billing Startup Block — Read-Only Investigation Report

**Date:** `2026-12-06`  
**Mode:** Strict Read-Only Investigation (`file:...?mode=ro&immutable=1`; zero database, code, or test modifications)

---

## 1. Exact Affected Invoice Identification

- **Table:** `sales_invoices` in `data/traditional_billing.db` (1 total row)
- **Invoice ID (`id`):** `905eaa05-92c1-460c-a242-8d73bc70555b`
- **Voucher ID (`voucher_id`):** `a7218965-54a8-4cbb-8d3f-25e5c6d063c9`
- **Voucher Number / Series:** `"001"` (`series = "Main"`, `sequence_number = 1`, `financial_year = "2026-2027"`)
- **Date / Created At:** `vch_date = "17-11-2026"`, `created_at = "2026-11-17 13:11:02.222500"`
- **Company / Branch:** `company_id = "be193886-cce2-4755-a43f-c075cdb780cf"` (`CORP01` — `"Anti - Matrix"`, `state = "Tamilnadu"`), `branch_id = "34d9bbea-61e7-42a0-a252-db036208b7a7"`
- **Customer:** `party_name = "Arasu Traders"`, `account_id = "a5fb7cf5-df4b-4e20-b359-35b41414fb30"`, `customer_category = "Direct Customer"`
- **Tax & Payment:** `sale_type = "L/GST-18%"`, `payment_method = "CASH"`, `payment_mode = "CASH"`, `status = "PAID"`
- **Header Totals:** `subtotal = 42`, `taxable_amount = 42`, `cgst_amount = 3.78`, `sgst_amount = 3.78`, `igst_amount = 0`, `round_off_amount = 0.44`, `grand_total = 50`, `total_amount = 50`
- **Related Records:**
  - `sales_invoice_items`: `0` rows
  - `journal_entries`: `0` rows
  - `stock_movements`: `0` rows
  - `receipt_allocations`: `0` rows
  - `audit_logs`: `id = "5c9e5d05-d283-4023-a3b8-d339279d7ab3"` (`SALES_INVOICE_CREATED` at `2026-11-17 13:11:02.223655`)
  - `items`: Item `9d46a625-777b-4b31-919e-68b7ddd94303` (`"Milk"`, `sku = "AM4SKEWY53UN"`, `company_id = "be193886-cce2-4755-a43f-c075cdb780cf"`) exists in the `items` master table.

---

## 2. Root Cause & Migration History

1. **Pre-Cutover Origin (`2026-11-17`):** Invoice `"001"` was created on `2026-11-17` while `data/traditional_billing.db` was at Alembic revision `009_merge_config_and_payments` (before relational `sales_invoice_items` existed in revision `011_add_sales_invoice_items`), storing its line item in `sales_invoices.items_json` only.
2. **Unbackfilled Schema Upgrade (`2026-12-04 09:00:17`):** During the Phase 1 incident documented in `MVP_PROGRESS.md` and `PHASE_1_FORMAL_CLOSURE.md`, `alembic command.upgrade(..., "head")` ran against `data/traditional_billing.db` from `009_merge_config_and_payments` to `018_add_quotations` without executing `scripts/backfill_sales_invoice_items.py`.
3. **Fail-Closed Startup Gate (`db/traditional_database.py:955-974`):** `TraditionalDatabaseManager.ensure_initialized()` checks `inspect_migration_state()` and intentionally raises `TraditionalMigrationRequiredError` whenever `invoices_requiring_backfill > 0` or `invoices_invalid_count > 0` even at head revision `018_add_quotations`.

---

## 3. Original Data Availability & Backup Comparison

### Original Line-Item Payload (`sales_invoices.items_json` & `audit_logs.payload_json`)
```json
[
  {
    "sn": 1,
    "item_id": "9d46a625-777b-4b31-919e-68b7ddd94303",
    "sku": "AM4SKEWY53UN",
    "name": "Milk",
    "unit": "Pcs.",
    "tax_category": "GST 18%",
    "tax_rate_percent": "18.00",
    "hsn": "",
    "selling_price": "42.00",
    "price": "42.00",
    "qty": "1",
    "gross_amount": "42.00",
    "discount_percent": "0",
    "discount_amount": "0.00",
    "amount": "42.00",
    "line_total": "42.00"
  }
]
```
The full original line data is **100% intact** in both `sales_invoices.items_json` and `audit_logs.payload_json`, and the referenced `item_id` exists in `items` for the same company.

### Read-Only Backup Comparison

| Database File | Alembic Revision | `sales_invoices` | `sales_invoice_items` | `items` | `journal_entries` | `stock_movements` |
|---|---|---|---|---|---|---|
| `data/traditional_billing.db` | `018_add_quotations` | `1` (`"001"`, `2026-11-17`) | `0` | `2` | `0` | `0` |
| `backups/forensic_traditional_billing_20261204_090017.db` | `018_add_quotations` | `1` (`"001"`, `2026-11-17`) | `0` | `2` | `0` | `0` |
| `backups/pristine_traditional_billing.db` | `009_merge_config_and_payments` | `1` (`"001"`, `2026-11-17`) | N/A (table absent) | `2` | `0` | `0` |

**Scope Determination:** The issue is **isolated strictly to this single pre-MVP invoice (`"001"`)**. It is not a wider multi-invoice migration defect.

---

## 4. Financial & Inventory Impact
- Invoice `"001"` is a historical `2026-11-17` cash invoice (`grand_total = 50.00`: `taxable_amount = 42.00`, `cgst_amount = 3.78`, `sgst_amount = 3.78`, `round_off_amount = 0.44`) with `0` `journal_entries`, `0` `stock_movements`, and `0` `receipt_allocations`.
- Backfilling its 1 `sales_invoice_items` row reconciles `SUM(sales_invoice_items)` (`42.00 + 3.78 + 3.78 = 49.56` + header `round_off_amount = 0.44` = `50.00`) with the `sales_invoices` header without altering any existing financial or inventory balances.

---

## 5. Safest Proposed Recovery Procedure *(Pending Explicit Owner Approval)*

**Can recovery be performed without losing existing transactions?** **Yes** — 100% non-destructive relational backfill of `sales_invoice_items` for invoice `"001"`.

1. **Preserve Existing Backups:** Keep `backups/pristine_traditional_billing.db` (`009`) and `backups/forensic_traditional_billing_20261204_090017.db` (`018`) untouched, and take a fresh pre-backfill copy of `data/traditional_billing.db`.
2. **Dry-Run Verification:** Execute `scripts/backfill_sales_invoice_items.py` with `--dry-run` against a disposable copy of `data/traditional_billing.db` and verify `invoices_requiring_backfill = 1`, `invoices_invalid_count = 0`, and `parity_verified = True`.
3. **Controlled Backfill Execution:** Run `scripts/backfill_sales_invoice_items.py` (write mode) against `data/traditional_billing.db` inside a single atomic transaction to insert the 1 `sales_invoice_items` row for `905eaa05-92c1-460c-a242-8d73bc70555b`.
4. **Post-Recovery Validation:**
   - Verify `TraditionalDatabaseManager.inspect_migration_state()` reports `invoices_requiring_backfill = 0`, `invoices_invalid_count = 0`, `sales_invoices_count = 1`, `sales_invoice_items_count = 1`.
   - Verify `PRAGMA integrity_check == 'ok'` and `PRAGMA foreign_key_check == 0`.
   - Verify `TraditionalDatabaseManager.ensure_initialized()` succeeds without raising `TraditionalMigrationRequiredError`.
   - Note that modifying `data/traditional_billing.db` will change its SHA-256 hash from `8d4ee9f2...` (consistent with `DEC-03` in `RELEASE_READINESS_AUDIT.md`).
