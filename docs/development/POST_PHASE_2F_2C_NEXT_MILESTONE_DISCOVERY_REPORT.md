# Post-Phase 2F.2C Roadmap Discovery & Next Milestone Proposal Report

**Project:** Alpha Billing V2 / Anti-Matrix Billing  
**Milestone Stage:** Post-Phase 2F.2C-4.8 Roadmap Discovery & Planning  
**Current System State:** Phase 2F.2C — C4.8 Collections Management **CERTIFIED WITH LIMITATIONS**  
**Author:** DeepMind Antigravity Core Verification & Architecture Engine  
**Date:** 2026-11-29  
**Decision Gate:** **AWAITING AUTHORIZATION** (Discovery & Scope Lock Proposal Only)  

---

## 1. Executive Summary & Context

Alpha Billing V2 has completed the comprehensive implementation, verification, and independent audit of **Phase 2F.2C — C4.8 Collections Management & Receivables Follow-Up**, concluding with an evidence-grounded **CERTIFIED WITH LIMITATIONS** certification.

### Recorded Subsystem Baseline
- **Verification Baselines:**
  - Dedicated Collections Test Suite (`B1`–`B4`, `R1`–`R3`): **138/138 PASSED** in 19.21s.
  - Full System Regression Suite (18 test files): **361/361 PASSED** in 78.03s.
- **Production Database Hashes (Byte-Identical & Invariant):**
  - `data/anti_matrix_billing.db`: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd`
  - `data/traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3`
  - `traditional_alembic_version`: `009_merge_config_and_payments`
- **Recorded Design Limitations (Strictly Preserved; C4.8 Remains Closed):**
  - **L-1:** Persisted follow-up completion status (`followup_status` column on `collection_activities`) is documented as candidate Migration 016.
  - **I-1:** Migration 015 is verified in disposable environments but has not been deployed to production.

### Objective
This discovery report examines the master engineering roadmaps, database architectures, service layers, IPC surfaces, and completed milestones to determine the single, logically cohesive, technically non-negotiable next milestone for Alpha Billing V2.

---

## 2. Gate A — Roadmap and Project-State Discovery

### 2.1 Master Roadmap Hierarchy

The master implementation blueprint established in `PHASE_2F_2A_IMPLEMENTATION_ROADMAP.md` and `PHASE_2F_2C_0_IMPLEMENTATION_ROADMAP.md` defines a strict sequence of enterprise transitions:

```
+----------------------------------------------------------------------------------------------------+
| Phase 2F.2A: Architecture Audit & Enterprise Gap Assessment                         (COMPLETE)     |
+----------------------------------------------------------------------------------------------------+
                                                 |
                                                 v
+----------------------------------------------------------------------------------------------------+
| Phase 2F.2B: Relational Foundation & Migrations 010-013                             (COMPLETE)     |
|   - 010: Materialize Purchase Tables (suppliers, purchase_vouchers, items)                         |
|   - 011: Materialize Sales Line Items (sales_invoice_items)                                        |
|   - 012: Materialize Return Tables (sales_returns, sales_return_items, purchase_returns)           |
|   - 013: Payment Allocations Purchase Foreign Key Link                                             |
+----------------------------------------------------------------------------------------------------+
                                                 |
                                                 v
+----------------------------------------------------------------------------------------------------+
| Phase 2F.2C: Traditional Sales-to-GL Integration                                    (IN PROGRESS)  |
|   - 2F.2C-1: Sales Line Item Relational Persistence (SaleInvoiceItem dual-write)     (COMPLETE)    |
|   - 2F.2C-2: Real-Time Stock Deduction & Ledger (record_stock_outward)               (COMPLETE)    |
|   - 2F.2C-3: Automated General Ledger & Sales Journal (record_sales_journal)         (COMPLETE)    |
|   - 2F.2C-4: Receivables & Customer Receipts Subsystem (C4.1 -> C4.8)                 (COMPLETE)    |
|       * C4.1: AR Foundation & Accounting Subledger Reconciliation                                  |
|       * C4.2: Customer Receipt Creation & Journal Entry Integration                                |
|       * C4.3: Receipt Invoice Allocation (Multi-invoice, partial, advances)                        |
|       * C4.4: Payment Status Lifecycle & Overdue Identification                                    |
|       * C4.5: AR Ageing Subsystem (Buckets 0-30, 31-60, 61-90, 90+ days)                           |
|       * C4.6: AR Controls (Overdue billing block, grace periods, write-offs)                       |
|       * C4.7: Customer Credit Management (Credit limits, exposure, overrides)                      |
|       * C4.8: Collections Management & Receivables Follow-Up (PTP, reconciliation)                 |
|   - 2F.2C-5: Traditional Sales Returns, Credit Notes & Invoice Reversals             (UNSTARTED)   |
|   - 2F.2C-6: Unified Reporting, UI Alignment & Final Sales Gate                      (UNSTARTED)   |
+----------------------------------------------------------------------------------------------------+
                                                 |
                                                 v
+----------------------------------------------------------------------------------------------------+
| Phase 2F.2D: Traditional Purchase-to-Pay (P2P) Unification                          (FUTURE)       |
|   - Workstreams D1-D5: Traditional purchase vouchers, supplier AP, purchase returns                |
+----------------------------------------------------------------------------------------------------+
                                                 |
                                                 v
+----------------------------------------------------------------------------------------------------+
| Phase 2F.2E: Enterprise Reconciliation & Database Hardening                         (FUTURE)       |
+----------------------------------------------------------------------------------------------------+
```

### 2.2 Source Inspection of Implemented Services vs. Remaining Gaps

1. **Sales Invoice Lifecycle (`services/traditional_product_service.py`):**
   - Line items are persisted relationally in `sales_invoice_items` (Migration 011).
   - Stock is deducted atomically via `TraditionalInventoryService.record_stock_outward()`.
   - Balanced double-entry sales journals are posted via `TraditionalAccountingService.record_sales_journal()`.
   - Credit sales link to customer accounts in `GRP_SUNDRY_DEBTORS`.
   - **Critical Gap:** Once an invoice is saved, **there is NO mechanism to void, cancel, or return it in Traditional Billing**. If a customer returns defective merchandise, or an operator makes an entry error, the Traditional Billing subsystem provides zero backend methods to reverse the stock deduction, reverse the GL entry, or credit the customer!
2. **Sales Return Models (`db/traditional_models.py` lines 478–540):**
   - The ORM models `SaleReturn` and `SaleReturnItem` **already exist** in the codebase.
   - Database schema was created in Migration 012 (`sales_returns`, `sales_return_items`).
   - Fields include: `company_id`, `branch_id`, `financial_year`, `voucher_number`, `return_date`, `original_invoice_id`, `account_id`, `party_name`, `taxable_amount`, `cgst_amount`, `sgst_amount`, `igst_amount`, `round_off`, `grand_total`, `journal_id`, `status`.
   - **Critical Gap:** The models exist in the database definition, but **no service method instantiates, validates, or persists them**!
3. **Inventory Engine (`services/traditional_inventory_service.py` lines 846–927):**
   - `TraditionalInventoryService.record_sales_return()` **already exists** to increment stock balances and append `SALES_RETURN` movements to `stock_movements`.
   - **Critical Gap:** It currently manages its own session rather than participating in an outer caller's atomic transaction. It must be updated to accept `session: Optional[Session] = None`.
4. **General Ledger Engine (`services/traditional_accounting_service.py`):**
   - Supports `record_sales_journal()`, `record_customer_receipt()`, `record_purchase_journal()`, and `record_supplier_payment()`.
   - **Critical Gap:** There is **NO `record_sales_return_journal()`** method to post Credit Note journals ($\text{DR: Sales Return/Revenue}$, $\text{DR: Output Tax Liability}$, $\text{CR: Debtor AR/Cash}$).
5. **IPC / WebBridge Layer (`desktop/web_bridge.py` lines 1323–1340):**
   - Existing sales return slots `createSalesReturn` and `listSalesReturns` **route exclusively to Fast Billing** (`billing_service.create_sales_return()`), which operates solely on `data/anti_matrix_billing.db`.
   - When an operator is in Traditional Billing mode, calling sales return routes to Fast Billing, causing cross-database errors or silent failures!
   - Traditional Billing has zero sales return IPC slots (Slots 88+).
6. **Frontend UI Layer (`app.js` lines 15390–15490 & `index.html` lines 2115–2160):**
   - The UI screen `view-sales-return` and modal `modal-sales-return` already exist.
   - However, `submitSalesReturnWorkspace()` hardcodes a call to `window.backend.createSalesReturn` (Fast Billing). It has no Traditional Billing dispatch or company context check!

---

## 3. Gate B — Cross-Module Gap Analysis

We evaluate the four potential candidate tracks for the next milestone:

### Candidate 1: Phase 2F.2C-5 — Traditional Sales Returns, Credit Notes & Invoice Reversals
- **Business Purpose:** Provide enterprise capability to accept customer returns, issue formal GST-compliant Credit Notes, adjust Accounts Receivable balances, restock inventory with traceable stock ledger records, and cancel/void erroneous sales invoices.
- **Current Status:** Schema materialized (Migration 012). Inventory engine method implemented. Service layer, GL credit note posting, IPC bridge, and UI integration are completely absent.
- **Dependencies:** `SaleInvoice`, `TraditionalInventoryService`, `TraditionalAccountingService`, `TraditionalPaymentService`. All dependencies are 100% complete and verified.
- **Missing Functionality:**
  1. `TraditionalProductService.create_sales_return()` with cumulative return quantity validation ($\sum \text{Returns} \le \text{Sold Qty}$).
  2. `TraditionalAccountingService.record_sales_return_journal()`.
  3. Session-sharing refactor for `TraditionalInventoryService.record_sales_return()`.
  4. Invoice cancellation handler: `TraditionalProductService.cancel_sale_invoice()`.
  5. IPC WebBridge slots (Slots 88–92) with company/branch authorization.
  6. Frontend wiring in `app.js` to dispatch to Traditional Billing when `isTrad` is active.
- **Database / Migration Impact:** **ZERO MIGRATIONS.** Uses existing Migration 012 tables.
- **Why It Must Be Next:** It completes the core sales lifecycle. Without sales returns and invoice cancellations, the Accounts Receivable and Collections subsystems (C4.1–C4.8) are left with unresolvable disputed invoices, and statutory GSTR-1 reporting cannot report Credit Notes (Table 9B).

### Candidate 2: Phase 2F.2C-6 — Unified Reporting, UI Alignment & Final Sales Gate
- **Business Purpose:** Integrate the Traditional Sales Register UI and implement statutory GST reporting (GSTR-1 extraction: B2B, B2C, HSN summary, and Document Summary).
- **Current Status:** GSTR-1 extraction exists for Fast Billing. Traditional Billing lacks comprehensive statutory reporting and unified register integration.
- **Dependencies:** Requires completed Sales Invoices (2F.2C-1..3), Receivables (2F.2C-4), AND Sales Returns/Credit Notes (2F.2C-5).
- **Why It Should NOT Precede 2F.2C-5:** Under GST rules, GSTR-1 Table 9B explicitly mandates the reporting of Credit/Debit Notes issued during the tax period. If Sales Returns are not implemented first, Table 9B will be permanently empty, and net turnover will be overstated. Sales returns must precede statutory reporting.

### Candidate 3: Phase 2F.2D — Purchase-to-Pay (P2P) Unification
- **Business Purpose:** Route purchases for Traditional companies to `purchase_vouchers` (Migration 010), implement supplier Accounts Payable ledgers, purchase returns (debit notes), and supplier payment allocations.
- **Current Status:** Schema materialized in Migration 010. Purchase service currently defaults to Fast Billing or hybrid states.
- **Dependencies:** Independent domain, but master roadmap establishes Phase 2F.2C (Sales Cycle) must complete before opening Phase 2F.2D (Purchase Cycle).
- **Why It Should NOT Precede 2F.2C-5:** Switching domains from Sales to Purchase while the Sales Cycle has no return or cancellation capability fragments engineering focus and leaves the sales ledger incomplete.

### Candidate 4: Collections Post-Audit Enhancements (Candidate Migration 016 / Migration 015 Deployment)
- **Business Purpose:** Apply Migration 015 to production and add persisted follow-up status lifecycle (candidate Migration 016).
- **Current Status:** Explicitly prohibited by governance instructions:
  - "L-1: Persisted follow-up completion lifecycle is a candidate Migration 016.
  - I-1: Migration 015 has not been deployed to production.
  - These limitations must remain recorded. Do not reopen C4.8.
  - No source code modification. No migrations. No production database writes. Migration 016 remains a future candidate, not authorized. Migration 015 deployment is not authorized."
- **Why It Cannot Be Next:** Strictly excluded by milestone boundaries.

---

## 4. Gate C — Next Milestone Recommendation

### **RECOMMENDED MILESTONE: Phase 2F.2C-5 — Traditional Sales Returns, Credit Notes & Invoice Reversals**

```
+----------------------------------------------------------------------------------------------------+
|                           PHASE 2F.2C-5: SALES RETURNS & REVERSALS                                 |
+----------------------------------------------------------------------------------------------------+
| 1. Business Objective:                                                                             |
|    - Enable customer returns with automated inventory restitution and Credit Note issuance.       |
|    - Reduce debtor AR balances or record cash refunds.                                             |
|    - Allow voiding/cancellation of committed sales invoices with complete GL & stock rollback.    |
|                                                                                                    |
| 2. Technical Objective:                                                                            |
|    - Implement TraditionalProductService.create_sales_return() using existing Migration 012 tables.|
|    - Enforce cumulative return limit (Sum of Returns <= Sold Qty) and price/tax preservation.      |
|    - Implement TraditionalAccountingService.record_sales_return_journal() (balanced double-entry). |
|    - Refactor TraditionalInventoryService.record_sales_return() to participate in caller session.  |
|    - Implement cancel_sale_invoice() with atomic stock and journal reversal.                       |
|    - Wire WebBridge IPC Slots 88-92 with branch/company authorization.                             |
|    - Connect UI workspace view-sales-return to Traditional backend.                               |
|                                                                                                    |
| 3. Schema & Database Impact:                                                                       |
|    - ZERO MIGRATIONS. Uses existing sales_returns and sales_return_items (Migration 012).          |
|    - Production databases remain 100% untouched. Tests run on disposable SQLite databases.         |
|                                                                                                    |
| 4. Financial Integrity:                                                                            |
|    - Credit note journal: DR Sales Return, DR Output GST, CR Sundry Debtors (or Cash).             |
|    - Strict balance verification: Debits == Credits.                                               |
|    - Accounting period lock enforcement (closed periods strictly reject returns/cancellations).    |
+----------------------------------------------------------------------------------------------------+
```

### Detailed Milestone Specification

1. **Milestone ID:** `Phase 2F.2C-5`
2. **Milestone Title:** `Traditional Sales Returns, Credit Notes & Invoice Reversals`
3. **Business Objective:** Provide reliable, auditable, GST-compliant handling for customer returns, credit notes, stock restitution, debtor receivable balance reductions, and invoice cancellations.
4. **Technical Objective:** Complete the service, accounting, inventory, IPC, and UI integration for the existing `SaleReturn` and `SaleReturnItem` models.
5. **Current Gap Addressed:** Fills the critical gap where Traditional Billing cannot process returns or cancel invoices.
6. **Scope:**
   - Multi-line sales returns referencing valid, active `SaleInvoice` records.
   - Cumulative return quantity enforcement ($\sum \text{Returned Qty} \le \text{Sold Qty}$).
   - Rate and GST tax rate preservation from original invoice lines.
   - Restocking into physical balance via `TraditionalInventoryService.record_sales_return()`.
   - Balanced double-entry Credit Note journal posting.
   - Invoice cancellation workflow (voiding unpaid invoice, restoring stock, reversing journal).
   - IPC Slots 88–92 for Traditional Sales Returns.
   - UI workspace dispatch in `app.js` for `view-sales-return`.
7. **Exclusions:**
   - **No schema migrations.**
   - No Purchase Returns (Debit Notes) — reserved for Phase 2F.2D.
   - No GSTR-1 extraction queries — reserved for Phase 2F.2C-6.
   - Zero changes to Fast Billing (`anti_matrix_billing.db`).
   - Zero modifications to C4.8 Collections subsystem.
8. **Affected Modules:**
   - `services/traditional_product_service.py`
   - `services/traditional_accounting_service.py`
   - `services/traditional_inventory_service.py`
   - `desktop/web_bridge.py`
   - `app.js`
9. **Security & Authorization:**
   - Server-side `session.company_id` enforcement.
   - Branch isolation via `_resolve_collections_branch` pattern.
   - Role checks: Returns and cancellations restricted to `Administrator`, `Store Manager`, and `Manager`.
10. **Testing Strategy:**
    - Dedicated test suite: `tests/traditional/test_phase_2f2c5_sales_returns_reversals.py` (~25 tests).
    - Validation: partial return, full return, over-return rejection, stock re-entry, credit note journal balancing, invoice cancellation, closed period rejection, rollback on error, concurrency races.
    - Full regression baseline execution (361 tests).
11. **Acceptance Criteria:**
    - 100% test pass on dedicated 2F.2C-5 suite.
    - Full regression suite (361+ tests) passing with 0 errors.
    - Production database hashes and Alembic revision 009 strictly invariant.

---

## 5. Gate D — Proposed Scope-Lock Document for Phase 2F.2C-5

```markdown
# SCOPE LOCK PROPOSAL: PHASE 2F.2C-5 TRADITIONAL SALES RETURNS & REVERSALS

## 1. Authorized Stage Boundaries
Implementation must follow the established milestone-gated pattern:
- Stage A: Architectural Audit & Detailed Design Specification (Read-Only)
- Stage B1: Core Backend Return & Cancellation Logic (Services)
- Stage B2: IPC / WebBridge Integration (Slots 88-92)
- Stage B3: UI Integration (Sales Return Workspace & Modals)
- Stage B4: Comprehensive Subsystem Audit & Regression Verification

## 2. In-Scope Deliverables
1. Backend Sales Return Service:
   - TraditionalProductService.create_sales_return()
   - TraditionalProductService.get_sales_return()
   - TraditionalProductService.list_sales_returns()
   - Cumulative return quantity limit enforcement per invoice line item.
   - Price and GST tax rate integrity preservation.
2. Accounting Integration:
   - TraditionalAccountingService.record_sales_return_journal()
   - Double-entry Credit Note journal (DR Sales Return, DR Output GST, CR Debtor/Cash, CR/DR Round Off).
   - Period status validation (reject if closed).
3. Inventory Integration:
   - Update TraditionalInventoryService.record_sales_return() to accept optional session.
   - Stock balance increment and immutable StockMovement logging.
4. Invoice Cancellation Workflow:
   - TraditionalProductService.cancel_sale_invoice()
   - Status update to 'CANCELLED', atomic stock restoration, and journal reversal.
5. IPC / WebBridge:
   - Slots 88-92 in desktop/web_bridge.py with company and branch authorization.
6. UI Integration:
   - Update app.js to detect Traditional Billing mode and dispatch to traditional return slots.
7. Testing:
   - Dedicated test suite test_phase_2f2c5_sales_returns_reversals.py.

## 3. Explicitly Excluded Scope
- ZERO database schema migrations.
- Zero modifications to Fast Billing (data/anti_matrix_billing.db).
- Zero modifications to C4.8 Collections subsystem.
- No Purchase Returns (Phase 2F.2D).
- No GSTR-1 extraction queries (Phase 2F.2C-6).
- No production database writes or migrations.

## 4. Verification Gates
- Disposable database execution only.
- Production DB hashes invariant:
  * Fast DB: bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd
  * Traditional DB: bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3
  * Traditional Alembic version: 009_merge_config_and_payments
- Full regression suite maintained at 100% pass rate.
```

---

## 6. Mandatory Integrity Invariants & Verification Evidence

Verified immediately prior to proposal completion:
- **Fast Billing Production Database:** `data/anti_matrix_billing.db`  
  SHA-256: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (Verified Invariant)
- **Traditional Billing Production Database:** `data/traditional_billing.db`  
  SHA-256: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (Verified Invariant)
- **Traditional Alembic Revision:** `009_merge_config_and_payments` (Verified Invariant)
- **Source Code & Git Tree:** Zero commits, zero file modifications, zero resets. All staged, unstaged, and untracked files strictly preserved.

---

## 7. Stop Condition Reached

This report completes the discovery and proposal phase. **No implementation has been initiated.** Execution is stopped awaiting your review and explicit authorization of the recommended milestone: **Phase 2F.2C-5: Traditional Sales Returns, Credit Notes & Invoice Reversals (Stage A — Architecture Audit)**.
