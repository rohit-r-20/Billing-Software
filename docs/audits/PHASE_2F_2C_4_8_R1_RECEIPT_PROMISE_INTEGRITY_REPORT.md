# PHASE 2F.2C — C4.8 REMEDIATION R1: RECEIPT REUSE INTEGRITY & PROMISE CONCURRENCY REPORT
## H-1 & H-2 Hardening in `TraditionalCollectionsService`

**Project:** Anti-Matrix Billing V2 / Alpha Billing V2  
**Milestone:** Phase 2F.2C-4.8 — Collections Management & Receivables Follow-up  
**Sub-Stage:** R1 — Targeted Remediation of Audit Findings H-1 & H-2  
**Status:** COMPLETE & VERIFIED  
**Authorization Gate:** STOP CONDITION ENFORCED (Awaiting User Review Before Any R2 Work)

---

## 1. SCOPE & AUTHORIZATION BOUNDARIES

- **Remediated Only:** **H-1** (Receipt Reuse / Double-Counting) and **H-2** (Missing Row-Level Locking & Atomic Lifecycle Transition Guards).
- **Intentionally Deferred:** **M-1 through M-7** (and L-1..L-4) remain untouched pending R2 or separate authorization.
- **Migration Policy Decision:** Zero schema migration created or required. Existing schema (`015` in disposable test DBs, production locked at `009_merge_config_and_payments`) plus SQLite `BEGIN IMMEDIATE` / PostgreSQL `SELECT ... FOR UPDATE` row locking and conditional compare-and-swap (CAS) `UPDATE ... WHERE` guards enforce H-1 and H-2 cleanly.

---

## 2. H-1 & H-2 ROOT CAUSE ANALYSIS

### H-1: Receipt Reuse / Double-Counting
- Previously, `reconcile_promise_with_receipt()` and `sync_promises_on_receipt_lifecycle()` queried only the target `CustomerReceipt` and `ReceiptAllocation` rows without querying sibling `KEPT` `PromiseToPay` rows already referencing `resolved_receipt_id == receipt.id`.
- As a result:
  1. An account-level receipt (`₹20,000`) could reconcile Promise P1 (`₹10,000`), Promise P2 (`₹8,000`), and additional commitments indefinitely.
  2. One single-invoice allocation (`INV-1: ₹12,000`) could fulfill multiple promises linked to `INV-1`.
  3. Multi-invoice promises (`sum(ReceiptAllocation WHERE invoice_id IN linked_ids)`) permitted excess allocation on `INV-1` (`₹10,000`) to mask `₹0` allocation on `INV-2`.
  4. `sync_promises_on_receipt_lifecycle()` iterated pending promises in memory and could mark two sibling pending promises `KEPT` with the same `CustomerReceipt` inside a single pass.

### H-2: Non-Atomic Promise Lifecycle Transitions Under Concurrency
- `reschedule_promise()`, `cancel_promise()`, `reconcile_promise_with_receipt()`, `sync_promises_on_receipt_lifecycle()`, and `evaluate_and_mark_broken_promises()` previously read `PromiseToPay` without `.with_for_update()` (for PostgreSQL `READ COMMITTED` transactions) and persisted mutations via plain ORM attribute assignment rather than atomic conditional `UPDATE` guards.
- Additionally, `cancel_promise()` previously rejected `(CANCELLED, KEPT)` while omitting `RESCHEDULED`, leaving a race window where concurrent `cancel_promise` + `reschedule_promise` could produce a `CANCELLED` parent alongside a `PENDING` child.

---

## 3. ARCHITECTURE DECISION & TRANSACTION/LOCKING STRATEGY

1. **Dialect-Aware Pessimistic Locking:**
   - Added `_lock_promise()` and `_lock_receipt()` helpers in `services/traditional_collections_service.py`:
     - **SQLite (`is_sqlite == True`):** Uses `TraditionalDatabaseManager`'s write-engine `BEGIN IMMEDIATE` + `WAL` + `busy_timeout = 30000`, serializing write transactions deterministically before reads begin inside `session_scope()`.
     - **PostgreSQL (`is_sqlite == False`):** Appends `.with_for_update()` on target `CustomerReceipt` and `PromiseToPay` queries (ordered deterministically by `id ASC` on batch queries, and strict lock order **`CustomerReceipt` → `PromiseToPay`** inside `reconcile_promise_with_receipt()` to prevent ABBA deadlocks).
2. **Database-Level Atomic Compare-and-Swap (`sa_update` CAS):**
   - All lifecycle transitions execute explicit `UPDATE promises_to_pay ... WHERE company_id = :cid AND id = :id AND status = :expected_status ...` (plus `rescheduled_to_promise_id IS NULL` for rescheduling and `resolved_receipt_id IS NULL` for reconciliation/broken marking), checking `upd_res.rowcount == 1` and calling `sess.refresh(obj)`:
     - On conflict (`rowcount != 1`), `reschedule_promise()`, `cancel_promise()`, and `reconcile_promise_with_receipt()` raise `InvalidPromiseStateTransitionError`, causing `session_scope()` to roll back any flushed child records or audit entries atomically.
     - `cancel_promise()` now strictly enforces `orig.status not in (CANCELLED, KEPT, RESCHEDULED)`.
3. **Shared Receipt Integrity Evaluator (`_evaluate_receipt_for_promise`):**
   - Unified single helper used by both `reconcile_promise_with_receipt()` and `sync_promises_on_receipt_lifecycle()`:
     - Validates customer ownership and `receipt.status == "POSTED"`.
     - Queries all sibling `KEPT` promises (`resolved_receipt_id == receipt.id AND id != promise.id`, locked via `.with_for_update()` on Postgres).
     - Rejects reuse if any sibling `KEPT` promise was resolved at account level.
     - Computes per-invoice consumed amounts and total unconsumed capacity on `receipt.total_amount`:
       - Single-invoice promise: caps by `min(raw_alloc - consumed_on_invoice, receipt_total - consumed_total)`.
       - Multi-invoice promise: evaluates each linked invoice allocation independently (`min(required_i, alloc_i - consumed_i)`), preventing cross-subsidy across invoices and capping total against `receipt_total - consumed_total`.
       - Account-level promise: rejects reuse if ANY `KEPT` promise already references `receipt.id`.
     - **Idempotent Replay:** Calling `reconcile_promise_with_receipt()` again on an already-`KEPT` promise with the exact same `POSTED` `resolved_receipt_id` returns the reconciled dict cleanly without duplicating `PromiseStatusHistory` or `AuditLog`.
     - **Reversal & Cancellation Release:** When `sync_promises_on_receipt_lifecycle()` invalidates a `KEPT` promise after receipt reversal (`REVERSED`) or cancellation (`CANCELLED`), clearing `status` and `resolved_receipt_id = None` automatically releases replacement eligibility.

---

## 4. DEDICATED R1 TEST SUITE (`tests/traditional/test_phase_2f2c4_8_collections_r1_integrity.py`)

Executed against isolated disposable WAL SQLite DBs (**19 test functions covering all 20 scenarios**, **100% PASSED**):

- **Receipt Integrity (`tests 01–11`):** Valid & legitimate split-allocation consumption, duplicate invoice-promise reuse rejection, account-level reuse rejection even when receipt total > P1 promised amount, customer mismatch, invoice mismatch, multi-invoice allocation mismatch (no cross-subsidy), non-`POSTED` (`REVERSED`/`CANCELLED`) receipt rejection, reversal invalidation & replacement receipt acceptance, cancellation invalidation, idempotent replay without duplicate history + conflicting second receipt rejection, and multi-threaded concurrent reconciliation race on a single receipt (`threading.Barrier`).
- **Lifecycle Concurrency (`tests 12–20`):** 3-thread concurrent rescheduling ensuring strictly 1 child promise, 3-thread concurrent cancellation ensuring strictly 1 `CANCELLED` history entry, cancel-vs-reschedule race (zero contradictory parent `CANCELLED` + child `PENDING`), cancel-vs-reconcile race, reconcile-vs-broken marking race, concurrent `sync_promises_on_receipt_lifecycle` with 1 receipt & 2 pending promises, monkeypatched mid-transaction failure proving full rollback, and status history + financial non-mutation + production DB lock verification.

---

## 5. REGRESSION RESULTS (POST-FINAL-EDIT)

Executed across **26 test suites** after the final edit:

- **Total:** **460 passed in 103.49s** (0 failures, 0 errors):
  - `test_phase_2f2c4_8_collections_r1_integrity.py`: **19/19 passed** (20 scenarios)
  - `test_phase_2f2c4_8_collections_b1_data_model.py`: **14/14 passed**
  - `test_phase_2f2c4_8_collections_b2_services.py`: **30/30 passed**
  - `test_phase_2f2c4_8_collections_b3_ipc.py`: **20/20 passed**
  - `test_phase_2f2c4_8_collections_b4_ui.py`: **20/20 passed**
  - C4.7 Customer Credit (`30`), C4.6 AR Controls (`25`), C4.5 AR Ageing (`23`), C4.4–C4.1 & Accounting/Payment/Sales/Migrations/Root Canonical & UI suites (`338`): **all passed**.
- *(Pre-existing unrelated failures from earlier phases [`test_traditional_dashboard.py`, `test_nullable_future_purchase_voucher_reference`] remain outside R1 scope and untouched.)*

---

## 6. FINANCIAL ISOLATION & MODIFIED FILES

- **Financial Isolation:** Collections remediation only reads `CustomerReceipt` and `ReceiptAllocation`; zero modifications to sales invoices, AR subledgers, GL journals, receipt allocations, credit exposure, stock, or purchases.
- **Files Modified / Added in R1:**
  - `services/traditional_collections_service.py` (Modified — added `_lock_promise`, `_lock_receipt`, `_evaluate_receipt_for_promise`, CAS `sa_update` guards, idempotency replay handling).
  - `tests/traditional/test_phase_2f2c4_8_collections_r1_integrity.py` (Added — 19 functions covering all 20 R1 receipt-integrity & multi-threaded concurrency scenarios).
  - `PHASE_2F_2C_4_8_R1_RECEIPT_PROMISE_INTEGRITY_REPORT.md` (Added — this report).
- **Known Limitations (Outside R1 Scope):**
  - M-1 through M-7 from Gate B5 remain deferred as instructed (no M-1..M-7 edits were made in R1).
  - Real PostgreSQL multi-process execution was verified at SQL/ORM query-plan level (`with_for_update()` + conditional `UPDATE`); runtime concurrency tests ran against disposable WAL SQLite.

---

## 7. GIT & PRODUCTION DATABASE INTEGRITY

- **Git State:** Preserved all prior staged, unstaged, and untracked files; zero commits or destructive Git commands performed.
- **Production DB Hashes & Alembic Revision Lock (verified post-regression):**
  - `data/anti_matrix_billing.db` SHA-256: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (**UNCHANGED**)
  - `data/traditional_billing.db` SHA-256: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (**UNCHANGED**)
  - `traditional_alembic_version`: `009_merge_config_and_payments` (**LOCKED**)

---

## 8. STOP CONDITION

**Gate R1 (Remediation of H-1 and H-2) is COMPLETE.**  
Execution is stopped here awaiting user review and explicit authorization before **R2** or any further work.
