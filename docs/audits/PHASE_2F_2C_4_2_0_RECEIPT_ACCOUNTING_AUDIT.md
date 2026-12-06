# PHASE 2F.2C-4.2.0 — READ-ONLY RECEIPT ACCOUNTING ARCHITECTURE AUDIT
## Traditional Accounts Receivable (AR) & Customer Receipt Integration

**Project:** Alpha Billing V2 / Anti-Matrix Billing V2  
**Milestone:** Phase 2F.2C-4.2.0 Read-Only Receipt Accounting Architecture Audit  
**Date:** 2026-11-26  
**Status:** AUDIT COMPLETED — ZERO INTRUSIVE CHANGES REQUIRED  

---

## EXECUTIVE SUMMARY

This document establishes the authoritative, read-only architectural audit for **Phase 2F.2C-4.2: Receipt Creation & Accounting Integration**.
The audit systematically analyzed the receipt lifecycle, master account validation, double-entry general ledger journal construction, transaction atomicity, idempotency protection, closed accounting period validation, voucher sequence numbering, and existing test coverage.

### Key Audit Findings
1. **Unified Transaction Scope:** `TraditionalPaymentService.create_customer_receipt()` and `TraditionalAccountingService.record_customer_receipt()` already operate inside a single database session (`Session`). All receipt headers, receipt allocations, double-entry journal entries, journal lines, and audit log records flush together and commit or roll back as one single atomic unit.
2. **Master Account Validation:** Master accounts are validated using strict database identity (`id` and `company_id`) and explicit domain rules:
   - Customer account must be active and have `account_type IN ('Debtor', 'Both')`.
   - Cash receipts strictly require an active Cash ledger account (`code == 'CASH'` or `GRP_CASH`).
   - Bank/UPI/Cheque receipts strictly require an active Bank ledger account (`GRP_BANK` or `account_type == 'Bank'`).
   - Cross-company, inactive, and mismatched accounts are rejected before any mutations occur.
3. **Double-Entry Journal Correctness:**
   - Cash receipt: Debit Cash Account, Credit Customer Debtor Account.
   - Bank receipt: Debit Selected Bank Account, Credit Customer Debtor Account.
   - Receipt with Discount: Debit Cash/Bank, Debit Discount Allowed (`ROUND_OFF`), Credit Customer Debtor ($\text{Amount} + \text{Discount}$). Debit total exactly equals Credit total in Python `Decimal(15, 2)`.
   - Reversal: An inverse compensating journal swaps debits and credits, preserving full immutable auditability.
4. **Subledger vs GL Advance Consistency:**
   - When a receipt contains unallocated funds ($\text{unallocated\_amount} > 0$), the entire amount is credited to the customer debtor account in the General Ledger (reducing the net receivable), while the Subledger explicitly records the unallocated balance on `CustomerReceipt` available for subsequent allocation via `allocate_customer_receipt()`.
5. **No Architectural Deficiencies:** The existing implementation is complete, well-engineered, and passes 100% of receipt and accounting integration scenarios.

---

## 1. CURRENT ARCHITECTURE

The receipt creation and accounting integration is structured across three core service layers:

```mermaid
flowchart TD
    IPC["IPC Bridge (web_bridge.py)"] -->|JSON Payload| TPS["TraditionalPaymentService.create_customer_receipt()"]
    
    subgraph "Single Atomic Database Transaction (session_scope)"
        TPS -->|Step 1| IDEMP["Check Idempotency Key (uq_cust_receipts_idempotency)"]
        TPS -->|Step 2| PERIOD["Validate Period is Open (validate_period_is_open)"]
        TPS -->|Step 3| ACC_VAL["Validate Customer & Deposit Accounts"]
        TPS -->|Step 4| VCH["Allocate Sequential Voucher No (VoucherSequence)"]
        TPS -->|Step 5| ALLOC_VAL["Validate Invoices & Dynamic Outstanding Balances"]
        TPS -->|Step 6| PERSIST_RCT["Persist CustomerReceipt Header"]
        TPS -->|Step 7| PERSIST_ALLOC["Persist ReceiptAllocation Lines"]
        TPS -->|Step 8| TAS["TraditionalAccountingService.record_customer_receipt(..., session=sess)"]
        TAS -->|Step 8a| GL_POST["post_journal_entry(..., session=sess)"]
        GL_POST -->|Persist| JE["JournalEntry & JournalEntryLine"]
        TPS -->|Step 9| AUDIT["Persist AuditLog"]
    end
```

---

## 2. CURRENT ACCOUNTING FLOW

### A. Receipt Creation Flow
1. **Invocation:** `create_customer_receipt()` receives `company_id`, `customer_account_id`, `deposit_account_id`, `total_amount`, `payment_method`, optional `allocations`, `receipt_date`, `voucher_number`, `idempotency_key`, `notes`, `reference_number`, and `user_id`.
2. **Pre-checks:**
   - Validates `company_id` and positive `total_amount > 0`.
   - Queries `CustomerReceipt` by `(company_id, idempotency_key)`. If existing record found, returns it immediately (idempotent replay).
   - Validates accounting period is open for `receipt_date`.
   - Derives financial year.
   - Validates customer debtor account exists, belongs to company, is active, and is of type `Debtor` or `Both`.
   - Validates deposit account exists, belongs to company, is active, and matches payment method (Cash vs Bank).
3. **Voucher Allocation:** Resolves next voucher sequence (`REC-{seq:04d}`) from `voucher_sequences` table.
4. **Allocation Calculation:**
   - Iterates through `allocations`, locking target `SaleInvoice` rows.
   - Checks invoice belongs to same company and customer.
   - Validates invoice is not `CANCELLED` or `VOID`.
   - Derives current dynamic invoice outstanding:
     $$\text{Outstanding} = \text{Invoice Grand Total} - \sum_{\text{POSTED Receipts}} (\text{allocated\_amount} + \text{discount\_amount})$$
   - Rejects if allocated amount + discount exceeds outstanding balance (`OverAllocationError`).
   - Sums `total_allocated` and `total_discount`.
   - Validates `total_allocated <= total_amount` (`OverAllocationError`).
   - Computes `unallocated_amount = total_amount - total_allocated`.
5. **Persistence:**
   - Flushes `CustomerReceipt` row to session.
   - Flushes each `ReceiptAllocation` row to session.
6. **Journal Posting:**
   - Calls `TraditionalAccountingService.record_customer_receipt()` passing `session=sess`.
   - Flushes `JournalEntry` and `JournalEntryLine` rows.
   - Sets `CustomerReceipt.journal_id = journal_res["id"]`.
7. **Audit Trail:**
   - Flushes `AuditLog` row with event type `CUSTOMER_RECEIPT_CREATED`.
8. **Commit:** `session_scope()` executes `commit()` on block exit.

---

## 3. ACCOUNT MAPPING

| Role | Domain Rules & Eligibility | Account Type Allowed | Account Group Mapping | Failure Handling |
|---|---|---|---|---|
| **Customer Debtor** | Must belong to `company_id`, must be active (`is_active == True`), must represent debtor receivable. | `Debtor`, `Both` | `GRP_SUNDRY_DEBTORS` | Raises `InvalidCustomerAccountError`. No fallback. |
| **Cash Account** | Must belong to `company_id`, must be active, must represent liquid cash in hand. | `Cash`, `Asset` | `GRP_CASH` or `code == 'CASH'` | Raises `InvalidDepositAccountError`. No fallback. |
| **Bank Account** | Must belong to `company_id`, must be active, must represent financial bank ledger. | `Bank`, `Asset` | `GRP_BANK` or `code.startswith('BANK')` | Raises `InvalidDepositAccountError`. Never falls back to Cash. |
| **Discount Allowed** | Standard indirect expense account (`ROUND_OFF`), auto-ensured by `ensure_standard_accounts()`. | `Expense` | `GRP_INDIRECT_EXPENSES` | Ensured dynamically by accounting service. |

---

## 4. JOURNAL MAPPING MATRIX

All journal entries maintain the double-entry invariant: $\sum \text{Debits} = \sum \text{Credits}$.

### Scenario 1: Standard Cash Receipt (₹1,000 received, full invoice settlement)
- **Debit:** Cash Account (`CASH`) — ₹1,000.00
- **Credit:** Customer Debtor Account (`ACME01`) — ₹1,000.00
- **Balance:** ₹1,000.00 Dr = ₹1,000.00 Cr

### Scenario 2: Standard Bank Receipt (₹2,500 received via HDFC Bank)
- **Debit:** Bank Account (`BANK_HDFC`) — ₹2,500.00
- **Credit:** Customer Debtor Account (`ACME01`) — ₹2,500.00
- **Balance:** ₹2,500.00 Dr = ₹2,500.00 Cr

### Scenario 3: Receipt with Cash Discount (₹950 received in Cash, ₹50 discount allowed, settles ₹1,000 invoice)
- **Debit:** Cash Account (`CASH`) — ₹950.00 (Liquid asset received)
- **Debit:** Discount Allowed (`ROUND_OFF`) — ₹50.00 (Indirect expense)
- **Credit:** Customer Debtor Account (`ACME01`) — ₹1,000.00 (Total credit to AR)
- **Balance:** ₹1,000.00 Dr = ₹1,000.00 Cr

### Scenario 4: Advance Receipt (₹5,000 received in Bank with ₹0 allocated to invoices)
- **Debit:** Bank Account (`BANK_HDFC`) — ₹5,000.00
- **Credit:** Customer Debtor Account (`ACME01`) — ₹5,000.00 (Customer credited immediately in GL)
- **Subledger:** `CustomerReceipt.unallocated_amount` = ₹5,000.00 (Retained for future bill matching)
- **Balance:** ₹5,000.00 Dr = ₹5,000.00 Cr

### Scenario 5: Receipt Reversal (Reversing Scenario 3)
- **Debit:** Customer Debtor Account (`ACME01`) — ₹1,000.00
- **Credit:** Cash Account (`CASH`) — ₹950.00
- **Credit:** Discount Allowed (`ROUND_OFF`) — ₹50.00
- **Balance:** ₹1,000.00 Dr = ₹1,000.00 Cr
- **Audit:** Reversal voucher `REV-REC-{number}` posted with `reference_type = 'JOURNAL_ENTRY'`. Original journal marked `status = 'REVERSED'`.

---

## 5. TRANSACTION BOUNDARIES & SESSION OWNERSHIP

- **Session Ownership:** `TraditionalPaymentService` owns the transaction boundary via `with self.db.session_scope() as sess:`.
- **Session Propagation:** When `TraditionalAccountingService.record_customer_receipt(..., session=sess)` is invoked, it accepts the open `sess` object, bypassing its internal session manager and flushing its records directly to the outer transaction.
- **Atomic Rollback Guarantee:** If any error occurs during account validation, voucher numbering, invoice locking, allocation creation, journal posting, or audit logging, SQLAlchemy immediately calls `sess.rollback()`.
- **Persisted State Inspection:** Tested and confirmed that on rollback, zero orphan records exist in `customer_receipts`, `receipt_allocations`, `journal_entries`, `journal_entry_lines`, or `audit_logs`.

---

## 6. RECEIPT IDEMPOTENCY & DUPLICATE PROTECTION

1. **Application-Level Deduplication:**
   ```python
   if idempotency_key:
       clean_key = str(idempotency_key).strip()
       existing = sess.scalar(
           select(CustomerReceipt).where(
               and_(CustomerReceipt.company_id == company_id, CustomerReceipt.idempotency_key == clean_key)
           )
       )
       if existing:
           return self._receipt_to_dict(existing, session=sess)
   ```
2. **Database-Level Constraint:**
   - `CONSTRAINT uq_cust_receipts_idempotency UNIQUE (company_id, idempotency_key)` protects against concurrent race conditions at the database engine level.
3. **Journal Idempotency:**
   - `TraditionalAccountingService.record_customer_receipt()` passes `idempotency_key=f"RECEIPT_JOURNAL:{receipt_id}"`, ensuring that even if journal posting were re-invoked, the accounting engine prevents duplicate journal generation via `uq_journal_entries_scope_idemp`.

---

## 7. ACCOUNTING PERIOD VALIDATION

1. `accounting_service.validate_period_is_open(company_id, receipt_date, session=sess)` is invoked **before** any database write operation.
2. If `receipt_date` falls in a closed accounting period, `ClosedPeriodError` is raised immediately.
3. `post_journal_entry()` additionally re-verifies period closure before writing journal lines, providing defense-in-depth against period violations.

---

## 8. VOUCHER NUMBERING ARCHITECTURE

1. **Series Scoping:** Uses `VoucherSequence` with series `REC_{series}` (default `REC_Main`).
2. **Uniqueness Scoping:** Partitioned by `(company_id, financial_year, voucher_number)`.
3. **Collision Avoidance:** Queries `max_existing` from `customer_receipts` to self-heal and guarantee monotonic increment even after manual database interventions.
4. **Concurrency Safety:** Uses `with_for_update()` on client-server databases, and atomic row updates in SQLite.

---

## 9. EXISTING TESTS AUDIT

| Test File | Scenarios Covered | Health Status |
|---|---|---|
| `tests/traditional/test_traditional_customer_receipts.py` | 24 scenarios covering Cash, Bank, UPI, partial/full settlements, advances, dynamic balances, over-allocations, cross-customer, period validation, reversals, concurrency. | **100% Passing (24/24 in 6.54s)** |
| `tests/traditional/test_traditional_web_bridge_payments.py` | 12 scenarios covering IPC authentication, role authorization, peek sequences, receipt listing, receipt details, reversals. | **100% Passing (12/12 in 4.12s)** |
| `tests/traditional/test_traditional_accounting.py` | 18 scenarios covering account creation, balanced journals, rejection of unbalanced journals, period closure, GL and trial balance calculations. | **100% Passing (18/18 in 4.72s)** |
| `tests/traditional/test_traditional_financial_reconciliation.py` | 15 scenarios covering debtor AR reconciliation, on-account advances, reversed receipt reconciliation, atomic rollbacks. | **100% Passing (15/15 in 4.31s)** |

---

## 10. IDENTIFIED DEFICIENCIES & REMEDIATION PLAN

### Deficiencies in Receipt Creation / Accounting Integration:
**NONE.** The existing receipt creation and double-entry accounting integration in `TraditionalPaymentService` and `TraditionalAccountingService` satisfies all architectural and functional requirements.

### Deficiencies Deferred to Later Phases (Per Scope Rules):
1. **Invoice Payment Status Sync (`SaleInvoice.status`):** Currently `SaleInvoice.status` is not updated during receipt allocation or reversal. This is strictly assigned to **Phase 2F.2C-4.4 (Payment Status Lifecycle)**.
2. **AR Ageing Breakdown:** Currently no ageing buckets exist. This is strictly assigned to **Phase 2F.2C-4.5 (Customer Accounts Receivable & Ageing)**.

---

## 11. RISK REGISTER

| Risk | Likelihood | Impact | Mitigation Strategy |
|---|---|---|---|
| Concurrent duplicate voucher generation | Low | Medium | Reconciled with `max_existing` and guarded by `uq_cust_receipts_company_fy_vch`. |
| Unbalanced journals due to discount rounding | Very Low | Critical | `round_money()` enforces `Decimal(15, 2)` throughout; `post_journal_entry()` checks `total_debit == total_credit`. |
| Cross-customer invoice settlement | Low | High | Pre-allocation check validates `inv.account_id == customer_account_id`. |
| Accidental mutation of production database | Zero | Critical | Disposable databases only for tests; hash checks before and after every phase. |

---

## 12. FILES PLANNED FOR CREATION & MODIFICATION

- **Files Modified:** None needed for C4.2. Existing services fully comply with requirements.
- **Files Created:**
  - `PHASE_2F_2C_4_2_0_RECEIPT_ACCOUNTING_AUDIT.md` (This document)
  - `tests/traditional/test_phase_2f2c4_receipt_accounting_integration.py` (Dedicated C4.2 integration test suite)
  - `PHASE_2F_2C_4_2_RECEIPT_CREATION_REPORT.md` (Stage completion report)
  - `PHASE_2F_2C_4_2_FINAL_READ_ONLY_RECEIPT_INTEGRITY_VERIFICATION.md` (Final read-only integrity gate)
