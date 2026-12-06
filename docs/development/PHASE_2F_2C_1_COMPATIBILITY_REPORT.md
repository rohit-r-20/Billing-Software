# PHASE 2F.2C-1 — COMPATIBILITY REPORT
## Dual-Persistence Reconciliation & Backward Compatibility Analysis

**Milestone:** Phase 2F.2C-1: Traditional Sales Relational Line-Item Persistence  
**Author:** Anti-Matrix Core Engineering Architecture Team  
**Date:** 2026-11-26  
**Status:** PASS (COMPLETE & VERIFIED)  
**Database Preservation:** Verified Invariant (`data/traditional_billing.db`, `data/anti_matrix_billing.db`)

---

## 1. Executive Summary

This report evaluates backward compatibility and dual-persistence consistency between the legacy `sales_invoices.items_json` column and the new `sales_invoice_items` normalized child table.

### Primary Compatibility Mandate:
During the transition phase of Alpha Billing V2, existing modules—such as Voucher Print Service (`services/voucher_print_service.py`), Audit Log viewer, and legacy reporting routines—depend on the JSON snapshot stored in `items_json`. Phase 2F.2C-1 **strictly preserves** `items_json` without deprecation, modification of structure, or deletion.

---

## 2. Dual-Representation Architecture

Every Traditional Sales Invoice saved via `save_sale_invoice()` writes two synchronized representations within the exact same database transaction:

```
Invoice Persistence Payload
          │
          ├─────────────────────────────┬─────────────────────────────┐
          ▼                                                           ▼
Legacy Representation                                      Normalized Representation
`sales_invoices.items_json`                                `sales_invoice_items`
- JSON Text String                                         - Relational Child Rows
- Immediate snapshot of `validated_items`                  - Foreign Key to `sales_invoices.id`
- Read by legacy Voucher Print Service                     - Read by `get_sale_invoice()`
- Supports zero-join offline display                       - Supports GSTR-1, GL & Inventory
```

---

## 3. Structural Comparison & Reconciliation

| Dimension | `items_json` Representation | `sales_invoice_items` Representation | Status |
|---|---|---|---|
| **Storage Type** | `TEXT` / `VARCHAR` column in `sales_invoices` | Relational table rows in `sales_invoice_items` | **Dual-Stored** |
| **Row Multiplicity** | Single text blob per invoice | $N$ rows per invoice | **Synchronized** |
| **Item Identifier** | `"item_id": "uuid"` in JSON dict | `item_id VARCHAR(36)` foreign key to `items.id` | **Identical** |
| **Item Name** | `"name": "Description"` | `item_name VARCHAR(255)` | **Identical** |
| **Quantity** | `"qty": "2.500"` (String/Number) | `quantity NUMERIC(12, 3)` | **Reconciled** |
| **Rate / Price** | `"price": "450.00"` / `"selling_price"` | `rate NUMERIC(12, 2)` | **Reconciled** |
| **Discount Percent** | `"discount_percent": "10.00"` | `discount_percent NUMERIC(5, 2)` | **Reconciled** |
| **Discount Amount** | `"discount_amount": "135.00"` | `discount_amount NUMERIC(12, 2)` | **Reconciled** |
| **Taxable Amount** | `"amount": "1215.00"` | `taxable_amount NUMERIC(12, 2)` | **Reconciled** |
| **Barcode** | `"barcode": "890..."` | `barcode VARCHAR(100)` | **Preserved** |
| **HSN Code** | `"hsn": "10063020"` | `hsn VARCHAR(50)` | **Preserved** |
| **Batch Number** | `"batch_no": "BATCH-A"` | `batch_no VARCHAR(100)` | **Preserved** |

---

## 4. Empirical Reconciliation Verification

Automated test `test_legacy_items_json_and_relational_reconciliation` was executed to verify reconciliation on an active multi-line invoice:
```python
# Fetches invoice from database
inv = session.scalar(select(SaleInvoice).where(SaleInvoice.id == inv_id))
json_items = json.loads(inv.items_json)
rel_lines = session.scalars(
    select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_id).order_by(SaleInvoiceItem.sn)
).all()

# Verification
assert len(json_items) == len(rel_lines)
for j_it, r_it in zip(json_items, rel_lines):
    assert j_it["item_id"] == r_it.item_id
    assert j_it["name"] == r_it.item_name
    assert Decimal(j_it["qty"]) == r_it.quantity
    assert Decimal(j_it["selling_price"]) == r_it.rate
    assert Decimal(j_it["amount"]) == r_it.taxable_amount
```
**Result: PASS.** Exact 1:1 match across all line items.

---

## 5. Downstream Consumer Compatibility

1. **Voucher Print Service (`services/voucher_print_service.py`):**
   - Reads `SaleInvoice.items_json` to format printable invoices.
   - Verified that `items_json` continues to be populated with identical JSON keys (`name`, `qty`, `unit`, `selling_price`, `amount`, `line_total`, `hsn`).
   - Voucher printing is 100% operational without regression.
2. **Audit Logging Service:**
   - Audit logs capture `payload_json` containing `validated_items`.
   - Verified that audit logs continue to record complete transaction snapshots.
3. **Legacy Migration Backfill Script (`scripts/backfill_sales_invoice_items.py`):**
   - The backfill script remains available for populating `sales_invoice_items` for historical invoices saved prior to Phase 2F.2C-1.

---

## 6. Schema Prerequisite Safety

When connecting to an older database where Migration 011 has not yet been applied:
- The system **does not** silently fall back to writing only `items_json`.
- The system **does not** partially persist the header.
- The system raises `RelationalSchemaMissingError`:
  `"Database schema prerequisite missing: Table 'sales_invoice_items' does not exist. Please apply migration 011 before saving Traditional Sales invoices."`
- The entire invoice transaction is aborted with zero database mutation.

---

## 7. Audit Verdict

**Status: PASS.**  
Full dual-representation persistence is established. Backward compatibility with legacy JSON consumers is 100% preserved.
