# PHASE 2F.2A — PURCHASE-TO-PAY WORKFLOW AUDIT
**Project:** Alpha Billing V2 — Anti-Matrix  
**Phase:** 2F.2A — Read-Only Architecture Assessment  
**Report:** 3 of 6 — Purchase-to-Pay Workflow Audit  
**Status:** FINAL  
**Date:** 2026-11-26  

---

## 1. SCOPE

This report audits the complete Purchase-to-Pay workflow for both billing modes:

- **Fast Billing** — `PurchaseService.create_purchase_voucher` → `purchase_service.py`
- **Traditional Billing** — Purchase tables and payment allocation → `traditional_payment_service.py`

The audit covers supplier resolution, stock receipt, journal posting, supplier ledger updates, bill-by-bill payment allocation, and purchase returns.

---

## 2. FAST BILLING — PURCHASE WORKFLOW

### 2.1 Entry Point

**File:** `services/purchase_service.py`  
**Class:** `PurchaseService`  
**Method:** `create_purchase_voucher` — Line 497  
**Trigger:** JavaScript bridge call from `app.js`

### 2.2 Database Routing

**Method:** `PurchaseService._get_db_and_company_id()` — called at the start of `create_purchase_voucher`.

| Check Order | Database | Description |
|-------------|----------|-------------|
| 1st | Fast DB | Looks up `company_id` in Fast `companies` table |
| 2nd | Traditional DB | Falls back if not found in Fast |

> [!WARNING]
> **Routing inconsistency risk:** `SupplierService._get_db_and_company_id()` checks **Traditional DB first**, then Fast DB — the **opposite order** from `PurchaseService`. If a company exists in both databases, the two services may resolve to different DB connections for the same session, causing data written to different stores.

### 2.3 Supplier Resolution (Lines ~564–629)

When a purchase voucher is created with a supplier identifier, `PurchaseService` performs auto-registration:

1. Looks up `suppliers` table in Fast DB by `supplier_name` and `company_id`
2. If not found: also checks `accounts` table for a matching creditor account name
3. If creditor account found in `accounts`: **auto-creates** a new row in `suppliers` table, linking it via `account_id` column
4. If neither found: creates new supplier record in `suppliers` table

**Gap:** Auto-registration is one-directional. A `suppliers` row is created from an `accounts` row, but the reverse is not guaranteed. If a supplier was created directly in `suppliers` without an `accounts` entry, the `AccountingService` virtual ledger has no corresponding account.

**Status:** CONFIRMED (Lines ~564–629)

### 2.4 Pre-Transaction Validation

| Step | Description | Classification |
|------|-------------|----------------|
| Supplier lookup | Resolves supplier via `_get_db_and_company_id()` and `suppliers` table | CONFIRMED |
| Draft check | `is_draft=True` → skips stock, supplier balance, and journal posting entirely | CONFIRMED |
| Item existence | Each line item validated against `items` table | CONFIRMED |
| Company GST settings | Reads `companies` table for intra/inter-state GST determination | CONFIRMED |

### 2.5 Transaction Boundary

**Single SQLite connection commit at approximately Line 900+.**

```
conn = db_manager.get_connection()
# --- writes begin ---
# ... (all inserts/updates) ...
conn.commit()   ← Line ~900+, single atomic boundary
```

**Status:** CONFIRMED ATOMIC — stock receipt and journal posting are in one `conn.commit()`.

### 2.6 Write Steps (In Transaction Order)

#### Step 1 — Voucher Sequence Allocation
- Table: `voucher_sequences`
- Operation: `UPDATE … SET last_number = last_number + 1 WHERE voucher_type='PURCHASE' AND company_id=?`
- **Status:** CONFIRMED ATOMIC

#### Step 2 — Purchase Voucher Insert
- Table: `purchase_vouchers`
- Columns: `id`, `voucher_number`, `voucher_date`, `supplier_id`, `supplier_name`, `subtotal`, `discount_amount`, `taxable_amount`, `cgst_amount`, `sgst_amount`, `igst_amount`, `freight_amount`, `handling_amount`, `total_amount`, `payment_mode`, `payment_status`, `is_draft`, `company_id`, `branch_id`, `created_at`
- **Status:** CONFIRMED

#### Step 3 — Purchase Voucher Items Insert
Per item:
- INSERT `purchase_voucher_items`: `voucher_id`, `item_id`, `item_name`, `hsn_code`, `quantity`, `unit`, `rate`, `discount_pct`, `taxable_amount`, `cgst_rate`, `sgst_rate`, `igst_rate`, `cgst_amount`, `sgst_amount`, `igst_amount`, `total_amount`
- **Status:** CONFIRMED

#### Step 4 — Stock Receipt (Conditional)
Executed only when `not is_draft and item_id and branch_id`:

- UPDATE `stock_balances`: `current_stock = current_stock + quantity WHERE item_id=? AND branch_id=? AND company_id=?`
- INSERT `stock_movements`: `item_id`, `movement_type='PURCHASE'`, `quantity`, `reference_id`, `branch_id`, `company_id`, `created_at`
- If batch tracking enabled: INSERT `stock_batches` with `batch_number`, `expiry_date`, `quantity`
- Mode-aware: Traditional mode uses scaled fixed-point qty (qty × 1000); Fast mode uses float qty

**Status:** CONFIRMED (Line ~715 condition check)

#### Step 5 — Purchase Price History
- INSERT `purchase_price_history`: `item_id`, `supplier_id`, `purchase_rate`, `voucher_date`, `company_id`
- Used to track supplier-wise price trends
- **Status:** CONFIRMED

#### Step 6 — Supplier Balance Update
- `UPDATE suppliers SET current_balance = current_balance + outstanding WHERE id=? AND company_id=?`
- `outstanding` = total amount that is NOT paid in cash/bank at time of purchase (credit portion)
- Executed only when `outstanding > 0`
- **Status:** CONFIRMED (Lines ~806–811)

#### Step 7 — Journal Posting (Inside try/except)

> [!CAUTION]
> Journal posting is wrapped in a `try/except` block at approximately Lines 813–885. A journal posting failure is caught, logged at `logger.debug()` only, and **does not roll back the transaction**. The purchase voucher and stock update will be committed even if the GL journal fails to post.

Journal entries posted:
- DR `Purchase Account` — `taxable_amount`
- DR `Input CGST Account` — `cgst_amount` (if CGST > 0)
- DR `Input SGST Account` — `sgst_amount` (if SGST > 0)
- DR `Input IGST Account` — `igst_amount` (if IGST > 0)
- DR `Freight/Inward Expenses` — `freight_amount` (if applicable)
- DR `Handling/Unloading Expenses` — `handling_amount` (if applicable)
- CR `{supplier_name}` (CREDIT payment) or `Cash/Bank` (CASH/BANK payment) — `total_amount`

**CRITICAL GAP:** CR line uses `supplier_name` as TEXT (not `account_id` FK), mirroring the sales journal gap. The supplier name in `journal_entry_lines` must exactly match how the supplier appears in the virtual CoA for Trial Balance to be correct.

**Status:** CONFIRMED

#### Step 8 — Audit Log
- INSERT `audit_logs`: `action='CREATE_PURCHASE'`, `entity_type='PURCHASE_VOUCHER'`, `entity_id`, `details_json`, `company_id`
- **Status:** CONFIRMED

### 2.7 Draft Mode Behavior

When `is_draft=True`:
- Voucher INSERT proceeds (draft record saved)
- Stock receipt: **SKIPPED**
- Supplier balance update: **SKIPPED**
- Journal posting: **SKIPPED**
- **Status:** CONFIRMED

### 2.8 Fast Billing Purchase Flowchart

```mermaid
flowchart TD
    A["UI: create_purchase_voucher(data)"] --> B["_get_db_and_company_id()\nFast DB first, then Traditional"]
    B --> C{"is_draft?"}
    C -->|Yes| D["INSERT purchase_vouchers\n(draft only, no stock/journal)"]
    C -->|No| E["Supplier Resolution\nauto-register if needed\n(Lines 564-629)"]
    E --> F["GST Calculation\nTaxService"]
    F --> G["BEGIN TRANSACTION\n(single conn.commit)"]
    G --> H["Allocate Voucher Sequence\n(voucher_sequences UPDATE)"]
    H --> I["INSERT purchase_vouchers"]
    I --> J["INSERT purchase_voucher_items\n(per line item)"]
    J --> K["Stock Receipt\nUPDATE stock_balances\nINSERT stock_movements\n(conditional: item_id & branch_id)"]
    K --> L["INSERT purchase_price_history"]
    L --> M["UPDATE suppliers.current_balance\n(only if outstanding > 0)"]
    M --> N["try:\n  INSERT journal_entries\n  INSERT journal_entry_lines\n  (TEXT account names)\nexcept:\n  logger.debug() ONLY\n  NO ROLLBACK"]
    N --> O["INSERT audit_logs"]
    O --> P["COMMIT"]

    style G fill:#d4edda
    style P fill:#d4edda
    style N fill:#f8d7da
    style C fill:#fff3cd
```

---

## 3. TRADITIONAL BILLING — PURCHASE WORKFLOW

### 3.1 Purchase Voucher Table

| Feature | Status |
|---------|--------|
| `purchase_vouchers` table | **NOT PRESENT** in Traditional DB schema |
| `purchase_voucher_items` table | **NOT PRESENT** |
| `PurchaseService.create_purchase_voucher` for Traditional | Routes to Fast DB via `_get_db_and_company_id()` |

**Classification:** NOT PRESENT — Traditional billing has **no native purchase voucher table**. All purchase vouchers, regardless of which billing mode the company uses, are written to the Fast DB `purchase_vouchers` table.

### 3.2 Traditional Supplier Payment

**File:** `services/traditional_payment_service.py`  
**Method:** `create_supplier_payment` — Line 1308  
**Entity model:** Traditional treats supplier as an `Account` record with `account_type='CREDITOR'`

| Feature | Description | Classification |
|---------|-------------|----------------|
| Supplier identity | `supplier_account_id` → references `accounts.id` (Traditional DB) | CONFIRMED |
| Fast `suppliers` table link | **NOT LINKED** — Traditional creditor account ≠ Fast suppliers row | CONFIRMED SPLIT |
| Payment journal | DR `{supplier_account}` CR `{bank_account}` via `TraditionalAccountingService.record_journal` | CONFIRMED DESIGN |
| Bill allocation | `allocate_supplier_payment` (Line 1654) → `PaymentAllocation` model | CONFIRMED |
| `get_supplier_bills_for_payment` | Line 2071 — queries outstanding bills for a supplier account | CONFIRMED |

> [!WARNING]
> **Entity split confirmed:** A `suppliers` row in Fast DB (identified by `supplier_name`, `supplier_id`) and a `Creditor` account in Traditional DB (identified by `account_id` in `accounts` table) represent the **same real-world supplier** but have **no FK relationship**. Cross-DB supplier ledger consolidation is impossible without a unification migration.

### 3.3 Bill-by-Bill Payment Allocation Comparison

| Feature | Fast Billing | Traditional Billing |
|---------|-------------|---------------------|
| Payment allocation table | ABSENT | `PaymentAllocation` model — CONFIRMED |
| Bill-level outstanding tracking | ABSENT (flat `suppliers.current_balance` only) | CONFIRMED via `SaleInvoice.payment_status` + allocation |
| `get_supplier_bills_for_payment` | ABSENT | Line 2071 of `traditional_payment_service.py` |
| Partial payment support | ABSENT | CONFIRMED via allocation model |
| Payment reversal | ABSENT | `reverse_customer_receipt` Line 992 (for receipts) |

**Gap:** Fast billing's `suppliers.current_balance` is a running scalar. There is no way to identify which individual purchase vouchers are outstanding vs. paid, or how much of a specific voucher remains unpaid.

---

## 4. PURCHASE RETURN

### 4.1 Fast Billing Purchase Return

**File:** `services/purchase_service.py`  
**Method:** `create_purchase_return` — Line 1730  

Workflow (inside single transaction):
1. Validate original `purchase_vouchers` record
2. Calculate return quantities (can be partial)
3. `UPDATE stock_balances` — deduct returned quantities from current stock
4. INSERT `stock_movements` with `movement_type='PURCHASE_RETURN'`
5. INSERT `purchase_returns` voucher
6. INSERT reversal `journal_entries` + `journal_entry_lines` (Dr Supplier/Cash, Cr Purchase Account)
7. `UPDATE suppliers.current_balance` — reduce by returned amount
8. Commit

**Live data:** 18 `PURCHASE_RETURN` stock movements confirmed in Fast DB.  
**Status:** CONFIRMED — Full reversal including stock and GL.

### 4.2 Traditional Billing Purchase Return

| Feature | Status |
|---------|--------|
| `purchase_returns` table | NOT PRESENT in Traditional DB |
| `create_purchase_return` in `TraditionalProductService` | NOT PRESENT |
| Stock reversal on return | NOT PRESENT |
| Journal reversal on return | NOT PRESENT |

**Classification:** NOT PRESENT — Traditional billing has no purchase return mechanism.

---

## 5. SUPPLIER LEDGER ARCHITECTURE

### 5.1 Fast Billing Supplier Ledger

| Column/Mechanism | Table | Description |
|-----------------|-------|-------------|
| `current_balance` | `suppliers` | Scalar outstanding balance; updated on purchase (+) and payment (?) |
| Supplier as GL account | `journal_entry_lines.account_name` | TEXT equals supplier name — no FK |
| Running ledger | `AccountingService` virtual CoA | Groups `journal_entry_lines` by `account_name` text |

**Gap:** `suppliers.current_balance` updated on purchase but payment deduction path is UNVERIFIED (requires reading payment processing code for Fast billing).

**Status:** PARTIALLY VERIFIED

### 5.2 Traditional Billing Supplier Ledger

| Column/Mechanism | Table | Description |
|-----------------|-------|-------------|
| Supplier as Account | `accounts` | `account_type='CREDITOR'` rows in Traditional DB |
| GL posting | `journal_entry_lines.account_id` FK | Strong referential integrity |
| Bill allocation | `PaymentAllocation` model | Per-bill outstanding tracking |
| Running balance | `TraditionalAccountingService.get_account_balance()` | Computed from FK-linked journal lines |

**Status:** CONFIRMED — Traditional supplier ledger architecture is robust, but Traditional purchase vouchers do not exist (all go to Fast DB).

---

## 6. GAP ANALYSIS SUMMARY

| Gap ID | Description | Billing Mode | Severity | Classification |
|--------|-------------|-------------|----------|----------------|
| GAP-P-01 | Journal posting wrapped in `try/except` — failure silently swallowed | Fast | CRITICAL | CONFIRMED DEFECT |
| GAP-P-02 | `journal_entry_lines.account_name` TEXT — no FK for supplier name | Fast | MEDIUM | CONFIRMED DEFECT |
| GAP-P-03 | No bill-by-bill payment allocation in Fast DB | Fast | HIGH | CONFIRMED NOT PRESENT |
| GAP-P-04 | `suppliers.current_balance` scalar only — no per-invoice outstanding | Fast | HIGH | CONFIRMED DEFECT |
| GAP-P-05 | `SupplierService` routing (Trad-first) vs `PurchaseService` routing (Fast-first) — inconsistency risk | Both | MEDIUM | CONFIRMED RISK |
| GAP-P-06 | Traditional `purchase_vouchers` table absent — all purchases written to Fast DB | Traditional | HIGH | CONFIRMED NOT PRESENT |
| GAP-P-07 | Traditional `purchase_returns` table absent | Traditional | HIGH | NOT PRESENT |
| GAP-P-08 | Supplier entity split — `suppliers` table (Fast) vs `Creditor` account (Traditional) — no FK link | Both | HIGH | CONFIRMED DEFECT |
| GAP-P-09 | Auto-registration one-directional — `suppliers` row created from `accounts` but not vice versa | Fast | MEDIUM | CONFIRMED |

---

## 7. EVIDENCE CITATIONS

| Fact | File | Location |
|------|------|----------|
| `create_purchase_voucher` entry | `services/purchase_service.py` | Line 497 |
| `_get_db_and_company_id()` Fast-first routing | `services/purchase_service.py` | Method start |
| Supplier auto-registration | `services/purchase_service.py` | Lines 564–629 |
| Stock receipt conditional | `services/purchase_service.py` | Line ~715 |
| Supplier balance update | `services/purchase_service.py` | Lines ~806–811 |
| Journal try/except block | `services/purchase_service.py` | Lines ~813–885 |
| `create_purchase_return` | `services/purchase_service.py` | Line 1730 |
| `create_supplier_payment` | `services/traditional_payment_service.py` | Line 1308 |
| `allocate_supplier_payment` | `services/traditional_payment_service.py` | Line 1654 |
| `get_supplier_bills_for_payment` | `services/traditional_payment_service.py` | Line 2071 |
| `reverse_customer_receipt` | `services/traditional_payment_service.py` | Line 992 |
| SupplierService Traditional-first routing | `services/supplier_service.py` | Method body |
| Traditional DB missing purchase tables | `data/traditional_billing.db` | `.schema` output |
| 18 PURCHASE_RETURN stock movements | `data/anti_matrix_billing.db` | Live count query |
| 147 PURCHASE journal entries | `data/anti_matrix_billing.db` | Live count query |

---

*Report generated: Phase 2F.2A Read-Only Audit. No source files modified.*
