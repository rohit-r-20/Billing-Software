# PHASE 2F.2C-4.7.0 — CUSTOMER CREDIT MANAGEMENT & RECEIVABLES RISK CONTROLS ARCHITECTURE AUDIT
## Read-Only Architectural Audit, Financial Authority Analysis, Policy Framework & Implementation Specification

**Project:** Alpha Billing V2 / Anti-Matrix Billing V2  
**Milestone:** Phase 2F.2C-4.7 Customer Credit Management & Receivables Risk Controls  
**Gate:** Gate A — Read-Only Architecture Audit  
**Date:** 2026-11-28  
**Status:** AUDIT COMPLETED — PENDING IMPLEMENTATION AUTHORIZATION  
**Audit Type:** Strict Read-Only Architectural & Financial Survey  

---

## 1. EXECUTIVE SUMMARY

Phase 2F.2C-4.7 addresses Customer Credit Management and Receivables Risk Controls in Traditional Billing.

Following the acceptance of C4.1 through C4.6, the Traditional Billing module has established:
- Relational sales invoice persistence with normalized items (`SaleInvoice`, `SaleInvoiceItem`).
- Dual-entry General Ledger journal integration (`JournalEntry`, `JournalEntryLine`).
- Dynamic stock deduction and stock movement ledger (`StockMovement`).
- Accounts Receivable receipt and allocation foundation (`CustomerReceipt`, `ReceiptAllocation`).
- Authoritative invoice payment status lifecycles (`UNPAID`, `PARTIALLY_PAID`, `PAID`).
- Point-in-time AR ageing with dynamic bucket categorization (`CURRENT`, `1_TO_30`, `31_TO_60`, `61_TO_90`, `OVER_90`).
- Comprehensive read-only AR financial controls and exception detection (`TraditionalARControlService`).

The objective of C4.7 is to design and implement a customer credit management system that assesses customer credit exposure, enforces credit limits and terms, and prevents or appropriately flags sales exceeding credit policies without disrupting normal cash workflows or modifying existing financial records.

In strict compliance with milestone safety directives:
1. **Read-Only Gate:** This audit is strictly non-destructive. Zero production rows were written; zero production migrations were executed; zero existing source files were modified.
2. **Production Database Hashes Verified:**
   - `data/anti_matrix_billing.db`: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (100% Invariant Match)
   - `data/traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (100% Invariant Match)
3. **Alembic Revision Pinned:** `traditional_alembic_version` is pinned at `009_merge_config_and_payments`.

---

## 2. CUSTOMER MASTER ARCHITECTURE AUDIT

### 2.1 Existing Customer Representation
In Traditional Billing, customer entities are not stored in a separate disconnected table; they are unified ledger accounts modeled by the `Account` class in `db/traditional_models.py`:
```python
class Account(TraditionalBase):
    __tablename__ = "accounts"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    company_id = Column(String(36), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    code = Column(String(50), nullable=False)  # e.g., 'CUS-000001'
    name = Column(String(100), nullable=False)
    account_type = Column(String(30), nullable=False)  # 'Debtor', 'Creditor', 'Cash', 'Bank', 'Both', etc.
    phone = Column(String(20), nullable=True)
    email = Column(String(100), nullable=True)
    address = Column(Text, nullable=True)
    gstin = Column(String(15), nullable=True)
    state = Column(String(50), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(UTCDateTime, default=utc_now, nullable=False)
    updated_at = Column(UTCDateTime, default=utc_now, onupdate=utc_now, nullable=True)
```
- **Classification:** Customers have `account_type == "Debtor"` (or `"Both"` for entities that act as both customer and vendor).
- **Group Association:** Through `AccountGroupMapping`, debtors belong to the `Sundry Debtors` group (`GRP_SUNDRY_DEBTORS`) with `account_nature == "ASSET"`.
- **Management Service:** `TraditionalCustomerService` (`services/traditional_customer_service.py`) handles sequential unique code generation (`CUS-000001`), searching, listing, creation, and editing under a tenant isolation lock.

### 2.2 Customer Master Gap Analysis
1. **Missing Credit Limits:** The `accounts` table contains NO `credit_limit` column.
2. **Missing Payment Terms:** The `accounts` table contains NO `credit_days` or `payment_terms` column.
3. **Missing Risk Controls:** The `accounts` table contains NO `is_credit_eligible`, `is_credit_hold`, or `hold_reason` flags.
4. **UI Gap:** The Account Master interface (`#form-account-master` in `index.html`) captures tax and contact details, but has no controls to inspect or update credit parameters.

---

## 3. SALES INVOICE & AR EXPOSURE AUTHORITY AUDIT

### 3.1 Sales Invoice Lifecycle & Payment Methods
In `services/traditional_product_service.py`, sales invoices are saved via `save_sale_invoice()`:
- `payment_method == "CASH"`: Invoice is immediately marked `status = "PAID"`. Cash sales do not create debtor receivable obligations and do not consume customer credit.
- `payment_method == "CREDIT"`:
  - Requires a registered customer account (`account_id`).
  - Account must exist and have `is_active == True`.
  - Invoice is created with `status = "UNPAID"`.
  - Creates a debit entry in the General Ledger against `Sundry Debtors` and credits `Sales Accounts` and `GST Output Tax Accounts`.
  - Becomes financially relevant for Accounts Receivable from the exact microsecond of database commit.

### 3.2 Authoritative Receivables & Exposure Calculation
Credit exposure must be derived strictly from authoritative financial records:
1. **Gross Invoice Outstanding (`TraditionalPaymentService.get_customer_invoice_outstanding`):**
   $$\text{Invoice Outstanding} = \max\big(0.00, \text{Grand Total} - \text{Valid Posted Allocations} - \text{Valid Discounts}\big)$$
   Excludes allocations from `REVERSED` or `CANCELLED` receipts.
2. **Unallocated Advance Receipts (`TraditionalPaymentService.get_customer_outstanding`):**
   Customer advance receipts with `status == "POSTED"` and `unallocated_amount > 0` represent customer funds held by the business.
3. **Subledger Net AR Exposure:**
   $$\text{Current Net Exposure} = \max\left(0.00, \sum_{\text{invoices}} \text{Invoice Outstanding} - \sum_{\text{receipts}} \text{Unallocated Advance}\right)$$
4. **General Ledger Parity:**
   Subledger Net Exposure reconciles directly with the closing debit balance of the customer's account in `Sundry Debtors` (`GL_AR_SUBLEDGER_MISMATCH` check in `TraditionalARControlService`).

---

## 4. BILLING WORKFLOW & CREDIT CHECKPOINT INTEGRATION

### 4.1 Sales Voucher Checkout Workflow
In `app.js` and `desktop/web_bridge.py`:
1. **Party Selection (`#vch-party-input`):**
   - If Party is `"CASH"` / `"DIRECT CUSTOMER"`, treated as direct cash billing.
   - If Party is a registered debtor, resolves `account_id` from `cachedAccountsList`.
2. **Save Sales Voucher (`traditional_saveSaleInvoice`):**
   - In `TraditionalProductService.save_sale_invoice()` (lines 1195–1206):
     ```python
     if is_credit_sale:
         if not customer_account_id:
             raise ValueError("Credit sale requires a customer debtor account_id.")
         cust_acc = session.scalar(
             select(Account).where(and_(Account.company_id == company_id, Account.id == customer_account_id))
         )
         if not cust_acc:
             raise ValueError(f"Customer debtor account '{customer_account_id}' not found.")
         if not cust_acc.is_active:
             raise ValueError(f"Customer account '{cust_acc.name}' is inactive and cannot be billed.")
     ```
3. **Checkpoint Integration Opportunity:**
   Right after validating `cust_acc.is_active`, the system can invoke the credit policy engine before voucher sequence allocation and before invoice persistence.

---

## 5. AUDIT INFRASTRUCTURE & TRACEABILITY AUDIT

Traditional Billing contains a standardized, high-performance audit ledger in `db/traditional_models.py`:
```python
class AuditLog(TraditionalBase):
    __tablename__ = "audit_logs"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    company_id = Column(String(36), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(36), nullable=True)
    event_type = Column(String(50), nullable=False)
    entity_type = Column(String(50), nullable=False)
    entity_id = Column(String(36), nullable=True)
    payload_json = Column(Text, nullable=True)
    created_at = Column(UTCDateTime, default=utc_now, nullable=False)
```
- Used across product sales, payment receipts, accounting periods, and company setups.
- **Traceability for Credit Events:**
  - `CREDIT_LIMIT_SET`: Initial creation or modification of customer credit limit.
  - `CREDIT_HOLD_TOGGLED`: Applying or releasing credit hold with justification.
  - `CREDIT_OVERRIDE_GRANTED`: Recording authorized supervisor override on an exceeded sale.
- **Decision:** No duplicate audit subsystems are needed. `AuditLog` provides 100% auditable history.

---

## 6. PROPOSED CREDIT POLICY & MATHEMATICAL FORMULATION

### 6.1 Credit Limit Semantics
- **Zero Limit (`credit_limit == 0.00`, `is_credit_eligible == False`):** Strict **Cash-Only**. Credit sales are not permitted.
- **Zero Limit (`credit_limit == 0.00`, `is_credit_eligible == True`):** **Zero Credit Headroom**. Customer can be billed on credit only via authorized override.
- **Positive Limit (`credit_limit > 0.00`):** Standard revolving credit limit.
- **Unlimited Credit (`credit_limit == -1` or `None` with `is_credit_eligible == True`):** Uncapped credit limit for trusted government/corporate institutions.

### 6.2 Credit Terms & Ageing Integration
- `credit_days`: Default payment terms (e.g. 0, 7, 15, 30, 45, 60 days).
- Invoices calculate individual due dates: $\text{Due Date} = \text{vch\_date} + \text{credit\_days}$.
- If an existing unpaid invoice exceeds its due date by more than a configurable policy threshold (e.g. > 60 days overdue), the customer is flagged as `OVERDUE_RESTRICTED`.

### 6.3 Formulae & Metric Calculations
Given a customer with `credit_limit`, `is_credit_eligible`, and `is_credit_hold`:
1. **Outstanding Receivables:**
   $$\text{Gross Outstanding} = \sum_{i \in \text{Unpaid Invoices}} \text{Outstanding}(i)$$
2. **Advances:**
   $$\text{Advances} = \sum_{r \in \text{Posted Receipts}} \text{Unallocated Amount}(r)$$
3. **Net Exposure:**
   $$\text{Net Exposure} = \max\big(0.00, \text{Gross Outstanding} - \text{Advances}\big)$$
4. **Available Credit:**
   $$\text{Available Credit} = \begin{cases} \infty & \text{if Unlimited} \\ \text{Credit Limit} - \text{Net Exposure} & \text{otherwise} \end{cases}$$
5. **Credit Utilization:**
   $$\text{Utilization \%} = \begin{cases} 0.0\% & \text{if Unlimited or Credit Limit } \le 0 \\ \min\left(100.0, \frac{\text{Net Exposure}}{\text{Credit Limit}} \times 100\right) & \text{otherwise} \end{cases}$$
6. **Proposed Sale Evaluation:**
   $$\text{Projected Exposure} = \text{Net Exposure} + \text{New Invoice Amount}$$
   $$\text{Projected Available} = \text{Credit Limit} - \text{Projected Exposure}$$

### 6.4 Deterministic Risk Hierarchy
1. **`CREDIT_HOLD` (CRITICAL - Red):** Customer is manually locked on administrative hold.
2. **`CASH_ONLY` (CRITICAL - Red):** Customer is marked ineligible for credit sales (`is_credit_eligible == False`).
3. **`OVERDUE_RESTRICTED` (HIGH - Red):** Customer has invoices overdue beyond grace period.
4. **`CREDIT_EXCEEDED` (HIGH - Red):** $\text{Net Exposure} > \text{Credit Limit}$ (or projected sale exceeds limit).
5. **`CREDIT_LIMIT_REACHED` (MEDIUM - Orange):** $\text{Net Exposure} == \text{Credit Limit}$.
6. **`CREDIT_NEAR_LIMIT` (MEDIUM - Yellow):** $\text{Utilization} \ge 85\%$.
7. **`CREDIT_AVAILABLE` (LOW - Green):** Headroom available ($\text{Utilization} < 85\%$).

### 6.5 Enforcement Modes
- **Mode 1 — `INFORMATIONAL`:** Display credit utilization and warnings in UI; never prevent sales.
- **Mode 2 — `WARNING` (Recommended Default):** Display clear warning dialog to operator; allow confirmation to proceed.
- **Mode 3 — `CONTROLLED_OVERRIDE`:** Prevent checkout unless authorized operator (`Administrator` / `Store Manager`) inputs an override justification note.
- **Mode 4 — `HARD_BLOCK`:** Strictly block transaction if credit limit or hold policy is breached.

---

## 7. EDGE CASE & CONCURRENCY ANALYSIS

1. **Cash Sales Exemption:** Direct cash sales or retail walk-in sales never consume credit exposure and never trigger credit policy blocks.
2. **Advance Receipts Exemption:** Customer paying an advance receipt increases customer credit availability because unallocated advances offset receivables.
3. **Reversed Receipts:** Reversing a receipt correctly restores invoice outstanding balances, increasing credit exposure back to its pre-payment level.
4. **Cancelled Invoices:** Invoices marked `CANCELLED` are strictly excluded from gross outstanding calculations.
5. **Tenant Isolation:** All calculations enforce `company_id`. Company 1 credit exposure never includes Company 2 invoices or receipts.
6. **Negative Available Credit:** Handled cleanly when an invoice is created and later the customer's credit limit is reduced.
7. **Concurrency Safety:** In desktop environments, credit check evaluation in `save_sale_invoice()` operates within the database transaction lock, preventing race conditions between concurrent sales.

---

## 8. PROPOSED IMPLEMENTATION PLAN (GATE B)

1. **Architecture & Service Layer:**
   - Implement `services/traditional_customer_credit_service.py` (`TraditionalCustomerCreditService`):
     - `get_customer_credit_profile(company_id, customer_id)`
     - `set_customer_credit_profile(company_id, customer_id, ...)`
     - `calculate_customer_credit_exposure(company_id, customer_id)`
     - `evaluate_sale_credit_policy(company_id, customer_id, proposed_amount, ...)`
     - `record_credit_override(company_id, user_id, customer_id, ...)`
     - `get_credit_risk_summary(company_id)`
2. **Data Model Strategy:**
   - Define `CustomerCreditProfile` model in `db/traditional_models.py` for structured persistence in disposable test environments.
   - For environments where legacy databases do not yet have the table, the service provides seamless, safe fallback to default/unlimited profiles with zero crashes.
3. **Sales Invoice Integration:**
   - Integrate policy evaluation into `TraditionalProductService.save_sale_invoice()` for credit transactions.
4. **Web Bridge IPC Slots:**
   - Add slots 66–72 to `desktop/web_bridge.py`.
5. **UI Extensions:**
   - Customer Master: Credit Limit and Terms inputs.
   - Sales Voucher: Live Credit Status Badge & Warning indicator.
6. **Dedicated Test Suite:**
   - `tests/traditional/test_phase_2f2c4_7_customer_credit.py` (30 test scenarios).
7. **Strict Safety & Gate Compliance:**
   - Zero production migrations.
   - Production DB hashes 100% invariant.
   - Pinned Alembic version `009_merge_config_and_payments`.

---

## 9. GATE A CONCLUSION & DECISION REQUEST

Gate A (Read-Only Architecture Audit) is complete. The system architecture, receivables data authority, credit policy formulas, edge cases, and implementation plan are thoroughly documented.

In accordance with Section 12 instructions, execution is **PAUSED**. We await user approval before proceeding to Gate B implementation.
