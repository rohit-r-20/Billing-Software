# PHASE 2F.2C-5 — STAGE B2.4 CREDIT LIFECYCLE DESIGN
## Customer Credit Application & Refund Settlement

**Project:** Anti-Matrix Billing V2  
**Subsystem:** Traditional Billing (`services/traditional_payment_service.py`, `services/traditional_accounting_service.py`)  
**Phase:** 2F.2C-5 — Sales Returns, Credit Notes & Invoice Reversals  
**Stage:** B2.4 — Customer Credit Application & Refund Settlement  
**Document:** Deliverable 2 of 4 — Credit Lifecycle & Allocation Specification  
**Status:** DESIGN READY FOR IMPLEMENTATION

---

## 1. Credit Lifecycle State Machine

Customer credit generated from a sales return undergoes a deterministic state machine across its lifecycle. Rather than relying on rigid database enums that can become desynchronized, credit status is dynamically derived from immutable transaction records while maintaining unambiguous operational states.

```mermaid
stateDiagram-v2
    [*] --> CREATED: SaleReturn Posted (B2.2)
    CREATED --> AUTO_ABSORBED: Return <= Pre-Return Invoice Outstanding
    CREATED --> AVAILABLE: Return > Pre-Return Invoice Outstanding (C_unapplied > 0)
    
    AVAILABLE --> PARTIALLY_APPLIED: Apply Credit to Invoice (Remaining > 0)
    AVAILABLE --> FULLY_APPLIED: Apply Credit to Invoice (Remaining == 0)
    
    PARTIALLY_APPLIED --> PARTIALLY_APPLIED: Apply Credit to Another Invoice
    PARTIALLY_APPLIED --> FULLY_APPLIED: Apply Balance to Settle Invoices
    
    AVAILABLE --> PARTIALLY_REFUNDED: Disburse Cash/Bank Refund (Remaining > 0)
    AVAILABLE --> FULLY_REFUNDED: Disburse Cash/Bank Refund (Remaining == 0)
    
    PARTIALLY_APPLIED --> PARTIALLY_REFUNDED: Refund Remaining Credit Balance
    PARTIALLY_APPLIED --> FULLY_REFUNDED: Refund Remaining Balance
    
    PARTIALLY_REFUNDED --> FULLY_REFUNDED: Settle Remaining Refund Balance
    
    FULLY_APPLIED --> PARTIALLY_APPLIED: Reverse Credit Allocation
    PARTIALLY_APPLIED --> AVAILABLE: Reverse All Credit Allocations
    
    FULLY_REFUNDED --> AVAILABLE: Reverse Customer Refund
    PARTIALLY_REFUNDED --> AVAILABLE: Reverse Customer Refund
    
    AUTO_ABSORBED --> [*]: Invoice Settled
    FULLY_APPLIED --> [*]: Credit Fully Consumed
    FULLY_REFUNDED --> [*]: Credit Fully Settled in Cash/Bank
```

### Derived Credit States & Invariants

| Derived State | Condition / Formula | Operational Meaning |
| :--- | :--- | :--- |
| **`AUTO_ABSORBED`** | $C_{unapplied} == 0.00$ ($G_{ret} \le \text{Pre-Return Outstanding}$) | Entire return was consumed against the original invoice debt. Zero credit generated. |
| **`AVAILABLE`** | $C_{unapplied} > 0.00$ and $\sum C_{applied} == 0$ and $\sum C_{refund} == 0$ | Full unapplied credit balance is available for application or cash/bank refund. |
| **`PARTIALLY_APPLIED`** | $\sum C_{applied} > 0.00$ and Available Balance $> 0.00$ | Part of the credit was used to settle other invoices; balance remains. |
| **`FULLY_APPLIED`** | Available Balance $== 0.00$ and $\sum C_{refund} == 0.00$ | Entire credit balance was consumed across one or more customer invoices. |
| **`PARTIALLY_REFUNDED`**| $\sum C_{refund} > 0.00$ and Available Balance $> 0.00$ | Part of the credit was disbursed in cash/bank; balance remains. |
| **`FULLY_REFUNDED`** | Available Balance $== 0.00$ and $\sum C_{refund} > 0.00$ | Credit balance has been completely settled via cash/bank payouts. |
| **`REVERSED`** | Allocation / Refund row has `status == "REVERSED"` | Transaction was voided; credit is restored to the available balance. |

---

## 2. Detailed Scenario Analysis (Scenarios A through G)

### Scenario A — Full Credit Application to a Single Invoice
- **Initial Context:**
  - Customer `CUST-001` has Sales Return `CRN-2026-0001` with $C_{unapplied} = \text{₹}5,000.00$.
  - Customer has outstanding Invoice `INV-2026-0100` with Grand Total = ₹5,000.00 and Outstanding = ₹5,000.00.
- **Action:**
  - Operator calls `apply_credit_to_invoice(company_id, return_id="CRN-2026-0001", invoice_id="INV-2026-0100", amount=5000.00)`.
- **System Behavior:**
  - Validates `CUST-001` matches on both return and invoice.
  - Inserts `CreditNoteAllocation(return_id, invoice_id, amount=5000.00, status="POSTED")`.
  - Target invoice dynamic outstanding evaluates to $\max(0.00, 5000 - 0 - 0 - 5000) = \mathbf{0.00}$.
  - Target invoice `SaleInvoice.status` synchronizes to `PAID`.
  - Return available credit becomes $\text{₹}5,000.00 - \text{₹}5,000.00 = \mathbf{0.00}$ (`FULLY_APPLIED`).
  - General Ledger: **No entry** (both amounts are already within `CUST-001`'s debtor account).

---

### Scenario B — Partial Credit Application (Credit < Target Invoice Outstanding)
- **Initial Context:**
  - Return `CRN-2026-0002` has $C_{unapplied} = \text{₹}2,000.00$.
  - Invoice `INV-2026-0200` has Grand Total = ₹10,000.00 and Outstanding = ₹10,000.00.
- **Action:**
  - Operator applies full available credit: `amount = 2000.00`.
- **System Behavior:**
  - Inserts `CreditNoteAllocation(return_id, invoice_id, amount=2000.00)`.
  - Target invoice outstanding becomes $\max(0.00, 10000 - 0 - 0 - 2000) = \mathbf{8,000.00}$.
  - Target invoice `SaleInvoice.status` synchronizes to `PARTIALLY PAID`.
  - Return available credit becomes $2000.00 - 2000.00 = \mathbf{0.00}$ (`FULLY_APPLIED`).

---

### Scenario C — Partial Invoice Credit Application (Credit > Target Invoice Outstanding)
- **Initial Context:**
  - Return `CRN-2026-0003` has $C_{unapplied} = \text{₹}10,000.00$.
  - Invoice `INV-2026-0300` has Grand Total = ₹3,500.00 and Outstanding = ₹3,500.00.
- **Action:**
  - Operator applies credit to settle the invoice: `amount = 3500.00`.
  - If operator requests `amount = 5000.00`, system rejects with `OverAllocationError: Allocation amount 5000.00 exceeds invoice outstanding 3500.00`.
- **System Behavior:**
  - Inserts `CreditNoteAllocation(return_id, invoice_id, amount=3500.00)`.
  - Target invoice outstanding becomes $3500.00 - 3500.00 = \mathbf{0.00}$ (`PAID`).
  - Return available credit becomes $10000.00 - 3500.00 = \mathbf{6,500.00}$ (`PARTIALLY_APPLIED`).
  - Remaining ₹6,500.00 remains available for further allocation or refund.

---

### Scenario D — Credit Applied Across Multiple Invoices
- **Initial Context:**
  - Return `CRN-2026-0004` has $C_{unapplied} = \text{₹}12,000.00$.
  - Customer has three unpaid invoices:
    - `INV-001`: Outstanding ₹4,000.00
    - `INV-002`: Outstanding ₹5,000.00
    - `INV-003`: Outstanding ₹6,000.00
- **Action:**
  - Allocate ₹4,000.00 to `INV-001` (settled, balance ₹8,000.00).
  - Allocate ₹5,000.00 to `INV-002` (settled, balance ₹3,000.00).
  - Allocate ₹3,000.00 to `INV-003` (partially paid, remaining ₹3,000.00).
- **System Behavior:**
  - Three distinct `CreditNoteAllocation` rows are created.
  - `INV-001`: Outstanding = ₹0.00 (`PAID`).
  - `INV-002`: Outstanding = ₹0.00 (`PAID`).
  - `INV-003`: Outstanding = ₹3,000.00 (`PARTIALLY PAID`).
  - Return available credit becomes $12000.00 - (4000 + 5000 + 3000) = \mathbf{0.00}$ (`FULLY_APPLIED`).
  - Each allocation is independently traceable and reversable.

---

### Scenario E — Multiple Credit Notes Applied to a Single Invoice
- **Initial Context:**
  - Invoice `INV-2026-0500` has Grand Total = ₹15,000.00.
  - Customer has two separate returns:
    - `CRN-001`: Available credit = ₹6,000.00
    - `CRN-002`: Available credit = ₹4,000.00
- **Action:**
  - Allocate ₹6,000.00 from `CRN-001`.
  - Allocate ₹4,000.00 from `CRN-002`.
- **System Behavior:**
  - Allocation 1: `CreditNoteAllocation(return_id=CRN-001, invoice_id=INV-0500, amount=6000)`.
  - Allocation 2: `CreditNoteAllocation(return_id=CRN-002, invoice_id=INV-0500, amount=4000)`.
  - Target invoice outstanding becomes $\max(0.00, 15000 - 0 - 0 - (6000 + 4000)) = \mathbf{5,000.00}$ (`PARTIALLY PAID`).
  - Both credit notes show their specific portions allocated, with audit provenance maintained.

---

### Scenario F — Interaction with Existing Cash/Bank Receipts
- **Initial Context:**
  - Invoice `INV-2026-0600` has Grand Total = ₹20,000.00.
  - Customer paid ₹12,000.00 via Bank Transfer (`CustomerReceipt` with `ReceiptAllocation` = ₹12,000.00).
  - Pre-Credit Outstanding = $20,000.00 - 12,000.00 = \text{₹}8,000.00$ (`PARTIALLY PAID`).
  - Customer has Return `CRN-2026-0006` with Available Credit = ₹5,000.00.
- **Action:**
  - Operator applies ₹5,000.00 credit to `INV-2026-0600`.
- **System Behavior:**
  - Inserts `CreditNoteAllocation(amount=5000.00)`.
  - The existing `ReceiptAllocation` of ₹12,000.00 remains **100% untouched**.
  - Dynamic invoice outstanding:
    $$O_{inv} = \max\Big(0.00, 20,000.00 - 12,000.00 (\text{Receipt}) - 0.00 - 5,000.00 (\text{Credit})\Big) = \mathbf{3,000.00}$$
  - `SaleInvoice.status` remains `PARTIALLY PAID`.
  - Receipts and credit allocations coexist cleanly without interference.

---

### Scenario G — Reversal of Credit Application
- **Initial Context:**
  - Scenario A was completed: `CreditNoteAllocation` of ₹5,000.00 from `CRN-0001` to `INV-0100`. Invoice is `PAID`.
  - Operator discovers credit was applied to the wrong invoice.
- **Action:**
  - Operator calls `reverse_credit_allocation(company_id, allocation_id, reason="Allocated to wrong invoice")`.
- **System Behavior:**
  - Validates allocation is currently `"POSTED"`.
  - Updates `CreditNoteAllocation.status = "REVERSED"` and records `reversal_reason`.
  - Target invoice `INV-0100` outstanding recalculates:
    $$O_{inv} = \max(0.00, 5000 - 0 - 0 - 0) = \mathbf{5,000.00}$$
  - Target invoice `SaleInvoice.status` synchronizes from `PAID` back to `UNPAID`.
  - Source return `CRN-0001` available credit is restored from ₹0.00 back to ₹5,000.00 (`AVAILABLE`).
  - Emits immutable `AuditLog(CREDIT_ALLOCATION_REVERSED)`.

---

## 3. Customer Refund Settlement Design

When a customer does not wish to carry forward store credit, Traditional Billing provides authoritative Cash or Bank refund disbursement.

```mermaid
flowchart TD
    RET["SaleReturn<br>(Available Unapplied Credit: ₹8,000)"]
    REQ["Operator Initiates Refund<br>(Customer: CUST-01, Amount: ₹5,000, Method: BANK)"]
    LOCK["Lock SaleReturn Row & Verify Available Credit"]
    VAL{"Amount <= Available Credit?"}
    
    VAL -- No --> REJ["Raise InsufficientCreditError"]
    VAL -- Yes --> REC_REF["Create CustomerRefund Voucher<br>(REF-2026-0001, status='POSTED')"]
    
    REC_REF --> POST_GL["Post Balanced JournalEntry:<br>Dr Customer Debtor: ₹5,000<br>Cr Bank Account: ₹5,000"]
    POST_GL --> UPD_RET["Return Available Credit Updates to ₹3,000<br>(PARTIALLY_REFUNDED)"]
    UPD_RET --> AUDIT["Emit AuditLog: CUSTOMER_REFUND_SETTLED"]
```

### Refund Capabilities:
1. **Partial & Full Refunds:** A return can be refunded in multiple tranches (e.g., ₹2,000 cash today, ₹3,000 bank transfer tomorrow) until available credit reaches ₹0.00.
2. **Disbursement Accounts:** Any active standard payment account (`CASH` or `BANK`) in the company can be selected.
3. **Double-Entry GL Impact:** Disbursing cash/bank requires a General Ledger journal entry to reduce company cash/bank assets and reduce the liability to the customer.
4. **Refund Reversals:** If a refund payment fails or was entered in error, `reverse_customer_refund()` marks the refund `"REVERSED"`, posts a compensating GL entry (Dr Cash/Bank, Cr Debtor), and restores the credit balance to the return.

---

## 4. Allocation & Settlement Rules

1. **Strict Customer Ownership:** `CreditNoteAllocation` and `CustomerRefund` can only bind to entities sharing the exact same `customer_account_id`. Cross-customer transfers are strictly rejected.
2. **Strict Company Boundary:** Lookups and insertions filter by `company_id`. Cross-company operations are impossible.
3. **Invoice Eligibility Gate:**
   - Invoices with status `CANCELLED`, `VOID`, or `DRAFT` cannot receive credit.
   - Invoices with `outstanding_amount <= 0.00` cannot receive credit.
4. **No Over-Allocation:**
   - $\text{Allocated Amount} \le \text{Target Invoice Outstanding Amount}$.
   - $\text{Allocated Amount} \le \text{Source Return Available Credit}$.
5. **No Over-Refund:**
   - $\text{Refund Amount} \le \text{Source Return Available Credit}$.
6. **Immutable Cancellation Gate:**
   - A `SaleReturn` CANNOT be cancelled or reversed if any active (non-reversed) `CreditNoteAllocation` or `CustomerRefund` exists against it. All downstream allocations and refunds must be reversed first.

---

## 5. UI & Operational Workflow Touchpoints

1. **Sales Return Workspace:** Displays Credit Status banner:
   - Original Credit: ₹10,000.00
   - Consumed by Original Invoice: ₹4,000.00
   - Applied to Other Invoices: ₹3,500.00
   - Refunded: ₹0.00
   - **Net Available Credit:** ₹2,500.00
   - Action buttons: `[Apply to Invoice]`, `[Issue Refund]`, `[View Credit History]`.
2. **Receipt & Collections Workspace:** When creating a receipt or reviewing collections for a customer, the UI surfaces an alert:
   > *Customer has ₹2,500.00 in unapplied credit notes. Click to apply credit before collecting cash.*
3. **Customer Statements & AR Ageing:** Statements include an "Unapplied Credits" ledger showing return vouchers, allocations, and cash refunds alongside standard invoices and receipts.
