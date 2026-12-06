# PHASE 2F.2C-4.5.0 — READ-ONLY AR AGEING & RECEIVABLES REPORTING ARCHITECTURE AUDIT
## Accounts Receivable (AR) Subledger, Historical Reconstruction & Ageing Diagnostic Audit

**Project:** Alpha Billing V2 / Anti-Matrix Billing V2  
**Milestone:** Phase 2F.2C-4.5.0 Read-Only AR Ageing Architecture Audit  
**Date:** 2026-11-26  
**Status:** AUDIT COMPLETED  
**Scope:** Strict Read-Only Audit of Traditional Billing AR Reporting Infrastructure  

---

## 1. EXECUTIVE SUMMARY

This audit establishes the architectural foundation for **Phase 2F.2C-4.5: AR Ageing & Receivables Reporting** in Traditional Billing.
Following the completion of C4.2 (Receipt Creation & Accounting Integration), C4.3 (Invoice Allocations), and C4.4 (Payment Status Lifecycle), Traditional Billing possesses:
1. Normalised sales invoices (`sales_invoices`, `sales_invoice_items`) with transactional payment status synchronization (`UNPAID`, `PARTIALLY PAID`, `PAID`, `CANCELLED`).
2. Robust customer receipt and allocation tracking (`customer_receipts`, `receipt_allocations`).
3. Authoritative double-entry General Ledger control accounts (Debtor asset ledgers, Cash, Bank, Discount Allowed).
4. Subledger dynamic outstanding calculation in `TraditionalPaymentService.get_customer_invoice_outstanding()`.

This audit evaluates the readiness of the data model, date mechanics, due-date handling, historical as-of date reconstruction capabilities, and GL subledger reconciliation to support enterprise-grade AR ageing and reporting.

---

## 2. SALES INVOICE ARCHITECTURE (SECTION 2.1)

### 2.1 Data Model & Authoritative Fields
- **ORM Model:** `SaleInvoice` (`db/traditional_models.py`, lines 386–443) mapped to `sales_invoices`.
- **Primary Financial Amount:** `grand_total` (`Numeric(12, 2)`). Represents the total invoice receivable amount payable by the customer (subtotal + CGST + SGST + IGST + round-off).
- **Payment Method:**
  - `CASH` / `BANK` / `UPI` / `CARD`: Billed and paid immediately at POS. Persisted with `status = 'PAID'` and zero outstanding.
  - `CREDIT`: Accounts receivable transaction requiring customer debtor account (`account_id`), debited to AR in GL, initialized with `status = 'UNPAID'`.
- **Date Fields:**
  - `vch_date`: Document voucher date (`String(20)`), formatted as `YYYY-MM-DD` or `DD-MM-YYYY`.
  - `created_at`: UTC timestamp of creation (`DateTime`).
- **Due Date Availability:**
  - `SaleInvoice` does **not** have a native `due_date` column in the SQLite schema (`traditional_migrations/versions/003_sales_voucher_sequences.py`).
  - In `voucher_print_service.py:249`, `due_date` is dynamically defaulted to `inv.vch_date`.
  - Production database schema modification is strictly prohibited. Therefore, due date must be derived using a clean business logic layer:
    $$\text{Due Date} = \text{vch\_date} + \text{Credit Period Days}$$
    where credit period defaults to $0$ days (net immediate / invoice-date ageing) or a configurable/parameterized credit term (e.g. 15, 30 days).
- **Document Status Lifecycle:**
  - `CANCELLED`, `VOID`, `REVERSED`: Excluded from active receivables calculations.
  - `UNPAID`, `PARTIALLY PAID`, `PAID`: Synchronized with actual allocation history.

---

## 3. CUSTOMER RECEIPT & ALLOCATION ARCHITECTURE (SECTION 2.2)

### 3.1 Data Model
- **`CustomerReceipt`:** Header record representing cash/bank inflow from customer.
  - `receipt_date`: Date of payment voucher (`DD-MM-YYYY` or `YYYY-MM-DD`).
  - `total_amount`: Gross receipt amount.
  - `allocated_amount`: Sum of principal allocations against invoices.
  - `unallocated_amount`: Unallocated advance balance available for future allocations.
  - `discount_amount`: Cash discount allowed to customer upon settlement.
  - `status`: `POSTED`, `REVERSED`, `CANCELLED`.
  - `journal_id`: FK to double-entry `journal_entries` header.
- **`ReceiptAllocation`:** Subledger mapping connecting a receipt to a specific invoice.
  - `receipt_id`: Reference to `customer_receipts.id`.
  - `invoice_id`: Reference to `sales_invoices.id`.
  - `allocated_amount`: Cash/bank amount applied against the invoice.
  - `discount_amount`: Discount applied against the invoice.
  - Check constraints ensure `allocated_amount > 0` and `discount_amount >= 0`.

### 3.2 Allocation Effective Amount
The effective settlement against an invoice $I$ is:
$$\text{Settlement}(I) = \sum \big( A.\text{allocated\_amount} + A.\text{discount\_amount} \big) \quad \forall \; A \in \text{Allocations}(I) \; \text{where} \; A.\text{receipt}.\text{status} = \text{'POSTED'}$$

---

## 4. C4.4 PAYMENT LIFECYCLE RECAP (SECTION 2.3)

The C4.4 milestone established:
1. `derive_invoice_payment_status()`: Computes `UNPAID`, `PARTIALLY PAID`, `PAID`, or document status.
2. `synchronize_invoice_payment_status()`: Synchronizes `SaleInvoice.status` atomically in the write transaction upon:
   - Receipt creation with allocations (`create_customer_receipt`).
   - Advance receipt allocation (`allocate_customer_receipt`).
   - Managerial receipt reversal (`reverse_customer_receipt`).
3. `get_sale_invoice()`: Returns real-time settlement metadata: `payment_status`, `total_allocated`, `total_discount`, `outstanding_amount`, and `is_settled`.

---

## 5. EXISTING RECONCILIATION & REPORTING INFRASTRUCTURE (SECTION 2.4)

### 5.1 Reusable Subsystems
- **`TraditionalAccountingService.get_general_ledger()`:**
  - Computes complete chronological customer ledger statements with opening balance, period debits, period credits, and running closing balances as of any date range (`start_date`, `end_date`).
- **`TraditionalAccountingService.get_receivables_report()`:**
  - Returns customer-level GL receivables summary across all `Debtor` accounts.
- **`TraditionalPaymentService.get_customer_invoice_outstanding()`:**
  - Authoritative query for single invoice outstandings.
- **`TraditionalFinancialReconciliationService.reconcile_customer_ar()`:**
  - Compares GL debtor control account closing balances against subledger invoice outstandings and unallocated advances.

---

## 6. GAPS IDENTIFIED FOR AR AGEING

| Component | Current State | Required State in C4.5 |
|---|---|---|
| **As-of Date Invoice Outstanding** | `get_customer_invoice_outstanding()` only calculates current live balance. | Must accept optional `as_of_date` and filter out allocations occurring after cutoff. |
| **Historical Invoices Filter** | Retrieves all invoices regardless of cutoff date. | Must filter `vch_date <= as_of_date` so future invoices are excluded from historical AR. |
| **Ageing Buckets Engine** | No central service calculates overdue days or ageing buckets. | Implement `TraditionalARAgeingService` computing deterministic overdue days and buckets. |
| **Overdue Classification** | No automated overdue filtering. | Implement overdue-only query filtering $\text{Days Overdue} > 0$ and $\text{Outstanding} > 0$. |
| **AR Reports Suite** | Only high-level GL receivables report existed. | Implement: 1. AR Summary, 2. Customer-wise AR, 3. Invoice-wise Ageing, 4. Overdue Receivables, 5. Customer Statement. |

---

## 7. PROPOSED BUSINESS RULES FOR AR AGEING

### 7.1 Outstanding Balance Formula as of Cutoff Date
For an invoice $I$ and cutoff date $T_{\text{as\_of}}$:
1. **Invoice Eligibility:**
   $$\text{Normalize}(I.\text{vch\_date}) \le \text{Normalize}(T_{\text{as\_of}})$$
   $$I.\text{status} \notin (\text{'CANCELLED'}, \text{'VOID'}, \text{'REVERSED'})$$
2. **Effective Settlements as of Cutoff:**
   $$\text{Allocations as of } T_{\text{as\_of}} = \sum \big( A.\text{allocated\_amount} + A.\text{discount\_amount} \big)$$
   where $A.\text{receipt}.\text{company\_id} == I.\text{company\_id}$, $A.\text{receipt}.\text{status} == \text{'POSTED'}$, and:
   $$\text{Normalize}(A.\text{receipt}.\text{receipt\_date}) \le \text{Normalize}(T_{\text{as\_of}})$$
3. **Outstanding Balance as of Cutoff:**
   $$\text{Outstanding}(I, T_{\text{as\_of}}) = \max\big(0.00, I.\text{grand\_total} - \text{Allocations as of } T_{\text{as\_of}}\big)$$

### 7.2 Ageing Date & Overdue Calculation
- **Due Date:** $\text{Due Date} = \text{vch\_date} + \text{credit\_days}$ (default $\text{credit\_days} = 0$, so $\text{Due Date} = \text{vch\_date}$).
- **Days Overdue:**
  $$\text{Days Overdue} = \text{Normalize}(T_{\text{as\_of}}) - \text{Normalize}(\text{Due Date})$$
- **Ageing Classification Buckets:**
  - `CURRENT`: $\text{Days Overdue} \le 0$ ("Current / Not Yet Due")
  - `1_TO_30`: $1 \le \text{Days Overdue} \le 30$ ("1–30 Days Overdue")
  - `31_TO_60`: $31 \le \text{Days Overdue} \le 60$ ("31–60 Days Overdue")
  - `61_TO_90`: $61 \le \text{Days Overdue} \le 90$ ("61–90 Days Overdue")
  - `OVER_90`: $\text{Days Overdue} \ge 91$ ("90+ Days Overdue")

### 7.3 Multi-Tenant & Customer Isolation
- All queries strictly enforce `company_id` matching on both `sales_invoices` and `customer_receipts`.
- Customer accounts must match `account_id` on the invoice.

---

## 8. IMPLEMENTATION PLAN

1. **Step 1: Enhance `TraditionalPaymentService.get_customer_invoice_outstanding`:**
   Add `as_of_date: Optional[str] = None` parameter, filtering allocations where `_normalize_date(CustomerReceipt.receipt_date) <= norm_as_of`.
2. **Step 2: Build `TraditionalARAgeingService` (`services/traditional_ar_ageing_service.py`):**
   - Implement core ageing calculation methods:
     - `get_ar_summary(company_id, as_of_date, branch_id, credit_days)`
     - `get_customer_wise_ar(company_id, as_of_date, branch_id, customer_id, credit_days)`
     - `get_invoice_wise_ageing(company_id, as_of_date, branch_id, customer_id, credit_days, overdue_only)`
     - `get_overdue_receivables(company_id, as_of_date, branch_id, customer_id, credit_days)`
     - `get_customer_statement(company_id, customer_id, start_date, end_date)`
     - `reconcile_ar_ageing_with_gl(company_id, as_of_date)`
3. **Step 3: Expose Read-Only Bridge in `desktop/web_bridge.py`:**
   - Add IPC pyqtSlots for AR summary, customer-wise AR, invoice ageing, overdue list, and customer statement.
4. **Step 4: Author Dedicated Automated Tests:**
   - Create `tests/traditional/test_phase_2f2c4_5_ar_ageing.py` covering all required scenarios.
5. **Step 5: Full Regression & Safety Verification:**
   - Execute all traditional test suites; verify production database hashes.
