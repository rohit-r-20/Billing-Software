# PHASE 2F.2C-4.6.0 — AR RECONCILIATION, FINANCIAL CONTROLS & EXCEPTION DETECTION ARCHITECTURE AUDIT
## Read-Only Architectural Review, Risk Analysis, Control Specification & Implementation Blueprint

**Project:** Alpha Billing V2 / Anti-Matrix Billing V2  
**Milestone:** Phase 2F.2C-4.6.0 Architecture Audit Gate  
**Date:** 2026-11-28  
**Status:** COMPLETE — READY FOR CONTROL DESIGN & IMPLEMENTATION  

---

## 1. EXECUTIVE SUMMARY & AUDIT SCOPE

Phase 2F.2C-4.5 established the core Accounts Receivable (AR) Ageing and Receivables Reporting foundation, including dynamic As-of Date calculation, ageing bucket categorization, customer-wise and invoice-wise reports, and high-level AR-to-GL parity verification.

Phase 2F.2C-4.6 is authorized to design and construct the **AR Financial Control & Exception Detection Layer**. 

### Explicit Non-Goals:
- This is **NOT** a rebuild of AR ageing (`TraditionalARAgeingService` remains the authoritative source for ageing buckets).
- This is **NOT** a redesign of Customer Receipts or Receipt Allocations (`TraditionalPaymentService` remains the transactional mutation engine).
- This is **NOT** a rebuild of the General Ledger (`TraditionalAccountingService` remains the double-entry accounting engine).
- This is **NOT** an automated data-repair or silent mutation tool (the control layer is strictly **read-only and diagnostic**).

### Core Objective:
Establish a deterministic, auditable, and traceable financial control framework that inspects sales invoices, customer receipts, receipt allocations, and accounting journals to detect data integrity anomalies, reconciliation variances, allocation violations, and cross-tenant contamination without mutating any financial records.

---

## 2. EXISTING ARCHITECTURE REVIEW

### 2.1 C4.5 AR Ageing Service (`TraditionalARAgeingService`)
- **Location:** `services/traditional_ar_ageing_service.py`
- **Capabilities Present:**
  - `get_ar_summary()`: Summarizes total receivables, overdue totals, customer and invoice counts, and aging buckets (`CURRENT`, `1_TO_30`, `31_TO_60`, `61_TO_90`, `OVER_90`).
  - `get_customer_wise_ar()`: Groups outstanding balances by customer debtor account.
  - `get_invoice_wise_ageing()`: Lists individual invoices with calculated due dates, days overdue, and aging buckets.
  - `get_overdue_receivables()`: Filtered subset where `days_overdue > 0` and `outstanding > 0`.
  - `get_customer_statement()`: Chronological ledger of invoices and receipts with running balance.
  - `reconcile_ar_ageing_with_gl()`: Basic high-level comparison between Subledger Net AR ($\sum \text{Invoice Outstanding} - \sum \text{Unallocated Advances}$) and GL Sundry Debtors closing balance.
- **Identified Gaps:**
  - `reconcile_ar_ageing_with_gl()` only identifies if a net variance exists; it does not classify *why* a variance exists (e.g. missing journal, unposted receipt, cross-customer allocation, unbalanced journal).
  - No detailed invoice-level or allocation-level structural validation (e.g. cross-company allocations, orphaned allocations, invalid statuses).
  - AR Ageing is optimized for reporting, not diagnostic exception detection.

### 2.2 Customer Receipt Architecture (`CustomerReceipt` & `TraditionalPaymentService`)
- **Location:** `db/traditional_models.py` (lines 920–1010) & `services/traditional_payment_service.py`
- **Authoritative Fields & Constraints:**
  - `CustomerReceipt` has `total_amount`, `allocated_amount`, `unallocated_amount`, `discount_amount`, `journal_id`, `status` (`POSTED`, `REVERSED`, `CANCELLED`).
  - Check constraints enforce: `total_amount > 0`, `allocated_amount >= 0`, `unallocated_amount >= 0`, `discount_amount >= 0`.
- **Potential Failure Modes & Vulnerabilities:**
  - `total_amount != allocated_amount + unallocated_amount`: If a manual script, legacy migration, or failed transaction wrote inconsistent amounts.
  - `journal_id is None` for a `POSTED` receipt: Receipt exists in subledger but was never posted to the General Ledger.
  - `status == 'REVERSED'` but no reversal journal entry exists: Subledger shows reversed, but GL still holds the original debit to Cash/Bank and credit to Debtors.
  - `unallocated_amount > 0` on a receipt whose allocations actually consume the full total.

### 2.3 Receipt Allocation Architecture (`ReceiptAllocation`)
- **Location:** `db/traditional_models.py` (lines 982–1010)
- **Authoritative Fields & Constraints:**
  - `ReceiptAllocation` links `receipt_id` $\to$ `CustomerReceipt` and `invoice_id` $\to$ `SaleInvoice`.
  - Unique constraint `uq_ralloc_receipt_invoice` prevents duplicate allocation records for the same receipt and invoice.
- **Potential Failure Modes & Vulnerabilities:**
  - **Cross-Customer Allocation:** `receipt.customer_account_id != invoice.account_id`. A payment from Customer A is erroneously applied to Customer B's invoice.
  - **Cross-Company Allocation:** `receipt.company_id != invoice.company_id`. A multi-tenant leak where Company 1's cash pays Company 2's invoice.
  - **Over-Allocation:** $\sum \text{Allocated Amount} > \text{Receipt Total Amount}$, or $\sum \text{Allocated Amount} + \text{Discount} > \text{Invoice Grand Total}$.
  - **Orphan Allocations:** Allocations where the receipt or invoice was hard-deleted or corrupted.

### 2.4 Sales Invoice Architecture (`SaleInvoice` & `TraditionalProductService`)
- **Location:** `db/traditional_models.py` (lines 386–440)
- **Authoritative Fields & Constraints:**
  - `SaleInvoice` has `grand_total`, `subtotal`, `status` (`UNPAID`, `PARTIALLY PAID`, `PAID`, `CANCELLED`, `VOID`, `REVERSED`, `DRAFT`), `account_id` (foreign key to `accounts.id`).
- **Potential Failure Modes & Vulnerabilities:**
  - **Missing Customer Account:** `account_id is None` on a credit sales invoice, leaving it unattached to any debtor in the GL.
  - **Payment Status Inconsistency:** Invoice status is `PAID` but calculated dynamic outstanding $> 0.00$, or status is `UNPAID` but allocations fully settle the invoice.
  - **Cancelled Invoice with Active Settlements:** `status == 'CANCELLED'` but active `ReceiptAllocation` records exist from `POSTED` receipts.
  - **Negative Calculated Outstanding:** Grand total is less than sum of allocations and discounts.

### 2.5 General Ledger Architecture (`JournalEntry` & `JournalEntryLine`)
- **Location:** `db/traditional_models.py` (lines 818–885) & `services/traditional_accounting_service.py`
- **Authoritative Fields & Rules:**
  - Double-entry balance invariant: $\sum \text{Debits} == \sum \text{Credits}$ for every `JournalEntry`.
  - Sundry Debtors control account aggregates all debtor transactions.
- **Potential Failure Modes & Vulnerabilities:**
  - Unbalanced journal entry ($\sum \text{Debits} \ne \sum \text{Credits}$).
  - Journal entry referencing the wrong company or an inactive account.
  - Credit sales invoice without a corresponding sales journal entry in `journal_entries`.
  - Reversal journal missing or with voucher date preceding the original voucher date.

---

## 3. AR CONTROL FRAMEWORK DEFINITION

The C4.6 control layer will organize controls into 6 functional areas:

```
+-----------------------------------------------------------------------------------+
|                        CENTRALIZED AR CONTROL SERVICE                             |
|                        (TraditionalARControlService)                              |
+-----------------------------------------------------------------------------------+
         |                  |                 |                  |                 |
         v                  v                 v                  v                 v
   [ 1. INVOICE ]    [ 2. RECEIPT ]   [ 3. ALLOCATION ]   [ 4. OUTSTANDING ] [ 5. GL PARITY ]
     INTEGRITY          INTEGRITY         INTEGRITY           INTEGRITY        & REVERSALS
         |                  |                 |                  |                 |
         +------------------+-----------------+------------------+-----------------+
                                    |
                                    v
                     +------------------------------+
                     |  STANDARDIZED EXCEPTION DTO  |
                     |  - Code                      |
                     |  - Category                  |
                     |  - Severity (Critical..Info) |
                     |  - Financial Impact ($)      |
                     |  - Entity References (UUIDs) |
                     |  - Resolution Guidance       |
                     +------------------------------+
```

### 3.1 Invoice Integrity Controls
1. `INV_MISSING_CUSTOMER`: Invoice lacks a valid customer account (`account_id is None` or invalid).
2. `INV_INVALID_FINANCIAL_VALUES`: Invoice has negative amounts or arithmetic mismatches between subtotal, taxes, and grand total.
3. `INV_INVALID_STATUS`: Invoice status is not in recognized lifecycle values.
4. `INV_STATUS_MISMATCH`: Persisted status (`UNPAID`, `PARTIALLY PAID`, `PAID`) does not match authoritative calculation.
5. `INV_CANCELLED_ACTIVE_ALLOC`: Cancelled/Void/Reversed invoice has active allocations from POSTED receipts.
6. `INV_DUPLICATE_REFERENCE`: Duplicate voucher number or sequence within the company/branch/fy scope.

### 3.2 Receipt Integrity Controls
1. `RCPT_MISSING_CUSTOMER`: Receipt lacks valid customer account reference.
2. `RCPT_INVALID_DEPOSIT_ACCOUNT`: Receipt deposit account is missing, inactive, or not Cash/Bank.
3. `RCPT_INVALID_AMOUNT`: Receipt `total_amount <= 0` or negative unallocated amount.
4. `RCPT_BALANCE_MISMATCH`: Receipt `total_amount != allocated_amount + unallocated_amount`.
5. `RCPT_REVERSED_NO_JOURNAL`: Receipt marked `REVERSED` but lacks reversing journal entry.
6. `RCPT_INCOMPLETE_ACCOUNTING`: Receipt marked `POSTED` but has no corresponding journal entry (`journal_id is None`).
7. `RCPT_DUPLICATE_REFERENCE`: Duplicate voucher number for receipt in the same company/financial year.

### 3.3 Allocation Integrity Controls
1. `ALLOC_INVALID_INVOICE`: Allocation references non-existent invoice.
2. `ALLOC_INVALID_RECEIPT`: Allocation references non-existent receipt.
3. `ALLOC_CROSS_COMPANY`: Receipt and invoice belong to different companies.
4. `ALLOC_CROSS_CUSTOMER`: Receipt customer does not match invoice customer.
5. `ALLOC_EXCEEDS_RECEIPT`: Sum of allocations for a receipt exceeds receipt total amount.
6. `ALLOC_EXCEEDS_INVOICE`: Sum of allocations + discounts for an invoice exceeds grand total.
7. `ALLOC_ORPHAN`: Allocation record missing foreign key counterpart.
8. `ALLOC_DUPLICATE`: Multiple active allocations between the same receipt and invoice.

### 3.4 AR Outstanding Controls
1. `AR_NEGATIVE_OUTSTANDING`: Calculated invoice outstanding balance is negative.
2. `AR_OUTSTANDING_EXCEEDS_TOTAL`: Calculated outstanding balance exceeds grand total.
3. `AR_SETTLED_WITH_OUTSTANDING`: Invoice marked PAID or settled but has positive remaining balance.
4. `AR_CUSTOMER_INVOICE_TOTAL_MISMATCH`: Customer debtor balance in subledger does not equal sum of individual invoice outstandings.

### 3.5 AR Subledger vs GL Controls
1. `GL_AR_SUBLEDGER_MISMATCH`: Subledger Net AR does not equal GL Sundry Debtors closing balance.
2. `GL_AR_UNBALANCED_JOURNAL`: Sales or receipt journal where debits do not equal credits.
3. `GL_AR_MISSING_JOURNAL`: Credit sales invoice or posted receipt lacks accounting journal entry.
4. `GL_AR_CROSS_COMPANY_JOURNAL`: Journal entry associated with foreign company.
5. `GL_AR_PERIOD_CLOSED`: Transaction dated in a closed accounting period.

### 3.6 Reversal Integrity Controls
1. `REV_RECEIPT_NO_REASON`: Receipt reversed without documented reversal reason.
2. `REV_DATE_INCONSISTENCY`: Reversal journal voucher date is earlier than original receipt date.
3. `REV_JOURNAL_UNBALANCED`: Reversing compensating journal has unbalanced debits/credits.

---

## 4. EXCEPTION CLASSIFICATION & SEVERITY SCHEMA

### 4.1 Severity Matrix
| Severity | Definition | Examples |
|---|---|---|
| **CRITICAL** | Severe financial violation, data corruption risk, cross-tenant leakage, or illegal double-entry imbalance. Immediate remediation required. | Cross-company allocation, unbalanced GL journal, negative outstanding balance, active allocations on cancelled invoice. |
| **HIGH** | Major financial reporting discrepancy or settlement inconsistency affecting balance sheet or customer balances. | Cross-customer allocation, status mismatch (marked PAID but unpaid), missing GL journal for posted receipt, allocation exceeding invoice amount. |
| **MEDIUM** | Structural or arithmetic discrepancy within subledger that does not corrupt GL but causes reconciliation noise. | Receipt balance mismatch (`total != allocated + unallocated`), credit invoice missing customer account mapping, customer total subledger mismatch. |
| **LOW** | Minor audit trail omission or non-blocking defect. | Reversal without documented reason, minor rounding discrepancy (< ₹0.05). |
| **INFORMATIONAL** | Informational diagnostic notice for normal operational verification. | Zero-balance invoice, fully settled receipt with zero advance, balanced reconciliation confirmation. |

### 4.2 Standardized Exception DTO
Each exception emitted by the control service conforms to:
```python
{
    "exception_id": str,          # Deterministic identifier: EXC-{CATEGORY}-{CODE}-{ENTITY_ID}
    "code": str,                  # Machine-readable stable code (e.g. ALLOC_CROSS_CUSTOMER)
    "category": str,              # INVOICE, RECEIPT, ALLOCATION, OUTSTANDING, GL_RECONCILIATION, REVERSAL
    "severity": str,              # CRITICAL, HIGH, MEDIUM, LOW, INFORMATIONAL
    "company_id": str,            # Tenant ID
    "customer_id": Optional[str], # Associated customer debtor ID
    "customer_name": Optional[str],
    "invoice_id": Optional[str],
    "voucher_number": Optional[str],
    "receipt_id": Optional[str],
    "receipt_voucher_number": Optional[str],
    "allocation_id": Optional[str],
    "journal_id": Optional[str],
    "detection_date": str,        # YYYY-MM-DD
    "transaction_date": Optional[str],
    "description": str,           # Plain-English explanation
    "financial_impact": str,      # Decimal string of monetary value involved
    "expected_value": Optional[str],
    "actual_value": Optional[str],
    "related_record_ids": List[str],
    "resolution_guidance": str,   # Actionable remediation advice
    "detection_status": "DETECTED"
}
```

---

## 5. SERVICE ARCHITECTURE & REUSE PLAN

To adhere strictly to architectural reuse and prevent circular dependencies:
1. Create `TraditionalARControlService` in `services/traditional_ar_control_service.py`.
2. Inject dependencies:
   - `TraditionalDatabaseManager` (session management)
   - `TraditionalPaymentService` (authoritative outstanding and status derivations)
   - `TraditionalAccountingService` (GL ledger, period validation, journal inspection)
   - `TraditionalARAgeingService` (ageing bucket calculations, customer AR aggregation)
   - `TraditionalFinancialReconciliationService` (GL balance reconciliation foundation)
3. Ensure all service operations run within **read-only database sessions** (`db.read_session_scope()`).
4. Financial impact calculations must use Python's `Decimal` with `ROUND_HALF_UP`—never binary floats.
5. Implement non-double-counting logic in summary aggregations: when multiple exceptions stem from the same underlying transaction (e.g. an allocation exceeding an invoice also causing a status mismatch), report the discrete exceptions while deduplicating the monetary exposure in `total_financial_impact`.

---

## 6. IPC & UI INTEGRATION PLAN

1. **Web Bridge (`desktop/web_bridge.py`):**
   - Add slots 59–64:
     - `traditional_getARControlSummary(params_json)`
     - `traditional_getInvoiceIntegrityReport(params_json)`
     - `traditional_getReceiptIntegrityReport(params_json)`
     - `traditional_getAllocationIntegrityReport(params_json)`
     - `traditional_getARToGLControlReport(params_json)`
     - `traditional_runFullARDiagnostics(params_json)`
   - All slots enforce session authentication and company isolation.
2. **Desktop UI Integration:**
   - Enhance the Traditional Billing navigation and `#view-customer-outstanding` workspace or add an AR Controls Tab with:
     - Control Health Indicator (Clean / Discrepancies Found).
     - Severity Breakdown Badges (`Critical`, `High`, `Medium`, `Low`).
     - Exception category filter dropdown.
     - Search & customer filter.
     - Responsive, paginated diagnostic table with drill-down record IDs and resolution guidance tooltips.
     - Strict read-only presentation (zero direct mutation triggers).

---

## 7. VERIFICATION & SAFETY READINESS GATE

- **Production Database Hashes Checked:** Both `data/anti_matrix_billing.db` and `data/traditional_billing.db` verified.
- **Production Migrations:** Zero authorized or required.
- **Fast Billing Decoupling:** Fast Billing strictly isolated and untouched.
- **Test Strategy:** Dedicated test suite `tests/traditional/test_phase_2f2c4_6_ar_controls.py` covering all 6 exception categories with synthetic corrupted states in disposable databases, followed by full 282+ regression run.

**Audit Status:** APPROVED — Proceed to Gate B (Implementation).
