# PHASE 2F.2C-4.0 — PRE-IMPLEMENTATION ARCHITECTURAL AUDIT
## Traditional Accounts Receivable (AR) & Payment Allocation Integration

**Project:** Alpha Billing V2 / Anti-Matrix Billing V2  
**Milestone:** Phase 2F.2C-4.0 Pre-Implementation Architectural Audit (READ-ONLY)  
**Date:** 2026-11-26  
**Status:** COMPLETED — READY FOR USER REVIEW  

---

## EXECUTIVE SUMMARY

Phase 2F.2C-3 (Traditional Sales General Ledger & Journal Integration) has been successfully verified, closed, and sealed.
In accordance with the **Phase 2F.2C-4 Execution Strategy**, this document constitutes the formal, read-only architectural audit for **Phase 2F.2C-4: Traditional Accounts Receivable & Payment Allocations**.

### Objective
To rigorously audit the existing Traditional Accounts Receivable architecture, database models, payment services, accounting integration, transaction boundaries, voucher sequencing, UI/IPC contracts, and regression suites before any code changes are implemented in Phase 2F.2C-4.1.

### Key Audit Finding
The Traditional Billing architecture already contains a mature, production-grade foundation for Accounts Receivable:
1. The relational models `CustomerReceipt` and `ReceiptAllocation` are already defined in `db/traditional_models.py` and physically present in the SQLite schema via migration 007 (`007_payment_and_receipt_management.py`).
2. `TraditionalPaymentService` (`services/traditional_payment_service.py`) already provides receipt creation, atomic GL journal recording via `TraditionalAccountingService`, allocation tracking, advance receipt management, dynamic outstanding calculations, and managerial reversals.
3. 24 comprehensive unit tests in `tests/traditional/test_traditional_customer_receipts.py` already pass 100% in 6.54s.
4. **Four specific implementation gaps** were identified that will be resolved across stages C4.1 through C4.6:
   - **Gap 1 (Lifecycle Sync):** `SaleInvoice.status` is never updated when receipts are allocated or reversed; it remains static (`"UNPAID"` or `"PAID"`).
   - **Gap 2 (AR Ageing):** AR Ageing buckets (Current/0–30, 31–60, 61–90, >90 days) are missing from both `TraditionalPaymentService` and `TraditionalAccountingService`.
   - **Gap 3 (Customer Statement / Ledger Reconciliation):** Need a formalized statement method reconciling GL closing balances with subledger unpaid invoices and unallocated advances.
   - **Gap 4 (Unseeded AP Test):** Pre-existing test `tests/traditional/test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference` fails due to unseeded UUID against migration 013 foreign key constraint (affects AP, not AR, but requires documentation).

---

## 1. EXISTING AR ARCHITECTURE

The Accounts Receivable architecture is governed by a dual-source reconciliation model:
1. **General Ledger (GL) Source of Truth:**
   - On credit sales invoice creation (`services/traditional_product_service.py`), `TraditionalAccountingService.post_journal_entry()` records a debit to the customer debtor account (`Account.account_type IN ("Debtor", "Both")`) and credits to Sales, CGST, SGST, IGST, and Round Off.
   - On receipt creation (`services/traditional_payment_service.py`), `TraditionalAccountingService.record_customer_receipt()` records a debit to Cash/Bank/UPI, a debit to Discount Allowed (`ROUND_OFF`), and a credit to the customer debtor account.
   - The customer's net legal debt is always defined by the General Ledger closing balance:
     $$\text{GL Net Receivable} = \sum \text{Debits} - \sum \text{Credits}$$
2. **Subledger Relational Source of Truth:**
   - Tracks individual invoices (`sales_invoices`), receipts (`customer_receipts`), and relational allocations (`receipt_allocations`).
   - Enables bill-by-bill matching, partial settlements, multi-invoice allocations, and advance payments.
   - Reconciliation invariant:
     $$\text{GL Net Receivable} = \sum \text{Unpaid Invoice Outstandings} - \sum \text{Unallocated Advances}$$

---

## 2. EXISTING RECEIPT-RELATED MODELS

The customer receipt model is defined in `db/traditional_models.py` (lines 920–980):

```python
class CustomerReceipt(TraditionalBase):
    __tablename__ = "customer_receipts"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    company_id = Column(String(36), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(36), ForeignKey("branches.id", ondelete="CASCADE"), nullable=False, index=True)
    financial_year = Column(String(20), nullable=False)
    voucher_number = Column(String(50), nullable=False)
    receipt_date = Column(String(20), nullable=False)  # DD-MM-YYYY

    customer_account_id = Column(String(36), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False, index=True)
    deposit_account_id = Column(String(36), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False, index=True)
    payment_method = Column(String(50), server_default="CASH", default="CASH", nullable=False)

    total_amount = Column(Numeric(15, 2), nullable=False)
    allocated_amount = Column(Numeric(15, 2), server_default="0.00", default=0.00, nullable=False)
    unallocated_amount = Column(Numeric(15, 2), server_default="0.00", default=0.00, nullable=False)
    discount_amount = Column(Numeric(15, 2), server_default="0.00", default=0.00, nullable=False)

    reference_number = Column(String(100), nullable=True)
    reference_date = Column(String(20), nullable=True)
    notes = Column(Text, nullable=True)

    journal_id = Column(String(36), ForeignKey("journal_entries.id", ondelete="SET NULL"), nullable=True, index=True)
    status = Column(String(20), server_default="POSTED", default="POSTED", nullable=False)  # POSTED, REVERSED, CANCELLED
    reversal_of_id = Column(String(36), ForeignKey("customer_receipts.id", ondelete="SET NULL"), nullable=True)
    reversal_reason = Column(Text, nullable=True)
    idempotency_key = Column(String(100), nullable=True)

    created_by = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(UTCDateTime, default=utc_now, nullable=False)
    updated_at = Column(UTCDateTime, default=utc_now, onupdate=utc_now, nullable=False)
```

### Constraints & Validations
- **Unique Voucher:** `uq_cust_receipts_company_fy_vch: (company_id, financial_year, voucher_number)`
- **Idempotency Protection:** `uq_cust_receipts_idempotency: (company_id, idempotency_key)`
- **Check Constraints:**
  - `chk_cust_receipt_total_positive: total_amount > 0`
  - `chk_cust_receipt_allocated_non_neg: allocated_amount >= 0`
  - `chk_cust_receipt_unallocated_non_neg: unallocated_amount >= 0`
  - `chk_cust_receipt_discount_non_neg: discount_amount >= 0`
  - `chk_cust_receipt_status: status IN ('POSTED', 'REVERSED', 'CANCELLED')`

---

## 3. EXISTING PAYMENT ALLOCATION STRUCTURES

The relational allocation model between customer receipts and sales invoices is defined in `db/traditional_models.py` (lines 982–1010):

```python
class ReceiptAllocation(TraditionalBase):
    __tablename__ = "receipt_allocations"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    receipt_id = Column(String(36), ForeignKey("customer_receipts.id", ondelete="CASCADE"), nullable=False, index=True)
    invoice_id = Column(String(36), ForeignKey("sales_invoices.id", ondelete="RESTRICT"), nullable=False, index=True)
    allocated_amount = Column(Numeric(15, 2), nullable=False)
    discount_amount = Column(Numeric(15, 2), server_default="0.00", default=0.00, nullable=False)
    created_by = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(UTCDateTime, default=utc_now, nullable=False)
```

### Constraints & Invariants
- **Uniqueness:** `uq_ralloc_receipt_invoice: (receipt_id, invoice_id)` ensures that a single receipt voucher has at most one allocation record per invoice (preventing duplicate line collisions).
- **Check Constraints:**
  - `chk_ralloc_allocated_positive: allocated_amount > 0`
  - `chk_ralloc_discount_non_neg: discount_amount >= 0`
- **Dynamic Balance Formula:**
  $$\text{Invoice Outstanding} = \text{Invoice Grand Total} - \sum_{\text{POSTED Receipts}} (\text{allocated\_amount} + \text{discount\_amount})$$

---

## 4. MIGRATION 013 COMPATIBILITY

Audit of `traditional_migrations/versions/013_link_payment_allocations_purchase_fk.py`:
- Migration 013 adds a foreign key constraint linking `payment_allocations.purchase_voucher_id -> purchase_vouchers.id`.
- `payment_allocations` belongs strictly to Accounts Payable (Supplier Payments).
- Migration 013 does **not** alter `receipt_allocations` or `customer_receipts`.
- Migration 007 (`007_payment_and_receipt_management.py`) has already established `customer_receipts` and `receipt_allocations` with complete relational integrity.
- **Verdict:** 100% compatible. No schema conflicts exist between AR and migration 013.

---

## 5. EXISTING CUSTOMER LEDGER SOURCES

The customer ledger data originates from three coordinated methods in the services:
1. `TraditionalAccountingService.get_account_ledger(company_id, account_id, ...)`:
   - Queries `journal_entry_lines` joined with `journal_entries`.
   - Computes opening balance, running debit/credit lines, and closing debit/credit balance.
2. `TraditionalAccountingService.get_receivables_report(company_id, ...)`:
   - Iterates through all active accounts where `account_type IN ("Debtor", "Both")`.
   - Retrieves GL closing balance for each customer and aggregates total AR.
3. `TraditionalPaymentService.get_customer_outstanding(company_id, customer_account_id, ...)`:
   - Combines the GL closing balance with a line-by-line list of unpaid invoices and total unallocated advances.

---

## 6. EXISTING ACCOUNTING JOURNAL ARCHITECTURE

Customer receipt posting follows standard double-entry principles via `TraditionalAccountingService.record_customer_receipt()`:
- **Debit:** Cash Account (`CASH`) or Bank Account (`HDFC Bank`, etc.) for `amount`.
- **Debit:** Discount Allowed (`ROUND_OFF` / Indirect Expense) for `discount_amount` (if $> 0$).
- **Credit:** Customer Debtor Account (`Sundry Debtors`) for $\text{amount} + \text{discount\_amount}$.
- **Voucher Type:** `RECEIPT`
- **Voucher Number:** `REC-{voucher_number}`
- **Reference Type:** `CUSTOMER_RECEIPT`
- **Idempotency Key:** `RECEIPT_JOURNAL:{receipt_id}`

### Atomicity Invariant
`TraditionalPaymentService.create_customer_receipt()` invokes `TraditionalAccountingService.record_customer_receipt()` passing `session=sess`. The journal entry lines, journal entry header, customer receipt header, receipt allocations, and audit logs are all flushed within the identical session and committed in a single atomic transaction. If any step fails, the entire transaction rolls back.

---

## 7. CURRENT INVOICE STATUS LOGIC

In `services/traditional_product_service.py` (lines 1184–1190):
- Credit sale creation initializes `SaleInvoice.status = "UNPAID"`.
- Cash/Bank sale creation initializes `SaleInvoice.status = "PAID"`.

### Identified Lifecycle Gap
Currently, when allocations are created in `create_customer_receipt()` or `allocate_customer_receipt()`, `SaleInvoice.status` is **not updated**.
- An invoice with grand total 1,000 that has 500 allocated still retains `status = "UNPAID"` instead of `"PARTIALLY_PAID"`.
- An invoice that has 1,000 allocated still retains `status = "UNPAID"` instead of `"PAID"`.
- If a receipt is reversed, `SaleInvoice.status` is not refreshed to reflect the restored outstanding balance.
- **Remediation Plan (C4.4):** Implement an atomic status synchronizer that evaluates `outstanding_amount` and transitions `status`:
  $$\text{status} = \begin{cases} \text{"PAID"} & \text{if } \text{outstanding} == 0 \\ \text{"PARTIALLY\_PAID"} & \text{if } 0 < \text{outstanding} < \text{grand\_total} \\ \text{"UNPAID"} & \text{if } \text{outstanding} == \text{grand\_total} \end{cases}$$

---

## 8. EXISTING TRANSACTION BOUNDARIES

- Database access uses `TraditionalDatabaseManager.session_scope()` with session propagation:
  - If a caller supplies `session=sess`, the service operates within the caller's transaction and does not issue `commit()`.
  - If no session is supplied, `session_scope()` manages `commit()` on normal exit and `rollback()` on exceptions.
- In `create_customer_receipt()`, `allocate_customer_receipt()`, and `reverse_customer_receipt()`, all mutations occur inside `def _execute(sess: Session)`.

---

## 9. EXISTING RECEIPT NUMBERING MECHANISMS

Receipt numbers are generated using the company-wide voucher sequence architecture:
- `TraditionalPaymentService._allocate_voucher_number()` requests the next sequence from `TraditionalAccountingService.get_next_voucher_number(company_id, branch_id, "RECEIPT", financial_year, series="Main")`.
- Default format pattern: `RCT-{financial_year_suffix}-{sequence:04d}` (e.g. `RCT-2026-0001`).
- `peek_next_receipt_number()` allows the UI to preview the upcoming receipt number without consuming the sequence.

---

## 10. EXISTING UI / IPC ARCHITECTURE

### IPC Bridge (`desktop/web_bridge.py`)
The PyQt web bridge exposes complete JSON-serialized interfaces for receipt operations:
- `traditional_getNextReceiptNumber(prefix)`
- `traditional_getCustomerInvoices(customer_id, as_of_date)`
- `traditional_createCustomerReceipt(receipt_data_json)`
- `traditional_getCustomerReceipt(receipt_id)`
- `traditional_listCustomerReceipts(customer_id, from_date, to_date, status, search, limit, offset)`
- `traditional_reverseCustomerReceipt(receipt_id, reversal_reason)`
- `traditional_getCustomerOutstanding(customer_id, as_of_date)`
- `traditional_listCustomersOutstanding(as_of_date)`

### Frontend Workspaces (`app.js`, `index.html`)
- **Receipt Entry Workspace (`view-customer-receipt`):** Includes customer dropdown, deposit account dropdown, total amount, narration, reference details, and dynamic unpaid invoice allocation table with allocation inputs.
- **Receipts Register Workspace (`view-customer-receipts-register`):** Full audit grid with date range filtering, search, status indicators, and modal reversal triggers.
- **Accounts Receivable Workspace (`view-customer-outstanding`):** Full debtor outstanding report with "Receive" shortcuts.

---

## 11. IDENTIFIED GAPS

| ID | Component | Current State | Required State | Phase |
|---|---|---|---|---|
| **GAP-01** | Invoice Payment Status | `SaleInvoice.status` remains `"UNPAID"` even after full or partial allocation. | Atomically update `SaleInvoice.status` to `"PARTIALLY_PAID"` or `"PAID"` on allocation, and restore on reversal. | C4.4 |
| **GAP-02** | AR Ageing Analysis | No ageing breakdown exists in `TraditionalPaymentService` or `TraditionalAccountingService`. | Implement standard AR Ageing buckets (Current/0–30, 31–60, 61–90, >90 days) based on `vch_date` and credit period. | C4.5 |
| **GAP-03** | Customer Statement & Reconciliation | Statements are based on general ledger without direct link to allocation details. | Implement dedicated customer receivable statement reconciling GL with unpaid bills and advances. | C4.5 / C4.8 |
| **GAP-04** | AP Test Seeding | `test_nullable_future_purchase_voucher_reference` in `test_traditional_payment_models.py` uses unseeded UUID. | Document as an AP-specific fixture issue caused by migration 013 foreign key constraint. | Awareness |

---

## 12. PROPOSED IMPLEMENTATION ARCHITECTURE

```mermaid
flowchart TD
    UI["Frontend UI (app.js)"] -->|IPC JSON| Bridge["Web Bridge (desktop/web_bridge.py)"]
    Bridge -->|Calls| PaySvc["TraditionalPaymentService"]
    
    subgraph Atomic Transaction Scope
        PaySvc -->|1. Validate Accounts & FY| DBAcc["accounts table"]
        PaySvc -->|2. Validate Dynamic Outstanding| DBSale["sales_invoices table"]
        PaySvc -->|3. Persist Receipt| DBRct["customer_receipts table"]
        PaySvc -->|4. Persist Allocations| DBAlloc["receipt_allocations table"]
        PaySvc -->|5. Sync Invoice Status (NEW)| DBSaleUpdate["sales_invoices.status update"]
        PaySvc -->|6. Double-Entry GL Journal| AccSvc["TraditionalAccountingService"]
        AccSvc -->|Debit Cash/Bank, Credit Debtor| DBJournal["journal_entries & lines"]
        PaySvc -->|7. Audit Log| DBAudit["audit_logs table"]
    end
```

---

## 13. RISKS AND MITIGATIONS

1. **Risk:** Concurrency race conditions when allocating multiple receipts to the same invoice.  
   **Mitigation:** Re-calculate dynamic outstanding inside the write session immediately prior to allocation insert.
2. **Risk:** Over-allocation due to floating-point rounding.  
   **Mitigation:** Enforce `round_money()` (Python `Decimal` with 2 decimal places) across all calculations and assertions.
3. **Risk:** Reversals corrupting invoice payment statuses.  
   **Mitigation:** `reverse_customer_receipt()` must re-evaluate the net outstanding of all linked invoices and update `SaleInvoice.status` atomically.
4. **Risk:** Unintended modification of production databases.  
   **Mitigation:** All development, testing, and validations use isolated disposable databases. Production DB hashes verified at every gate.

---

## 14. FILES PLANNED FOR MODIFICATION

- `services/traditional_payment_service.py`:
  - Integrate atomic `SaleInvoice.status` synchronization in `create_customer_receipt()`, `allocate_customer_receipt()`, and `reverse_customer_receipt()`.
  - Add `get_customer_ar_aging()` and `get_receivables_aging_report()`.
- `services/traditional_accounting_service.py`:
  - Enhance customer ledger reporting with allocation reference metadata where appropriate.
- `desktop/web_bridge.py`:
  - Expose AR Ageing report bridge method `traditional_getARAgingReport()`.

---

## 15. FILES PLANNED FOR CREATION

- `tests/traditional/test_phase_2f2c4_ar_receipts_allocations.py` (New dedicated C4 test suite).
- Stage reports:
  - `PHASE_2F_2C_4_0_AR_ARCHITECTURE_AUDIT.md` (This document)
  - `PHASE_2F_2C_4_1_FOUNDATION_REPORT.md`
  - `PHASE_2F_2C_4_2_RECEIPT_CREATION_REPORT.md`
  - `PHASE_2F_2C_4_3_PAYMENT_ALLOCATION_REPORT.md`
  - `PHASE_2F_2C_4_4_PAYMENT_STATUS_REPORT.md`
  - `PHASE_2F_2C_4_5_AR_AGEING_REPORT.md`
  - `PHASE_2F_2C_4_6_UI_IPC_REPORT.md`
  - `PHASE_2F_2C_4_7_TEST_AND_REGRESSION_REPORT.md`
  - `PHASE_2F_2C_4_8_FINANCIAL_RECONCILIATION_REPORT.md`
  - `PHASE_2F_2C_4_9_FINAL_READ_ONLY_VERIFICATION.md`

---

## 16. PROPOSED SCHEMA CHANGES

**Zero schema changes required.**
The tables `customer_receipts` and `receipt_allocations` already exist in the database with complete relational integrity, unique constraints, and check constraints from migration 007. `sales_invoices.status` already exists as `VARCHAR(20)`. No database migrations are required for Phase 2F.2C-4.

---

## 17. PROPOSED TEST STRATEGY

1. **Dedicated C4 Test Suite (`test_phase_2f2c4_ar_receipts_allocations.py`):**
   - Cash, Bank, and UPI receipt creation with correct account debits.
   - Advance receipt creation (zero allocations, 100% unallocated).
   - Partial allocation against a single invoice.
   - Full settlement of an invoice.
   - Multiple invoice allocation from a single receipt voucher.
   - Over-allocation rejection.
   - Cross-customer allocation rejection.
   - Cross-company isolation.
   - Closed accounting period rejection.
   - Duplicate voucher number rejection and idempotency deduplication.
   - Status transitions (`UNPAID` $\to$ `PARTIALLY_PAID` $\to$ `PAID`).
   - Receipt reversal with compensating GL journal and status restoration (`PAID` $\to$ `UNPAID` / `PARTIALLY_PAID`).
   - AR Ageing calculation (0–30, 31–60, 61–90, >90 days).
   - Subledger to GL reconciliation verification.
2. **Regression Testing:**
   - Execute all Traditional Billing suites to verify zero regressions across sales lines, stock deduction, GL integration, and master data.

---

## 18. PRODUCTION PRESERVATION BASELINE

Both production database hashes remain strictly intact and invariant:

| Database File | Expected Baseline SHA-256 | Current Audit SHA-256 | Status |
|---|---|---|---|
| `data/anti_matrix_billing.db` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | **PRESERVED** |
| `data/traditional_billing.db` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | **PRESERVED** |

---

## 19. STAGE GATE RECOMMENDATION

**Gate Decision:** **PROCEED TO USER REVIEW**  
**Read-Only Status:** Strict read-only audit confirmed. Zero code modifications or migrations executed.  
**Next Action:** Await user authorization before beginning **Phase 2F.2C-4.1 (Receipt Data Model & Payment Allocation Foundation)**.
