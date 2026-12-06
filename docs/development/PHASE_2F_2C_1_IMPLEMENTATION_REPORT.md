# PHASE 2F.2C-1 — IMPLEMENTATION REPORT
## Traditional Sales Relational Line-Item Persistence Implementation

**Milestone:** Phase 2F.2C-1: Traditional Sales Relational Line-Item Persistence  
**Author:** Anti-Matrix Core Engineering Architecture Team  
**Date:** 2026-11-26  
**Status:** PASS (COMPLETE & VERIFIED)  
**Database Preservation:** Verified Invariant (`data/traditional_billing.db`, `data/anti_matrix_billing.db`)

---

## 1. Scope and Objectives

Phase 2F.2C-1 transitions Traditional Sales Invoicing from storing invoice line items solely within a serialized text JSON column (`sales_invoices.items_json`) to active dual-persistence, creating normalized, foreign-key-constrained child rows in `sales_invoice_items` (materialized in Migration 011).

### Authorized Scope:
- Integrating relational line-item persistence into `TraditionalProductService.save_sale_invoice()`.
- Enforcing single-transaction atomicity between `sales_invoices` and `sales_invoice_items`.
- Preserving exact legacy `items_json` compatibility and dual-representation reconciliation.
- Guarding against unmigrated databases with `RelationalSchemaMissingError`.
- Implementing `TraditionalProductService.get_sale_invoice()` for normalized relational retrieval.
- Adding WebBridge IPC slot `traditional_getSaleInvoice`.
- Creating a comprehensive test suite in `tests/traditional/test_phase_2f2c1_sales_line_persistence.py`.

### Excluded / Prohibited Scope (Maintained):
- Zero stock mutation or inventory integration (deferred to Phase 2F.2C-2).
- Zero GL journal posting (deferred to Phase 2F.2C-3).
- Zero customer AR redesign or payment receipt changes (deferred to Phase 2F.2C-4).
- Zero sales return or cancellation changes (deferred to Phase 2F.2C-5).
- Zero Fast Billing changes.
- Zero production database migrations or mutations.

---

## 2. Files Modified

| File Path | Type | Modifications Performed |
|---|---|---|
| `services/traditional_product_service.py` | Core Service | 1. Added `RelationalSchemaMissingError` and `TraditionalProductError`.<br>2. Added schema prerequisite check (`inspector.has_table('sales_invoice_items')`).<br>3. Wired `SaleInvoiceItem` child row insertion inside `save_sale_invoice()` transaction.<br>4. Preserved `barcode`, `batch_no`, `hsn` and flat `discount_amount` in `validate_invoice_items()`.<br>5. Implemented `get_sale_invoice(company_id, invoice_id_or_number, branch_id)`. |
| `desktop/web_bridge.py` | IPC Bridge | Added `@pyqtSlot(str, result=str) traditional_getSaleInvoice` exposing normalized relational invoice retrieval across QWebChannel. |
| `tests/traditional/test_phase_2f2c1_sales_line_persistence.py` | Test Suite | Created 11-case test suite covering single/multi-line invoices, precision, GST routing, reconciliation, atomic rollback, schema guards, tenant isolation, and cascade deletes. |

---

## 3. Implementation Details

### 3.1 Schema Prerequisite Detection Guard
Production Traditional databases may remain at revision 009 before scheduled migration windows. To ensure invoices never partially commit when the child table is absent, `save_sale_invoice()` executes:
```python
inspector = inspect(session.get_bind())
if not inspector.has_table("sales_invoice_items"):
    raise RelationalSchemaMissingError(
        "Database schema prerequisite missing: Table 'sales_invoice_items' does not exist. "
        "Please apply migration 011 before saving Traditional Sales invoices."
    )
```
If the table is missing, an explicit exception is raised, triggering an automatic rollback of the entire transaction with zero database mutation.

### 3.2 Dual-Persistence Within Single Transaction
Within `with self.db.session_scope() as session:`, the following operations occur in strict sequence:
1. Voucher sequence is atomically allocated.
2. `SaleInvoice` header is instantiated and added to `session`.
3. `items_json` text column is populated with the serialized `validated_items` snapshot.
4. `session.flush()` assigns the invoice UUID and validates header integrity.
5. For each validated item, a normalized `SaleInvoiceItem` is created:
   - `quantity` quantized to 3 decimal places (`Numeric(12, 3)`).
   - `rate`, `discount_amount`, `taxable_amount`, `cgst_amount`, `sgst_amount`, `igst_amount`, `line_total` quantized to 2 decimal places (`Numeric(12, 2)`).
   - Line taxes aligned with voucher-level GST routing (Intra-state CGST/SGST vs. Inter-state IGST).
   - Check constraints `chk_sii_qty_positive` and `chk_sii_line_total_non_neg` enforced.
6. `session.add(rel_line)` appends each line item to the session.
7. `session.flush()` validates all child line constraints and foreign keys.
8. `AuditLog` entry is appended with complete payload.
9. At session exit, the transaction commits atomically. If any error occurs at any point, the entire transaction rolls back.

---

## 4. Verification & Test Summary

The implementation was validated against disposable temporary databases:
- **Test Suite:** `tests/traditional/test_phase_2f2c1_sales_line_persistence.py`
- **Result:** **11 passed in 2.92s**
- **Regressions Run:** 37 tests across sales pricing, voucher numbering, and Phase 2F.2B migrations passed in 7.87s.
- **Production Hashes:** Verified invariant before and after execution.

---

## 5. Implementation Status

| Component | Status | Verification Note |
|---|---|---|
| Relational Line Item Persistence | **PASS** | Child rows correctly inserted into `sales_invoice_items`. |
| Legacy `items_json` Compatibility | **PASS** | Dual-written and 100% reconciled in `test_legacy_items_json_and_relational_reconciliation`. |
| Transaction Atomicity & Rollback | **PASS** | Zero partial commits on line failure verified in `test_atomic_rollback_on_relational_line_failure`. |
| Schema Prerequisite Detection | **PASS** | `RelationalSchemaMissingError` raised on revision 009 in `test_schema_prerequisite_guard_on_unmigrated_database`. |
| Decimal Precision & Rounding | **PASS** | Scale=3 for quantity and scale=2 for monetary amounts strictly preserved. |
| Tenant Isolation | **PASS** | Company and branch scoping verified in `test_tenant_isolation_rejects_foreign_company_product`. |
| Database Preservation | **PASS** | Production databases completely untouched. |
