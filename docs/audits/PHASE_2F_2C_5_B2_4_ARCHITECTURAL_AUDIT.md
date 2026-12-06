# PHASE 2F.2C-5 — STAGE B2.4 ARCHITECTURAL AUDIT
## Customer Credit Application & Refund Settlement

**Project:** Anti-Matrix Billing V2  
**Subsystem:** Traditional Billing (`services/traditional_payment_service.py`, `services/traditional_accounting_service.py`, `services/traditional_ar_ageing_service.py`)  
**Phase:** 2F.2C-5 — Sales Returns, Credit Notes & Invoice Reversals  
**Stage:** B2.4 — Customer Credit Application & Refund Settlement  
**Gate:** A — Architectural Investigation & Design Audit  
**Auditor:** Senior Software Architect, Accounting Systems Engineer & Independent Verification Agent  
**Authorization:** Architectural Audit & Design Only (No Implementation)  
**Gate A Verdict:** **DESIGN READY FOR IMPLEMENTATION**

---

## 1. Executive Summary

This architectural audit evaluates the current state of Traditional Billing across customer receivables, payments, sales returns, and general ledger integration to establish the blueprint for **Stage B2.4: Customer Credit Application & Refund Settlement**.

Stage B2.2 successfully delivered credit note accounting (reversing sales revenue, output GST, and crediting the customer's debtor account in the General Ledger). Stage B2.3 delivered operational inventory restoration into branch stock balances. 

However, when a sales return is issued against a **fully paid** or **partially paid** invoice where the return amount exceeds the invoice's remaining receivable, the return generates **Unapplied Customer Credit**. Currently:
1. The General Ledger correctly reflects this credit as a net credit balance on the customer's debtor account.
2. The dynamic invoice outstanding formula (`get_customer_invoice_outstanding`) clamps invoice outstanding to `0.00` via `max(Decimal("0.00"), ...)`.
3. The AR subledger currently lacks a persistence structure or service API to track, allocate, or refund this unapplied credit balance.
4. Consequently, customers cannot apply store credit to settle subsequent invoices, nor can cashiers disburse cash/bank refunds with proper audit trails and balancing journal entries.

This audit establishes the comprehensive technical and financial architecture to resolve this gap cleanly, safely, and symmetrically with the accepted `CustomerReceipt` / `ReceiptAllocation` subsystem.

---

## 2. Integrity Baselines & Audit Scope

Prior to conducting this audit, all integrity baselines were independently verified using read-only methods:

| Metric / Asset | Target Baseline | Verified State | Status |
| :--- | :--- | :--- | :--- |
| **Git HEAD** | `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` | `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` | **VERIFIED UNCHANGED** |
| **Git Commits Since Baseline** | 0 commits | 0 commits | **VERIFIED UNCHANGED** |
| **Fast Billing DB SHA-256** | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | **VERIFIED IDENTICAL** |
| **Traditional Billing DB SHA-256** | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | **VERIFIED IDENTICAL** |
| **Production Alembic Revision** | `009_merge_config_and_payments` | `traditional_alembic_version` = `009_merge_config_and_payments` | **VERIFIED IDENTICAL** |
| **Migrations in Tree** | Versions 001–016 | Versions 001–016 (No version 017 created) | **VERIFIED COMPLIANT** |

---

## 3. End-to-End Mapping of Existing AR & Credit Subsystems

Traditional Billing manages accounts receivable across several tightly integrated services and database entities:

```mermaid
flowchart TD
    subgraph Core_Sales_Domain
        INV["SaleInvoice<br>(id, voucher_number, grand_total, status)"]
        RET["SaleReturn<br>(id, voucher_number, grand_total, status='POSTED')"]
    end

    subgraph AR_Cash_Receipts
        RCPT["CustomerReceipt<br>(id, total_amount, allocated_amount, unallocated_amount)"]
        R_ALLOC["ReceiptAllocation<br>(receipt_id, invoice_id, allocated_amount)"]
    end

    subgraph General_Ledger
        JV["JournalEntry<br>(voucher_type='SALES', 'SALES_RETURN', 'RECEIPT')"]
        JVL["JournalEntryLine<br>(account_id, debit, credit)"]
        ACC_CUST["Account: Debtor<br>(party_id, group='Sundry Debtors')"]
        ACC_BANK["Account: Cash/Bank<br>(code='CASH', 'HDFC_BANK')"]
    end

    subgraph Subledger_Services
        PAY_SVC["TraditionalPaymentService<br>get_customer_invoice_outstanding()<br>synchronize_invoice_payment_status()"]
        AGE_SVC["TraditionalARAgeingService<br>reconcile_ar_ageing_with_gl()<br>get_customer_statement()"]
        CRED_SVC["TraditionalCustomerCreditService<br>calculate_customer_credit_exposure()"]
    end

    INV --> PAY_SVC
    RET --> PAY_SVC
    RCPT --> R_ALLOC
    R_ALLOC --> PAY_SVC
    PAY_SVC --> AGE_SVC
    PAY_SVC --> CRED_SVC

    INV -.-> JV
    RET -.-> JV
    RCPT -.-> JV
    JV --> JVL
    JVL --> ACC_CUST
    JVL --> ACC_BANK
```

### Authoritative Source of Truth Matrix

| Financial Metric | Source of Truth | Location / Model | Calculation / Derivation Method |
| :--- | :--- | :--- | :--- |
| **1. Credit Created from Return** | `SaleReturn` | `sales_returns.grand_total` | Immutable document header total for `status == "POSTED"` |
| **2. Customer Receivable Balance** | General Ledger | `journal_entry_lines` on `accounts.id` | $\sum \text{Debits} - \sum \text{Credits}$ across all posted journals |
| **3. Customer Credit Balance** | Derived AR / Subledger | Unapplied Returns + Unallocated Advances | $\sum C_{unapplied} + \sum \text{CustomerReceipt.unallocated\_amount}$ |
| **4. Unapplied Receipts (Advances)** | `CustomerReceipt` | `customer_receipts.unallocated_amount` | `total_amount - allocated_amount` |
| **5. Invoice Outstanding** | Dynamic AR Formula | `TraditionalPaymentService` | $\max(0.00, G_{inv} - \sum R_{alloc} - \sum D_{alloc} - C_{applied})$ |
| **6. Credit Applied to Other Invoices** | **MISSING IN B2.2** | Proposed `credit_note_allocations` | Explicit allocation link: `return_id` $\rightarrow$ `invoice_id` |
| **7. Refund Payable** | Derived Subledger | Unapplied return credit balance | Total available credit eligible for cash/bank disbursement |
| **8. Refund Settled** | **MISSING IN B2.2** | Proposed `customer_refunds` | Disbursement voucher linking return/customer to payment account |
| **9. Cash / Bank Movement** | `JournalEntryLine` | Cash/Bank Accounts (`CASH`, `BANK`) | Disbursed credit reduces cash/bank assets via refund journal |
| **10. Financial Journal Entries** | `JournalEntry` | `journal_entries`, `journal_entry_lines` | Balanced double-entry vouchers (`voucher_type="REFUND"`) |

---

## 4. Audit of the B2.2 Credit Note Mechanism

### 4.1. Financial Posting Flow
In `TraditionalAccountingService.record_sales_return_journal()`:
```python
lines = [
    # Debit Sales Revenue Reversal
    {"account_id": accs["SALES"].id, "debit": t_amt, "credit": 0.00},
    # Debit Output GST Reversals
    {"account_id": accs["OUTPUT_CGST"].id, "debit": cgst, "credit": 0.00},
    {"account_id": accs["OUTPUT_SGST"].id, "debit": sgst, "credit": 0.00},
    {"account_id": accs["OUTPUT_IGST"].id, "debit": igst, "credit": 0.00},
    # Credit Customer Account (Debtor)
    {"account_id": cr_account_id, "debit": 0.00, "credit": total_credited},
]
```
- Total debits match total credits (`sr.grand_total`).
- Customer's debtor account in the General Ledger is credited by `total_credited`.
- Sales return journal entry is immutable and idempotent (`SALES_RETURN_JOURNAL:{return_id}`).

### 4.2. Current Subledger Impact and Clamping Behavior
Following journal posting, `TraditionalProductService.create_sales_return()` calls `TraditionalPaymentService.synchronize_invoice_payment_status()`.

In `TraditionalPaymentService.get_customer_invoice_outstanding()`:
```python
grand_total = Decimal(str(invoice.grand_total))
outstanding = max(Decimal("0.00"), grand_total - total_allocated - total_discount - total_returned)
```

#### The Clamping Dilemma:
- When an invoice was **fully paid** prior to return ($total\_allocated == grand\_total$):
  $$outstanding = \max(0.00, 10,000.00 - 10,000.00 - 0.00 - 3,000.00) = \max(0.00, -3,000.00) = \mathbf{0.00}$$
- The invoice outstanding correctly remains `0.00` (an invoice cannot demand negative payment).
- The customer's General Ledger balance becomes **Cr ₹3,000.00** (a net liability to the customer).
- However, the subledger formula currently discards the `-₹3,000.00` via `max(0.00, ...)`.
- As identified in Stage B2-A.1, this creates a potential discrepancy in `reconcile_ar_ageing_with_gl()`:
  $$\text{Subledger Net AR} = 0.00 - 0.00 = 0.00$$
  $$\text{GL Control AR} = -3,000.00$$
  $$\text{Discrepancy} = 0.00 - (-3,000.00) = \mathbf{+3,000.00} \quad (\mathbf{MISMATCHED})$$

**Key Finding:** To preserve mathematical balance across subledger and general ledger, the system must bifurcate the return into:
1. $C_{applied\_orig}$: The portion consumed against the original invoice's remaining receivable.
2. $C_{unapplied}$: The remaining unapplied credit belonging to the customer account.

---

## 5. Architectural Gap Analysis for B2.4

| Operational Requirement | Current Capability in Codebase | Architectural Gap |
| :--- | :--- | :--- |
| **Credit Bifurcation** | Clamped at invoice level via `max(0)` | Needs explicit calculation of $C_{applied\_orig}$ vs $C_{unapplied}$ |
| **Apply Credit to Other Invoices** | Not supported | Needs `CreditNoteAllocation` entity and allocation service API |
| **Cash/Bank Refund Disbursement** | Fast Billing has raw SQL stub; Traditional has none | Needs `CustomerRefund` entity, payment validation, and GL journal |
| **Available Credit Tracking** | Inferred only from GL net balance | Needs dynamic or ledger-tracked available credit balance |
| **AR Reconciliation Integration** | Considers only `CustomerReceipt.unallocated_amount` | Needs inclusion of unapplied credit notes in subledger net |
| **Credit Application Reversal** | Not supported | Needs compensating allocation reversal and invoice status resync |
| **Refund Reversal** | Not supported | Needs compensating refund reversal, GL reversal, and credit restoration |

---

## 6. Proposed Architecture & Scope Boundaries

### 6.1. In-Scope for Stage B2.4
1. **Migration 017:** Materialize `credit_note_allocations` and `customer_refunds` tables with strict foreign keys, unique constraints, and indexes.
2. **Domain Models:** Implement SQLAlchemy models `CreditNoteAllocation` and `CustomerRefund` in `db/traditional_models.py`.
3. **Credit Bifurcation & Availability APIs:**
   - Add `get_sales_return_credit_status(company_id, return_id)` to calculate original applied, unapplied, allocated to other invoices, refunded, and net available credit.
   - Add `get_customer_available_credits(company_id, customer_account_id)` to list all active credit notes with positive available balances.
4. **Credit Note Application Service:**
   - Add `apply_credit_to_invoice(company_id, return_id, invoice_id, amount, ...)` to allocate store credit to any outstanding sales invoice of the same customer.
   - Synchronize target invoice outstanding and payment status (`PAID`, `PARTIALLY PAID`).
5. **Customer Refund Settlement Service:**
   - Add `create_customer_refund(company_id, customer_account_id, payment_account_id, amount, ...)` to disburse cash/bank refunds.
   - Post balanced double-entry GL journal (Debit Customer Debtor, Credit Cash/Bank).
6. **Reversal Operations:**
   - Add `reverse_credit_allocation(company_id, allocation_id, reason)` to restore credit and reinstate invoice receivable.
   - Add `reverse_customer_refund(company_id, refund_id, reason)` to restore credit and post compensating GL journal.
7. **AR Reconciliation Integration:**
   - Update `TraditionalARAgeingService.reconcile_ar_ageing_with_gl()` to deduct unapplied credit notes from subledger net receivables, guaranteeing `BALANCED` status across all return and refund scenarios.
8. **Concurrency & Atomicity:**
   - Enforce row-level locking on `SaleReturn` during allocation and refund to prevent double-spending race conditions.
   - Guarantee unified database transactions with atomic rollback.

### 6.2. Strictly Out-of-Scope for Stage B2.4
- Fast Billing modifications (Traditional Billing only).
- UI frontend implementation (Gate B focuses on backend service, models, and migrations; UI occurs in subsequent milestones).
- Perpetual COGS GL entries (periodic inventory accounting model strictly preserved).
- Automated credit allocation bots (manual operator-directed allocation only).

---

## 7. Gate A Architectural Verdict

### **VERDICT: DESIGN READY FOR IMPLEMENTATION**

The existing architecture is thoroughly understood. The accounting principles, data models, state transitions, and integration boundaries have been rigorously established. Implementation may proceed upon authorization.
