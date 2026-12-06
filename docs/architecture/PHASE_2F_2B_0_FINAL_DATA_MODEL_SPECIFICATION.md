# PHASE 2F.2B-0 — FINAL DATA MODEL SPECIFICATION
**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** Phase 2F.2B-0 — Data Model Reconciliation & Migration Specification  
**Status:** SPECIFICATION ONLY (DESIGN GATE — NO DATABASE MUTATIONS)  
**Date:** 2026-11-26  

---

## 1. Architectural Principles & Boundaries

1. **Party Canonical Source of Truth:**
   In Traditional Billing, parties are canonically modeled in the `accounts` table (`account_type='CREDITOR'` for suppliers, `'DEBTOR'` for customers, `'CASH'`/`'BANK'` for financial institutions). No standalone redundant `suppliers` table will be introduced into Traditional Billing.
2. **Plural Naming Consistency:**
   All transaction voucher tables follow canonical naming: `sales_invoices`, `sales_invoice_items`, `purchase_vouchers`, `purchase_voucher_items`, `sales_returns`, `sales_return_items`, `purchase_returns`, `purchase_return_items`.
3. **Monetary & Quantity Precision:**
   - Financial currency columns: `Numeric(12,2)` / `Numeric(15,2)` (never `FLOAT` or `REAL`).
   - Physical quantities: `Numeric(12,3)` / `Numeric(15,3)` (3 decimal places for precision unit handling).
   - Traditional stock balances: `BIGINT` representing scaled fixed-point (`current_qty_scaled = qty * 1000`).
4. **Tenant & Branch Scoping:**
   Every root entity carries `company_id` (UUID string `VARCHAR(36)`), `branch_id` (`VARCHAR(36)`), and strict foreign key references to `companies.id` and `branches.id`.
5. **Referential Integrity:**
   `PRAGMA foreign_keys = ON;` must be active for all connections. All parent-child items use `ON DELETE CASCADE`. All financial links use `ON DELETE RESTRICT` or `ON DELETE SET NULL`.

---

## 2. Table Classification Summary

| Category | Table Name | Status in Traditional Architecture | Notes |
|---|---|---|---|
| **Existing Materialized Table** | `sales_invoices` | Live in DB (31 tables live) | Contains `items_json`; to be normalized |
| **Existing Materialized Table** | `customer_receipts` | Live in DB | References `accounts.id` for party |
| **Existing Materialized Table** | `receipt_allocations` | Live in DB | Links `customer_receipts` to `sales_invoices` |
| **Existing Materialized Table** | `supplier_payments` | Live in DB | References `accounts.id` for supplier party |
| **Existing Materialized Table** | `payment_allocations` | Live in DB | Contains `purchase_voucher_id` (needs FK) |
| **Existing Materialized Table** | `stock_balances` | Live in DB | Fixed-point `current_qty_scaled` |
| **Existing Materialized Table** | `stock_movements` | Live in DB | Immutable stock audit ledger |
| **Existing Materialized Table** | `journal_entries` | Live in DB | Double-entry GL header |
| **Existing Materialized Table** | `journal_entry_lines` | Live in DB | Strict FK to `accounts.id` |
| **Existing Materialized Table** | `voucher_sequences` | Live in DB | Isolated sequence allocator |
| **Pre-Defined ORM (Unmaterialized)** | `purchase_vouchers` | Defined in `traditional_models.py` L444 | Must be materialized by migration |
| **Pre-Defined ORM (Unmaterialized)** | `purchase_voucher_items` | Defined in `traditional_models.py` L494 | Must be materialized by migration |
| **Pre-Defined ORM (Unmaterialized)** | `purchase_price_history` | Defined in `traditional_models.py` L526 | Must be materialized by migration |
| **Proposed New Table** | `sales_invoice_items` | Proposed for normalization | Extracts items from `sales_invoices.items_json` |
| **Proposed New Table** | `sales_returns` | Proposed for return tracking | Replaces missing sales return capability |
| **Proposed New Table** | `sales_return_items` | Proposed for return items | Fully normalized return lines |
| **Proposed New Table** | `purchase_returns` | Proposed for return tracking | Replaces missing purchase return capability |
| **Proposed New Table** | `purchase_return_items` | Proposed for return items | Fully normalized purchase return lines |
| **PROHIBITED TABLE** | `suppliers` (Traditional) | **DO NOT CREATE** | Suppliers are canonical `accounts` |

---

## 3. Comprehensive Schema Specifications

### 3.1 Pre-Defined Model 1: `purchase_vouchers`
- **Purpose:** Primary accounting and inventory document for vendor purchases in Traditional Billing.
- **ORM Class:** `PurchaseVoucher` (`traditional_models.py` L444–492).
- **Table Name:** `purchase_vouchers`

| Column | Type | Nullable | Default | PK / FK / Constraint |
|---|---|---|---|---|
| `id` | VARCHAR(36) | NO | UUID | PRIMARY KEY |
| `company_id` | VARCHAR(36) | NO | None | FK `companies(id)` ON DELETE CASCADE, INDEX |
| `branch_id` | VARCHAR(36) | YES | None | FK `branches(id)` ON DELETE SET NULL, INDEX |
| `godown_id` | VARCHAR(36) | YES | None | Optional warehouse identifier |
| `vch_no` | VARCHAR(50) | NO | None | Voucher number |
| `supplier_invoice_no` | VARCHAR(100) | NO | None | Vendor's bill/invoice number |
| `supplier_invoice_date`| VARCHAR(20) | NO | None | Vendor's invoice date (DD-MM-YYYY) |
| `vch_date` | VARCHAR(20) | NO | None | Posting date (DD-MM-YYYY) |
| `supplier_id` | VARCHAR(36) | YES | None | **FK `accounts(id)` ON DELETE SET NULL, INDEX** |
| `supplier_name` | VARCHAR(255) | NO | None | Vendor business name snapshot |
| `supplier_gstin` | VARCHAR(20) | YES | None | Vendor GST identification number |
| `supplier_address` | TEXT | YES | None | Vendor billing address |
| `supplier_state` | VARCHAR(100) | YES | 'Tamilnadu' | Vendor state |
| `place_of_supply` | VARCHAR(100) | YES | 'Tamilnadu' | GST Place of Supply |
| `payment_type` | VARCHAR(50) | YES | 'CREDIT' | 'CREDIT', 'CASH', 'BANK' |
| `due_date` | VARCHAR(20) | YES | None | Payment due date (DD-MM-YYYY) |
| `purchase_type` | VARCHAR(50) | YES | 'GST Purchase' | Purchase tax classification |
| `narration` | TEXT | YES | None | Notes/remarks |
| `gross_amount` | NUMERIC(12,2)| YES | 0.00 | Item subtotal before tax and expenses |
| `discount_total` | NUMERIC(12,2)| YES | 0.00 | Total discount amount |
| `additional_expenses`| NUMERIC(12,2)| YES | 0.00 | Ancillary expense charges |
| `freight_charges` | NUMERIC(12,2)| YES | 0.00 | Inward freight charges |
| `handling_charges` | NUMERIC(12,2)| YES | 0.00 | Unloading and handling charges |
| `taxable_amount` | NUMERIC(12,2)| YES | 0.00 | Net taxable turnover |
| `cgst_amount` | NUMERIC(12,2)| YES | 0.00 | Central GST |
| `sgst_amount` | NUMERIC(12,2)| YES | 0.00 | State GST |
| `igst_amount` | NUMERIC(12,2)| YES | 0.00 | Integrated GST |
| `cess_amount` | NUMERIC(12,2)| YES | 0.00 | GST Cess |
| `round_off` | NUMERIC(12,2)| YES | 0.00 | Fractional rounding adjustment |
| `grand_total` | NUMERIC(12,2)| NO | None | Final invoice total |
| `amount_paid` | NUMERIC(12,2)| YES | 0.00 | Amount settled at purchase |
| `outstanding_balance`| NUMERIC(12,2)| YES | 0.00 | Remaining unpaid vendor liability |
| `is_draft` | INTEGER | YES | 0 | 1 = Draft (no GL/stock), 0 = Committed |
| `is_cancelled` | INTEGER | YES | 0 | 1 = Cancelled |
| `created_by` | VARCHAR(100)| YES | 'Admin' | Creator identifier |
| `created_at` | DATETIME | NO | CURRENT_TIMESTAMP | UTC timestamp |
| `updated_at` | DATETIME | YES | None | UTC timestamp on update |

- **Constraints & Indexes:**
  - `UNIQUE(company_id, vch_no)` (Name: `uq_trad_purchase_vouchers_comp_vchno`)
  - `INDEX(company_id, vch_date)`
  - `INDEX(supplier_id)`

---

### 3.2 Pre-Defined Model 2: `purchase_voucher_items`
- **Purpose:** Normalized line items for purchase vouchers.
- **ORM Class:** `PurchaseVoucherItem` (`traditional_models.py` L494–525).
- **Table Name:** `purchase_voucher_items`

| Column | Type | Nullable | Default | PK / FK / Constraint |
|---|---|---|---|---|
| `id` | VARCHAR(36) | NO | UUID | PRIMARY KEY |
| `voucher_id` | VARCHAR(36) | NO | None | **FK `purchase_vouchers(id)` ON DELETE CASCADE, INDEX** |
| `item_id` | VARCHAR(36) | YES | None | **FK `items(id)` ON DELETE SET NULL, INDEX** |
| `sn` | INTEGER | YES | 1 | Serial order |
| `name` | VARCHAR(255) | YES | None | Item display name |
| `item_name` | VARCHAR(255) | YES | None | Canonical item name |
| `barcode` | VARCHAR(100) | YES | None | Scanned barcode |
| `hsn` | VARCHAR(50) | YES | None | HSN/SAC code |
| `qty` | NUMERIC(12,3)| NO | None | Purchased quantity |
| `free_qty` | NUMERIC(12,3)| YES | 0.000 | Bonus/sample quantity |
| `unit` | VARCHAR(20) | YES | 'Pcs.' | Unit of measurement |
| `purchase_rate` | NUMERIC(12,2)| NO | None | Unit cost before tax/discount |
| `discount_percent` | NUMERIC(5,2) | YES | 0.00 | Line discount % |
| `discount_amount` | NUMERIC(12,2)| YES | 0.00 | Line discount value |
| `taxable_amount` | NUMERIC(12,2)| NO | None | Net taxable value |
| `tax_rate` | NUMERIC(5,2) | YES | 18.00 | GST slab percentage |
| `cgst_amount` | NUMERIC(12,2)| YES | 0.00 | Central tax |
| `sgst_amount` | NUMERIC(12,2)| YES | 0.00 | State tax |
| `igst_amount` | NUMERIC(12,2)| YES | 0.00 | Integrated tax |
| `cess_amount` | NUMERIC(12,2)| YES | 0.00 | Line cess |
| `landed_cost` | NUMERIC(12,2)| YES | 0.00 | Effective cost per unit including freight |
| `line_total` | NUMERIC(12,2)| NO | None | Total line value |
| `batch_no` | VARCHAR(100) | YES | None | Batch number |
| `expiry_date` | VARCHAR(20) | YES | None | Batch expiry date |

---

### 3.3 Pre-Defined Model 3: `purchase_price_history`
- **Purpose:** Audit tracking of vendor pricing trends and cost escalation.
- **ORM Class:** `PurchasePriceHistory` (`traditional_models.py` L526–558).
- **Table Name:** `purchase_price_history`

| Column | Type | Nullable | Default | PK / FK / Constraint |
|---|---|---|---|---|
| `id` | VARCHAR(36) | NO | UUID | PRIMARY KEY |
| `company_id` | VARCHAR(36) | NO | None | FK `companies(id)` ON DELETE CASCADE, INDEX |
| `branch_id` | VARCHAR(36) | YES | None | FK `branches(id)` ON DELETE SET NULL, INDEX |
| `item_id` | VARCHAR(36) | NO | None | FK `items(id)` ON DELETE CASCADE, INDEX |
| `supplier_id` | VARCHAR(36) | YES | None | FK `accounts(id)` ON DELETE SET NULL, INDEX |
| `voucher_id` | VARCHAR(36) | NO | None | FK `purchase_vouchers(id)` ON DELETE CASCADE, INDEX |
| `voucher_number` | VARCHAR(50) | NO | None | Purchase voucher number |
| `supplier_invoice_no`| VARCHAR(100)| YES | None | Vendor reference |
| `purchase_date` | VARCHAR(20) | NO | None | Transaction date |
| `purchase_rate` | NUMERIC(12,2)| NO | None | Rate before tax |
| `qty` | NUMERIC(12,3)| NO | None | Quantity purchased |
| `discount_percent` | NUMERIC(5,2) | YES | 0.00 | Discount % |
| `tax_rate` | NUMERIC(5,2) | YES | 0.00 | GST slab % |
| `landed_cost` | NUMERIC(12,2)| YES | 0.00 | Landed unit cost |
| `previous_rate` | NUMERIC(12,2)| YES | 0.00 | Prior unit rate |
| `is_revision` | INTEGER | YES | 0 | 1 = Price revision |
| `revision_notes` | TEXT | YES | None | Remarks |
| `created_at` | DATETIME | NO | CURRENT_TIMESTAMP | Audit timestamp |

---

### 3.4 Proposed New Table: `sales_invoice_items`
- **Purpose:** Normalized relational item rows for `sales_invoices`, replacing the opaque `items_json` text blob.
- **Proposed ORM Class:** `SaleInvoiceItem` (to be added to `traditional_models.py`).
- **Table Name:** `sales_invoice_items`

| Column | Type | Nullable | Default | PK / FK / Constraint |
|---|---|---|---|---|
| `id` | VARCHAR(36) | NO | UUID | PRIMARY KEY |
| `invoice_id` | VARCHAR(36) | NO | None | **FK `sales_invoices(id)` ON DELETE CASCADE, INDEX** |
| `item_id` | VARCHAR(36) | YES | None | **FK `items(id)` ON DELETE SET NULL, INDEX** |
| `sn` | INTEGER | YES | 1 | Serial line number |
| `item_name` | VARCHAR(255) | NO | None | Item name snapshot |
| `barcode` | VARCHAR(100) | YES | None | Product barcode |
| `hsn` | VARCHAR(50) | YES | None | HSN code |
| `quantity` | NUMERIC(12,3)| NO | None | Sold quantity |
| `unit` | VARCHAR(20) | YES | 'Pcs.' | Unit |
| `rate` | NUMERIC(12,2)| NO | None | Selling price per unit |
| `discount_percent`| NUMERIC(5,2) | YES | 0.00 | Line discount % |
| `discount_amount` | NUMERIC(12,2)| YES | 0.00 | Line discount value |
| `taxable_amount` | NUMERIC(12,2)| NO | None | Net taxable amount |
| `tax_rate` | NUMERIC(5,2) | YES | 0.00 | GST rate % |
| `cgst_amount` | NUMERIC(12,2)| YES | 0.00 | Central tax |
| `sgst_amount` | NUMERIC(12,2)| YES | 0.00 | State tax |
| `igst_amount` | NUMERIC(12,2)| YES | 0.00 | Integrated tax |
| `line_total` | NUMERIC(12,2)| NO | None | Total line value |
| `batch_no` | VARCHAR(100) | YES | None | Batch number |
| `created_at` | DATETIME | NO | CURRENT_TIMESTAMP | Creation timestamp |

- **Constraints & Indexes:**
  - `INDEX(invoice_id)`
  - `INDEX(item_id)`
  - `CheckConstraint("quantity > 0", name="chk_sii_qty_positive")`
  - `CheckConstraint("line_total >= 0", name="chk_sii_line_total_non_neg")`

---

### 3.5 Proposed New Table: `sales_returns` and `sales_return_items`
- **Purpose:** First-class Credit Note management for Traditional Billing.
- **Proposed ORM Classes:** `SaleReturn`, `SaleReturnItem` (to be added to `traditional_models.py`).
- **Table Names:** `sales_returns`, `sales_return_items`

#### Table: `sales_returns`
| Column | Type | Nullable | Default | PK / FK / Constraint |
|---|---|---|---|---|
| `id` | VARCHAR(36) | NO | UUID | PRIMARY KEY |
| `company_id` | VARCHAR(36) | NO | None | FK `companies(id)` ON DELETE CASCADE, INDEX |
| `branch_id` | VARCHAR(36) | NO | None | FK `branches(id)` ON DELETE CASCADE, INDEX |
| `financial_year` | VARCHAR(20) | NO | None | FY string (e.g. '2024-2025') |
| `voucher_number` | VARCHAR(50) | NO | None | Return voucher number |
| `return_date` | VARCHAR(20) | NO | None | Return date (DD-MM-YYYY) |
| `original_invoice_id`| VARCHAR(36)| YES | None | **FK `sales_invoices(id)` ON DELETE SET NULL, INDEX** |
| `account_id` | VARCHAR(36) | YES | None | **FK `accounts(id)` ON DELETE RESTRICT, INDEX** |
| `party_name` | VARCHAR(255) | NO | None | Customer name snapshot |
| `narration` | TEXT | YES | None | Reason for return |
| `taxable_amount` | NUMERIC(12,2)| NO | 0.00 | Taxable return sum |
| `cgst_amount` | NUMERIC(12,2)| NO | 0.00 | CGST return sum |
| `sgst_amount` | NUMERIC(12,2)| NO | 0.00 | SGST return sum |
| `igst_amount` | NUMERIC(12,2)| NO | 0.00 | IGST return sum |
| `round_off` | NUMERIC(12,2)| NO | 0.00 | Round off adjustment |
| `grand_total` | NUMERIC(12,2)| NO | 0.00 | Total credit note value |
| `journal_id` | VARCHAR(36) | YES | None | FK `journal_entries(id)` ON DELETE SET NULL |
| `status` | VARCHAR(20) | NO | 'POSTED' | 'POSTED', 'CANCELLED' |
| `created_by` | VARCHAR(36) | YES | None | User ID |
| `created_at` | DATETIME | NO | CURRENT_TIMESTAMP | Audit timestamp |

- **Constraints & Indexes:**
  - `UNIQUE(company_id, financial_year, voucher_number, name="uq_sales_returns_comp_fy_vch")`
  - `INDEX(company_id, return_date)`

#### Table: `sales_return_items`
| Column | Type | Nullable | Default | PK / FK / Constraint |
|---|---|---|---|---|
| `id` | VARCHAR(36) | NO | UUID | PRIMARY KEY |
| `return_id` | VARCHAR(36) | NO | None | **FK `sales_returns(id)` ON DELETE CASCADE, INDEX** |
| `item_id` | VARCHAR(36) | YES | None | **FK `items(id)` ON DELETE SET NULL, INDEX** |
| `item_name` | VARCHAR(255) | NO | None | Item name |
| `quantity` | NUMERIC(12,3)| NO | None | Returned quantity |
| `rate` | NUMERIC(12,2)| NO | None | Return rate per unit |
| `taxable_amount` | NUMERIC(12,2)| NO | None | Taxable amount |
| `tax_rate` | NUMERIC(5,2) | YES | 0.00 | Tax slab % |
| `cgst_amount` | NUMERIC(12,2)| YES | 0.00 | CGST amount |
| `sgst_amount` | NUMERIC(12,2)| YES | 0.00 | SGST amount |
| `igst_amount` | NUMERIC(12,2)| YES | 0.00 | IGST amount |
| `line_total` | NUMERIC(12,2)| NO | None | Line total |

---

### 3.6 Proposed New Table: `purchase_returns` and `purchase_return_items`
- **Purpose:** First-class Debit Note management for Traditional Billing.
- **Proposed ORM Classes:** `PurchaseReturn`, `PurchaseReturnItem` (to be added to `traditional_models.py`).
- **Table Names:** `purchase_returns`, `purchase_return_items`

#### Table: `purchase_returns`
| Column | Type | Nullable | Default | PK / FK / Constraint |
|---|---|---|---|---|
| `id` | VARCHAR(36) | NO | UUID | PRIMARY KEY |
| `company_id` | VARCHAR(36) | NO | None | FK `companies(id)` ON DELETE CASCADE, INDEX |
| `branch_id` | VARCHAR(36) | NO | None | FK `branches(id)` ON DELETE CASCADE, INDEX |
| `financial_year` | VARCHAR(20) | NO | None | FY string |
| `voucher_number` | VARCHAR(50) | NO | None | Return voucher number |
| `return_date` | VARCHAR(20) | NO | None | Return date (DD-MM-YYYY) |
| `original_voucher_id`| VARCHAR(36)| YES | None | **FK `purchase_vouchers(id)` ON DELETE SET NULL, INDEX** |
| `supplier_id` | VARCHAR(36) | YES | None | **FK `accounts(id)` ON DELETE RESTRICT, INDEX** |
| `supplier_name` | VARCHAR(255) | NO | None | Vendor name |
| `narration` | TEXT | YES | None | Reason for return |
| `taxable_amount` | NUMERIC(12,2)| NO | 0.00 | Taxable sum |
| `cgst_amount` | NUMERIC(12,2)| NO | 0.00 | CGST sum |
| `sgst_amount` | NUMERIC(12,2)| NO | 0.00 | SGST sum |
| `igst_amount` | NUMERIC(12,2)| NO | 0.00 | IGST sum |
| `round_off` | NUMERIC(12,2)| NO | 0.00 | Round off |
| `grand_total` | NUMERIC(12,2)| NO | 0.00 | Total debit note value |
| `journal_id` | VARCHAR(36) | YES | None | FK `journal_entries(id)` ON DELETE SET NULL |
| `status` | VARCHAR(20) | NO | 'POSTED' | 'POSTED', 'CANCELLED' |
| `created_by` | VARCHAR(36) | YES | None | User ID |
| `created_at` | DATETIME | NO | CURRENT_TIMESTAMP | Audit timestamp |

- **Constraints & Indexes:**
  - `UNIQUE(company_id, financial_year, voucher_number, name="uq_purchase_returns_comp_fy_vch")`
  - `INDEX(company_id, return_date)`

#### Table: `purchase_return_items`
| Column | Type | Nullable | Default | PK / FK / Constraint |
|---|---|---|---|---|
| `id` | VARCHAR(36) | NO | UUID | PRIMARY KEY |
| `return_id` | VARCHAR(36) | NO | None | **FK `purchase_returns(id)` ON DELETE CASCADE, INDEX** |
| `item_id` | VARCHAR(36) | YES | None | **FK `items(id)` ON DELETE SET NULL, INDEX** |
| `item_name` | VARCHAR(255) | NO | None | Item name |
| `quantity` | NUMERIC(12,3)| NO | None | Returned quantity |
| `purchase_rate` | NUMERIC(12,2)| NO | None | Unit cost |
| `taxable_amount` | NUMERIC(12,2)| NO | None | Taxable amount |
| `tax_rate` | NUMERIC(5,2) | YES | 0.00 | GST rate % |
| `cgst_amount` | NUMERIC(12,2)| YES | 0.00 | CGST amount |
| `sgst_amount` | NUMERIC(12,2)| YES | 0.00 | SGST amount |
| `igst_amount` | NUMERIC(12,2)| YES | 0.00 | IGST amount |
| `line_total` | NUMERIC(12,2)| NO | None | Line total |

---

### 3.7 Existing Model Modification: `PaymentAllocation`
- **Table Name:** `payment_allocations`
- **Modification:** Add explicit foreign key constraint from `payment_allocations.purchase_voucher_id` to `purchase_vouchers.id` `ON DELETE SET NULL`.

---

## 4. Entity-Relationship Architecture

```mermaid
erDiagram
    COMPANIES ||--o{ ACCOUNTS : "owns"
    COMPANIES ||--o{ SALES_INVOICES : "issues"
    COMPANIES ||--o{ PURCHASE_VOUCHERS : "records"
    COMPANIES ||--o{ SALES_RETURNS : "issues"
    COMPANIES ||--o{ PURCHASE_RETURNS : "records"
    COMPANIES ||--o{ SUPPLIER_PAYMENTS : "executes"
    COMPANIES ||--o{ CUSTOMER_RECEIPTS : "receives"

    ACCOUNTS ||--o{ SALES_INVOICES : "customer_account"
    ACCOUNTS ||--o{ PURCHASE_VOUCHERS : "supplier_account"
    ACCOUNTS ||--o{ SUPPLIER_PAYMENTS : "supplier_and_source"
    ACCOUNTS ||--o{ CUSTOMER_RECEIPTS : "customer_and_deposit"

    SALES_INVOICES ||--o{ SALES_INVOICE_ITEMS : "contains"
    SALES_INVOICES ||--o{ RECEIPT_ALLOCATIONS : "allocates"
    SALES_INVOICES ||--o{ SALES_RETURNS : "reversed_by"

    PURCHASE_VOUCHERS ||--o{ PURCHASE_VOUCHER_ITEMS : "contains"
    PURCHASE_VOUCHERS ||--o{ PAYMENT_ALLOCATIONS : "allocates"
    PURCHASE_VOUCHERS ||--o{ PURCHASE_RETURNS : "reversed_by"
    PURCHASE_VOUCHERS ||--o{ PURCHASE_PRICE_HISTORY : "tracks_cost"

    CUSTOMER_RECEIPTS ||--o{ RECEIPT_ALLOCATIONS : "allocates"
    SUPPLIER_PAYMENTS ||--o{ PAYMENT_ALLOCATIONS : "allocates"
```
