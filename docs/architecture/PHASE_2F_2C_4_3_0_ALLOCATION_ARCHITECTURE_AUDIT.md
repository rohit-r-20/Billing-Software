# PHASE 2F.2C-4.3.0 — READ-ONLY ALLOCATION ARCHITECTURE AUDIT
## Customer Receipt → Sales Invoice Allocation Workflow

**Project:** Alpha Billing V2 / Anti-Matrix Billing V2  
**Milestone:** Phase 2F.2C-4.3.0 Read-Only Architecture Audit  
**Date:** 2026-11-26  
**Status:** AUDIT COMPLETED — ZERO INTRUSIVE REFACTORING REQUIRED  

---

## EXECUTIVE SUMMARY

This document establishes the formal, read-only architectural audit for **Phase 2F.2C-4.3: Customer Receipt Invoice Allocation Workflow**.
The audit analyzed the relational persistence of allocations, dynamic outstanding calculations, unallocated customer advances, allocation reversal handling, and concurrency safeguards across the Traditional Billing engine.

### Key Audit Findings
1. **Mature Relational Subledger Foundation:**
   - The relational model `ReceiptAllocation` (`receipt_allocations`) connects `CustomerReceipt` to `SaleInvoice` with explicit foreign keys, unique constraint `uq_ralloc_receipt_invoice: (receipt_id, invoice_id)`, and positive amount checks.
2. **Dual-Allocation Workflows Supported:**
   - **Immediate Allocation (Creation-time):** Executed during `create_customer_receipt()` where receipt funds and optional discounts are allocated against one or multiple sales invoices in the same atomic transaction as receipt persistence and GL journal posting.
   - **Post-Creation Advance Allocation:** Executed via `allocate_customer_receipt()` where an existing posted receipt with an unallocated advance balance ($\text{unallocated\_amount} > 0$) is applied against subsequent sales invoices. Crucially, this operation does **not** create redundant GL journal entries because the customer was already credited in the General Ledger when the advance receipt was initially created.
3. **Dynamic Authoritative Balance Derivation:**
   - Sales invoice outstanding is calculated dynamically:
     $$\text{Invoice Outstanding} = \text{Invoice Grand Total} - \sum_{\substack{\text{ReceiptAllocation} \\ \text{CustomerReceipt.status} = \text{'POSTED'}}} (\text{allocated\_amount} + \text{discount\_amount})$$
   - This architectural design ensures that receipt reversals immediately restore the invoice outstanding balance without requiring physical record deletion or complex data migrations.
4. **Targeted Hardening Identified:**
   - In `allocate_customer_receipt()`, duplicate invoice lines within the same request and negative discount values can be defensively guarded with clean domain exceptions (`seen_invoices` check) to match the rigorous validation already present in `create_customer_receipt()`.

---

## 1. MODELS INSPECTED

### A. `ReceiptAllocation` (`db/traditional_models.py` lines 982–1010)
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

    __table_args__ = (
        UniqueConstraint("receipt_id", "invoice_id", name="uq_ralloc_receipt_invoice"),
        Index("ix_ralloc_invoice", "invoice_id"),
        Index("ix_ralloc_receipt", "receipt_id"),
        CheckConstraint("allocated_amount > 0", name="chk_ralloc_allocated_positive"),
        CheckConstraint("discount_amount >= 0", name="chk_ralloc_discount_non_neg"),
    )
```

### B. `CustomerReceipt` (`db/traditional_models.py` lines 920–980)
- Holds authoritative header balances: `total_amount`, `allocated_amount`, `unallocated_amount`, `discount_amount`.
- Invariant: $\text{total\_amount} = \text{allocated\_amount} + \text{unallocated\_amount}$.
- State check: `status IN ('POSTED', 'REVERSED', 'CANCELLED')`.

### C. `SaleInvoice` (`db/traditional_models.py` lines 500–560)
- Contains `grand_total`, `account_id` (customer debtor reference), `party_name`, `vch_date`, `status` (`"PAID"`, `"UNPAID"`, `"CANCELLED"`).
- Relationship: `receipt_allocations = relationship("ReceiptAllocation", back_populates="invoice")`.

---

## 2. ALLOCATION WORKFLOWS & TRANSACTION BOUNDARIES

### Workflow 1: Immediate Allocation during Receipt Creation
```mermaid
sequenceDiagram
    participant User
    participant TPS as TraditionalPaymentService
    participant DB as SQLite / PostgreSQL
    participant TAS as TraditionalAccountingService

    User->>TPS: create_customer_receipt(..., allocations=[...])
    TPS->>DB: Lock Target Invoices & Customer Account
    TPS->>TPS: Validate Invoices belong to Customer & Company
    TPS->>TPS: Verify Dynamic Outstandings >= Allocations
    TPS->>DB: Insert CustomerReceipt (POSTED)
    TPS->>DB: Insert ReceiptAllocation Lines
    TPS->>TAS: record_customer_receipt(..., session=sess)
    TAS->>DB: Insert JournalEntry (RECEIPT) & Lines (Dr Cash/Bank, Cr Debtor)
    TPS->>DB: Insert AuditLog (CUSTOMER_RECEIPT_CREATED)
    TPS->>DB: Commit Single Atomic Transaction
```

### Workflow 2: Post-Creation Advance Allocation
```mermaid
sequenceDiagram
    participant User
    participant TPS as TraditionalPaymentService
    participant DB as SQLite / PostgreSQL

    User->>TPS: allocate_customer_receipt(receipt_id, allocations=[...])
    TPS->>DB: Lock Receipt & Target Invoices
    TPS->>TPS: Verify Receipt Status is POSTED
    TPS->>TPS: Verify unallocated_amount >= sum(allocations)
    TPS->>TPS: Verify Dynamic Outstandings >= Allocations
    TPS->>DB: Insert or Update ReceiptAllocation
    TPS->>DB: Update CustomerReceipt (allocated += X, unallocated -= X)
    TPS->>DB: Insert AuditLog (CUSTOMER_RECEIPT_ALLOCATED)
    TPS->>DB: Commit Single Atomic Transaction (NO duplicate GL posting)
```

---

## 3. INVOICE OUTSTANDING CALCULATION METHODOLOGY

The outstanding balance of a sales invoice is calculated in `get_customer_invoice_outstanding()`:
1. Queries `SaleInvoice` by `(company_id, invoice_id)`.
2. Queries the sum of `allocated_amount` and `discount_amount` from `receipt_allocations` inner-joined with `customer_receipts` filtered by:
   - `ReceiptAllocation.invoice_id == invoice_id`
   - `CustomerReceipt.company_id == company_id`
   - `CustomerReceipt.status == "POSTED"`
3. Derives:
   $$\text{outstanding\_amount} = \max\left(0, \text{grand\_total} - \text{total\_allocated} - \text{total\_discount}\right)$$
4. Settlement condition:
   $$\text{is\_settled} = (\text{outstanding\_amount} == 0.00)$$

---

## 4. ADVANCE RECEIPT ALLOCATION RULES

1. **Advance Creation:** A customer receipt created with $\text{allocations} = []$ or $\text{total\_amount} > \sum \text{allocations}$ stores the surplus in `unallocated_amount`.
2. **GL Credit Conservation:** When the advance receipt was created, the customer debtor was credited in GL for the entire `total_amount`.
3. **Subsequent Allocation:** When `allocate_customer_receipt()` applies unallocated advance funds against invoices:
   - It validates that $\sum \text{new\_allocations} \le \text{receipt.unallocated\_amount}$.
   - It reduces `receipt.unallocated_amount` and increases `receipt.allocated_amount`.
   - It reduces the invoice's dynamic outstanding balance.
   - **Zero redundant GL journals are generated.**

---

## 5. ALLOCATION REVERSAL & CORRECTION MECHANICS

1. When a receipt is reversed via `reverse_customer_receipt()`:
   - The status is transitioned to `CustomerReceipt.status = "REVERSED"`.
   - An inverse compensating GL journal is posted.
   - `ReceiptAllocation` rows are **never deleted**, preserving the historical audit trail.
   - Because `get_customer_invoice_outstanding()` filters for `CustomerReceipt.status == "POSTED"`, all allocations belonging to the reversed receipt are immediately excluded from future balance deductions.
   - Invoices previously settled by this receipt immediately regain their outstanding balance.
2. Re-allocation:
   - Once a receipt is reversed, attempting to allocate against it is rejected: `receipt.status != "POSTED"`.

---

## 6. IDEMPOTENCY & CONCURRENCY CONTROLS

1. **Uniqueness Constraint:** `uq_ralloc_receipt_invoice: (receipt_id, invoice_id)` enforces that a receipt voucher has at most one allocation row per invoice.
2. **In-Flight Session Merging:** If `allocate_customer_receipt()` is called for an invoice already partially allocated by the same receipt, it increments `existing_alloc.allocated_amount += alloc_amt` rather than inserting a duplicate line.
3. **Row Locking:** On non-SQLite database engines, `select(...).with_for_update()` is applied to both `CustomerReceipt` and `SaleInvoice` rows to prevent race conditions during concurrent allocation attempts.

---

## 7. IDENTIFIED HARDENING OPPORTUNITIES

1. **Defensive Validation in `allocate_customer_receipt`:**
   - Add duplicate invoice detection (`seen_invoices = set()`) within a single request payload to raise a clean `ValueError` rather than triggering a lower-level SQL uniqueness violation.
   - Add negative discount rejection (`if disc_amt < Decimal("0.00"): raise ValueError(...)`).

---

## 8. RISK REGISTER

| Risk | Severity | Mitigation Strategy |
|---|---|---|
| Concurrent over-allocation of the same invoice | High | `get_customer_invoice_outstanding()` derives balance within the active session scope; row locking on non-SQLite. |
| Double GL crediting on advance allocation | Critical | `allocate_customer_receipt()` strictly mutates subledger balances without invoking `post_journal_entry()`. |
| Loss of audit trail on allocation correction | High | Historical `receipt_allocations` are retained permanently; status flags control participation in active balances. |

---

## 9. CONCLUSION & PLAN

The existing allocation infrastructure in `TraditionalPaymentService` is structurally sound.
We will apply the two minor defensive validations to `allocate_customer_receipt()`, author the comprehensive 30-scenario test suite `tests/traditional/test_phase_2f2c4_3_receipt_invoice_allocations.py`, verify all failure rollbacks, run the full 153+ test regression suite, and verify that production database hashes remain 100% invariant.
