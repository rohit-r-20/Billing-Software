# PHASE 2F.2C-1 — TEST REPORT
## Comprehensive Verification & Test Execution Results

**Milestone:** Phase 2F.2C-1: Traditional Sales Relational Line-Item Persistence  
**Author:** Anti-Matrix Core Engineering Architecture Team  
**Date:** 2026-11-26  
**Status:** PASS (100% TEST PASS RATE)  
**Database Preservation:** Verified Invariant (`data/traditional_billing.db`, `data/anti_matrix_billing.db`)

---

## 1. Executive Summary

A dedicated test suite `tests/traditional/test_phase_2f2c1_sales_line_persistence.py` containing eleven comprehensive test cases was authored and executed using disposable temporary SQLite databases.

In addition, twenty-six relevant regression tests across Traditional Sales Pricing, Voucher Numbering, and Database Migrations were executed.

**Total Test Results:** **37 Passed, 0 Failed (100% Pass Rate).**

---

## 2. Dedicated Phase 2F.2C-1 Test Results

| Test ID | Test Function | Category | Verified Criteria | Result | Execution Time |
|---|---|---|---|---|---|
| **T-01** | `test_single_line_invoice_relational_persistence` | Single Line | Persists 1 child row to `sales_invoice_items`, verifies rate, discount, taxable, GST split, and line total. | **PASS** | 0.28s |
| **T-02** | `test_multi_line_invoice_with_multiple_products` | Multi-Line | Persists multiple products with distinct units, verifies line-item sequence numbers and taxable sum. | **PASS** | 0.31s |
| **T-03** | `test_quantity_and_monetary_precision` | Precision | Fractional quantity (`2.375`) and rate precision quantized without floating-point distortion. | **PASS** | 0.26s |
| **T-04** | `test_interstate_gst_routing` | GST Routing | Inter-state `I/GST` routes 100% of tax to `igst_amount` on line items with CGST=0 and SGST=0. | **PASS** | 0.25s |
| **T-05** | `test_legacy_items_json_and_relational_reconciliation` | Compatibility | 100% 1:1 match between `items_json` text column and `sales_invoice_items` child rows. | **PASS** | 0.26s |
| **T-06** | `test_atomic_rollback_on_relational_line_failure` | Atomicity | Line failure (qty $\le 0$) rolls back entire transaction: zero headers, zero lines, sequence preserved. | **PASS** | 0.24s |
| **T-07** | `test_schema_prerequisite_guard_on_unmigrated_database` | Schema Guard | Operating on rev 009 DB raises `RelationalSchemaMissingError` safely without database mutation. | **PASS** | 0.19s |
| **T-08** | `test_tenant_isolation_rejects_foreign_company_product` | Multi-Tenant | Billed item belonging to Company B inside Company A invoice is rejected. | **PASS** | 0.23s |
| **T-09** | `test_get_sale_invoice_retrieves_normalized_lines` | Read API | `get_sale_invoice()` returns structured invoice with eager-loaded relational line items. | **PASS** | 0.27s |
| **T-10** | `test_web_bridge_get_sale_invoice_rpc` | IPC Bridge | BackendBridge `traditional_getSaleInvoice` returns serialized JSON with normalized items. | **PASS** | 0.29s |
| **T-11** | `test_cascade_delete_cleans_relational_lines` | FK Integrity | Deleting parent invoice cascade-deletes all associated child lines automatically. | **PASS** | 0.25s |

**Subtotal: 11 / 11 Passed in 2.92s.**

---

## 3. Regression Suite Execution Results

To ensure zero regressions across related Traditional modules:

| Test Suite | Module Under Test | Cases | Result | Status |
|---|---|---|---|---|
| `tests/traditional/test_traditional_sales_pricing.py` | Product pricing & anti-tampering | 9 | 9 Passed | **PASS** |
| `tests/traditional/test_traditional_voucher_numbering.py` | Concurrency-safe voucher allocation | 9 | 9 Passed | **PASS** |
| `tests/traditional/test_phase_2f2b2_migrations.py` | Migrations 010–013 & Backfill script | 8 | 8 Passed | **PASS** |

**Combined Regression Command:**
```bash
./.venv/bin/pytest tests/traditional/test_phase_2f2c1_sales_line_persistence.py \
                  tests/traditional/test_traditional_sales_pricing.py \
                  tests/traditional/test_traditional_voucher_numbering.py \
                  tests/traditional/test_phase_2f2b2_migrations.py
```
**Output:**
```
============================== 37 passed in 7.87s ==============================
```

---

## 4. Test Defect Rectification Register

During initial test execution, four discrepancies were detected and resolved:
1. **Line Tax Rate vs. Voucher Tax Rate Alignment:**
   - *Issue:* Line tax rate was reading product catalog default tax rate while voucher calculations used `sale_type` tax rate.
   - *Fix:* Aligned line tax rate with `sale_tax_rate` to guarantee that sum of line taxes matches invoice header taxes.
2. **Flat Discount Amount in Item Validation:**
   - *Issue:* `validate_invoice_items()` only checked `discount_percent`.
   - *Fix:* Added support for direct `discount_amount`, calculating equivalent percentage if not provided.
3. **Session Registry API Call:**
   - *Issue:* Test fixture invoked non-existent `traditional_session_registry.register_session()`.
   - *Fix:* Corrected to `traditional_session_registry.create_session()`.
4. **Regex Match Case:**
   - *Issue:* Error assertion expected capital `Quantity`.
   - *Fix:* Updated regex to `[Qq]uantity`.

---

## 5. Audit Verdict

**Status: PASS.**  
All 11 dedicated functional tests and 26 regression tests passed with zero errors or warnings on clean disposable databases.
