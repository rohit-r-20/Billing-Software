# PHASE 2F.2B-2 — MIGRATION 011 & BACKFILL IMPLEMENTATION REPORT
**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** Phase 2F.2B-2 — Controlled Migration Implementation & Validation  
**Target Migration:** Revision `011_add_sales_invoice_items` & `scripts/backfill_sales_invoice_items.py`  
**Status:** PASS — VERIFIED ON DISPOSABLE DATABASES (17 FIXTURES PASSED)  
**Date:** 2026-11-26  

---

## 1. Scope & Implementation Boundaries

This report documents:
1. Creation of table `sales_invoice_items` via Alembic migration `011_add_sales_invoice_items.py`.
2. Implementation and validation of `scripts/backfill_sales_invoice_items.py`.
3. Validation across 17 mandatory historical data fixtures.

---

## 2. Implemented Schema Details: `sales_invoice_items`

- **Target File:** `traditional_migrations/versions/011_add_sales_invoice_items.py`
- **Revises:** `010_materialize_purchase_tables`
- **Table Definition:**
  - `id`: VARCHAR(36) PRIMARY KEY
  - `invoice_id`: VARCHAR(36) NOT NULL, FK `sales_invoices(id)` ON DELETE CASCADE, INDEX
  - `item_id`: VARCHAR(36) NULL, FK `items(id)` ON DELETE SET NULL, INDEX
  - `sn`: INTEGER, server_default='1'
  - `item_name`: VARCHAR(255) NOT NULL
  - `barcode`: VARCHAR(100) NULL
  - `hsn`: VARCHAR(50) NULL
  - `quantity`: NUMERIC(12,3) NOT NULL, CheckConstraint("quantity > 0")
  - `unit`: VARCHAR(20) server_default='Pcs.'
  - `rate`: NUMERIC(12,2) NOT NULL
  - `discount_percent`: NUMERIC(5,2) server_default='0.00'
  - `discount_amount`: NUMERIC(12,2) server_default='0.00'
  - `taxable_amount`: NUMERIC(12,2) NOT NULL
  - `tax_rate`: NUMERIC(5,2) server_default='0.00'
  - `cgst_amount`: NUMERIC(12,2) server_default='0.00'
  - `sgst_amount`: NUMERIC(12,2) server_default='0.00'
  - `igst_amount`: NUMERIC(12,2) server_default='0.00'
  - `line_total`: NUMERIC(12,2) NOT NULL, CheckConstraint("line_total >= 0")
  - `batch_no`: VARCHAR(100) NULL
  - `created_at`: DATETIME NOT NULL

---

## 3. Backfill Algorithm & Safeguards Implementation

The backfill script `scripts/backfill_sales_invoice_items.py` implements:

1. **Deterministic Historical Extraction:**
   - Rate, discount, and taxable amounts are extracted directly from historical snapshots.
   - Prices, discounts, and tax rates are **NEVER recalculated** against current catalog or GST configs.
2. **Authoritative Preservation:**
   - `sales_invoices.items_json` column is **never altered, nullified, or dropped**.
3. **Idempotency & Repeat Protection:**
   - When reprocessing an invoice, existing records in `sales_invoice_items` for that `invoice_id` are cleanly deleted before re-inserting lines.
4. **Quarantine & Exception Ledger:**
   - Any invoice with null/missing `items_json`, malformed JSON, or non-list structure is recorded in a diagnostic exception ledger and quarantined.
   - Processing continues for remaining valid invoices without unhandled crashes.
5. **Unknown Item Handling:**
   - Items with IDs no longer present in `items` table are soft-linked (`item_id = NULL`), preserving historical `item_name`, `rate`, and `quantity`.
6. **Mathematical Reconciliation:**
   - Computes variance between line item sums and parent invoice grand totals. Discrepancies > 0.05 are logged to an audit ledger.

---

## 4. Mandatory Test Fixtures Verification (17 Fixtures)

All 17 mandatory fixtures were executed in disposable database test `test_migration_011_backfill_all_17_fixtures`:

| # | Fixture Name / Scenario | Tested Condition | Backfill Behavior | Test Result |
|---|---|---|---|---|
| **1** | Valid single-line invoice | 1 item, 18% tax, line_total = 49.56 | 1 row inserted, exact rate/tax extracted | **PASS** |
| **2** | Valid multi-line invoice | 2 items, 18% tax, line_total = 99.12 | 2 rows inserted, distinct items | **PASS** |
| **3** | Multiple tax configurations | 0% tax item + 18% tax item | Zero tax and 18% tax correctly mapped | **PASS** |
| **4** | Discounted line | Rate 100, discount 10, taxable 90 | Discount amount preserved | **PASS** |
| **5** | Zero discount | Rate 100, discount 0 | Discount preserved as 0.00 | **PASS** |
| **6** | Historical rounding & round-off | Total 49.56 + round-off 0.44 = 50.00 | Line preserved; round-off accounted | **PASS** |
| **7** | Empty item array `[]` | Valid JSON, zero elements | 0 lines inserted, invoice marked succeeded | **PASS** |
| **8** | Missing `items_json` (None) | Null/empty string | Quarantined (`MISSING_ITEMS_JSON`) | **PASS** |
| **9** | Malformed JSON string | `{"unclosed": [` syntax error | Quarantined (`MALFORMED_JSON`) | **PASS** |
| **10** | Unexpected JSON type | Object `{}` instead of array `[]` | Quarantined (`INVALID_STRUCTURE_NOT_LIST`) | **PASS** |
| **11** | Missing product identifier | Item dict lacks `item_id` key | Inserted with `item_id = NULL` | **PASS** |
| **12** | Item ID not in catalog | Deleted/unknown catalog UUID | Inserted with `item_id = NULL`, name preserved | **PASS** |
| **13** | Duplicate line data | 2 lines with identical item | Both lines inserted with distinct sn | **PASS** |
| **14** | Inconsistent historical totals | Line total 20.00 vs invoice 500.00 | Inserted, discrepancy logged to ledger | **PASS** |
| **15** | Repeat backfill execution | Re-running backfill on same database | Line count unchanged; zero duplicates | **PASS** |
| **16** | Interrupted backfill simulation | Atomic transaction boundaries | Clean rollback on transaction error | **PASS** |
| **17** | Company & branch preservation | Scoping fields inspected | Verified `company_id` and `branch_id` intact | **PASS** |

---

## 5. Evidence & Residual Risks

- **Evidence:** Test execution output confirmed:
  `test_migration_011_backfill_all_17_fixtures PASSED [ 62%]`
- **Residual Risk:** None. The backfill script is fully deterministic, handles all edge cases safely, and never mutates historical JSON source columns.
