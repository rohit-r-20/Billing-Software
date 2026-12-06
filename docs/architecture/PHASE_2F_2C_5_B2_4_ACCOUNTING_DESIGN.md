# PHASE 2F.2C-5 — STAGE B2.4 ACCOUNTING DESIGN
## Customer Credit Application & Refund Settlement

**Project:** Anti-Matrix Billing V2  
**Subsystem:** Traditional Billing (`services/traditional_accounting_service.py`, `services/traditional_payment_service.py`, `services/traditional_ar_ageing_service.py`)  
**Phase:** 2F.2C-5 — Sales Returns, Credit Notes & Invoice Reversals  
**Stage:** B2.4 — Customer Credit Application & Refund Settlement  
**Document:** Deliverable 3 of 4 — Double-Entry Accounting Specification & Reconciliation Proof  
**Status:** DESIGN READY FOR IMPLEMENTATION

---

## 1. Executive Accounting Principles

Stage B2.4 operates strictly under the standard accounting rules established in Traditional Billing:
1. **Periodic Inventory Accounting Invariant:**
   - Sales returns adjust physical inventory via operational stock movements (`StockMovement`, `StockBalance`).
   - The General Ledger does not contain perpetual `COGS` or `INVENTORY` asset accounts.
   - Stage B2.4 creates **zero** COGS or inventory journal entries, completely eliminating double-counting and P&L distortion.
2. **Double-Entry Balance Guarantee:**
   - Every financial transaction that touches company assets or liabilities produces a balanced double-entry `JournalEntry` where $\sum \text{Debits} == \sum \text{Credits}$.
3. **Subledger vs General Ledger Duality:**
   - Invoices, credit notes, and customer advances all post to the customer's unified `Account` (under group `Sundry Debtors`).
   - Reallocating credit between two invoices of the same customer is an **AR subledger reclassification**. It requires no General Ledger journal because both invoices and the credit note already reside in the same debtor account.
   - Disbursing a refund in cash or bank transfer **does** affect the General Ledger, reducing cash/bank assets and reducing debtor liability.

---

## 2. Standard Chart of Accounts Mapping

All journal entries utilize the standard accounts verified in `services/traditional_accounting_service.py`:

| Account Code | Account Name | Account Type | Normal Balance | Usage in Stage B2.4 |
| :--- | :--- | :--- | :--- | :--- |
| **`DEBTOR`** | Customer Account (`accounts.id`) | Asset (Accounts Receivable) | Debit | Debited on sales; Credited on returns/receipts; Debited on refunds |
| **`CASH`** | Cash in Hand | Asset (Liquid Funds) | Debit | Credited when cash refund is paid out; Debited on refund reversal |
| **`BANK`** | Bank Account (e.g. HDFC/SBI) | Asset (Bank Balance) | Debit | Credited when bank refund is paid out; Debited on refund reversal |
| **`SALES`** | Sales Revenue | Income / Revenue | Credit | Debited on sales return (revenue reversal in B2.2) |
| **`OUTPUT_CGST`** | Output Central GST | Current Liability | Credit | Debited on sales return (tax liability reversal in B2.2) |
| **`OUTPUT_SGST`** | Output State GST | Current Liability | Credit | Debited on sales return (tax liability reversal in B2.2) |
| **`OUTPUT_IGST`** | Output Integrated GST | Current Liability | Credit | Debited on sales return (tax liability reversal in B2.2) |
| **`ROUND_OFF`** | Round Off Account | Indirect Expense / Income | Balanced | Balancing entry for fractional decimal rounding |

---

## 3. Double-Entry Journal Specifications by Scenario

### 3.1. Foundation: Sales Return Credit Note (B2.2 Baseline)
When a sales return of ₹11,800.00 (₹10,000 taxable + 9% CGST ₹900 + 9% SGST ₹900) is created:

| Entry # | Account | Account Role | Debit (₹) | Credit (₹) | Narration |
| :---: | :--- | :--- | :---: | :---: | :--- |
| 1 | `SALES` | Revenue Account | 10,000.00 | — | Sales Return #CRN-001 - Revenue Reversal |
| 2 | `OUTPUT_CGST` | GST Liability | 900.00 | — | Output CGST Reversal |
| 3 | `OUTPUT_SGST` | GST Liability | 900.00 | — | Output SGST Reversal |
| 4 | `CUST-001` | Debtor Account | — | 11,800.00 | Credit Note #CRN-001 |
| **TOTAL** | | | **11,800.00** | **11,800.00** | **Balanced** |

*Outcome on Customer Ledger:* The customer's debtor account in the General Ledger is credited by ₹11,800.00.

---

### 3.2. Credit Application to Another Invoice (Pure AR Subledger Operation)
Customer applies ₹5,000.00 of their unapplied return credit to settle Invoice #INV-0200.

#### General Ledger Impact:
- **No Journal Entry is Posted.**
- *Proof:* 
  - Invoice #INV-0200 was debited to `CUST-001` upon creation (Dr ₹5,000.00).
  - Return #CRN-001 was credited to `CUST-001` upon creation (Cr ₹11,800.00).
  - The customer's net GL balance is: $\text{Dr } 5,000.00 - \text{Cr } 11,800.00 = -\text{₹}6,800.00$ ($\text{Cr ₹6,800.00}$).
  - Posting `Dr CUST-001 ₹5,000, Cr CUST-001 ₹5,000` is a redundant self-cancelling no-op.
  - Posting any revenue entry would corrupt the P&L by duplicating the return.

#### Subledger Impact:
- Inserts `CreditNoteAllocation(return_id=CRN-001, invoice_id=INV-0200, amount=5000.00)`.
- Invoice #INV-0200 outstanding: $\max(0.00, 5000.00 - 0.00 - 0.00 - 5000.00) = \mathbf{0.00}$ (`PAID`).
- Return #CRN-001 available unapplied credit: $11,800.00 - 5,000.00 = \mathbf{6,800.00}$.

---

### 3.3. Cash Refund Settlement
Customer requests a Cash refund of ₹2,000.00 from their remaining ₹6,800.00 credit balance.

| Entry # | Account | Account Role | Debit (₹) | Credit (₹) | Narration |
| :---: | :--- | :--- | :---: | :---: | :--- |
| 1 | `CUST-001` | Debtor Account | 2,000.00 | — | Customer Refund #REF-001 against CRN-001 |
| 2 | `CASH` | Asset (Liquid Funds) | — | 2,000.00 | Cash Payout #REF-001 |
| **TOTAL** | | | **2,000.00** | **2,000.00** | **Balanced** |

*Voucher Type:* `REFUND`  
*Reference:* `reference_type="CUSTOMER_REFUND"`, `reference_id=refund.id`  
*Outcome on General Ledger:* 
- Customer GL balance moves from $\text{Cr ₹6,800.00}$ to $\text{Cr ₹4,800.00}$ (Dr ₹2,000 reduces liability).
- Cash in hand decreases by ₹2,000.00.
*Outcome on Subledger:*
- Return available credit updates to $6,800.00 - 2,000.00 = \mathbf{4,800.00}$.

---

### 3.4. Bank Refund Settlement
Customer requests a Bank Transfer refund of ₹4,000.00 for the remainder of their credit.

| Entry # | Account | Account Role | Debit (₹) | Credit (₹) | Narration |
| :---: | :--- | :--- | :---: | :---: | :--- |
| 1 | `CUST-001` | Debtor Account | 4,000.00 | — | Customer Refund #REF-002 against CRN-001 |
| 2 | `HDFC_BANK` | Asset (Bank Account) | — | 4,000.00 | Bank Disbursement UTR #NEFT982734 |
| **TOTAL** | | | **4,000.00** | **4,000.00** | **Balanced** |

*Outcome on General Ledger:*
- Customer GL balance moves from $\text{Cr ₹4,800.00}$ to $\text{Cr ₹800.00}$.
- Bank balance decreases by ₹4,000.00.
*Outcome on Subledger:*
- Return available credit updates to $4,800.00 - 4,000.00 = \mathbf{800.00}$.

---

### 3.5. Reversal of Customer Refund
Bank transfer of ₹4,000.00 bounces or was entered in error. Operator reverses the refund.

| Entry # | Account | Account Role | Debit (₹) | Credit (₹) | Narration |
| :---: | :--- | :--- | :---: | :---: | :--- |
| 1 | `HDFC_BANK` | Asset (Bank Account) | 4,000.00 | — | Reversal of Refund #REF-002 (Bounced Transfer) |
| 2 | `CUST-001` | Debtor Account | — | 4,000.00 | Reinstating Customer Credit for REF-002 |
| **TOTAL** | | | **4,000.00** | **4,000.00** | **Balanced** |

*Outcome on General Ledger:*
- Customer GL balance restored to $\text{Cr ₹4,800.00}$.
- Bank balance restored by ₹4,000.00.
*Outcome on Subledger:*
- `CustomerRefund` row marked `status = "REVERSED"`.
- Return available credit restored from ₹800.00 to $\mathbf{4,800.00}$.

---

### 3.6. Reversal of Credit Application
Operator reverses the ₹5,000.00 credit allocation to Invoice #INV-0200.

#### General Ledger Impact:
- **No Journal Entry is Posted** (maintains symmetry with the original application).

#### Subledger Impact:
- `CreditNoteAllocation` row marked `status = "REVERSED"`.
- Invoice #INV-0200 outstanding: $\max(0.00, 5000.00 - 0.00 - 0.00 - 0.00) = \mathbf{5,000.00}$ (`UNPAID`).
- Return available credit: $4,800.00 + 5,000.00 = \mathbf{9,800.00}$.

---

## 4. Subledger vs General Ledger Reconciliation Proof

In `services/traditional_ar_ageing_service.py`, `reconcile_ar_ageing_with_gl()` reconciles the AR subledger against the General Ledger control accounts.

### 4.1. Current Formula (Prior to B2.4)
$$\text{Subledger Net AR} = \sum \text{Invoice Outstanding} - \sum \text{CustomerReceipt Unallocated Advances}$$
$$\text{GL Control AR} = \sum \text{Debtor Account Closing Balances}$$
$$\text{Discrepancy} = \text{Subledger Net AR} - \text{GL Control AR}$$

### 4.2. Updated Formula for Stage B2.4
To incorporate unapplied credit notes and refunds seamlessly without discrepancy:
$$\text{Subledger Net AR} = \sum \text{Invoice Outstanding} - \sum \text{CustomerReceipt Advances} - \sum \text{Unapplied Return Credits}$$

Where:
$$\text{Unapplied Return Credit} = G_{ret} - C_{applied\_orig} - \sum C_{applied\_other} - \sum C_{refunded}$$

---

### 4.3. Mathematical Reconciliation Proof Across All Lifecycle States

Let a customer experience the following complete transaction sequence:
1. **Invoice #1 issued:** Grand Total = ₹10,000.00 (Unpaid).
2. **Invoice #2 issued:** Grand Total = ₹5,000.00 (Unpaid).
3. **Receipt received:** ₹10,000.00 allocated to Invoice #1 (Invoice #1 is `PAID`).
4. **Sales Return on Invoice #1:** Goods returned worth ₹6,000.00.
   - $G_{ret} = 6,000.00$.
   - Pre-Return Outstanding of Invoice #1 = ₹0.00.
   - $C_{applied\_orig} = \min(0.00, 6,000.00) = \mathbf{0.00}$.
   - $C_{unapplied} = 6,000.00 - 0.00 = \mathbf{6,000.00}$ (Unapplied Store Credit).
5. **Credit Applied to Invoice #2:** ₹3,500.00 applied to Invoice #2.
   - $C_{applied\_other} = \mathbf{3,500.00}$.
   - Remaining unapplied credit = $6,000.00 - 3,500.00 = \mathbf{2,500.00}$.
6. **Cash Refund Paid:** ₹1,500.00 refunded in cash.
   - $C_{refunded} = \mathbf{1,500.00}$.
   - Remaining unapplied credit = $2,500.00 - 1,500.00 = \mathbf{1,000.00}$.

#### Step-by-Step State & Balance Reconciliation Table:

| Event | Invoice #1 Out | Invoice #2 Out | Unapplied Credit | Subledger Net AR | GL Debtor Balance | Discrepancy | Status |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 1. Inv #1 Issued | 10,000.00 | — | 0.00 | 10,000.00 | Dr 10,000.00 | 0.00 | **BALANCED** |
| 2. Inv #2 Issued | 10,000.00 | 5,000.00 | 0.00 | 15,000.00 | Dr 15,000.00 | 0.00 | **BALANCED** |
| 3. Receipt Paid | 0.00 | 5,000.00 | 0.00 | 5,000.00 | Dr 5,000.00 | 0.00 | **BALANCED** |
| 4. Return Issued | 0.00 | 5,000.00 | 6,000.00 | $5,000 - 6,000 = \mathbf{-1,000.00}$ | $\text{Dr } 5,000 - \text{Cr } 6,000 = \mathbf{-1,000.00}$ | 0.00 | **BALANCED** |
| 5. Credit Applied | 0.00 | 1,500.00 | 2,500.00 | $1,500 - 2,500 = \mathbf{-1,000.00}$ | $\mathbf{-1,000.00}$ (No GL change) | 0.00 | **BALANCED** |
| 6. Cash Refunded | 0.00 | 1,500.00 | 1,000.00 | $1,500 - 1,000 = \mathbf{+500.00}$ | $-1,000 + \text{Dr } 1,500 = \mathbf{+500.00}$ | 0.00 | **BALANCED** |

$$\text{Final Discrepancy} = \text{Subledger Net } (+500.00) - \text{GL Control } (+500.00) = \mathbf{0.00} \quad (\mathbf{BALANCED})$$

**Q.E.D.** The accounting architecture maintains 100% mathematical and financial fidelity across all states.
