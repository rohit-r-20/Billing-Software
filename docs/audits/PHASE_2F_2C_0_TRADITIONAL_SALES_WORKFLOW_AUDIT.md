# PHASE 2F.2C-0 — TRADITIONAL SALES WORKFLOW AUDIT
## Complete Lifecycle Analysis from UI Trigger to Database Persistence

**Milestone:** Phase 2F.2C-0: Traditional Sales-to-GL Read-Only Workflow Audit  
**Author:** Anti-Matrix Core Engineering Architecture Team  
**Date:** 2026-11-26  
**Status:** COMPLETE & AUTHORITATIVE  
**Database Integrity:** Verified Unchanged (`data/traditional_billing.db`, `data/anti_matrix_billing.db`)

---

## 1. Executive Summary

This audit establishes the definitive baseline of the Traditional Sales Invoicing workflow within the Alpha Billing V2 / Anti-Matrix platform. It traces every transaction stage from user interface event handlers to database persistence, assessing the degree of integration between Sales, Relational Line Items, Inventory, General Ledger (GL), and Accounts Receivable (AR).

### Key Audit Finding: "The Isolated Island"
The Traditional Sales subsystem currently functions as a **disconnected data silo**:
1. When a Traditional Sales Invoice is submitted via `traditional_saveSaleInvoice`, it successfully validates prices against the database, allocates an atomic sequential voucher number, and persists a header row to `sales_invoices` with a serialized `items_json` text blob.
2. **However, it does NOT populate the relational line item table `sales_invoice_items`** (created in Migration 011).
3. **It does NOT invoke `TraditionalInventoryService`** — no stock is deducted, no stock movement is appended to `stock_movements`, and branch stock balances remain completely untouched.
4. **It does NOT invoke `TraditionalAccountingService`** — despite the existence of a pre-built `record_sales_journal()` helper, no double-entry journal entry is created, leaving Cash, Sales Revenue, Output GST, and Accounts Receivable completely unrecorded in the General Ledger.
5. **It hardcodes `status = 'PAID'`** even for credit sales with specified customer accounts, while simultaneously creating no receipt or allocation records.
6. **The UI Sales Register (`view-sales-list`) does not even query Traditional Sales Invoices**; it invokes Fast Billing's `listVouchers()`, displaying nothing or displaying Fast Billing POS invoices instead of Traditional invoices.

---

## 2. End-to-End Workflow Trace & Classification

| Stage # | Workflow Step | Source File & Line | IPC / Backend Method | Current Operational Status | Audit Finding |
|---|---|---|---|---|---|
| **1.1** | Add Sales Voucher UI Entry | `app.js:681`, `1009`, `17000` | `showScreen("view-sales-voucher")` | **CONFIRMED WORKING** | Screen renders form with date, series, customer selector, sale type, item grid. |
| **1.2** | Customer Selection & Account Resolution | `app.js:7768-7771` | `traditional_listCustomers` | **PARTIALLY WORKING** | Party name and customer account ID resolved from `accounts` table. If Direct Cash, sets party to `"CASH"` and account_id to `None`. |
| **1.3** | Item Addition & Dynamic Price Lookup | `app.js:7777-7786` | `traditional_listProducts` | **CONFIRMED WORKING** | Barcode scan or product search fetches item ID, unit selling price, unit, and tax category. |
| **1.4** | Frontend Totals & Round-Off Calculation | `app.js:7730-7738`, `7781-7786` | Client-side JS | **CONFIRMED WORKING** | Client calculates subtotal and grand total. However, backend recalculates authoritatively. |
| **1.5** | Form Submission & IPC Dispatch | `app.js:7815-7832` | `window.backend.traditional_saveSaleInvoice` | **CONFIRMED WORKING** | Detects `isTrad` mode correctly and dispatches JSON payload across QWebChannel bridge. |
| **1.6** | WebBridge Authentication & Role Gate | `desktop/web_bridge.py:3093-3107` | `_require_traditional_role` | **CONFIRMED WORKING** | Restricts execution to `"Administrator"`, `"Store Manager"`, `"Cashier"`, `"Manager"`. Session company and branch resolved. |
| **1.7** | Backend Item Validation | `services/traditional_product_service.py:640-732` | `validate_invoice_items` | **CONFIRMED WORKING** | Verifies items exist in company catalogue, checks `is_active`, verifies supplied price matches database `selling_price` (strict anti-tampering check). |
| **1.8** | Backend Financial Recalculation | `services/traditional_product_service.py:734-790` | `calculate_invoice_totals` | **PARTIALLY WORKING** | Recalculates subtotal, CGST, SGST, IGST, round-off, and grand total using `Decimal`. **Defect:** Applies uniform `sale_type` rate across entire bill rather than item-level tax rates. |
| **1.9** | Concurrency-Safe Voucher Number Allocation | `services/traditional_product_service.py:1007-1083` | Atomic `VoucherSequence` | **CONFIRMED WORKING** | Scans `sales_invoices` and `audit_logs`, locks sequence row (or increments), formats voucher number with prefix and padding, avoids collisions. |
| **1.10** | Header Insertion (`sales_invoices`) | `services/traditional_product_service.py:1099-1130` | `session.add(SaleInvoice(...))` | **PARTIALLY WORKING** | Inserts header with `items_json`. **Defect:** Hardcodes `status='PAID'` regardless of payment mode. |
| **1.11** | Relational Line Item Persistence (`sales_invoice_items`) | `services/traditional_product_service.py:1130` | Missing | **BROKEN / MISSING** | Migration 011 created table `sales_invoice_items` and ORM model `SaleInvoiceItem`. `save_sale_invoice` does NOT insert rows into this table! |
| **1.12** | Stock Deduction & Movement Logging | `services/traditional_product_service.py:1130` | Missing | **BROKEN / MISSING** | `TraditionalInventoryService.record_stock_outward` is NEVER called. Physical inventory does not decrease! |
| **1.13** | General Ledger Double-Entry Posting | `services/traditional_product_service.py:1130` | Missing | **BROKEN / MISSING** | `TraditionalAccountingService.record_sales_journal` is NEVER called. GL accounts (Cash, Sales, GST, Debtors) receive zero postings! |
| **1.14** | Customer Receivables & Settlement Tracking | `services/traditional_product_service.py:1130` | Missing | **BROKEN / MISSING** | No `CustomerReceipt` or allocation is linked for cash sales; credit sales are marked `PAID` without receivable ledger sync. |
| **1.15** | Audit Log Trail | `services/traditional_product_service.py:1162-1172` | `session.add(AuditLog(...))` | **CONFIRMED WORKING** | Detailed `AuditLog` entry persisted with `event_type='SALES_INVOICE_CREATED'` and full JSON payload. |
| **1.16** | Invoice Retrieval & Display in Sales Register | `app.js:7992-8037`, `desktop/web_bridge.py:837` | `listVouchers` (Fast Billing) | **BROKEN** | UI calls `window.backend.listVouchers` which queries Fast Billing (`anti_matrix_billing.db`). Traditional invoices never appear in the register! |
| **1.17** | Invoice Modification | `app.js:7741-7764`, `desktop/web_bridge.py:791` | `modifySaleInvoice` (Fast Billing) | **BROKEN** | UI calls Fast Billing's `modifySaleInvoice`. No Traditional invoice modification method exists in `web_bridge.py` or `traditional_product_service.py`. |
| **1.18** | Invoice Cancellation | Missing | Missing | **MISSING** | No method exists to void or cancel a Traditional Sales Invoice. Status cannot transition to `CANCELLED`. |
| **1.19** | Sales Return (Credit Note) | `desktop/web_bridge.py:1286` | `createSalesReturn` (Fast Billing) | **BROKEN / MISSING** | UI calls Fast Billing's `createSalesReturn`. Traditional `sales_returns` table exists, but zero backend service or bridge exists. |

---

## 3. Detailed Inspection of Key Components

### 3.1 `TraditionalProductService.save_sale_invoice()`
Located in `services/traditional_product_service.py` (lines 978–1174).
```python
def save_sale_invoice(
    self,
    company_id: str,
    user_id: str,
    invoice_data: Dict[str, Any],
    branch_id: Optional[str] = None,
) -> Dict[str, Any]:
```
**Execution Anatomy:**
1. Calls `validate_invoice_items(company_id, items_raw, strict_price=True)`. Validates that every line item has a valid `item_id`, that the product is active, and that the client-submitted price matches `item_record.selling_price`.
2. Calls `calculate_invoice_totals(validated_items, sale_type=sale_type)`. Sums item amounts, computes CGST/SGST or IGST based on the bill sale type (e.g. `L/GST-18%`), applies rupee-level integer rounding to grand total, and computes round-off amount.
3. Opens `with self.db.session_scope() as session:`.
4. Resolves branch and financial year.
5. Scans `VoucherSequence`, `SaleInvoice`, and `AuditLog` for maximum sequence number.
6. Formats `voucher_number` according to custom configuration or default prefix/padding.
7. Inserts `SaleInvoice` row:
   - `status="PAID"` (Hardcoded regardless of payment mode!)
   - `items_json=json.dumps(validated_items)`
8. Inserts `AuditLog` row.
9. Returns `result_payload`.

**Critical Architectural Gaps:**
- **Zero Relational Line Items:** `SaleInvoiceItem` is imported from `db.traditional_models` in migration tests, but never instantiated in `save_sale_invoice`. The `sales_invoices.items` relationship remains empty.
- **Zero Stock Mutation:** Inventory balances in `stock_balances` and movement log in `stock_movements` are completely ignored.
- **Zero Accounting Posting:** No call to `accounting_service.post_journal_entry` or `record_sales_journal`.
- **Zero Payment Flow Integration:** Credit invoices are incorrectly marked `PAID` without receipt allocation.

### 3.2 Relational Line Items (`sales_invoice_items`) vs `items_json`
Migration 011 established the normalized `sales_invoice_items` table:
```sql
CREATE TABLE sales_invoice_items (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    invoice_id VARCHAR(36) NOT NULL REFERENCES sales_invoices(id) ON DELETE CASCADE,
    item_id VARCHAR(36) REFERENCES items(id) ON DELETE SET NULL,
    sn INTEGER DEFAULT 1,
    item_name VARCHAR(255) NOT NULL,
    barcode VARCHAR(100),
    hsn VARCHAR(50),
    quantity NUMERIC(12, 3) NOT NULL,
    unit VARCHAR(20) DEFAULT 'Pcs.',
    rate NUMERIC(12, 2) NOT NULL,
    discount_percent NUMERIC(5, 2) DEFAULT 0.0,
    discount_amount NUMERIC(12, 2) DEFAULT 0.0,
    taxable_amount NUMERIC(12, 2) NOT NULL,
    tax_rate NUMERIC(5, 2) DEFAULT 0.0,
    cgst_amount NUMERIC(12, 2) DEFAULT 0.0,
    sgst_amount NUMERIC(12, 2) DEFAULT 0.0,
    igst_amount NUMERIC(12, 2) DEFAULT 0.0,
    line_total NUMERIC(12, 2) NOT NULL,
    batch_no VARCHAR(100),
    created_at TIMESTAMP NOT NULL,
    CONSTRAINT chk_sii_qty_positive CHECK (quantity > 0),
    CONSTRAINT chk_sii_line_total_non_neg CHECK (line_total >= 0)
);
```
**Current State:**
- The database schema is fully prepared and validated on disposable databases.
- The backfill script `scripts/backfill_sales_invoice_items.py` has been verified to normalize existing legacy JSON items into relational rows.
- However, the live write path in `save_sale_invoice` still writes exclusively to `items_json` and neglects `sales_invoice_items`.
- This creates an immediate need for Phase 2F.2C-1: active write-path dual persistence (writing both `items_json` for backward compatibility and `sales_invoice_items` for relational queries).

---

## 4. UI / IPC Interface Disconnect Analysis

### 4.1 The WebBridge Defect
In `desktop/web_bridge.py`:
- `traditional_saveSaleInvoice` exists at line 3094.
- **Missing RPCs:**
  - `traditional_getSaleInvoice(invoice_id)` — MISSING
  - `traditional_listSaleInvoices(filters_json)` — MISSING
  - `traditional_cancelSaleInvoice(invoice_id, reason)` — MISSING
  - `traditional_createSaleReturn(return_data_json)` — MISSING
  - `traditional_listSaleReturns(filters_json)` — MISSING

### 4.2 The Frontend Navigation & Display Defect
In `app.js`:
- In `renderSalesRegister()` (line 7992):
  ```javascript
  if (window.backend && activeCompany) {
    window.backend.listVouchers(activeCompany.id, (resp) => { ... });
  }
  ```
  `listVouchers` invokes Fast Billing's `BillingService.list_vouchers()` against `anti_matrix_billing.db`.
  As a direct result:
  - An operator working in Traditional Billing saves an invoice.
  - The notification pops up: `"Sales Bill #001 saved and committed!"`.
  - The operator navigates to "Sales Register" (`view-sales-list`).
  - **The register is completely empty or displays Fast Billing retail bills!**
  - The operator cannot inspect, print, or review the newly created Traditional invoice from the register.

---

## 5. Audit Conclusion & Phase 2F.2C-0 Verdict

The Traditional Sales workflow is structurally sound at the invoice validation and voucher sequencing layer, but it is **entirely detached from enterprise ERP capabilities**. It behaves as an isolated data-capture form rather than an integrated transaction engine.

To achieve enterprise-grade unification, the following sequence of integrations is strictly required:
1. **Phase 2F.2C-1:** Dual persistence of line items into `sales_invoice_items`.
2. **Phase 2F.2C-2:** Real-time stock deduction via `TraditionalInventoryService`.
3. **Phase 2F.2C-3:** Double-entry journal posting via `TraditionalAccountingService`.
4. **Phase 2F.2C-4:** Customer receivables and payment allocation integration.
5. **Phase 2F.2C-5:** Sales return, credit note, and reversal integration.
6. **Phase 2F.2C-6:** Unified sales register, reporting, and audit sign-off.
