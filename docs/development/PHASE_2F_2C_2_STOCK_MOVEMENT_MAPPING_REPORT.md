# PHASE 2F.2C-2 — STOCK MOVEMENT MAPPING REPORT
## Relational Line to Stock Movement & Stock Balance Mapping

**Milestone:** Phase 2F.2C-2 — Traditional Sales Stock Deduction & Stock Ledger Integration  
**Date:** 2026-11-26  
**Status:** COMPLETE & AUTHORITATIVE  

---

## 1. Schema Mapping Specification

Every stock-tracked line item persisted into `sales_invoice_items` maps directly to:
1. An update on `stock_balances` (`current_qty_scaled -= scaled_delta`).
2. An immutable insert into `stock_movements`.

| Source Entity (`SaleInvoiceItem`) | Target Entity (`StockMovement`) | Target Entity (`StockBalance`) | Transformation / Rule |
| :--- | :--- | :--- | :--- |
| `company_id` | `company_id` | `company_id` | Strict multi-tenant isolation |
| `branch_id` | `branch_id` | `branch_id` | Single-branch (`BR01`) tenant scope |
| `item_id` | `item_id` | `item_id` | Foreign key to `items.id` |
| `quantity` (e.g. `2.500`) | `qty_scaled` (e.g. `-2500`) | `current_qty_scaled` | `qty_to_scaled(qty)` inverted for outward (`-scaled`) |
| `rate` / `cogs_amount` | `unit_cost` | N/A | Valued at item `cogs_amount` |
| `invoice_id` | `reference_id` | N/A | Foreign reference to `sales_invoices.id` |
| `"SALES_INVOICE"` | `reference_type` | N/A | Constant: `"SALES_INVOICE"` |
| `"SALE"` | `movement_type` | N/A | Constant: `"SALE"` |
| `invoice_id:item_id:sn` | `idempotency_key` | N/A | `f"STOCK_OUT:{invoice_id}:{item_id}:{sn}"` |
| `item_name`, `vch_no`, `sn` | `notes` | N/A | `f"Sales invoice {vch_no} line {sn}"` |
| `created_at` | `created_at` | `updated_at` | UTC timestamp |

---

## 2. Quantity Scaling and Precision Details

Traditional Billing mandates fixed-point integer quantity representation:
$$\text{scaled\_delta} = \text{int}(\text{Decimal}(\text{quantity}) \times 1000)$$

- **Scale Factor:** $1000$ (3 decimal places).
- **Storage:** `stock_balances.current_qty_scaled` is `BigInteger` / `INTEGER`.
- **Constraint:** `CheckConstraint("current_qty_scaled >= 0", name="chk_stock_balances_qty_non_neg")` ensures non-negative balance at the database layer.
- **Ledger Invariant:** Outward movements are stored as negative quantities:
  $$\text{StockMovement.qty\_scaled} = -\text{scaled\_delta}$$

---

## 3. Product Classification & Filtering Rules

### 3.1 Physical vs. Service Line Items
Lines are categorized during line validation in `validate_invoice_items()`:
```python
is_service = bool(
    raw_it.get("is_service")
    or raw_it.get("is_non_stock")
    or (item_record.category and str(item_record.category).lower() in ("service", "services", "non-stock", "non_stock"))
    or (item_record.tax_category and str(item_record.tax_category).lower() in ("service", "services"))
    or (item_record.unit and str(item_record.unit).lower() in ("hours", "hr", "service", "services", "n/a", "na"))
)
```

### 3.2 Execution Routing
- **Physical Products:** Billed, persisted to `sales_invoice_items`, deducted from `stock_balances`, appended to `stock_movements`.
- **Service Lines:** Billed, persisted to `sales_invoice_items`, completely bypassed by stock deduction and movement logging.
