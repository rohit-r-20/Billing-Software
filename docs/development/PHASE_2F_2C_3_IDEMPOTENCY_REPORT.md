# Phase 2F.2C-3 — Traditional Sales Journal Idempotency Report

**Milestone:** Phase 2F.2C-3: Automated General Ledger & Journal Integration  
**Component:** Idempotency Protection & Deduplication  
**Status:** VALIDATED  
**Date:** 2026-11-26  

---

## 1. Overview

To prevent duplicate journal postings in distributed, concurrent, or replay scenarios, Phase 2F.2C-3 enforces two-tier idempotency protection:

1. **Application-Level Deduplication Guard:** In `TraditionalAccountingService.post_journal_entry()`.
2. **Database Schema Unique Constraint:** In `JournalEntry` table definition.

---

## 2. Idempotency Key Specification

Every sales journal is assigned an explicit, deterministic idempotency key derived from the unique sales invoice ID:

$$\text{idempotency\_key} = \text{"SALES\_JOURNAL:"} + \text{SaleInvoice.id}$$

Example:
`SALES_JOURNAL:5730e840-9e65-4e89-80cb-62e8f3ef45d4`

---

## 3. Two-Tier Protection Mechanism

### Tier 1: Application-Level Deduplication Guard
In `post_journal_entry()`:
```python
if idempotency_key:
    clean_key = str(idempotency_key).strip()
    existing = sess.scalar(
        select(JournalEntry).where(
            and_(JournalEntry.company_id == company_id, JournalEntry.idempotency_key == clean_key)
        )
    )
    if existing:
        logger.info(f"Duplicate journal posting ignored via idempotency_key '{clean_key}'.")
        return self._journal_to_dict(existing)
```
If an entry with the same idempotency key already exists for the company:
- No new journal entry is created.
- No new journal lines are inserted.
- The existing journal dictionary is safely returned.

### Tier 2: Database Schema Unique Constraint
In `db/traditional_models.py` (`JournalEntry` table):
```sql
CONSTRAINT uq_journal_entries_idempotency UNIQUE (company_id, idempotency_key)
```
Even if concurrent threads bypass the application check, the database rejects the second insert with an `IntegrityError`, guaranteeing ledger uniqueness.

---

## 4. Empirical Validation (Test 12)

In `test_journal_idempotency_protection`:
- Step 1: `record_sales_journal()` posted with `invoice_id=UUID_X`. Journal `j1` created.
- Step 2: `record_sales_journal()` re-called with identical `invoice_id=UUID_X`.
- Result:
  - `j2["id"] == j1["id"]`
  - `j2["voucher_number"] == j1["voucher_number"]`
  - Database verification: exactly 1 `JournalEntry` record exists in the table.
  - Zero duplicate rows or duplicate journal lines created.
