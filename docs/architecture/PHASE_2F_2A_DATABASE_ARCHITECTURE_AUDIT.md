# PHASE 2F.2A — DATABASE ARCHITECTURE AUDIT
**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** 2F.2A — Read-Only Architecture Assessment  
**Date:** 2026-11-26  
**Status:** Investigation Complete — No Source or Schema Modified

---

## 1. Fast Billing Database (`data/anti_matrix_billing.db`)

### 1.1 Database Manager
**File:** `db/database.py`  
**Class:** `DatabaseManager`  
**Engine:** SQLite (primary), PostgreSQL (opt-in via `DATABASE_URL`)  
**Connection:** Raw `sqlite3` / `psycopg2` via `get_connection()` context manager  
**Isolation:** Per-company using `company_id` (UUID) FK on every table  

### 1.2 Migration System
**Location:** `db/migrations/`  
**Mechanism:** Sequential SQL files applied by `DatabaseMigrationService` via `schema_migrations` version table

| Version | File | Purpose |
|---|---|---|
| 001 | `001_initial_schema.sql` | Foundation: companies, branches, accounts, items, sales_vouchers, stock_balances, journal_entries |
| 002 | `002_add_discounts_and_daily_config.sql` | customer_category_discounts, daily_discount_configs |
| 003 | `003_enterprise_erp_purchase_inventory_accounting.sql` | purchase_vouchers, purchase_voucher_items, suppliers, godowns, stock_movements, payments |
| 004 | `004_low_stock_and_customer_discounts.sql` | low_stock_alerts, item alert fields |
| 005 | `005_shared_inventory_and_negative_stock_policy.sql` | allow_negative_stock policy, stock_adjustments, stock_transfers |
| 006 | `006_reorder_levels_and_notification_system.sql` | reorder_level, reorder_qty, max_stock_level |
| 007 | `007_party_masters_enhanced_fields.sql` | customer_category, whatsapp, pincode, payment_terms on accounts |
| 008 | `008_add_purchase_price_history_and_landed_cost.sql` | purchase_price_history, landed_cost, stock_batches |

### 1.3 Fast Billing Complete Table Inventory

| Table | Key Columns | PK Type | Company FK | Notes |
|---|---|---|---|---|
| `companies` | id, code, name, fin_year, gstin, state | UUID TEXT | — | Root tenant table |
| `branches` | id, company_id, code, name, is_default | UUID TEXT | REFERENCES companies(id) CASCADE | Multi-branch support |
| `registers` | id, branch_id, code, name | UUID TEXT | via branch | POS register |
| `company_configs` | company_id (PK), vch_start, vch_digits, vch_prefix, default_tax, allow_negative_stock | company_id | REFERENCES companies(id) CASCADE | 1:1 with company |
| `accounts` | id, company_id, name, account_group, op_bal, op_type, current_balance, gstin, mobile, customer_category | UUID TEXT | REFERENCES companies(id) CASCADE | Customer masters, also used for GL |
| `suppliers` | id, company_id, code, name, gstin, state, opening_balance, current_balance, credit_limit | UUID TEXT | REFERENCES companies(id) CASCADE | Separate from accounts |
| `items` | id, company_id, name, alias, unit, op_stock_qty, tax_category, hsn, sales_price, purc_price | UUID TEXT | REFERENCES companies(id) CASCADE | Product master |
| `item_barcodes` | id, item_id, company_id, barcode, is_primary | UUID TEXT | REFERENCES companies(id) CASCADE | Multi-barcode |
| `godowns` | id, company_id, branch_id, code, name, is_default | UUID TEXT | REFERENCES companies(id) CASCADE | Material centres |
| `sales_vouchers` | id, company_id, branch_id, vch_no, series, vch_date, party_name, account_id, subtotal, cgst/sgst/igst, grand_total, payment_method, payment_status | UUID TEXT | REFERENCES companies(id) CASCADE | 604 journals posted |
| `sales_voucher_items` | id, voucher_id, item_id, qty, price, tax_rate, cgst/sgst/igst | UUID TEXT | — | Cascades from voucher |
| `sales_returns` | id, company_id, vch_no, original_invoice_id, customer_name | UUID TEXT | REFERENCES companies(id) CASCADE | Credit notes |
| `sales_return_items` | id, return_id, item_id, qty, unit_price | UUID TEXT | — | — |
| `purchase_vouchers` | id, company_id, branch_id, godown_id, vch_no, supplier_invoice_no, supplier_id, payment_type, grand_total, amount_paid, outstanding_balance, is_cancelled | UUID TEXT | REFERENCES companies(id) CASCADE | 2 live records |
| `purchase_voucher_items` | id, voucher_id, item_id, qty, purchase_rate, landed_cost, tax_rate | UUID TEXT | — | — |
| `purchase_returns` | id, company_id, vch_no, original_purchase_id, supplier_name | UUID TEXT | REFERENCES companies(id) CASCADE | Debit notes |
| `purchase_return_items` | id, return_id, item_id, qty | UUID TEXT | — | — |
| `payments` | id, company_id, voucher_id, method, amount | UUID TEXT | REFERENCES companies(id) CASCADE | Per-voucher splits |
| `stock_balances` | id, company_id, branch_id, item_id, current_qty, last_updated | UUID TEXT | UNIQUE(branch_id, item_id) | Authoritative balance |
| `stock_movements` | id, company_id, branch_id, item_id, movement_type, qty, unit_cost, reference_type, reference_id | UUID TEXT | — | 873 records; audit trail |
| `stock_adjustments` | id, company_id, branch_id, item_id, adjustment_type, qty | UUID TEXT | — | — |
| `stock_transfers` | id, company_id, from_branch_id, to_branch_id | UUID TEXT | — | Branch transfers |
| `stock_transfer_items` | id, transfer_id, item_id, qty | UUID TEXT | — | — |
| `stock_batches` | id, company_id, item_id, batch_no, qty_received, qty_available | UUID TEXT | — | Optional batch tracking |
| `journal_entries` | id, company_id, vch_no, vch_date, vch_type (SALE/PURCHASE/SALES_RETURN), reference_id, narration | UUID TEXT | REFERENCES companies(id) CASCADE | 792 records |
| `journal_entry_lines` | id, journal_id, account_name, debit, credit, notes | UUID TEXT | — | 3208 lines; TEXT account names |
| `voucher_sequences` | id, company_id, voucher_type, series, current_number | UUID TEXT | — | Sequence allocator |
| `audit_logs` | id, company_id, username, action, entity_type, entity_id | UUID TEXT | — | — |
| `barcode_sequences` | id, company_id | UUID TEXT | — | Auto barcode gen |
| `item_branch_stock_configs` | id, item_id, branch_id | UUID TEXT | — | Branch overrides |
| `low_stock_alerts` | id, company_id, item_id, branch_id, alert_level | UUID TEXT | — | — |
| `unit_conversions` | id, company_id, from_unit, to_unit, factor | UUID TEXT | — | — |
| `ocr_invoice_drafts` | id, company_id, raw_text, parsed_json | UUID TEXT | — | OCR staging |
| `purchase_price_history` | id, company_id, item_id, supplier_id, voucher_id, purchase_rate, landed_cost, previous_rate | UUID TEXT | — | Pricing audit |
| `customer_category_discounts` | id, company_id, customer_category, discount_percent | UUID TEXT | — | — |
| `daily_discount_configs` | id, company_id, branch_id, business_date, discount_percent, is_active | UUID TEXT | — | — |
| `roles` | id, name | UUID TEXT | — | — |
| `users` | id, company_id, username, role_name | UUID TEXT | REFERENCES companies(id) CASCADE | — |
| `schema_migrations` | version, name, applied_at | INTEGER | — | Migration tracker |

**Record counts (live Fast DB as of 2026-11-26):**
- Journal entries: 792 | Journal lines: 3,208 | Stock movements: 873
- Sales vouchers: 604 journals (SALE type) | Purchase journals: 147 | Sales Return journals: 41
- Items: 404 | Accounts: 404 | Companies: 3 | Suppliers: 2 (live non-test)

---

## 2. Traditional Billing Database (`data/traditional_billing.db`)

### 2.1 Database Manager
**File:** `db/traditional_database.py`  
**Class:** `TraditionalDatabaseManager`  
**Engine:** SQLAlchemy ORM (SQLite, PostgreSQL)  
**Session:** `session_scope()` for write, `read_session_scope()` for read  
**Isolation:** Per-company using `company_id` on every model  

### 2.2 Migration System
**Location:** `traditional_migrations/versions/`  
**Mechanism:** Alembic; version tracked via `traditional_alembic_version`  
**Current Head:** `009_merge_config_and_payments`

| Alembic Revision | File | Purpose |
|---|---|---|
| 001_foundation_schema | `001_foundation_schema.py` | companies, branches, roles, users, accounts, items, item_barcodes, barcode_reservations, audit_logs, voucher_sequences, sale_invoices |
| 002_masters_enhancement | `002_masters_enhancement.py` | Account phone/email/address/gstin/state; Item unit/category/hsn/mrp |
| 003_sales_voucher_sequences | `003_sales_voucher_sequences.py` | Financial year tracking, series, padding on VoucherSequence |
| 004_inventory_movements_and_adjustments | `004_inventory_movements_and_adjustments.py` | stock_balances (scaled), stock_movements, stock_adjustments, stock_transfers |
| 004_paper_configuration | `004_paper_configuration.py` | paper_configurations |
| 005_bill_layout_configuration | `005_bill_layout_configuration.py` | bill_layout_configurations |
| 005_traditional_accounting_foundation | `005_traditional_accounting_foundation.py` | account_groups, account_group_mappings, accounting_periods, journal_entries, journal_entry_lines |
| 006_financial_year_closing_and_opening_balances | `006_financial_year_closing_and_opening_balances.py` | financial_year_closings |
| 006_voucher_numbering_configuration | `006_voucher_numbering_configuration.py` | voucher_numbering_configurations |
| 007_gst_tax_configuration | `007_gst_tax_configuration.py` | gst_tax_configurations |
| 007_payment_and_receipt_management | `007_payment_and_receipt_management.py` | customer_receipts, receipt_allocations, supplier_payments, payment_allocations |
| 008_inventory_configuration | `008_inventory_configuration.py` | inventory_configurations |
| 009_merge_config_and_payments | `009_merge_config_and_payments.py` | Merge of divergent config and payment branches |

### 2.3 Traditional DB Complete Table Inventory

| Table | Key Columns | PK Type | Company FK | Notes |
|---|---|---|---|---|
| `companies` | id, code, name, fin_year, gstin, state, is_active | UUID VARCHAR(36) | — | Root tenant |
| `branches` | id, company_id, code, name | VARCHAR(36) | REFERENCES companies(id) CASCADE | — |
| `roles` | id, name | VARCHAR(36) | — | System roles |
| `users` | id, company_id, username, password_hash, role_name | VARCHAR(36) | REFERENCES companies(id) CASCADE | — |
| `accounts` | id, company_id, **code**, name, account_type, phone, email, gstin | VARCHAR(36) | REFERENCES companies(id) CASCADE | 3 records (seed only). **No customer_category field.** account_type is a simple string. |
| `account_groups` | id, company_id, code, name, nature, parent_group_id, is_system | VARCHAR(36) | REFERENCES companies(id) CASCADE | Hierarchical 5-nature CoA |
| `account_group_mappings` | id, company_id, account_id, group_id, account_nature, opening_balance | VARCHAR(36) | REFERENCES companies(id) CASCADE | Links account to group |
| `accounting_periods` | id, company_id, branch_id, financial_year, period_name, is_closed | VARCHAR(36) | REFERENCES companies(id) CASCADE | Period controls |
| `items` | id, company_id, **sku**, name, tax_rate_percent, selling_price, cogs_amount, unit, category, hsn | VARCHAR(36) | REFERENCES companies(id) CASCADE | **No purc_price or op_stock_qty fields** |
| `item_barcodes` | id, item_id, company_id, barcode | VARCHAR(36) | REFERENCES companies(id) CASCADE | — |
| `barcode_reservations` | id, company_id, barcode, reserved_until | VARCHAR(36) | — | Concurrency reservation |
| `sales_invoices` | id, voucher_id, company_id, branch_id, user_id, financial_year, series, sequence_number, voucher_number, vch_date, party_name, account_id, sale_type, payment_method, subtotal, taxable_amount, cgst_amount, sgst_amount, igst_amount, round_off_amount, grand_total, **items_json** | VARCHAR(36) | REFERENCES companies(id) CASCADE | 1 live record. **Items stored as JSON blob** — no line item table |
| `stock_balances` | id, company_id, branch_id, item_id, **current_qty_scaled** (BIGINT×1000), updated_at | VARCHAR(36) | REFERENCES companies(id) CASCADE | Fixed-point; no float |
| `stock_movements` | id, company_id, branch_id, item_id, movement_type, qty_scaled, unit_cost, reference_type, reference_id | VARCHAR(36) | — | Immutable ledger |
| `stock_adjustments` | id, company_id, branch_id, item_id, adjustment_type, qty_scaled | VARCHAR(36) | — | — |
| `stock_transfers` | id, company_id, from_branch_id, to_branch_id | VARCHAR(36) | — | — |
| `journal_entries` | id, company_id, branch_id, financial_year, voucher_number, voucher_type, voucher_date, narration, total_debit, total_credit, status, reference_type, reference_id, reversal_of_id, reversed_by_id, idempotency_key | VARCHAR(36) | REFERENCES companies(id) CASCADE | 1 live record |
| `journal_entry_lines` | id, journal_id, company_id, line_number, **account_id** (FK to accounts), debit, credit, party_type, party_id | VARCHAR(36) | — | **Account FK — not text name** |
| `customer_receipts` | id, company_id, branch_id, receipt_number, receipt_date, customer_account_id, deposit_account_id, amount, payment_method | VARCHAR(36) | REFERENCES companies(id) CASCADE | 0 live records |
| `receipt_allocations` | id, receipt_id, invoice_id, allocated_amount | VARCHAR(36) | — | Bill-by-bill allocation |
| `supplier_payments` | id, company_id, branch_id, payment_number, payment_date, supplier_account_id, source_account_id, amount, payment_method | VARCHAR(36) | REFERENCES companies(id) CASCADE | 0 live records |
| `payment_allocations` | id, payment_id, invoice_id, allocated_amount | VARCHAR(36) | — | Bill-by-bill allocation |
| `financial_year_closings` | id, company_id, financial_year, closed_at, closed_by | VARCHAR(36) | — | — |
| `paper_configurations` | id, company_id, branch_id, paper_size, orientation | VARCHAR(36) | REFERENCES companies(id) CASCADE | — |
| `bill_layout_configurations` | id, company_id, voucher_type | VARCHAR(36) | REFERENCES companies(id) CASCADE | — |
| `voucher_numbering_configurations` | id, company_id, branch_id, voucher_type, series, is_custom_enabled, prefix, start_number, padding | VARCHAR(36) | REFERENCES companies(id) CASCADE | — |
| `gst_tax_configurations` | id, company_id, branch_id, is_gst_enabled, gstin, state_code | VARCHAR(36) | REFERENCES companies(id) CASCADE | — |
| `inventory_configurations` | id, company_id, branch_id, valuation_method, allow_negative_stock | VARCHAR(36) | REFERENCES companies(id) CASCADE | — |
| `audit_logs` | id, company_id, user_id, event_type, entity_type, entity_id, payload_json | VARCHAR(36) | — | — |
| `voucher_sequences` | id, company_id, branch_id, financial_year, series, current_number, prefix, padding | VARCHAR(36) | — | FY + series scoped |
| `traditional_alembic_version` | version_num | VARCHAR(32) | — | Alembic head |

**Record counts (live Traditional DB as of 2026-11-26):**
- Companies: 0 (Traditional DB separate from Fast; test data only) → actual: 0 live traditional companies in production Traditional DB
- Accounts: 3 (seed/test only) | Journal entries: 1 | Sales invoices: 1 | Supplier payments: 0 | Customer receipts: 0

---

## 3. Schema Comparison

| Business Entity | Fast DB Table(s) | Traditional DB Table(s) | Relationship | Gap |
|---|---|---|---|---|
| **Companies** | `companies` (UUID TEXT PK, raw SQLite) | `companies` (VARCHAR(36), SQLAlchemy ORM) | Completely separate DBs. No shared company registry. | CONFIRMED: Company isolation is intentional by design. |
| **Branches** | `branches` (integer is_default) | `branches` (code, alphabetic ordering) | Separate. FK to own companies. | No gap — by design. |
| **Customers** | `accounts` (account_group='Sundry Debtors', customer_category, mobile, gstin) | `accounts` (account_type string, no customer_category) | SPLIT: Fast uses accounts table with rich fields. Traditional accounts lacks customer_category, mobile, pin code. | GAP: Traditional customer master is inferior — missing customer_category, mobile, pincode, payment_terms. |
| **Suppliers** | `suppliers` (dedicated table, current_balance tracked) + fallback to `accounts` | `accounts` (Creditor type) + no dedicated suppliers table | SPLIT: Fast has dedicated `suppliers` table. Traditional uses generic `accounts` for supplier entity. | GAP: Traditional lacks dedicated supplier table — supplier identity is an Account record. PurchaseService auto-registers suppliers in Fast's `suppliers` table when needed. |
| **Items** | `items` (name, alias, op_stock_qty, purc_price, sales_price, min_stock_alert_level) | `items` (sku, selling_price, cogs_amount; **no purc_price, no op_stock_qty**) | Separate. Different field names. | GAP: Traditional items missing purchase price, opening stock, alias, barcode fields available in Fast. |
| **Sales Invoices** | `sales_vouchers` + `sales_voucher_items` (normalized line items) | `sales_invoices` (**items_json** JSON blob — not normalized) | Structurally different. Fast normalizes; Traditional denormalizes items. | CRITICAL GAP: Traditional items_json prevents line-item queries, reporting by item, and AR aging per item. |
| **Purchase Vouchers** | `purchase_vouchers` + `purchase_voucher_items` (normalized) | No purchase voucher table | MISSING in Traditional DB | CRITICAL GAP: Traditional Billing has no purchase voucher, purchase invoice, or AP tracking table. |
| **Sales Returns** | `sales_returns` + `sales_return_items` | No sales return table | MISSING in Traditional DB | GAP: Traditional has no credit note or sales return schema. |
| **Purchase Returns** | `purchase_returns` + `purchase_return_items` | No purchase return table | MISSING in Traditional DB | GAP: Traditional has no debit note or purchase return schema. |
| **Inventory** | `stock_balances` (REAL current_qty), `stock_movements`, `stock_adjustments`, `stock_transfers` | `stock_balances` (BIGINT current_qty_scaled×1000), `stock_movements`, `stock_adjustments`, `stock_transfers` | Parallel implementations. Different quantity representation. | GAP: Traditional uses fixed-point scaled integers; Fast uses REAL float — cannot share balances without conversion. |
| **Warehouses / Godowns** | `godowns` (branch_id, is_default, address) | No godown table | MISSING in Traditional DB | GAP: Traditional has no warehouse/godown structure. |
| **Accounts / CoA** | `accounts` (account_group free text) + system ledger names as TEXT strings in journal lines | `accounts` (account_type) + `account_groups` (hierarchical CoA) + `account_group_mappings` | STRUCTURAL DIFFERENCE: Fast uses free-text account names in journal_entry_lines. Traditional enforces FK from journal_entry_lines.account_id → accounts.id | CRITICAL GAP: Fast journals are not FK-enforced — account_name is a plain TEXT column. This means account names can drift. Traditional journals enforce FK integrity. |
| **Journal Entries** | `journal_entries` + `journal_entry_lines` (account_name TEXT, debit REAL, credit REAL) | `journal_entries` + `journal_entry_lines` (account_id FK, debit NUMERIC(15,2), credit NUMERIC(15,2)) | Different account reference strategy. | CRITICAL: Fast journal lines use TEXT account names (no FK). Traditional enforces FK to accounts table. |
| **Payments / Receipts** | `payments` (per-voucher splits, no bill-by-bill allocation table) | `customer_receipts` + `receipt_allocations` + `supplier_payments` + `payment_allocations` (full bill-by-bill) | STRUCTURALLY DIFFERENT. Fast lacks allocation tables. | CRITICAL GAP: Fast has no bill-by-bill payment allocation mechanism. `payments` is a flat split-payment table with no invoice linkage for partial settlements. |

---

## 4. Database Isolation Assessment

**CONFIRMED:** The two databases are physically separate SQLite files:
- Fast Billing: `data/anti_matrix_billing.db`
- Traditional Billing: `data/traditional_billing.db`

**CONFIRMED:** No shared tables, no cross-DB foreign keys.

**CONFIRMED SAFE:** `TraditionalInventoryService` exclusively uses `traditional_db_manager`. `InventoryService` (Fast Billing) exclusively uses `db_manager`. They cannot cross-contaminate.

**PARTIALLY VERIFIED:** `PurchaseService._get_db_and_company_id()` checks Fast DB first, then Traditional DB. This design allows one `PurchaseService` to route to either DB based on company lookup. This is intentional for dual-mode operation.

**PARTIALLY VERIFIED:** `SupplierService._get_db_and_company_id()` checks Traditional DB first, then Fast DB. The order differs from `PurchaseService` — this may cause subtle routing differences if a company exists in both DBs.

---

## 5. Summary Classification

| Finding | Classification |
|---|---|
| Fast DB is physically isolated from Traditional DB | CONFIRMED |
| Fast DB has fully normalized purchase/sales/return schema | CONFIRMED |
| Traditional DB lacks purchase voucher, purchase return, sales return tables | CONFIRMED |
| Traditional DB journal_entry_lines use account_id FK (strict) | CONFIRMED |
| Fast DB journal_entry_lines use account_name TEXT (no FK enforcement) | CONFIRMED |
| Traditional items_json denormalizes line items | CONFIRMED |
| Fast DB has no bill-by-bill payment allocation | CONFIRMED |
| Traditional DB has full bill-by-bill receipt and payment allocation | CONFIRMED |
| Traditional DB supplier entity is an Account record (no suppliers table) | CONFIRMED |
| Fast DB has dedicated suppliers table with current_balance | CONFIRMED |
| Traditional stock uses fixed-point×1000 scaling; Fast uses REAL float | CONFIRMED |
| Fast DB godowns table exists; Traditional DB has no godown table | CONFIRMED |
