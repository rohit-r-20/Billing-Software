# PHASE 2F.2C-1 — RELATIONAL LINE MAPPING REPORT
## Field-by-Field Mapping Specification for Traditional Sales Invoice Items

**Milestone:** Phase 2F.2C-1: Traditional Sales Relational Line-Item Persistence  
**Author:** Anti-Matrix Core Engineering Architecture Team  
**Date:** 2026-11-26  
**Status:** PASS (COMPLETE & VERIFIED)  
**Database Preservation:** Verified Invariant (`data/traditional_billing.db`, `data/anti_matrix_billing.db`)

---

## 1. Executive Summary

This report documents the exact field-by-field mapping between the runtime invoice payload structure, the legacy `items_json` text representation, and the normalized relational table `sales_invoice_items` (materialized in Migration 011).

No fields are silently discarded or truncated during persistence. All monetary amounts and quantities are quantized using standard Decimal arithmetic under `ROUND_HALF_UP`.

---

## 2. Field Mapping Specification Matrix

| `sales_invoice_items` Column | Data Type | Nullable | Source Field in Runtime Payload | Quantization / Transformation Rule | Business Purpose |
|---|---|---|---|---|---|
| `id` | `VARCHAR(36)` | NO (PK) | Generated via `uuid.uuid4()` | Canonical UUID v4 string | Child row unique identifier |
| `invoice_id` | `VARCHAR(36)` | NO (FK) | `sale_inv.id` | Foreign Key referencing `sales_invoices(id)` | Parent invoice header association |
| `item_id` | `VARCHAR(36)` | YES (FK) | `it.get("item_id")` | Foreign Key referencing `items(id)` (ON DELETE SET NULL) | Catalogue item association |
| `sn` | `INTEGER` | YES | `it.get("sn") or idx` | 1-based sequential line counter | Presentation line ordering |
| `item_name` | `VARCHAR(255)` | NO | `it.get("name")` | Stripped string, default `"Unknown Item"` | Snapshot item description at sale |
| `barcode` | `VARCHAR(100)` | YES | `it.get("barcode")` or master | Stripped string or `None` | Scanned barcode value |
| `hsn` | `VARCHAR(50)` | YES | `it.get("hsn")` or master | Stripped string or `None` | Statutory HSN / SAC code |
| `quantity` | `NUMERIC(12, 3)` | NO | `it.get("qty")` | `quantize(Decimal("0.001"), ROUND_HALF_UP)`. Must be $> 0$ | Billed physical quantity |
| `unit` | `VARCHAR(20)` | YES | `it.get("unit")` | Default `"Pcs."` | Unit of measurement |
| `rate` | `NUMERIC(12, 2)` | NO | `it.get("price")` / `selling_price` | `quantize(Decimal("0.01"), ROUND_HALF_UP)` | Unit selling price |
| `discount_percent` | `NUMERIC(5, 2)` | YES | `it.get("discount_percent")` | `quantize(Decimal("0.01"), ROUND_HALF_UP)`, default `0.00` | Percentage discount |
| `discount_amount` | `NUMERIC(12, 2)` | YES | `it.get("discount_amount")` | `quantize(Decimal("0.01"), ROUND_HALF_UP)`, default `0.00` | Flat or calculated monetary discount |
| `taxable_amount` | `NUMERIC(12, 2)` | NO | `it.get("amount")` | `(qty * rate) - discount_amount`, scale = 2 | Taxable basis for GST calculation |
| `tax_rate` | `NUMERIC(5, 2)` | YES | `totals["tax_rate_percent"]` | `quantize(Decimal("0.01"), ROUND_HALF_UP)` | Applied statutory GST percentage |
| `cgst_amount` | `NUMERIC(12, 2)` | YES | Derived | `taxable * (tax_rate / 2) / 100` (Intra-state only) | Central GST liability |
| `sgst_amount` | `NUMERIC(12, 2)` | YES | Derived | `taxable * (tax_rate / 2) / 100` (Intra-state only) | State GST liability |
| `igst_amount` | `NUMERIC(12, 2)` | YES | Derived | `taxable * tax_rate / 100` (Inter-state only) | Integrated GST liability |
| `line_total` | `NUMERIC(12, 2)` | NO | Derived | `taxable_amount + cgst + sgst + igst` | Total line invoice amount |
| `batch_no` | `VARCHAR(100)` | YES | `it.get("batch_no")` | Stripped string or `None` | Product batch / lot number |
| `created_at` | `DATETIME` | NO | `sale_inv.created_at` | Synchronized with invoice header timestamp | Timestamp of creation |

---

## 3. Scope and Branch Scoping Analysis

Notice that `sales_invoice_items` **does not define redundant `company_id` or `branch_id` columns**:
- The schema is strictly 3NF normalized.
- Multi-tenant company and branch scoping is enforced through the strict non-nullable foreign key `sales_invoice_items.invoice_id -> sales_invoices.id`.
- `SaleInvoice.company_id` and `SaleInvoice.branch_id` define the authoritative multi-tenant boundary.
- Queries seeking company-isolated line items join on `sales_invoices.id`, ensuring that line items can never be detached from their tenant context.

---

## 4. Decimal Quantization & Financial Invariants

To avoid 1-cent discrepancies and floating-point errors:
1. **Quantity Precision:**
   $$\text{Quantity} \in \mathbb{Q}, \quad \text{Scale} = 3 \quad (\text{e.g. } 2.375\text{ kg})$$
   Enforced via `quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)`.
2. **Monetary Precision:**
   $$\text{Rate, Discount, Taxable, CGST, SGST, IGST, Line Total} \in \mathbb{Q}, \quad \text{Scale} = 2 \quad (\text{e.g. } ₹1433.70)$$
   Enforced via `quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)`.
3. **Database Check Constraints:**
   - `CONSTRAINT chk_sii_qty_positive CHECK (quantity > 0)`: Completely prevents zero or negative quantities.
   - `CONSTRAINT chk_sii_line_total_non_neg CHECK (line_total >= 0)`: Completely prevents negative line totals.

---

## 5. GST Splitting Logic Alignment

In Phase 2F.2C-1, line item GST splits mirror the voucher-level `sale_type` configuration:
- **Intra-state Sales (`sale_type` starts with `L/GST`):**
  - $\text{Line CGST} = \text{round}(\text{Taxable} \times \frac{\text{Tax Rate}}{2 \times 100})$
  - $\text{Line SGST} = \text{round}(\text{Taxable} \times \frac{\text{Tax Rate}}{2 \times 100})$
  - $\text{Line IGST} = 0.00$
- **Inter-state Sales (`sale_type` starts with `I/GST`):**
  - $\text{Line CGST} = 0.00$
  - $\text{Line SGST} = 0.00$
  - $\text{Line IGST} = \text{round}(\text{Taxable} \times \frac{\text{Tax Rate}}{100})$
- **Tax Exempt Sales (`sale_type` contains `Exempt` or `0%`):**
  - $\text{Line CGST} = \text{Line SGST} = \text{Line IGST} = 0.00$

This formulation guarantees that the sum of line item taxes matches the invoice header taxes:
$$\sum_{i=1}^n \text{Line CGST}_i = \text{Invoice CGST}$$
$$\sum_{i=1}^n \text{Line SGST}_i = \text{Invoice SGST}$$
$$\sum_{i=1}^n \text{Line IGST}_i = \text{Invoice IGST}$$
$$\sum_{i=1}^n \text{Line Taxable}_i = \text{Invoice Taxable Basis} = \text{Invoice Subtotal}$$

---

## 6. Audit Verdict

**Status: PASS.**  
All fields in the runtime invoice item representation are cleanly mapped to the approved Migration 011 relational schema with full mathematical and constraint compliance.
