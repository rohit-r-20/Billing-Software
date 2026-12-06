# PHASE 2F.2A — ACCOUNTING AND INVENTORY INTEGRATION AUDIT
**Project:** Alpha Billing V2 — Anti-Matrix  
**Phase:** 2F.2A — Read-Only Architecture Assessment  
**Report:** 4 of 6 — Accounting & Inventory Integration Audit  
**Status:** FINAL  
**Date:** 2026-11-26  

---

## 1. SCOPE

This report audits the accounting and inventory architecture for both billing modes, covering:
- Chart of Accounts structure
- Journal entry mechanics (posting, balancing, FK enforcement)
- Inventory stock tracking (atomicity, concurrency, negative stock)
- Cross-mode isolation proof
- Known partial-commit risks

---

## 2. FAST BILLING — ACCOUNTING ARCHITECTURE

### 2.1 Service Layer

**File:** `services/accounting_service.py`  
**Class:** `AccountingService`  
**Lines:** 1–188 (complete, small file)

`AccountingService` is a **thin read/reporting service** — it does not post journals. All journal inserts are performed inline within `BillingService` and `PurchaseService`.

| Capability | Description | Classification |
|-----------|-------------|----------------|
| Chart of Accounts | Virtual — combines `accounts` table rows + `suppliers` table names + hard-coded system ledger name strings | CONFIRMED |
| Day Book | Reads `sales_vouchers`, `purchase_vouchers`, `sales_returns`, `purchase_returns` by date | CONFIRMED |
| Trial Balance | Groups `journal_entry_lines` by `account_name TEXT` — SUM of debit/credit per distinct name | CONFIRMED |
| General Ledger | Filters `journal_entry_lines` by `account_name` match | CONFIRMED |

### 2.2 Journal Entry Schema (Fast DB)

**Table:** `journal_entries`

| Column | Type | Description |
|--------|------|-------------|
| `id` | TEXT (UUID) | Primary key |
| `vch_type` | TEXT | SALE / PURCHASE / SALES_RETURN |
| `voucher_id` | TEXT | FK to `sales_vouchers.id` or `purchase_vouchers.id` |
| `voucher_date` | TEXT | ISO date |
| `narration` | TEXT | Free text narration |
| `total_debit` | REAL | Sum of all debit lines |
| `total_credit` | REAL | Sum of all credit lines |
| `company_id` | TEXT | Company isolation |
| `created_at` | TEXT | Timestamp |

**Table:** `journal_entry_lines`

| Column | Type | Description | Gap |
|--------|------|-------------|-----|
| `id` | TEXT (UUID) | Primary key | — |
| `journal_entry_id` | TEXT | FK to `journal_entries.id` | — |
| `account_name` | TEXT | **Free-text account name** | ⚠️ No FK to `accounts.id` |
| `debit` | REAL | Debit amount (0 if credit line) | — |
| `credit` | REAL | Credit amount (0 if debit line) | — |
| `line_order` | INTEGER | Display order | — |

> [!CAUTION]
> `journal_entry_lines.account_name` is `TEXT` with no FK constraint. The Trial Balance groups by this text field. Any inconsistency in account naming (e.g., `"Cash"` vs `"CASH"` vs `"Cash Account"`) creates silently split ledger buckets. There is no DB-level guarantee that journal lines reference a valid account.

### 2.3 Standard Account Names (Fast Billing — Hard-coded Strings)

The following are the account name strings embedded in `BillingService` and `PurchaseService` GL posting code:

| Account Name String | Used For |
|--------------------|---------|
| `"Sales Account"` | Sales revenue credit |
| `"Purchase Account"` | Purchase expense debit |
| `"Output CGST Account"` | CGST tax credit on sales |
| `"Output SGST Account"` | SGST tax credit on sales |
| `"Output IGST Account"` | IGST tax credit on sales |
| `"Input CGST Account"` | CGST tax debit on purchase |
| `"Input SGST Account"` | SGST tax debit on purchase |
| `"Input IGST Account"` | IGST tax debit on purchase |
| `"Freight/Inward Expenses"` | Freight expense debit on purchase |
| `"Handling/Unloading Expenses"` | Handling expense debit on purchase |
| `{party_name}` | Debtor (credit sales) or Cash/Bank name (cash sales) |
| `{supplier_name}` | Creditor (credit purchases) |

**Risk:** None of these strings are centrally defined constants. If any service uses a slightly different string, the Trial Balance will show duplicate accounts.

### 2.4 Journal Balancing (Fast Billing)

| Mechanism | Description | Classification |
|-----------|-------------|----------------|
| `total_debit` and `total_credit` stored | Yes — in `journal_entries` table | CONFIRMED |
| DB-level constraint (Debit = Credit) | **ABSENT** — no CHECK constraint in SQLite schema | CONFIRMED GAP |
| Service-level balancing | Journal lines computed by service; balanced by construction | CONFIRMED |
| Verification query post-commit | No automatic reconciliation run after each commit | CONFIRMED GAP |

### 2.5 Live Data (Fast DB)

| Metric | Count | Source |
|--------|-------|--------|
| Total journal entries | 792 | Live count query |
| Total journal entry lines | 3,208 | Live count query |
| `vch_type = 'SALE'` | 604 | Live count query |
| `vch_type = 'PURCHASE'` | 147 | Live count query |
| `vch_type = 'SALES_RETURN'` | 41 | Live count query |
| Accounts in `accounts` table | 404 | Live count query |

---

## 3. TRADITIONAL BILLING — ACCOUNTING ARCHITECTURE

### 3.1 Service Layer

**File:** `services/traditional_accounting_service.py`  
**Class:** `TraditionalAccountingService`  
**Lines:** 1–300+ (reviewed lines 1–300)

`TraditionalAccountingService` is a **full double-entry engine** — it manages the entire chart of accounts, posts journals, and enforces structural integrity.

| Capability | Description | Classification |
|-----------|-------------|----------------|
| Hierarchical CoA | 5 natures × 23 groups, defined in `STANDARD_ACCOUNT_GROUPS` constant | CONFIRMED |
| `ensure_standard_accounts` | On startup — creates required system accounts if absent | CONFIRMED |
| `record_journal` | Posts a balanced journal entry with idempotency key | CONFIRMED |
| Reversal mechanics | `reversal_of_id` / `reversed_by_id` FK on `journal_entries` | CONFIRMED |
| Period controls | `accounting_periods` table — open/closed periods enforced | CONFIRMED |
| Idempotency | `idempotency_key` UNIQUE on `journal_entries` — prevents duplicate posts | CONFIRMED |
| Account balance | Computed from `journal_entry_lines` via `account_id` FK join | CONFIRMED |

### 3.2 Standard Account Groups (Traditional)

Defined in `STANDARD_ACCOUNT_GROUPS` constant in `traditional_accounting_service.py` Lines ~50–130:

| Nature | Group Count | Example Groups |
|--------|-------------|----------------|
| ASSET | — | Current Assets, Fixed Assets, Bank Accounts, Cash in Hand |
| LIABILITY | — | Current Liabilities, Loans & Borrowings, GST Liabilities |
| EQUITY | — | Capital & Reserves, Retained Earnings |
| INCOME | — | Sales, Other Income |
| EXPENSE | — | Purchases, Direct Expenses, Indirect Expenses |

**Total groups:** 23 groups across 5 natures.

### 3.3 Standard System Accounts (Auto-Created)

| Account Name | Nature | Purpose |
|-------------|--------|---------|
| CASH | ASSET | Cash payments/receipts |
| SALES | INCOME | Sales revenue |
| PURCHASE | EXPENSE | Purchase expense |
| INPUT_CGST | ASSET (GST) | Input tax credit — CGST |
| INPUT_SGST | ASSET (GST) | Input tax credit — SGST |
| INPUT_IGST | ASSET (GST) | Input tax credit — IGST |
| OUTPUT_CGST | LIABILITY (GST) | Output tax — CGST |
| OUTPUT_SGST | LIABILITY (GST) | Output tax — SGST |
| OUTPUT_IGST | LIABILITY (GST) | Output tax — IGST |
| ROUND_OFF | EXPENSE | Rounding differences |
| STOCK_IN_HAND | ASSET | Opening/closing stock |
| RETAINED_EARNINGS | EQUITY | Retained earnings |

### 3.4 Journal Entry Schema (Traditional DB)

**Model:** `JournalEntry` (SQLAlchemy ORM)

| Column | Type | Description |
|--------|------|-------------|
| `id` | VARCHAR(36) | UUID PK |
| `entry_date` | DATE | Posting date |
| `narration` | TEXT | Description |
| `total_debit` | NUMERIC(15,2) | Sum debit |
| `total_credit` | NUMERIC(15,2) | Sum credit |
| `idempotency_key` | VARCHAR(255) UNIQUE | Dedup key |
| `reversal_of_id` | VARCHAR(36) FK | Points to original entry |
| `reversed_by_id` | VARCHAR(36) FK | Points to reversal entry |
| `period_id` | VARCHAR(36) FK | `accounting_periods.id` |
| `company_id` | VARCHAR(36) | Company isolation |

**Model:** `JournalEntryLine` (SQLAlchemy ORM)

| Column | Type | Description |
|--------|------|-------------|
| `id` | VARCHAR(36) | UUID PK |
| `journal_entry_id` | VARCHAR(36) FK | → `journal_entries.id` |
| `account_id` | VARCHAR(36) FK | → **`accounts.id`** (STRICT FK) |
| `debit` | NUMERIC(15,2) | Debit amount |
| `credit` | NUMERIC(15,2) | Credit amount |
| `narration` | TEXT | Line narration |

> [!NOTE]
> Traditional `JournalEntryLine.account_id` is a strict FK to `accounts.id`. This prevents ghost account entries, ensures all journal lines reference a valid account, and makes Trial Balance computation reliable by account ID rather than text string.

### 3.5 Journal Balancing (Traditional)

| Mechanism | Description | Classification |
|-----------|-------------|----------------|
| `total_debit` and `total_credit` stored | Yes — in `journal_entries` model | CONFIRMED |
| Balancing check in `record_journal` | `TraditionalAccountingService.record_journal` raises exception if DR ≠ CR | CONFIRMED |
| DB-level constraint | `total_debit = total_credit` stored; PostgreSQL can add CHECK constraint | PARTIALLY VERIFIED |
| Idempotency guard | `UNIQUE(idempotency_key)` — duplicate journal post rejected at DB level | CONFIRMED |
| Period guard | Posting to closed period raises `PeriodClosedError` | CONFIRMED |

### 3.6 Live Data (Traditional DB)

| Metric | Count | Source |
|--------|-------|--------|
| Total journal entries | 1 | Live count query |
| Accounts in `accounts` table | 3 | Live count query |
| Sales invoices | 1 | Live count query |
| Supplier payments | 0 | Live count query |
| Customer receipts | 0 | Live count query |

**Assessment:** Traditional DB contains only test/seed data. The traditional accounting engine is structurally sound but not in active production use.

---

## 4. STANDARD JOURNAL ENTRIES — EXPECTED DEBIT/CREDIT PATTERNS

### 4.1 Sale (Cash/Bank)
| Dr/Cr | Account | Amount |
|-------|---------|--------|
| DR | Cash / Bank | Total Invoice Amount |
| CR | Sales Account | Taxable Amount |
| CR | Output CGST Account | CGST Amount |
| CR | Output SGST Account | SGST Amount |

### 4.2 Sale (Credit Customer)
| Dr/Cr | Account | Amount |
|-------|---------|--------|
| DR | {Customer Name} | Total Invoice Amount |
| CR | Sales Account | Taxable Amount |
| CR | Output CGST Account | CGST Amount |
| CR | Output SGST Account | SGST Amount |
> **Gap:** Fast billing always posts as PAID. No Debtor DR is posted for credit customers — `payment_status='PAID'` hardcoded.

### 4.3 Purchase (Credit Supplier)
| Dr/Cr | Account | Amount |
|-------|---------|--------|
| DR | Purchase Account | Taxable Amount |
| DR | Input CGST Account | CGST Amount |
| DR | Input SGST Account | SGST Amount |
| DR | Freight/Inward Expenses | Freight Amount |
| CR | {Supplier Name} | Total Amount |

### 4.4 Sales Return
| Dr/Cr | Account | Amount |
|-------|---------|--------|
| DR | Sales Account | Taxable Amount Returned |
| DR | Output CGST Account | CGST Returned |
| DR | Output SGST Account | SGST Returned |
| CR | Cash / Bank or {Customer} | Total Return Amount |
> **Fast Billing:** CONFIRMED PRESENT (`create_sales_return` L1049). **Traditional:** NOT PRESENT.

### 4.5 Purchase Return
| Dr/Cr | Account | Amount |
|-------|---------|--------|
| DR | Cash / Bank or {Supplier} | Total Return Amount |
| CR | Purchase Account | Taxable Amount Returned |
| CR | Input CGST Account | CGST Returned |
| CR | Input SGST Account | SGST Returned |
> **Fast Billing:** CONFIRMED PRESENT (`create_purchase_return` L1730). **Traditional:** NOT PRESENT.

### 4.6 Customer Receipt
| Dr/Cr | Account | Amount |
|-------|---------|--------|
| DR | Cash / Bank | Receipt Amount |
| CR | {Customer / Debtor Account} | Receipt Amount |
> **Traditional:** `create_customer_receipt` Line 481 — CONFIRMED. **Fast:** No AR, so no receipt journal.

### 4.7 Supplier Payment
| Dr/Cr | Account | Amount |
|-------|---------|--------|
| DR | {Supplier / Creditor Account} | Payment Amount |
| CR | Cash / Bank | Payment Amount |
> **Traditional:** `create_supplier_payment` Line 1308 — CONFIRMED. **Fast:** Flat `suppliers.current_balance` deduction — no GL journal confirmed.

---

## 5. INVENTORY INTEGRATION

### 5.1 Fast Billing Inventory

**File:** `services/inventory_service.py`  
**Class:** `InventoryService`  
**DB:** Fast DB (`anti_matrix_billing.db`)

| Feature | Description | Classification |
|---------|-------------|----------------|
| Quantity type | REAL (float) | CONFIRMED |
| Stock table | `stock_balances`: `item_id`, `branch_id`, `company_id`, `current_stock` | CONFIRMED |
| Movement table | `stock_movements`: type, quantity, reference_id | CONFIRMED |
| Atomicity with journal | Stock deduction + journal in **same** `conn.commit()` | CONFIRMED ATOMIC |
| Negative stock | Configurable via `company_configs.allow_negative_stock` | CONFIRMED |
| Low stock alerts | `evaluate_low_stock_alerts()` — OUTSIDE transaction (soft notification) | CONFIRMED |
| Multi-godown | `branch_id` column on `stock_balances` and `stock_movements` | CONFIRMED |

**Live data:** 873 stock movements (ADJUSTMENT: 18, PURCHASE: 165, PURCHASE_RETURN: 18, SALE: 607, SALES_RETURN: 47, TRANSFER_OUT: 18)

### 5.2 Traditional Billing Inventory

**File:** `services/traditional_inventory_service.py`  
**Class:** `TraditionalInventoryService`  
**DB:** Traditional DB (`traditional_billing.db`)

| Feature | Description | Classification |
|---------|-------------|----------------|
| Quantity type | BIGINT × 1000 (fixed-point, 3 decimal places) | CONFIRMED |
| Stock table | `stock_balances` (Traditional DB — separate from Fast) | CONFIRMED ISOLATED |
| `_get_or_create_stock_balance` | Creates stock record on first movement | CONFIRMED |
| Atomicity with journal | `save_sale_invoice` does NOT call `TraditionalInventoryService` | CONFIRMED DEFECT |
| Negative stock | Via `inventory_configurations.allow_negative_stock` (Traditional DB) | CONFIRMED |
| Multi-godown | Supported via `location_id` column | PARTIALLY VERIFIED |

**Live data:** 0 stock movements in Traditional DB (no active traditional inventory transactions).

### 5.3 Inventory Atomicity Comparison

| Scenario | Fast Billing | Traditional Billing |
|----------|-------------|---------------------|
| Sale: Stock & GL atomic | ✅ YES — single commit | ❌ NO — `save_sale_invoice` skips both |
| Purchase: Stock & GL atomic | ✅ YES — single commit | N/A — no Traditional purchase voucher |
| Sales Return: Stock & GL atomic | ✅ YES — single commit | N/A — not present |
| GL failure rolls back stock | ❌ NO — `try/except` swallows journal error | N/A |

---

## 6. CONCURRENCY CONTROLS

| Mechanism | Fast Billing | Traditional Billing |
|-----------|-------------|---------------------|
| DB engine | SQLite (WAL mode) | SQLAlchemy ORM (SQLite dev / PostgreSQL prod) |
| Sequence allocation | Atomic `UPDATE … SET last_number = last_number + 1` in transaction | `with_for_update()` on PostgreSQL; sequential fallback on SQLite |
| Stock locking | SQLite WAL prevents dirty reads; no row-level lock | `with_for_update()` on `stock_balances` available but not used in `save_sale_invoice` |
| Journal idempotency | None | `UNIQUE(idempotency_key)` on `journal_entries` |
| Session isolation | Per-request connection | SQLAlchemy `session_scope()` per request |

---

## 7. CROSS-DB ISOLATION PROOF

| Test | Evidence | Classification |
|------|---------|----------------|
| Different DB files | Fast: `data/anti_matrix_billing.db` / Traditional: `data/traditional_billing.db` | CONFIRMED |
| Different DB managers | `db_manager` (Fast) vs `traditional_db_manager` (Traditional) — separate connection objects | CONFIRMED |
| Services typed to their own manager | `BillingService` uses `db_manager`; `TraditionalProductService` uses `traditional_db_manager` | CONFIRMED |
| No shared SQLite file | Schema inspection confirms separate files | CONFIRMED |
| Fast stock ≠ Traditional stock | `InventoryService` reads Fast `stock_balances`; `TraditionalInventoryService` reads Traditional `stock_balances` | CONFIRMED |
| Voucher sequences isolated | Fast `voucher_sequences` table ≠ Traditional `VoucherSequence` model | CONFIRMED |

**Conclusion:** Fast Billing and Traditional Billing databases are **fully isolated** at the file, connection manager, and service layer levels. Cross-contamination is not possible under normal operation.

---

## 8. PARTIAL COMMIT RISK REGISTER

| Risk ID | Scenario | Mode | Consequence | Classification |
|---------|----------|------|-------------|----------------|
| PCR-01 | Journal insert fails inside `try/except` | Fast Purchase | Voucher committed, stock received, GL NOT posted — financial records incomplete | CONFIRMED RISK |
| PCR-02 | `save_sale_invoice` commits without stock deduction | Traditional Sale | Invoice recorded, stock NOT deducted — inventory inflated | CONFIRMED DEFECT |
| PCR-03 | `save_sale_invoice` commits without journal posting | Traditional Sale | Invoice recorded, GL NOT posted — accounts understated | CONFIRMED DEFECT |
| PCR-04 | Low-stock alert insertion fails post-commit | Fast Sale | No impact on financial data; alert missed | ACCEPTABLE |
| PCR-05 | `accounts.current_balance` NOT updated on Fast credit sale | Fast Sale | Customer ledger balance stale — running balance incorrect | CONFIRMED DEFECT |

---

## 9. GAP ANALYSIS SUMMARY

| Gap ID | Description | Mode | Severity | Classification |
|--------|-------------|------|----------|----------------|
| GAP-A-01 | `journal_entry_lines.account_name` TEXT — no FK, no case enforcement | Fast | MEDIUM | CONFIRMED DEFECT |
| GAP-A-02 | Journal posting inside `try/except` — silent failure on purchase | Fast | CRITICAL | CONFIRMED DEFECT |
| GAP-A-03 | No DB-level DR=CR constraint on `journal_entries` | Fast | LOW | CONFIRMED GAP |
| GAP-A-04 | Traditional `save_sale_invoice` skips `TraditionalInventoryService` | Traditional | CRITICAL | CONFIRMED DEFECT |
| GAP-A-05 | Traditional `save_sale_invoice` skips `TraditionalAccountingService` | Traditional | CRITICAL | CONFIRMED DEFECT |
| GAP-A-06 | Traditional DB has only 1 live journal entry — engine not in production use | Traditional | INFO | CONFIRMED |
| GAP-A-07 | Fast billing float qty vs Traditional fixed-point qty — reconciliation incompatible | Both | MEDIUM | CONFIRMED |
| GAP-A-08 | No `accounts.current_balance` update on credit sales (Fast) | Fast | HIGH | CONFIRMED DEFECT |

---

## 10. EVIDENCE CITATIONS

| Fact | File | Location |
|------|------|----------|
| `AccountingService` — virtual CoA, Day Book, Trial Balance | `services/accounting_service.py` | Lines 1–188 |
| `STANDARD_ACCOUNT_GROUPS` — 23 groups, 5 natures | `services/traditional_accounting_service.py` | Lines ~50–130 |
| `ensure_standard_accounts` | `services/traditional_accounting_service.py` | Method body |
| `JournalEntry`/`JournalEntryLine` ORM models | `services/traditional_accounting_service.py` | Model definitions |
| `account_id FK` on Traditional journal lines | `data/traditional_billing.db` | `.schema journal_entry_lines` |
| `account_name TEXT` on Fast journal lines | `data/anti_matrix_billing.db` | `.schema journal_entry_lines` |
| `BillingService` journal `try/except` | `services/billing_service.py` | — |
| `PurchaseService` journal `try/except` | `services/purchase_service.py` | Lines ~813–885 |
| `TraditionalInventoryService` fixed-point qty | `services/traditional_inventory_service.py` | Lines 1–200 |
| `InventoryService` float qty | `services/inventory_service.py` | Lines 1–120 |
| 792 journal entries, 3208 lines live | `data/anti_matrix_billing.db` | Live count |
| 873 stock movements | `data/anti_matrix_billing.db` | Live count |
| 1 journal entry Traditional | `data/traditional_billing.db` | Live count |

---

*Report generated: Phase 2F.2A Read-Only Audit. No source files modified.*
