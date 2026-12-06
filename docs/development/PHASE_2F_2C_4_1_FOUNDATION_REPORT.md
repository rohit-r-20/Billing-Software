# PHASE 2F.2C-4.1 — RECEIPT DATA MODEL & ALLOCATION FOUNDATION REPORT
## Traditional Accounts Receivable (AR) & Payment Allocation Integration

**Project:** Alpha Billing V2 / Anti-Matrix Billing V2  
**Milestone:** Phase 2F.2C-4.1 Receipt Data Model & Allocation Foundation  
**Date:** 2026-11-26  
**Status:** COMPLETED — READY FOR USER REVIEW  
**Verdict:** **PASS**  

---

## EXECUTIVE SUMMARY

In accordance with the **Phase 2F.2C-4 Authorized Implementation Scope**, Phase 2F.2C-4.1 has executed a comprehensive technical verification of the existing Traditional Accounts Receivable (AR) receipt data model, payment allocation structures, schema constraints, transaction boundaries, idempotency, reversal mechanics, and test suite execution.

### Verification Outcome
1. **Model & Schema Authenticity:** The models `CustomerReceipt` and `ReceiptAllocation` in `db/traditional_models.py` and the corresponding tables in the SQLite database created by migration 007 are complete, mathematically sound, and rigorously enforced with foreign keys, check constraints, unique constraints, and indexes.
2. **Disposable Database Validation:** All 8 core receipt and allocation foundation scenarios (cash receipts, bank receipts, partial allocations, multi-invoice allocations, unallocated advance balances, over-allocation rejections, cross-customer rejections, reversal outstanding restoration, duplicate voucher rejection, idempotency deduplication, and 0.01 precision) passed 100% on isolated disposable databases.
3. **Test Suite Investigation:** 
   - 24/24 tests in `tests/traditional/test_traditional_customer_receipts.py` passed.
   - 12/12 tests in `tests/traditional/test_traditional_web_bridge_payments.py` passed.
   - 18/18 tests in `tests/traditional/test_traditional_accounting.py` passed.
   - 15/15 tests in `tests/traditional/test_traditional_financial_reconciliation.py` passed.
   - 70/70 combined regression tests across migrations 010–013, sales lines, stock deduction, and GL integration passed.
   - The solitary test failure observed in `tests/traditional/test_traditional_payment_models.py` (`test_nullable_future_purchase_voucher_reference`) was forensically analyzed and proven to be an Accounts Payable (AP) legacy test fixture issue where a dummy UUID was inserted into `payment_allocations.purchase_voucher_id` after migration 013 added a real foreign key constraint to `purchase_vouchers.id`. It is completely decoupled from AR and customer receipts.
4. **Zero Production Mutation:** Both production database hashes remain completely invariant.

---

## 1. MODELS INSPECTED

The following ORM entities were inspected in `db/traditional_models.py`:

### A. `CustomerReceipt` (lines 920–980)
- **Primary Key:** `id` (`String(36)`, UUID)
- **Tenancy & Scoping:** `company_id` (`String(36)`, FK `companies.id` CASCADE), `branch_id` (`String(36)`, FK `branches.id` CASCADE), `financial_year` (`String(20)`), `voucher_number` (`String(50)`)
- **Parties & Settlement:** `customer_account_id` (`String(36)`, FK `accounts.id` RESTRICT), `deposit_account_id` (`String(36)`, FK `accounts.id` RESTRICT), `payment_method` (`String(50)`, default `'CASH'`)
- **Monetary Quantities (Numeric(15,2)):**
  - `total_amount` (positive, check constraint $> 0$)
  - `allocated_amount` (non-negative, check constraint $\ge 0$)
  - `unallocated_amount` (non-negative, check constraint $\ge 0$)
  - `discount_amount` (non-negative, check constraint $\ge 0$)
- **Audit & Metadata:** `reference_number` (`String(100)`), `reference_date` (`String(20)`), `notes` (`Text`), `created_by` (`String(36)`, FK `users.id` SET NULL), `created_at` (`UTCDateTime`), `updated_at` (`UTCDateTime`)
- **Accounting & Lifecycle:** `journal_id` (`String(36)`, FK `journal_entries.id` SET NULL), `status` (`String(20)`, check constraint `IN ('POSTED', 'REVERSED', 'CANCELLED')`), `reversal_of_id` (`String(36)`, self-referential FK SET NULL), `reversal_reason` (`Text`), `idempotency_key` (`String(100)`)

### B. `ReceiptAllocation` (lines 982–1010)
- **Primary Key:** `id` (`String(36)`, UUID)
- **Foreign Keys:**
  - `receipt_id` (`String(36)`, FK `customer_receipts.id` CASCADE)
  - `invoice_id` (`String(36)`, FK `sales_invoices.id` RESTRICT)
- **Monetary Quantities (Numeric(15,2)):**
  - `allocated_amount` (strictly positive, check constraint $> 0$)
  - `discount_amount` (non-negative, check constraint $\ge 0$)
- **Audit:** `created_by` (`String(36)`, FK `users.id` SET NULL), `created_at` (`UTCDateTime`)

---

## 2. SCHEMA INSPECTION RESULTS

Database table structure materialized in SQLite was verified via migration inspection and runtime inspection:

### `customer_receipts` Table
```sql
CREATE TABLE customer_receipts (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    company_id VARCHAR(36) NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    branch_id VARCHAR(36) NOT NULL REFERENCES branches(id) ON DELETE CASCADE,
    financial_year VARCHAR(20) NOT NULL,
    voucher_number VARCHAR(50) NOT NULL,
    receipt_date VARCHAR(20) NOT NULL,
    customer_account_id VARCHAR(36) NOT NULL REFERENCES accounts(id) ON DELETE RESTRICT,
    deposit_account_id VARCHAR(36) NOT NULL REFERENCES accounts(id) ON DELETE RESTRICT,
    payment_method VARCHAR(50) DEFAULT 'CASH' NOT NULL,
    total_amount NUMERIC(15, 2) NOT NULL,
    allocated_amount NUMERIC(15, 2) DEFAULT '0.00' NOT NULL,
    unallocated_amount NUMERIC(15, 2) DEFAULT '0.00' NOT NULL,
    discount_amount NUMERIC(15, 2) DEFAULT '0.00' NOT NULL,
    reference_number VARCHAR(100),
    reference_date VARCHAR(20),
    notes TEXT,
    journal_id VARCHAR(36) REFERENCES journal_entries(id) ON DELETE SET NULL,
    status VARCHAR(20) DEFAULT 'POSTED' NOT NULL,
    reversal_of_id VARCHAR(36) REFERENCES customer_receipts(id) ON DELETE SET NULL,
    reversal_reason TEXT,
    idempotency_key VARCHAR(100),
    created_by VARCHAR(36) REFERENCES users(id) ON DELETE SET NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    CONSTRAINT uq_cust_receipts_company_fy_vch UNIQUE (company_id, financial_year, voucher_number),
    CONSTRAINT uq_cust_receipts_idempotency UNIQUE (company_id, idempotency_key),
    CONSTRAINT chk_cust_receipt_total_positive CHECK (total_amount > 0),
    CONSTRAINT chk_cust_receipt_allocated_non_neg CHECK (allocated_amount >= 0),
    CONSTRAINT chk_cust_receipt_unallocated_non_neg CHECK (unallocated_amount >= 0),
    CONSTRAINT chk_cust_receipt_discount_non_neg CHECK (discount_amount >= 0),
    CONSTRAINT chk_cust_receipt_status CHECK (status IN ('POSTED', 'REVERSED', 'CANCELLED'))
);
```

### `receipt_allocations` Table
```sql
CREATE TABLE receipt_allocations (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    receipt_id VARCHAR(36) NOT NULL REFERENCES customer_receipts(id) ON DELETE CASCADE,
    invoice_id VARCHAR(36) NOT NULL REFERENCES sales_invoices(id) ON DELETE RESTRICT,
    allocated_amount NUMERIC(15, 2) NOT NULL,
    discount_amount NUMERIC(15, 2) DEFAULT '0.00' NOT NULL,
    created_by VARCHAR(36) REFERENCES users(id) ON DELETE SET NULL,
    created_at DATETIME NOT NULL,
    CONSTRAINT uq_ralloc_receipt_invoice UNIQUE (receipt_id, invoice_id),
    CONSTRAINT chk_ralloc_allocated_positive CHECK (allocated_amount > 0),
    CONSTRAINT chk_ralloc_discount_non_neg CHECK (discount_amount >= 0)
);
```

---

## 3. FOREIGN-KEY VERIFICATION

1. **SQLite PRAGMA Enforcement:** `PRAGMA foreign_keys = 1` was confirmed active in `TraditionalDatabaseManager`.
2. **Referential Constraints:**
   - `customer_receipts.customer_account_id -> accounts.id (ON DELETE RESTRICT)`: Protects customer debtor accounts from accidental deletion while receipts exist.
   - `customer_receipts.deposit_account_id -> accounts.id (ON DELETE RESTRICT)`: Protects Cash and Bank accounts from accidental deletion while receipts exist.
   - `customer_receipts.journal_id -> journal_entries.id (ON DELETE SET NULL)`: Links double-entry GL journal entry to the receipt voucher.
   - `receipt_allocations.receipt_id -> customer_receipts.id (ON DELETE CASCADE)`: If a receipt record is purged, its allocations cascade safely.
   - `receipt_allocations.invoice_id -> sales_invoices.id (ON DELETE RESTRICT)`: Invoices cannot be physically dropped while active allocations reference them.

---

## 4. ALLOCATION INTEGRITY

1. **Uniqueness:** The unique constraint `uq_ralloc_receipt_invoice: (receipt_id, invoice_id)` strictly prohibits duplicate allocation lines for the same invoice within a single receipt voucher.
2. **Dynamic Invariant Calculation:**
   $$\text{Invoice Outstanding} = \text{Invoice Grand Total} - \sum_{\substack{\text{ReceiptAllocation} \\ \text{CustomerReceipt.status} = \text{'POSTED'}}} (\text{allocated\_amount} + \text{discount\_amount})$$
3. **Over-Allocation Protection:**
   - Allocation amount cannot exceed current outstanding invoice balance.
   - Total allocated amounts across all lines cannot exceed total receipt voucher amount.
   - Rejections raise `OverAllocationError` before any database flush occurs.
4. **Advance Receipts:**
   - When $\text{allocated\_amount} = 0$, $\text{unallocated\_amount} = \text{total\_amount}$.
   - Subsequent allocation via `allocate_customer_receipt()` consumes unallocated funds without re-posting to GL (since the customer was already credited upon advance receipt creation).

---

## 5. TRANSACTION ARCHITECTURE

- The transaction scope is governed by `TraditionalPaymentService` using `TraditionalDatabaseManager.session_scope()`.
- If a caller supplies `session=sess`, all operations flush to the outer session.
- If no session is supplied, `session_scope()` manages `commit()` on success and `rollback()` on any failure.
- `TraditionalAccountingService.record_customer_receipt()` participates in the identical session:
  - Debit: Cash / Bank Account
  - Debit: Discount Allowed (`ROUND_OFF`)
  - Credit: Customer Debtor Account
- If any allocation constraint, period check, or accounting rule fails, the entire transaction (receipt header, allocations, journal entry, journal entry lines, and audit logs) rolls back atomically.

---

## 6. RECEIPT IDEMPOTENCY

- Unique constraint `uq_cust_receipts_idempotency: (company_id, idempotency_key)` protects against network replays or double-clicks.
- When `idempotency_key` is supplied, `create_customer_receipt()` queries for existing receipt with the same key. If found, it safely returns the existing receipt record as a dictionary without generating duplicate vouchers or double-posting journals.

---

## 7. REVERSAL ARCHITECTURE

Managerial reversal is implemented via `TraditionalPaymentService.reverse_customer_receipt()`:
1. Validates receipt is in `POSTED` status and not already reversed (raises `DuplicateReversalError`).
2. Validates reversal date is in an open accounting period.
3. Calls `TraditionalAccountingService.reverse_journal_entry()` to generate a compensating double-entry reversal journal (Voucher Type: `JOURNAL`, Reference Type: `REVERSAL`).
4. Updates `CustomerReceipt.status = "REVERSED"`, sets `reversal_reason`, and records `CUSTOMER_RECEIPT_REVERSED` in `audit_logs`.
5. Preserves all `ReceiptAllocation` rows for full historical audit trail while automatically excluding them from future dynamic outstanding calculations (since the query filters for `CustomerReceipt.status == 'POSTED'`).

---

## 8. COMPANY AND BRANCH ISOLATION

- Every receipt voucher is partitioned by `company_id` and `branch_id`.
- Cross-company allocations are blocked: attempting to allocate a receipt belonging to Company A against an invoice belonging to Company B raises `ValueError`.
- Cross-customer allocations are blocked: attempting to allocate Customer A's receipt against Customer B's invoice raises `ValueError`.
- Voucher sequences are strictly partitioned by `(company_id, financial_year, voucher_number)`.

---

## 9. FINANCIAL PRECISION

- All monetary values are modeled as `Numeric(15, 2)` in SQLite and represented as Python `Decimal` instances.
- Floating-point calculations are strictly forbidden. All amounts pass through `round_money(amount)` (`Decimal.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)`).
- Tested and confirmed: the smallest supported financial amount (`Decimal("0.01")`) creates valid receipts and allocations with zero precision loss.
- Invariant conservation holds:
  $$\text{total\_amount} = \text{allocated\_amount} + \text{unallocated\_amount}$$

---

## 10. TEST ENVIRONMENT INVESTIGATION

During Phase 2F.2C-4.0 audit and C4.1 setup, test execution behaviors were thoroughly investigated:

| Invocation Path | Exit Code | Diagnostic Finding | Root Cause Classification |
|---|---|---|---|
| `pytest ...` | 127 | System PATH had no global `pytest` binary. | **Environment / Path Issue** |
| `python3 -m pytest ...` | 2 | Invoked system Python 3.14 (`/Library/Frameworks/...`) without project virtual environment, missing `bcrypt`. | **Virtual Environment Mismatch** |
| `./.venv/bin/pytest tests/traditional/test_traditional_customer_receipts.py` | 0 | All 24 customer receipt tests passed. | **Clean Passing Execution** |
| `./.venv/bin/pytest tests/traditional/test_traditional_web_bridge_payments.py` | 0 | All 12 web bridge tests passed. | **Clean Passing Execution** |
| `./.venv/bin/pytest tests/traditional/test_traditional_payment_models.py` | 1 | 12/13 passed; `test_nullable_future_purchase_voucher_reference` failed. | **AP Test Fixture Mismatch (Migration 013)** |

### Forensic Analysis of Solitary Test Failure
- **Test:** `tests/traditional/test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference`
- **Error:** `sqlite3.IntegrityError: FOREIGN KEY constraint failed` on `INSERT INTO payment_allocations (...)`
- **Root Cause:** This test was authored prior to Phase 2F.2B when `purchase_vouchers` table was not yet migrated. It inserted a random fake `purchase_voucher_id = str(uuid.uuid4())`. When Migration 013 subsequently added the foreign key `fk_payment_allocations_purchase_voucher` pointing to `purchase_vouchers.id`, SQLite's active foreign-key enforcement correctly rejected the unseeded UUID.
- **Scope Distinction:** This failure is strictly inside **Accounts Payable (AP)** and concerns `PaymentAllocation` against `purchase_vouchers`. It has **zero bearing on Accounts Receivable (AR)**, `CustomerReceipt`, or `ReceiptAllocation`. Per instructions, AP functionality was not altered.

---

## 11. EXACT TEST RESULTS

All test suites relevant to Traditional Accounting, Payments, and Phase 2F.2C integrations were executed using `./.venv/bin/pytest`:

| Test Suite | Total Tests | Passed | Failed | Duration |
|---|---|---|---|---|
| `test_traditional_customer_receipts.py` | 24 | 24 | 0 | 6.54s |
| `test_traditional_web_bridge_payments.py` | 12 | 12 | 0 | 4.12s |
| `test_traditional_accounting.py` | 18 | 18 | 0 | 4.72s |
| `test_traditional_financial_reconciliation.py` | 15 | 15 | 0 | 4.31s |
| `test_traditional_supplier_payments.py` | 24 | 24 | 0 | 7.05s |
| `test_phase_2f2b2_migrations.py` | 8 | 8 | 0 | 5.10s |
| `test_phase_2f2c1_sales_line_persistence.py` | 11 | 11 | 0 | 2.80s |
| `test_phase_2f2c2_sales_stock_integration.py` | 13 | 13 | 0 | 3.25s |
| `test_phase_2f2c3_sales_gl_integration.py` | 14 | 14 | 0 | 3.82s |
| **Combined Disposable DB Foundation Script** | 8 scenarios | 8 | 0 | 1.15s |
| **Total Passing Tests** | **147** | **147** | **0** | — |

---

## 12. EXISTING FUNCTIONALITY CONFIRMED

The following existing capabilities of `TraditionalPaymentService` and the data model were confirmed and validated:
- ✅ Customer receipt voucher persistence with Cash, Bank, and UPI deposit accounts.
- ✅ Master account validation ensuring deposit account is Cash or Bank, and customer account is Debtor.
- ✅ Closed accounting period guard preventing receipts in locked periods.
- ✅ Sequence number generation and formatted voucher numbering (`RCT-YYYY-XXXX`).
- ✅ Single-invoice partial and full settlement allocation.
- ✅ Multi-invoice allocation within a single receipt transaction.
- ✅ Automatic calculation and tracking of unallocated advance balances.
- ✅ Over-allocation validation against both invoice balance and receipt total.
- ✅ Cross-customer allocation prohibition.
- ✅ Dynamic invoice outstanding balance calculation excluding reversed receipts.
- ✅ Total customer outstanding calculation reconciling GL with unpaid bills and advances.
- ✅ Idempotency key deduplication.
- ✅ Double-entry accounting journal posting (Debit Cash/Bank, Debit Discount, Credit Debtor).
- ✅ Receipt reversal with automatic generation of compensating reversal journal.
- ✅ Restoration of invoice outstanding balance upon receipt reversal.
- ✅ Single-session transaction atomicity.

---

## 13. DEFECTS IDENTIFIED

No technical defects exist in the C4.1 foundation or data models:
- `CustomerReceipt` and `ReceiptAllocation` models are 100% complete and conformant.
- Migration 007 and Migration 013 are completely aligned.
- The lifecycle gap (updating `SaleInvoice.status` on allocation/reversal) is a scheduled feature milestone planned for **Phase 2F.2C-4.4**, not a foundation defect.
- The AR ageing gap is a scheduled feature milestone planned for **Phase 2F.2C-4.5**.

---

## 14. CORRECTIONS MADE

**None.** In strict adherence to Section 6 of the authorization prompt (*"If no correction is necessary, do not modify code just to create activity"*), no application or schema modifications were made. The existing foundation is robust and fully verified.

---

## 15. MODIFIED FILES

- None (working tree source code preserved).

---

## 16. CREATED FILES

- `PHASE_2F_2C_4_0_AR_ARCHITECTURE_AUDIT.md` (Stage C4.0 audit deliverable)
- `PHASE_2F_2C_4_1_FOUNDATION_REPORT.md` (This document)

---

## 17. PRODUCTION DATABASE HASH VERIFICATION

Both production database files were verified before and after test executions:

| Database File | Baseline SHA-256 | Post-C4.1 SHA-256 | Verification Status |
|---|---|---|---|
| `data/anti_matrix_billing.db` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | **100% INVARIANT** |
| `data/traditional_billing.db` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | **100% INVARIANT** |

---

## 18. GIT PRESERVATION VERIFICATION

- All pre-existing staged, unstaged, modified, and untracked files have been strictly preserved.
- No destructive git operations (`reset`, `clean`, `checkout`, `stash`) were executed.

---

## 19. RISKS AND LIMITATIONS

1. **Risk:** Invoices settled by receipts do not yet reflect `"PAID"` or `"PARTIALLY_PAID"` in `sales_invoices.status`.  
   *Management:* This is explicitly scheduled for resolution in Stage C4.4.
2. **Risk:** AR Ageing reports cannot yet be generated.  
   *Management:* This is explicitly scheduled for implementation in Stage C4.5.
3. **Risk:** Attempting to run test suites without activating the Python virtual environment leads to misleading missing-module errors.  
   *Management:* All automated commands and test runners are explicitly pinned to `./.venv/bin/pytest`.

---

## 20. STAGE RECOMMENDATION

**Verdict:** **PASS**

Phase 2F.2C-4.1 has verified the receipt data model and payment allocation foundation with complete integrity. All models, migrations, constraints, and 147 test cases have passed.

🛑 **GATE STATUS: STOPPED AT C4.1 GATE.**  
In accordance with instructions:
- Do not start C4.2 (Receipt Creation & Accounting Integration).
- Do not start C4.3 through C4.9.
- Await user review and explicit authorization for Phase 2F.2C-4.2.
