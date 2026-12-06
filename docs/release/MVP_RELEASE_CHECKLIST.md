# Anti-Matrix Billing V2 — MVP Release Checklist

**Release Candidate Baseline:** Git `e63fa619f8c885ca7ef9719ddbb23c86adc734d8` (uncommitted working changes)  
**Target Head Revision:** `018_add_quotations` (Traditional)

---

## Pre-Release Verification Gate

| Check | Requirement | Result | Notes |
|---|---|---|---|
| **1. Traditional Purchase MVP** | Entry, GST/Non-GST Decimal math, landed cost/WAC, single stock inward, balanced GL, duplicate/idempotency/rollback, AP bills & print | **PASS** | `10/10` in `test_traditional_purchase_mvp.py`, `24/24` in `test_traditional_supplier_payments.py` |
| **2. Traditional Sales MVP** | Customer/product Traditional routing, CASH/BANK/CREDIT selector & GL isolation, GST/Non-GST math, single stock outward, idempotency, rollback, register & print | **PASS** | `7/7` in `test_traditional_sales_mvp.py`, `38/38` in `2F.2C1..3` |
| **3. Separate Quotation Module** | Standalone `DRAFT`/`SENT`/`ACCEPTED`/`REJECTED`/`EXPIRED`/`CONVERTED`, zero pre-conversion side effects, snapshot preservation, atomic conversion, concurrency/rollback safety | **PASS** | `6/6` in `test_traditional_quotations_mvp.py` |
| **4. Database Migrations** | `001` through `018_add_quotations` upgrade, idempotency & symmetric downgrade | **PASS** | `8/8` in `test_phase_2f2b2_migrations.py`, `alembic heads == 018_add_quotations` |
| **5. Fast Billing Isolation** | Fast Billing DB schema, POS flow & purchase tests unaffected | **PASS** | `test_fast_billing_e2e_integration_qa.py`, `test_purchase_module_complete.py`, `test_separate_traditional_and_fast_billing.py` passed |
| **6. Production DB Integrity** | `anti_matrix_billing.db` & `traditional_billing.db` unmodified | **PASS** | Verified exact baseline SHA-256 hashes & Traditional rev `009_merge_config_and_payments` |
| **7. Code & JS Syntax Integrity** | Python services/tests clean; `app.js`, `js/dashboard.js`, `js/navigation.js` parse without errors | **PASS** | `node --check` exit `0` across all 3 scripts; `pytest` `686/687` passed (`1` superseded legacy stub test) |
| **8. Startup & Memory Tuning** | Lazy bridge loading, single Alembic check, SQLite PRAGMAs, N+1 fix, Chromium heap cap, idle timer reduction | **PASS (macOS dev)** | Cold bridge `-60.1%`, cold WebEngine boot `-63.8%`, Purchase load SQL `189 -> 12`, idle CPU `0.0%` |
| **9. 2 GB RAM & Windows Interactive QA** | Physical 2 GB RAM hardware & Windows desktop UI verification | **NOT TESTED** | Host environment is macOS arm64; must validate on target hardware before signing off hardware compatibility |

---

## Controlled Production Cutover Procedure (When Operator Authorizes Deployment)
1. Back up `data/traditional_billing.db` and `data/anti_matrix_billing.db` to timestamped bundle.
2. Run `./.venv/bin/alembic -c traditional_alembic.ini upgrade head` (`009` -> `018_add_quotations`).
3. Run `./.venv/bin/python scripts/backfill_sales_invoice_items.py` on the upgraded Traditional DB.
4. Smoke-test login -> Purchase Entry -> Supplier Payment -> Quotation Create/Accept/Convert -> Sales Register -> Print on target Windows / low-memory test workstation.

---

**FINAL VERDICT:** **READY WITH DOCUMENTED LIMITATIONS**
