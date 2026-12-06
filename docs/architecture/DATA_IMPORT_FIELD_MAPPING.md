# Anti-Matrix Billing V2 — Canonical Field Mapping & Accounting Transformation Rules

**Date:** `2026-12-04`  
**Module:** `services/data_import_engine.py`

---

## 1. Account Group Classification Mapping Table (Traditional Billing)

Source ledger parent group / classification strings map through an explicit reviewed dictionary (`ACCOUNT_GROUP_MAPPING_RULES`):

| Source Parent Group Aliases | Canonical `AccountGroup.code` | `account_type` | `nature` | Normal Balance |
|---|---|---|---|---|
| `Sundry Debtors`, `Customers`, `Accounts Receivable`, `Debtor` | `GRP_SUNDRY_DEBTORS` | `Debtor` | `ASSET` | `Dr` |
| `Sundry Creditors`, `Suppliers`, `Accounts Payable`, `Creditor` | `GRP_SUNDRY_CREDITORS` | `Creditor` | `LIABILITY` | `Cr` |
| `Both`, `Customer & Supplier` | `GRP_SUNDRY_DEBTORS` | `Both` | `ASSET` | `Dr` |
| `Cash-in-Hand`, `Cash`, `Petty Cash` | `GRP_CASH` | `Cash` | `ASSET` | `Dr` |
| `Bank Accounts`, `Bank` | `GRP_BANK` | `Bank` | `ASSET` | `Dr` |
| `Bank OD`, `Bank OCC`, `Bank OD A/c` | `GRP_BANK_OD` | `Bank` | `LIABILITY` | `Cr` |
| `Sales Accounts`, `Sales`, `Revenue` | `GRP_SALES` | `Sales` | `INCOME` | `Cr` |
| `Purchase Accounts`, `Purchases`, `Cost of Goods` | `GRP_PURCHASE` | `Purchase` | `EXPENSE` | `Dr` |
| `Indirect Expenses`, `Direct Expenses`, `Expenses` | `GRP_INDIRECT_EXPENSES` / `GRP_DIRECT_EXPENSES` | `Expense` | `EXPENSE` | `Dr` |
| `Indirect Incomes`, `Direct Incomes`, `Other Income` | `GRP_INDIRECT_INCOME` / `GRP_DIRECT_INCOME` | `Income` | `INCOME` | `Cr` |
| `Duties & Taxes`, `Output GST`, `Input GST` | `GRP_DUTIES_TAXES` / `GRP_OUTPUT_GST` / `GRP_INPUT_GST` | `Tax` | `LIABILITY` / `ASSET` | `Cr` / `Dr` |
| `Fixed Assets` | `GRP_FIXED_ASSETS` | `Asset` | `ASSET` | `Dr` |
| `Current Liabilities`, `Loans (Liability)`, `Provisions` | `GRP_CURR_LIAB` / `GRP_LOANS_LIAB` / `GRP_PROVISIONS` | `Liability` | `LIABILITY` | `Cr` |
| `Capital Account`, `Reserves & Surplus`, `Equity` | `GRP_CAPITAL` / `GRP_RESERVES` | `Capital` / `Equity` | `EQUITY` | `Cr` |
| *Unrecognized / Incompatible Group* | — | **REJECTED** | — | Blocked with error `UNMAPPED_ACCOUNT_GROUP` unless explicitly mapped by user |

---

## 2. Canonical Field Mappings by Business Category

1. **Customers / Suppliers (`customers`, `suppliers`):**
   - `name` ← `Party Name`, `Customer Name`, `Supplier Name`, `Ledger Name`, `Account Name`, `Name` (**Required**)
   - `code` ← `Customer Code`, `Supplier Code`, `Party Code`, `Account Code`, `Code` (auto-generated if omitted)
   - `gstin` ← `GSTIN`, `GSTIN/UIN`, `GST No`, `Tax No` (validated against India GSTIN regex)
   - `pan` ← `PAN`, `PAN No`, `IT Pan` (stored in extended reference metadata / audit payload; validated 10-char format when provided)
   - `phone` ← `Phone`, `Mobile`, `Contact No`, `Telephone`
   - `email` ← `Email`, `E-Mail`
   - `state`, `address`, `contact_person`, `credit_limit`, `credit_days`, `opening_dr`, `opening_cr`, `opening_balance`, `balance_type`, `outstanding_amount`, `source_ref`, `is_active`
2. **Products & Opening Stock (`products`, `opening_stock`):**
   - `name` ← `Item Name`, `Product Name`, `Stock Item`, `Name` (**Required**)
   - `sku` ← `SKU`, `Item Code`, `Part No`, `Product Code`, `Code`
   - `barcode`, `alt_barcode`, `category`, `brand`, `unit`, `alt_unit`, `conversion_ratio`, `hsn`, `gst_rate`, `cess_rate`, `purchase_price`, `selling_price`, `mrp`, `wholesale_price`, `retail_price`, `discount_percent`, `min_stock`, `reorder_level`, `opening_qty`, `valuation_rate`, `opening_value`, `batch_no`, `serial_no`, `expiry_date`, `mfg_date`, `godown`, `is_active`
3. **Vouchers (`purchase_vouchers`, `sales_invoices`, `returns`, `receipts_payments`, `journals`, `quotations`):**
   - All numeric amounts converted via strict `Decimal` (`ROUND_HALF_UP`, never binary `float`), quantities quantized to `Decimal("0.001")`, dates normalized to canonical `YYYY-MM-DD` (accepting `YYYY-MM-DD`, `DD-MM-YYYY`, `DD/MM/YYYY`, `DD-MMM-YYYY`, and Excel `1900` serial integers), tax-inclusive line rates back-computed strictly in `Decimal` (`rate / (1 + gst_rate/100)` when `tax_inclusive=True`) and verified against line total.

---

## 3. Mandatory Cut-Off & Anti-Double-Counting Rules

1. **Closing Balance ≠ Opening Balance Guard:** Mapped `Closing Balance` fields trigger a **blocking validation error** unless the operator explicitly confirms migration cut-off equivalence (`closing_as_opening_confirmed=True` & defined `cutoff_date`).
2. **Double-Counting Prevention (`historical_mode`):**
   - When both Opening Balances AND Historical Vouchers for the **same** Financial Year are present inside one migration batch, each historical voucher on/before `cutoff_date` is tagged cleanly (`HISTORICAL_SNAPSHOT` vs `LIVE_POSTING`) so subledger/GL balances are never posted twice!
   - When `vouchers` belong *strictly after* `cutoff_date`, opening balances seed pre-cutoff state and post-cutoff vouchers post forward cleanly.
3. **Allocation Cap:** Receipt/Payment allocations validate `SUM(allocated_amount) <= voucher.amount` and `allocated_amount <= target_invoice.outstanding`, preventing double-counted settlements.
4. **Company Configuration Conflict Guard:** Never overwrites an existing company profile/GSTIN/FY unless `config_conflict_policy == "OVERWRITE"` is explicitly selected.
