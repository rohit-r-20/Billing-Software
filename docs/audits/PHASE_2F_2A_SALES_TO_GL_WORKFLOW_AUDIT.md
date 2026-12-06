# PHASE 2F.2A — SALES-TO-GL WORKFLOW AUDIT
**Project:** Alpha Billing V2 — Anti-Matrix  
**Phase:** 2F.2A — Read-Only Architecture Assessment  
**Report:** 2 of 6 — Sales-to-GL Workflow Audit  
**Status:** FINAL  
**Date:** 2026-11-26  

---

## 1. SCOPE

This report audits the complete Sales-to-General-Ledger workflow for both billing modes:

- **Fast Billing** — `BillingService.create_sale_invoice` → `billing_service.py`
- **Traditional Billing** — `TraditionalProductService.save_sale_invoice` → `traditional_product_service.py`

Each workflow is traced from UI invocation through stock deduction, voucher numbering, payment recording, and GL journal posting.

---

## 2. FAST BILLING — SALES WORKFLOW

### 2.1 Entry Point

**File:** `services/billing_service.py`  
**Class:** `BillingService`  
**Method:** `create_sale_invoice` — Line 100  
**Trigger:** JavaScript bridge call from `app.js` → `window.backend.create_sale_invoice(data)`

### 2.2 Pre-Transaction Validation

| Step | Description | Classification |
|------|-------------|----------------|
| Customer validation | Looks up `accounts` table by `account_id`; rejects if not found | CONFIRMED |
| Stock availability | Reads `stock_balances` per item; compares required qty vs available; respects `allow_negative_stock` from `company_configs` | CONFIRMED |
| Company lookup | Reads `companies` table for GST settings (state code, GSTIN, intra/inter-state determination) | CONFIRMED |
| GST calculation | Calls `TaxService.calculate_voucher_totals()` → CGST+SGST (intra-state) or IGST (inter-state) based on `company_state` vs `customer_state` | CONFIRMED |

### 2.3 Transaction Boundary

**Single SQLite connection commit at approximately Line 534.** All database writes below occur within this single commit.

```
conn = db_manager.get_connection()
# --- writes begin ---
# ... (all inserts/updates) ...
conn.commit()   ← Line ~534, single atomic boundary
```

**Status:** CONFIRMED ATOMIC — stock deduction and journal posting are in one `conn.commit()`.

### 2.4 Write Steps (In Transaction Order)

#### Step 1 — Voucher Sequence Allocation
- Table: `voucher_sequences`
- Operation: `UPDATE voucher_sequences SET last_number = last_number + 1 WHERE voucher_type = 'SALE' AND company_id = ?`
- Returns incremented sequence; used to build voucher number string (e.g. `INV-2024-00001`)
- **Status:** CONFIRMED ATOMIC — sequence allocated inside transaction; rollback on failure reverts number

#### Step 2 — Sales Voucher Insert
- Table: `sales_vouchers`
- Columns: `id`, `voucher_number`, `voucher_date`, `account_id`, `party_name`, `subtotal`, `discount_amount`, `taxable_amount`, `cgst_amount`, `sgst_amount`, `igst_amount`, `total_amount`, `payment_mode`, `payment_status`, `notes`, `company_id`, `created_at`
- **CRITICAL:** `payment_status` is hardcoded `'PAID'` at approximately Line 345 — regardless of `payment_mode`
- **Status:** CONFIRMED

#### Step 3 — Sales Voucher Items Insert + Stock Deduction
Per item in invoice:
- INSERT `sales_voucher_items`: `voucher_id`, `item_id`, `item_name`, `hsn_code`, `quantity`, `unit`, `rate`, `discount_pct`, `taxable_amount`, `cgst_rate`, `sgst_rate`, `igst_rate`, `cgst_amount`, `sgst_amount`, `igst_amount`, `total_amount`
- UPDATE `stock_balances`: `current_stock = current_stock - quantity WHERE item_id = ? AND branch_id = ? AND company_id = ?`
- INSERT `stock_movements`: `item_id`, `movement_type='SALE'`, `quantity`, `reference_id`, `branch_id`, `company_id`, `created_at`
- **Status:** CONFIRMED ATOMIC — both item insert and stock deduction inside transaction

#### Step 4 — Payment Recording
- Table: `payments`
- Columns: `id`, `voucher_id`, `voucher_type='SALE'`, `amount`, `payment_mode`, `payment_date`, `company_id`
- **GAP:** No linkage to AR ledger; no bill-by-bill allocation table
- **Status:** CONFIRMED

#### Step 5 — Journal Entry + Lines Insert
- INSERT `journal_entries`: `id`, `vch_type='SALE'`, `voucher_id`, `voucher_date`, `narration`, `total_debit`, `total_credit`, `company_id`, `created_at`
- INSERT `journal_entry_lines` (Debit side): `account_name = payment_mode (e.g. "Cash", "Bank")` or `account_name = party_name` for credit customers; `debit = total_amount`
- INSERT `journal_entry_lines` (Credit side per tax component):
  - `account_name = 'Sales Account'`, `credit = taxable_amount`
  - `account_name = 'Output CGST Account'`, `credit = cgst_amount` (if CGST > 0)
  - `account_name = 'Output SGST Account'`, `credit = sgst_amount` (if SGST > 0)
  - `account_name = 'Output IGST Account'`, `credit = igst_amount` (if IGST > 0)
- **CRITICAL GAP:** `account_name` is `TEXT` — no FK to `accounts.id`. Account names are literal strings like `"Sales Account"`, `"Output CGST Account"`. Any inconsistency (e.g. `"Sales A/c"` vs `"Sales Account"`) silently creates duplicate ledger buckets in Trial Balance.
- **Status:** CONFIRMED

#### Step 6 — Audit Log
- INSERT `audit_logs`: `action='CREATE_SALE'`, `entity_id`, `entity_type='SALE_VOUCHER'`, `details_json`, `user_id`, `company_id`, `created_at`
- **Status:** CONFIRMED

### 2.5 Post-Transaction (Outside Commit)

After `conn.commit()`:
- `InventoryService.evaluate_low_stock_alerts()` — reads `stock_balances` and `items.reorder_level`; inserts `low_stock_alerts` if threshold breached
- **Acceptable:** This is a soft notification, not a financial record. Failure here does not roll back the invoice.

### 2.6 Fast Billing Sales Flowchart

```mermaid
flowchart TD
    A["UI: create_sale_invoice(data)"] --> B["Customer Validation\n(accounts table)"]
    B --> C["Stock Availability Check\n(stock_balances)"]
    C --> D["GST Calculation\nTaxService.calculate_voucher_totals()"]
    D --> E["BEGIN TRANSACTION\n(single conn.commit)"]
    E --> F["Allocate Voucher Sequence\n(voucher_sequences UPDATE)"]
    F --> G["INSERT sales_vouchers\npayment_status='PAID' hardcoded"]
    G --> H["For each item:\nINSERT sales_voucher_items\nUPDATE stock_balances\nINSERT stock_movements"]
    H --> I["INSERT payments\n(no AR linkage)"]
    I --> J["INSERT journal_entries\n+ journal_entry_lines\n(TEXT account names, no FK)"]
    J --> K["INSERT audit_logs"]
    K --> L["COMMIT"]
    L --> M["evaluate_low_stock_alerts()\n(outside transaction)"]
    M --> N["Return voucher_id to UI"]

    style E fill:#d4edda
    style L fill:#d4edda
    style G fill:#fff3cd
    style J fill:#f8d7da
```

---

## 3. TRADITIONAL BILLING — SALES WORKFLOW

### 3.1 Entry Point

**File:** `services/traditional_product_service.py`  
**Class:** `TraditionalProductService`  
**Method:** `save_sale_invoice` — Line 978  
**Trigger:** JavaScript bridge call → Traditional billing UI route

### 3.2 Pre-Transaction Validation

| Step | Description | Classification |
|------|-------------|----------------|
| Item validation | `validate_invoice_items()` — checks items exist in Traditional items/products table | CONFIRMED |
| Total calculation | Computes subtotal, discount, GST, net total in service layer | CONFIRMED |
| Voucher sequence | `VoucherSequence` model with `with_for_update()` on PostgreSQL; sequential fallback on SQLite | CONFIRMED |

### 3.3 Transaction Boundary

Uses **SQLAlchemy** `session_scope()` context manager — ORM-managed transaction.

```python
with session_scope() as session:
    # validate_invoice_items
    # calculate totals
    # VoucherSequence allocation (with_for_update on PG)
    # INSERT SaleInvoice
    # session commits on __exit__
```

### 3.4 Write Steps (In Transaction)

#### Step 1 — Voucher Sequence Allocation
- Model: `VoucherSequence` (Traditional DB)
- Isolated from Fast DB `voucher_sequences` table
- **Status:** CONFIRMED

#### Step 2 — Sale Invoice Insert
- Model: `SaleInvoice`
- Table: `sale_invoices` (Traditional DB)
- Columns include: `id`, `voucher_number`, `invoice_date`, `customer_name`, `customer_gstin`, `items_json` (TEXT blob), `subtotal`, `discount`, `cgst`, `sgst`, `igst`, `total`, `payment_mode`, `company_id`, `created_at`
- **CRITICAL GAP:** `items_json` stores all line items as a JSON TEXT blob — not normalized rows in a separate `sale_invoice_items` table. This prevents line-item queries, per-item reporting, and stock linkage.
- **Status:** CONFIRMED

### 3.5 CRITICAL MISSING STEPS

> [!CAUTION]
> The following operations are **NOT present** in `save_sale_invoice`. The Traditional billing sales path is **incomplete** compared to Fast Billing.

| Operation | Fast Billing | Traditional Billing | Classification |
|-----------|-------------|---------------------|----------------|
| Stock deduction (`stock_balances` UPDATE) | ✅ PRESENT | ❌ ABSENT — no call to `TraditionalInventoryService` | CONFIRMED DEFECT |
| Stock movement record (`stock_movements` INSERT) | ✅ PRESENT | ❌ ABSENT | CONFIRMED DEFECT |
| Accounting journal posting (`journal_entries` INSERT) | ✅ PRESENT | ❌ ABSENT — no call to `TraditionalAccountingService.record_journal` | CONFIRMED DEFECT |
| Accounts receivable for credit sales | ❌ ABSENT | ❌ ABSENT | NOT PRESENT (both) |
| Sales return reversal | ✅ PRESENT (`create_sales_return` L1049) | ❌ ABSENT — no `sale_returns` table | NOT PRESENT |
| Audit log | ✅ PRESENT | UNVERIFIED | UNVERIFIED |

### 3.6 Traditional Billing Sales Flowchart

```mermaid
flowchart TD
    A["UI: save_sale_invoice(data)"] --> B["validate_invoice_items()"]
    B --> C["Calculate totals\n(subtotal, GST, net)"]
    C --> D["BEGIN ORM session_scope()"]
    D --> E["VoucherSequence allocation\n(with_for_update on PG)"]
    E --> F["INSERT SaleInvoice\nitems_json TEXT blob"]
    F --> G["COMMIT"]

    G -.->|MISSING| H["❌ TraditionalInventoryService\nstock_balances NOT updated"]
    G -.->|MISSING| I["❌ TraditionalAccountingService\njournal_entries NOT inserted"]
    G -.->|MISSING| J["❌ stock_movements\nNOT recorded"]

    style D fill:#d4edda
    style G fill:#d4edda
    style H fill:#f8d7da
    style I fill:#f8d7da
    style J fill:#f8d7da
```

---

## 4. CUSTOMER OUTSTANDING TRACKING

### 4.1 Fast Billing

| Mechanism | Description | Classification |
|-----------|-------------|----------------|
| `accounts.current_balance` column | Exists in `accounts` table | CONFIRMED COLUMN EXISTS |
| Balance update on sale | **NOT updated** by `create_sale_invoice` | CONFIRMED GAP |
| AR journal entry for credit sale | Absent — `payment_status='PAID'` hardcoded | CONFIRMED GAP |
| Supplier/Customer ledger view | `AccountingService` constructs virtual ledger from `journal_entry_lines` by account_name TEXT | PARTIALLY VERIFIED |

**Result:** Fast Billing has **no live accounts receivable tracking** for credit customers. `accounts.current_balance` is never updated by sales transactions.

### 4.2 Traditional Billing

| Mechanism | Description | Classification |
|-----------|-------------|----------------|
| `ReceiptAllocation` model | Links customer receipts to outstanding invoices | CONFIRMED MODEL EXISTS |
| `create_customer_receipt` | `TraditionalPaymentService` Line 481 — allocates receipt against invoices | CONFIRMED |
| Invoice-level outstanding | Via `SaleInvoice.payment_status` field + allocation table | PARTIALLY VERIFIED |
| Running balance on GL | Via `TraditionalAccountingService` journal entries (Debtor account) | CONFIRMED DESIGN — but no sales journal is posted (see §3.5) |

**Result:** Traditional Billing has the architecture for customer outstanding tracking but it **cannot function** because `save_sale_invoice` does not post the Debtor DR / Sales CR journal entry.

---

## 5. GST CALCULATION DETAIL

**File:** `services/tax_service.py` (Phase 2E.2 Rounding — DO NOT MODIFY)  
**Method:** `TaxService.calculate_voucher_totals()`

| Scenario | Tax Applied | Determination |
|----------|-------------|---------------|
| Intra-state sale | CGST + SGST (equal split of GST rate) | `company_state == customer_state` |
| Inter-state sale | IGST (full GST rate) | `company_state != customer_state` |
| Exempt / zero-rated | Zero all tax fields | Tax rate = 0 |

**Journal mapping:**
- CGST → `'Output CGST Account'` (Fast DB TEXT)  
- SGST → `'Output SGST Account'` (Fast DB TEXT)  
- IGST → `'Output IGST Account'` (Fast DB TEXT)  
- Traditional: **no journal posted** — no tax account mapping applicable

---

## 6. VOUCHER NUMBERING

| Feature | Fast Billing | Traditional Billing |
|---------|-------------|---------------------|
| Table | `voucher_sequences` (Fast DB) | `VoucherSequence` model (Traditional DB) |
| Sequence isolation | Per `company_id` + `voucher_type` | Per `company_id` + `voucher_type` |
| Concurrency control | `UPDATE … SET last_number = last_number + 1` inside transaction | `with_for_update()` on PostgreSQL; sequential on SQLite |
| Cross-DB isolation | CONFIRMED ISOLATED | CONFIRMED ISOLATED |
| Rollback on failure | Yes — entire transaction rolls back including sequence | Yes — ORM session rollback |

**Status:** CONFIRMED — voucher numbering series are fully isolated between Fast and Traditional billing.

---

## 7. FAST BILLING SALES RETURN

**File:** `services/billing_service.py`  
**Method:** `create_sales_return` — Line 1049  

Workflow (inside single transaction):
1. Validate original `sales_vouchers` record exists
2. Calculate return quantities (can be partial)
3. `UPDATE stock_balances` — add back returned quantities
4. INSERT `stock_movements` with `movement_type='SALES_RETURN'`
5. INSERT `sales_returns` voucher
6. INSERT reversal `journal_entries` + `journal_entry_lines` (Dr Sales Account, Cr Cash/Bank or Debtor)
7. Commit

**Status:** CONFIRMED — Full reversal including stock and GL.  
**Live data:** 41 `SALES_RETURN` journal entries confirmed in Fast DB.

---

## 8. TRADITIONAL BILLING SALES RETURN

| Feature | Status |
|---------|--------|
| `sale_returns` table | NOT PRESENT in Traditional DB schema |
| `create_sales_return` method in `TraditionalProductService` | NOT PRESENT (not found in file) |
| Stock reversal on return | NOT PRESENT |
| Journal reversal on return | NOT PRESENT |

**Classification:** NOT PRESENT — Traditional billing has no sales return mechanism.

---

## 9. GAP ANALYSIS SUMMARY

| Gap ID | Description | Billing Mode | Severity | Classification |
|--------|-------------|-------------|----------|----------------|
| GAP-S-01 | `payment_status` hardcoded `'PAID'` — no AR for credit sales | Fast | HIGH | CONFIRMED DEFECT |
| GAP-S-02 | `accounts.current_balance` not updated on sale | Fast | HIGH | CONFIRMED DEFECT |
| GAP-S-03 | `journal_entry_lines.account_name` TEXT — no FK to `accounts` | Fast | MEDIUM | CONFIRMED DEFECT |
| GAP-S-04 | No bill-by-bill AR allocation table for credit sales | Fast | HIGH | CONFIRMED NOT PRESENT |
| GAP-S-05 | `save_sale_invoice` does not call `TraditionalInventoryService` | Traditional | CRITICAL | CONFIRMED DEFECT |
| GAP-S-06 | `save_sale_invoice` does not call `TraditionalAccountingService` | Traditional | CRITICAL | CONFIRMED DEFECT |
| GAP-S-07 | `sale_invoice_items` table absent — items stored in `items_json` blob | Traditional | MEDIUM | CONFIRMED |
| GAP-S-08 | No sales return mechanism in Traditional billing | Traditional | HIGH | NOT PRESENT |
| GAP-S-09 | `ReceiptAllocation` unusable — no sales journal to allocate against | Traditional | CRITICAL | CONFIRMED DEFECT |

---

## 10. EVIDENCE CITATIONS

| Fact | File | Location |
|------|------|----------|
| `create_sale_invoice` entry | `services/billing_service.py` | Line 100 |
| Single `conn.commit()` transaction boundary | `services/billing_service.py` | Line ~534 |
| `payment_status='PAID'` hardcoded | `services/billing_service.py` | Line ~345 |
| `create_sales_return` | `services/billing_service.py` | Line 1049 |
| `save_sale_invoice` entry | `services/traditional_product_service.py` | Line 978 |
| `SaleInvoice` with `items_json` | `services/traditional_product_service.py` | Line ~990+ |
| No `TraditionalInventoryService` call | `services/traditional_product_service.py` | Absent from method body |
| No `TraditionalAccountingService` call | `services/traditional_product_service.py` | Absent from method body |
| `create_customer_receipt` | `services/traditional_payment_service.py` | Line 481 |
| `TaxService.calculate_voucher_totals` | `services/tax_service.py` | (Phase 2E.2 scope) |
| Fast `journal_entry_lines` schema (TEXT) | `data/anti_matrix_billing.db` | `.schema journal_entry_lines` |
| 41 SALES_RETURN journal entries live | `data/anti_matrix_billing.db` | Live count query |

---

*Report generated: Phase 2F.2A Read-Only Audit. No source files modified.*
