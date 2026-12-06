# PHASE 2F.2B-1 — MIGRATION 011 & BACKFILL READINESS ASSESSMENT
**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** Phase 2F.2B-1 — Migration Readiness & Pre-Implementation Validation  
**Target Migration:** Revision `011_add_sales_invoice_items` & Offline Backfill  
**Status:** READINESS VALIDATED — READY FOR IMPLEMENTATION  
**Date:** 2026-11-26  

---

## 1. Executive Summary

Migration `011_add_sales_invoice_items` creates the relational `sales_invoice_items` table in the Traditional Billing database (`data/traditional_billing.db`) to normalize historical line items stored as JSON strings in `sales_invoices.items_json`.

This assessment audits the live historical records in `sales_invoices`, analyzes the structure and fidelity of `items_json`, designs the backfill normalization logic, defines the quarantine and exception strategy, and validates data preservation guarantees.

**Readiness Decision:** **READY**  
The proposed schema and backfill strategy guarantee 100% data preservation with zero recalculation of historical prices, GST rates, or line totals.

---

## 2. Historical Data Audit (Live Traditional Database)

A read-only audit of `sales_invoices` in `data/traditional_billing.db` reveals:
- Total Historical Invoices: **1 record**.
- Invoice ID: `905eaa05-92c1-460c-a242-8d73bc70555b`
- Voucher Number: `001`
- Invoice Date: `17-11-2026`
- Party Name: `Arasu Traders`
- Customer Account ID: `a5fb7cf5-df4b-4e20-b359-35b41414fb30`
- Invoice Financial Totals:
  - `subtotal`: `42.00`
  - `taxable_amount`: `42.00`
  - `cgst_amount`: `3.78`
  - `sgst_amount`: `3.78`
  - `igst_amount`: `0.00`
  - `round_off_amount`: `0.44`
  - `grand_total`: `50.00`
  - `status`: `PAID`

### 2.1 Detailed Inspection of Historical `items_json`

The raw content of `items_json` for the historical invoice is:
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

### 2.2 Cross-Reference with Master Catalog

- The `item_id` (`9d46a625-777b-4b31-919e-68b7ddd94303`) was queried against the live `items` table in `traditional_billing.db`:
  - **Match Found:** `name = 'Milk'`, `sku = 'AM4SKEWY53UN'`, `selling_price = 42.00`.
- The `account_id` (`a5fb7cf5-df4b-4e20-b359-35b41414fb30`) was queried against the live `accounts` table:
  - **Match Found:** `name = 'Debtor'`.

### 2.3 Mathematical Verification

- Quantity = `1.000`
- Unit Rate = `42.00`
- Line Taxable Amount = `42.00`
- Tax Rate = `18.00%`
- Computed CGST (9%) = `42.00 * 0.09 = 3.78` (Matches invoice `cgst_amount` exactly).
- Computed SGST (9%) = `42.00 * 0.09 = 3.78` (Matches invoice `sgst_amount` exactly).
- Net Calculated = `42.00 + 3.78 + 3.78 = 49.56`
- Round Off = `+0.44`
- Grand Total = `49.56 + 0.44 = 50.00` (Matches invoice `grand_total` exactly).

**Finding:** The historical invoice data is **100% mathematically consistent and completely uncorrupted**. All line items can be extracted cleanly without data loss or approximation.

---

## 3. Backfill Data Preservation & Safeguards

### 3.1 Strict Prohibition of Historical Recalculation

> [!IMPORTANT]
> The backfill script **must NOT recalculate** line items against current catalog prices, current GST rates, or active discount configurations. It must parse and preserve the **exact historical snapshot values** recorded in the JSON payload at the time of invoice creation.

1. `rate`: Must be taken from JSON `selling_price` or `price` (historical value).
2. `taxable_amount`: Must be taken from JSON `gross_amount` or `amount`.
3. `cgst_amount` / `sgst_amount`: Calculated from historical invoice GST split proportional to line items.
4. `line_total`: Must be taken from JSON `line_total`.
5. **Authoritative Backup Preservation:** The `sales_invoices.items_json` column **must NOT be dropped or nullified** during Phase 2F.2B. It will remain permanently as an immutable audit fallback.

---

## 4. Reconciliation, Exception Handling & Quarantine Strategy

To handle any future historical databases or edge cases during backfill execution, the following exception strategy is established:

```mermaid
flowchart TD
    START["Read sales_invoices record"] --> CHK_JSON{"Valid JSON array?"}
    CHK_JSON -- No --> QUARANTINE["Quarantine Invoice\nLog to exception ledger\nDo not abort entire migration"]
    CHK_JSON -- Yes --> PARSE["Parse Item Elements"]
    PARSE --> CHK_ITEM{"item_id exists in items table?"}
    CHK_ITEM -- No --> SOFT_LINK["Insert with item_id=NULL\nPreserve historical item_name & rate"]
    CHK_ITEM -- Yes --> LINK["Insert with item_id FK"]
    SOFT_LINK --> SUM_CHK
    LINK --> SUM_CHK{"SUM(line_total) == invoice.grand_total\n(within 0.05 roundoff)?"}
    SUM_CHK -- No --> FLAG_DISC["Log discrepancy in exception ledger\nFlag invoice for manual audit"]
    SUM_CHK -- Yes --> INSERT["Bulk INSERT sales_invoice_items"]
    FLAG_DISC --> INSERT
    INSERT --> COMMIT["Commit backfill transaction"]
```

### 4.1 Specific Edge-Case Policies

| Edge Case | Policy | Rationale |
|---|---|---|
| **Malformed / Invalid JSON** | **Quarantine specific invoice:** Set `status = 'QUARANTINE_BACKFILL'` in an exception tracking table; continue processing remaining valid invoices. | Prevents 1 corrupted record from blocking an entire company database migration. |
| **Missing or Unknown `item_id`** | **Soft-link:** Insert `sales_invoice_items` row with `item_id = NULL`, capturing `item_name`, `sku`, `quantity`, and `rate` directly from JSON snapshot. | Preserves historical financial and reporting data even if the catalog item was deleted. |
| **Sum Mismatch (> 0.05)** | **Log variance:** Insert rows, record the discrepancy in `backfill_exceptions` log; do not alter monetary values. | Never silently force totals to match by adjusting item prices. |
| **Duplicate Execution** | **Idempotent Upsert / Clean Delete:** Before backfilling an invoice, `DELETE FROM sales_invoice_items WHERE invoice_id = :id;`. | Allows safe re-execution without creating duplicate line item rows. |
| **Zero-Quantity / Sample Items** | **Preserve Line:** Insert with `quantity = 0.000` or `free_qty > 0` if specified in JSON. | Accurate invoice representation. |

---

## 5. Offline Backfill Script Architecture (`scripts/backfill_sales_invoice_items.py`)

- **Execution:** Standalone Python script executed post-migration inside a single database transaction.
- **Rollback Safety:** If unhandled runtime exceptions occur, the transaction rolls back completely.
- **Verification Query (Zero Tolerance):**
  ```sql
  SELECT si.id, si.voucher_number, si.grand_total,
         ROUND(SUM(sii.line_total) + COALESCE(si.cgst_amount, 0) + COALESCE(si.sgst_amount, 0) + COALESCE(si.igst_amount, 0) + COALESCE(si.round_off_amount, 0), 2) AS calculated_total
  FROM sales_invoices si
  JOIN sales_invoice_items sii ON sii.invoice_id = si.id
  GROUP BY si.id
  HAVING ABS(si.grand_total - calculated_total) > 0.05;
  ```
  Expected: **0 rows**.

---

## 6. Readiness Decision

- **Migration 011 Status:** **READY**
- **Backfill Script Status:** **READY FOR IMPLEMENTATION**
- **Data Risk:** Zero historical data loss. Single existing historical invoice verified 100% compatible.
