# PHASE 2F.2C — C4.8 GATE A: ARCHITECTURE AUDIT REPORT
## Collections Management & Receivables Follow-up

**Project:** Anti-Matrix Billing V2 / Alpha Billing V2  
**Milestone:** Phase 2F.2C-4.8 — Collections Management & Receivables Follow-up (Gate A)  
**Audit Status:** COMPLETE  
**Authorization Gate:** READ-ONLY ARCHITECTURE DISCOVERY ONLY (No Implementation)  
**Fast Billing Isolation:** 100% Maintained | Untouched  
**Production Databases:** 100% Invariant | Zero Migrations Applied  

---

## 1. EXECUTIVE SUMMARY

This architecture audit evaluates the requirements, design boundaries, data models, and workflow integration for **Collections Management & Receivables Follow-up** within Traditional Billing.

### Core Strategic Findings:
1. **Clear Functional Boundary:** The system has successfully established authoritative Accounts Receivable (AR) accounting, receipt allocations (C4.3), payment lifecycle tracking (C4.4), AR ageing (C4.5), AR subledger reconciliation (C4.6), and customer credit policy enforcement (C4.7). However, the application currently possesses **zero operational collections management capabilities**. Credit controllers and cashiers have no mechanism to log customer contact attempts, record interaction notes, track promises to pay (PTP), or monitor broken commitments.
2. **Operational vs. Financial Separation:** Collections management is strictly an **operational workflow**, distinct from financial accounting. A debtor's promise to pay (PTP) is a operational commitment; it is **not cash**, **not a receipt**, and **not a journal entry**. Under no circumstances may a collection record or promise alter customer balances, reduce gross invoice outstandings, mutate general ledger balances, or manipulate customer credit exposure.
3. **Reuse of Authoritative AR Engines:** Overdue receivables identification, invoice outstanding calculations, and customer statement generation are already fully implemented and verified in `TraditionalPaymentService` and `TraditionalARAgeingService`. Collections must consume these existing services directly, avoiding any duplication of financial arithmetic.
4. **Pragmatic Two-Table Data Architecture:** To maintain referential integrity without enterprise bloat, a structured two-table schema (`collection_activities` and `promises_to_pay`) is recommended. This cleanly isolates chronological touchpoint logs from financial commitment lifecycles while linking directly to existing `companies`, `accounts`, `sale_invoices`, and `users`.
5. **Seamless UI Integration:** Collections functionality should not be an isolated, disconnected module. It should naturally extend the existing `#view-customers-outstanding` workspace (adding a dedicated "Collections & Follow-ups" view mode and row-level follow-up actions) and integrate into `#form-account-master` for quick customer collection timelines.

---

## 2. EXISTING AR INFRASTRUCTURE AUDIT

An audit of existing services in Traditional Billing confirmed the current state of Accounts Receivable:

| Service | Primary Responsibilities | Existing Collections Capabilities |
| :--- | :--- | :---: |
| `TraditionalPaymentService` | Customer receipts, invoice allocations, FIFO auto-allocation, receipt reversals, dynamic invoice outstanding calculation (`get_customer_invoice_outstanding`). | **None** (Focus is strictly receipt accounting & allocation). |
| `TraditionalARAgeingService` | AR ageing buckets (`0-30`, `31-60`, `61-90`, `91-120`, `120+`), customer statements, customer-wise and invoice-wise ageing, overdue receivables query (`get_overdue_receivables`). | **None** (Focus is reporting & chronological ledger statements). |
| `TraditionalARControlService` | AR subledger vs GL `Sundry Debtors` reconciliation, exception detection (orphan receipts, split mismatches, negative outstandings). | **None** (Focus is audit & exception detection). |
| `TraditionalCustomerCreditService` | Customer credit limits, credit terms, credit holds, risk classifications, pre-sequence transaction-boundary policy enforcement. | **None** (Focus is billing-time credit risk prevention). |
| `TraditionalCustomerService` | Customer master CRUD, code generation, group mapping (`Sundry Debtors`). | **None** (Focus is master data management). |

**Conclusion:** All mathematical and financial foundations for Accounts Receivable are in place, but operational debtor follow-up tracking is entirely absent.

---

## 3. EXISTING OVERDUE CALCULATION MECHANICS

Overdue receivables are already calculated authoritatively in `TraditionalARAgeingService`:

### Formula & Derivation Rules:
1. **Invoice Due Date:**
   $$\text{Due Date} = \text{Invoice Date} + \text{Credit Days}$$
   Where `credit_days` is retrieved from `CustomerCreditProfile.credit_days` (or default 0).
2. **Days Overdue:**
   $$\text{Days Overdue} = \text{As-Of Date} - \text{Due Date}$$
3. **Overdue Qualification:**
   An invoice is strictly overdue when:
   $$\text{Days Overdue} > 0 \quad \text{AND} \quad \text{Outstanding Amount} > 0.00$$
4. **Ageing Buckets:**
   - `Current`: $\le 0$ days overdue (not yet due)
   - `1-30 Days`: $1 \le \text{Days Overdue} \le 30$
   - `31-60 Days`: $31 \le \text{Days Overdue} \le 60$
   - `61-90 Days`: $61 \le \text{Days Overdue} \le 90$
   - `91-120 Days`: $91 \le \text{Days Overdue} \le 120$
   - `120+ Days`: $\text{Days Overdue} > 120$

**Architectural Rule:** The Collections module will call `TraditionalARAgeingService.get_overdue_receivables()` and `get_customer_wise_ar()` directly. No independent overdue calculation logic will be introduced.

---

## 4. EXISTING CUSTOMER STATEMENT ARCHITECTURE

`TraditionalARAgeingService.get_customer_statement()` (invoked via IPC slot 59) provides an audit-compliant, chronological ledger of all customer financial activity:
- Opening balance as of period start.
- Chronological transactions: Sales Invoices (debits), Customer Receipts (credits), and Journal Entries.
- Running balance calculation.
- Individual invoice payment statuses (`PAID`, `PARTIAL`, `UNPAID`).

**Integration Opportunity:** When a credit controller reviews a customer in the Collections workspace, one-click access to `get_customer_statement()` allows immediate inspection and export of the exact financial transactions under discussion.

---

## 5. EXISTING CREDIT MANAGEMENT INTEGRATION

Phase 2F.2C-4.7 established `CustomerCreditProfile`:
- `credit_limit`, `is_unlimited`, `credit_days`, `is_credit_hold`, `hold_reason`, `enforcement_mode`.
- Deterministic risk classifications (`CREDIT_HOLD`, `CASH_ONLY`, `OVERDUE_RESTRICTED`, `CREDIT_EXCEEDED`, etc.).

### Cross-Functional Collections Synergies:
1. **Administrative Hold Trigger:** If a customer repeatedly breaks promises to pay or becomes uncontactable, the credit controller can place the customer on `is_credit_hold = True` with a documented reason directly from the Collections workspace.
2. **Credit Terms Synchronization:** Collections due dates dynamically reflect the customer's negotiated `credit_days`.
3. **Risk Profile Visibility:** The collections worklist will display the live credit risk badge for each customer.

---

## 6. COLLECTIONS CAPABILITY GAP ANALYSIS

| Capability | Current State | Target Collections Capability | Severity of Gap |
| :--- | :---: | :--- | :---: |
| **Overdue Identification** | Supported (`TraditionalARAgeingService`) | Direct query of overdue invoices into collections queue | **None (Reused)** |
| **Activity Logging** | None | Log contact attempts (phone, email, visit, note, SMS) | **HIGH** |
| **Interaction Notes** | None | Record customer responses, disputes, and excuses | **HIGH** |
| **Promise-to-Pay (PTP) Tracking** | None | Track promised amount, target date, and linked invoice | **CRITICAL** |
| **Automated PTP Verification** | None | Auto-detect if payment receipt was posted on/before date | **HIGH** |
| **Broken Promise Detection** | None | Identify expired promises without matching receipts | **HIGH** |
| **Next Follow-up Scheduling** | None | Schedule next contact date with "Due Today" queue | **MEDIUM** |
| **Collector Assignment** | None | Assign debtor accounts or cases to existing `User` | **MEDIUM** |
| **Operational Reporting** | None | Daily collection agenda, PTP success rate metrics | **MEDIUM** |

---

## 7. PROPOSED COLLECTIONS WORKFLOW

The proposed collections workflow operates as a continuous, operational receivables recovery loop:

```
+-----------------------------------------------------------------------------------+
|                           1. Prioritization & Worklist                            |
|  - Overdue Receivables Query (TraditionalARAgeingService)                         |
|  - Scheduled Follow-ups Due Today                                                 |
|  - Active Promises to Pay & Flagged Broken Promises                               |
+-----------------------------------------------------------------------------------+
                                          │
                                          ▼
+-----------------------------------------------------------------------------------+
|                           2. Customer Review & Contact                            |
|  - View Customer AR Statement & Overdue Invoices                                  |
|  - Inspect Customer Credit Profile & Historical Notes                             |
|  - Contact Debtor (Phone / In-Person / Email)                                     |
+-----------------------------------------------------------------------------------+
                                          │
                                          ▼
+-----------------------------------------------------------------------------------+
|                        3. Log Follow-up & Action Outcome                          |
|  ┌───────────────────────┬────────────────────────┬────────────────────────────┐  |
|  │ Outcome A: Promise    │ Outcome B: Callback    │ Outcome C: Dispute         │  |
|  │ - Record Promise Date │ - Set Next Follow-up   │ - Record Dispute Details   │  |
|  │ - Record Amount       │   Date & Notes         │ - Flag for Manager Review  │  |
|  │ - Link to Invoice(s)  │                        │                            │  |
|  └───────────────────────┴────────────────────────┴────────────────────────────┘  |
+-----------------------------------------------------------------------------------+
                                          │
                                          ▼
+-----------------------------------------------------------------------------------+
|                     4. Settlement Verification (Non-Intrusive)                    |
|  - Standard Customer Receipt created via TraditionalPaymentService                |
|  - Background check evaluates PTP status:                                         |
|    * If Receipt Date <= Promise Date & Amount >= Promised Amount -> KEPT          |
|    * If Current Date > Promise Date & No Qualifying Receipt     -> BROKEN         |
+-----------------------------------------------------------------------------------+
```

---

## 8. PROPOSED DATA ARCHITECTURE

To avoid unnecessary complexity while ensuring full auditability, a **two-table relational architecture** is recommended:

```
                      +-----------------------------+
                      |         companies           |
                      +-----------------------------+
                                     │
                 ┌───────────────────┴───────────────────┐
                 │ 1                                     │ 1
                 ▼ *                                     ▼ *
+-----------------------------------+   +-----------------------------------+
|       collection_activities       |   |          promises_to_pay          |
+-----------------------------------+   +-----------------------------------+
| id: VARCHAR(36) PK                |   | id: VARCHAR(36) PK                |
| company_id: VARCHAR(36) FK        |   | company_id: VARCHAR(36) FK        |
| branch_id: VARCHAR(36) FK (opt)   |   | branch_id: VARCHAR(36) FK (opt)   |
| customer_account_id: VARCHAR(36)FK|   | customer_account_id: VARCHAR(36)FK|
| invoice_id: VARCHAR(36) FK (opt)  |   | invoice_id: VARCHAR(36) FK (opt)  |
| activity_date: VARCHAR(10)        |   | activity_id: VARCHAR(36) FK (opt) |
| contact_method: VARCHAR(30)       |   | promise_date: VARCHAR(10)         |
| contact_person: VARCHAR(100)      |   | promised_amount: NUMERIC(14, 2)   |
| outcome: VARCHAR(50)              |   | status: VARCHAR(30)               |
| notes: TEXT                       |   | notes: TEXT                       |
| next_followup_date: VARCHAR(10)   |   | resolved_receipt_id: VARCHAR(36)  |
| assigned_user_id: VARCHAR(36) FK  |   | resolved_date: VARCHAR(10)        |
| recorded_by_user_id: VARCHAR(36)FK|   | created_at: DATETIME              |
| created_at: DATETIME              |   | updated_at: DATETIME              |
+-----------------------------------+   +-----------------------------------+
```

### Table 1: `collection_activities`
Captures individual interaction touchpoints (phone call, email, site visit, reminder note).
- `contact_method`: `PHONE`, `EMAIL`, `VISIT`, `SMS`, `WHATSAPP`, `NOTE`
- `outcome`: `PROMISE_TO_PAY`, `CALL_BACK`, `DISPUTE`, `NO_ANSWER`, `ESCALATED`, `RESOLVED`
- `next_followup_date`: Enables scheduling and daily action queues.

### Table 2: `promises_to_pay`
Captures formal financial commitments made by debtors.
- `promised_amount`: Exact monetary commitment in ₹.
- `promise_date`: Expected payment date (`YYYY-MM-DD`).
- `status`: `PENDING`, `KEPT`, `BROKEN`, `RESCHEDULED`, `CANCELLED`.
- `resolved_receipt_id`: Links to the `CustomerReceipt.id` that fulfilled the commitment.

---

## 9. LIFECYCLE AND STATE TRANSITIONS

### Promise to Pay (PTP) State Machine:

```
                          ┌─────────────────────────┐
                          │         PENDING         │
                          └─────────────────────────┘
                                       │
            ┌──────────────────────────┼──────────────────────────┐
            │ Qualifying Receipt       │ Target Date Expired      │ Debtor Requests
            │ Posted On Time           │ Without Payment          │ New Date
            ▼                          ▼                          ▼
┌─────────────────────────┐┌─────────────────────────┐┌─────────────────────────┐
│          KEPT           ││         BROKEN          ││       RESCHEDULED       │
└─────────────────────────┘└─────────────────────────┘└─────────────────────────┘
                                                                   │
                                                                   ▼
                                                       [Creates New PENDING PTP]
```

### Transition Triggers:
1. **Creation:** Created in `PENDING` status with future `promise_date`.
2. **Fulfillment (`KEPT`):** Triggered when a `CustomerReceipt` with status `POSTED` is recorded for that customer with receipt date $\le \text{promise\_date}$ and amount $\ge \text{promised\_amount}$.
3. **Default (`BROKEN`):** Evaluated when the current date exceeds `promise_date` and no qualifying receipt has been posted.
4. **Reschedule (`RESCHEDULED`):** Customer requests an extension prior to or upon expiration. The existing record transitions to `RESCHEDULED`, and a new linked `PENDING` record is spawned.
5. **Cancellation (`CANCELLED`):** Administrative cancellation if the invoice is disputed or voided.

---

## 10. PROMISE-TO-PAY DESIGN & NON-ACCOUNTING INTEGRITY

### Strict Architectural Boundaries:
- A Promise to Pay is **not an asset, not cash, and not a receipt**.
- A Promise to Pay **does not modify the General Ledger**.
- A Promise to Pay **does not reduce `gross_invoice_outstanding`**.
- A Promise to Pay **does not alter `current_net_exposure` or available credit**.
- A Promise to Pay **does not alter invoice `status`** (an invoice remains `UNPAID` or `PARTIAL`).
- A Promise to Pay is strictly an **operational intent tracking mechanism** for credit controllers.

---

## 11. FOLLOW-UP ASSIGNMENT

Collections assignment will leverage existing models without duplicating user or employee schemas:
- `assigned_user_id`: Foreign key referencing `users.id` in `db/traditional_models.py`.
- `recorded_by_user_id`: Foreign key referencing `users.id` (creator of the record).
- Allows assigning specific customer accounts or overdue cases to staff members (`Administrator`, `Store Manager`, `Manager`, or `Cashier`).
- Collectors can filter the daily worklist by `My Assigned Customers`.

---

## 12. UI ARCHITECTURE & INTEGRATION

Collections functionality will integrate into existing Traditional Billing interfaces:

### Primary Workspace: Customer Outstanding & AR (`#view-customers-outstanding`)
1. **View Mode Extension:** Add a new option to `#cust-out-view-mode`:
   - `Collections & Follow-ups`
2. **Collections Summary Strip:** Displays metrics:
   - Follow-ups Due Today
   - Overdue Follow-ups
   - Active Promises to Pay
   - Broken Promises (Last 30 Days)
3. **Interactive Table Row Actions:**
   - Button: `Log Follow-up / PTP` -> Opens `#modal-collection-followup`.
   - Button: `View History` -> Opens customer collection timeline.
   - Button: `Statement` -> Dispatches `traditional_getCustomerStatement`.

### Modal Component: `#modal-collection-followup`
- Select Customer and Invoice (pre-selected from row).
- Contact Method dropdown (`Phone`, `Email`, `In-Person`, `Note`).
- Contact Person & Phone.
- Outcome dropdown.
- Notes / Conversation summary.
- Promise to Pay Section (Optional checkbox):
  - Promised Amount (₹).
  - Promise Date.
- Next Follow-up Date picker.

---

## 13. PROPOSED IPC ARCHITECTURE

Six new pyqtSlots in `desktop/web_bridge.py`:

| Slot | Method Name | Parameters | Purpose |
| :---: | :--- | :--- | :--- |
| **71** | `traditional_getCollectionsWorklist` | `filter_type: str, as_of_date: str = ""` | Retrieves collections agenda (due today, overdue follow-ups, pending PTPs). |
| **72** | `traditional_getCustomerCollectionHistory`| `customer_id: str` | Retrieves chronological activity log and promise history for a customer. |
| **73** | `traditional_recordCollectionActivity` | `payload_json: str` | Persists a new touchpoint in `collection_activities`. |
| **74** | `traditional_recordPromiseToPay` | `payload_json: str` | Persists a new financial commitment in `promises_to_pay`. |
| **75** | `traditional_updatePromiseStatus` | `promise_id: str, status: str, notes: str` | Updates PTP status (`KEPT`, `BROKEN`, `RESCHEDULED`, `CANCELLED`). |
| **76** | `traditional_getCollectionsSummary` | None | Returns portfolio KPI metrics (PTP kept rate, follow-up backlog). |

---

## 14. SECURITY AND ROLE-BASED ACCESS CONTROL

- **Authentication:** All collections slots require active session validation via `_require_traditional_session()`.
- **Role Permissions:**
  - `Cashier`, `Store Manager`, `Administrator`, `Manager`: Can view worklist, log activities, and record promises.
  - `Administrator`, `Store Manager`: Can reassign cases, cancel promises, or place customers on administrative credit hold.
- **Tenant Isolation:** Every query and insert strictly filters by `session.company_id`. Cross-company access is architecturally prevented.

---

## 15. AUDIT LOGGING STRATEGY

The following non-repudiable events will be recorded in `audit_logs`:
1. `COLLECTION_ACTIVITY_RECORDED`: Captures contact method, outcome, and notes.
2. `PROMISE_TO_PAY_CREATED`: Captures customer, invoice, promised amount, and promise date.
3. `PROMISE_TO_PAY_STATUS_CHANGED`: Captures transition to `KEPT`, `BROKEN`, or `RESCHEDULED`.
4. `COLLECTION_CASE_REASSIGNED`: Captures transfer of responsibility between users.

---

## 16. REPORTING AND OPERATIONAL METRICS

Collections reporting will provide operational management metrics without duplicating AR ageing:

| Metric | Source Engine | Interpretation |
| :--- | :--- | :--- |
| **Total Overdue Receivables** | `TraditionalARAgeingService` | Total outstanding debt past credit terms. |
| **Follow-ups Due Today** | `collection_activities` | Accounts scheduled for contact today. |
| **Overdue Follow-ups** | `collection_activities` | Follow-ups whose scheduled date has elapsed. |
| **Active Promises (PTP)** | `promises_to_pay` | Total count & monetary volume of pending commitments. |
| **PTP Kept Rate (%)** | `promises_to_pay` | $\left(\frac{\text{Kept Promises}}{\text{Total Resolved Promises}}\right) \times 100$. |
| **Collector Activity Count** | `collection_activities` | Total touchpoints logged per user per week/month. |

---

## 17. DATABASE SCHEMA & MIGRATION IMPACT

A dedicated migration will be authored for disposable testing:

- **Migration File:** `traditional_migrations/versions/015_add_collections_management.py`
- **Revision ID:** `015_add_collections_management`
- **Revises:** `014_add_customer_credit_profiles`
- **Tables to Create:**
  1. `collection_activities`
  2. `promises_to_pay`
- **Constraints & Indexes:**
  - FKs to `companies.id`, `accounts.id`, `sale_invoices.id`, and `users.id` with `CASCADE` or `SET NULL`.
  - Indexes on `(company_id, customer_account_id)`, `(company_id, next_followup_date)`, `(company_id, promise_date, status)`.
- **Downgrade:** Symmetrical drop of indexes and tables.
- **Production Safety:** Applied strictly to disposable test databases; production database remains at revision `009`.

---

## 18. PROPOSED TESTING STRATEGY

A 30-scenario dedicated test suite (`test_phase_2f2c4_8_collections_management.py`) will cover:
1. **Follow-up Logging:** Verification of activity creation with notes, contact methods, and next follow-up dates.
2. **Promise-to-Pay Lifecycle:** Creation of PTP, transition to `KEPT` on receipt, `BROKEN` on expiration, and `RESCHEDULED`.
3. **Financial Non-Mutation Invariants:** Verification that PTP creation and activity logs result in **zero changes** to invoice outstandings, customer net exposure, or General Ledger journal lines.
4. **Worklist Filtering:** Verification of queries for Due Today, Overdue Follow-ups, and Active Promises.
5. **Multi-Tenant Isolation:** Verification that Company 1 collections activities and promises are completely invisible to Company 2.
6. **Role Authorization:** Verification that unauthenticated or unauthorized users are denied.
7. **IPC Slot Coverage:** Direct invocation of slots 71–76 via Qt bridge.
8. **Full Regression:** Zero regressions across existing 345 project tests.

---

## 19. RISKS AND MITIGATIONS

| Identified Risk | Severity | Mitigation Strategy |
| :--- | :---: | :--- |
| **Financial State Confusion** | HIGH | Explicit architectural invariant: PTP is operational only. No ledger, AR, or exposure mutations permitted. |
| **Collector Workload Duplication** | MEDIUM | Unique active PTP constraint per customer/invoice prevents overlapping conflicting promises. |
| **Performance on Large Worklists** | LOW | Compound database indexes on `(company_id, next_followup_date)` and `(company_id, status)`. |
| **Cross-Company Bleed** | HIGH | Enforce `company_id` scoping in every query and mutation. |

---

## 20. EXPLICIT SCOPE EXCLUSIONS

The following capabilities are explicitly excluded from Phase 2F.2C-4.8:
- Automated telephony / IVR dialing.
- Automated SMS / WhatsApp messaging gateways.
- Automated customer dunning email dispatch.
- Automated legal notices.
- Bad debt accounting write-offs or provision for doubtful debts (belongs to accounting year-end).

---

## 21. INTEGRITY VERIFICATION EVIDENCE

Pre-audit and post-audit baseline hashes were recorded:

| Target File | Baseline SHA-256 | Current SHA-256 | Integrity Status |
| :--- | :--- | :--- | :---: |
| `data/anti_matrix_billing.db` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` | **100% INVARIANT** |
| `data/traditional_billing.db` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` | **100% INVARIANT** |
| `traditional_alembic_version` | `009_merge_config_and_payments` | `009_merge_config_and_payments` | **100% INVARIANT** |

Zero source files, models, or migrations were modified during Gate A.

---

## 22. RECOMMENDED GATE B IMPLEMENTATION PLAN

Upon approval of this architecture audit, Gate B will proceed in controlled stages:
1. **Phase 1 (Data & Models):** Define `CollectionActivity` and `PromiseToPay` models in `db/traditional_models.py` and author migration `015_add_collections_management.py`.
2. **Phase 2 (Service Layer):** Implement `TraditionalCollectionsService` (`services/traditional_collections_service.py`) supporting activities, promises, worklist queries, and receipt settlement detection.
3. **Phase 3 (IPC Bridge):** Wire slots 71–76 into `desktop/web_bridge.py`.
4. **Phase 4 (UI Integration):** Add Collections view mode and follow-up modal to `#view-customers-outstanding`.
5. **Phase 5 (Testing & Verification):** Author 30 dedicated tests, execute full 345+ test regression, and re-verify database integrity.

---

## 23. STOP CONDITION

Phase 2F.2C-4.8 Gate A Architecture Audit is complete. No implementation has been performed. Standing by for user authorization to proceed to Gate B.
