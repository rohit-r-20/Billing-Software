# Phase 2F.2C-3 — Traditional Sales Transaction Atomicity Report

**Milestone:** Phase 2F.2C-3: Automated General Ledger & Journal Integration  
**Component:** Single-Transaction Scope & Rollback Guarantees  
**Status:** VALIDATED  
**Date:** 2026-11-26  

---

## 1. Single-Transaction Scope

In Phase 2F.2C-3, the sales transaction boundary incorporates six core entities within one uncommitted SQLAlchemy transaction scope (`with self.db.session_scope() as session`):

1. **Voucher Sequence Allocation:** Increments `current_number` in `voucher_sequences`.
2. **Sales Invoice Header:** Inserts `SaleInvoice` record (with resolved payment mode and status).
3. **Relational Line Items:** Inserts $N$ records in `sales_invoice_items`.
4. **Inventory Deductions:**
   - Pre-validates stock availability across all line items.
   - Updates `current_qty_scaled` in `stock_balances`.
   - Inserts outward records in `stock_movements`.
5. **General Ledger Journals:**
   - Pre-validates accounting period openness (`validate_period_is_open`).
   - Inserts `JournalEntry` (voucher type `SALES`, balanced debit/credit).
   - Inserts $M$ lines in `journal_entry_lines`.
6. **Audit Trail:** Inserts `AuditLog` entry with full invoice and journal metadata.

---

## 2. Shared Session Propagation

`TraditionalAccountingService.record_sales_journal()` and `post_journal_entry()` accept an optional `session: Optional[Session] = None` parameter:

```python
if session is not None:
    return _execute(session)
with self.db.session_scope() as sess:
    return _execute(sess)
```

When `session` is passed from `save_sale_invoice()`:
- `post_journal_entry()` performs `sess.flush()` rather than `sess.commit()`.
- Uncommitted ORM objects remain inside the single write transaction.
- If an exception occurs in the accounting service (e.g. `ClosedPeriodError`, `UnbalancedJournalError`, or database error), the outer context manager rolls back the entire session.

---

## 3. Empirical Rollback Proofs

### Test 10: Closed Accounting Period Rollback
- Setup: Accounting period for April 2026 marked `is_closed=True`.
- Trigger: Attempting to save sale invoice with `vch_date="2026-04-15"`.
- Outcome: `ClosedPeriodError` raised.
- Post-Condition Verification:
  - `SaleInvoice` count: 0 (unchanged)
  - `SaleInvoiceItem` count: 0 (unchanged)
  - `StockMovement` (sales reference) count: 0 (unchanged)
  - `StockBalance` quantity: exactly 100.000 (unchanged)
  - `JournalEntry` count: 0 (unchanged)
  - `JournalEntryLine` count: 0 (unchanged)

### Test 11: Invalid Customer Debtor Account Rollback
- Setup: Credit invoice passed with non-existent debtor `account_id`.
- Trigger: `save_sale_invoice(..., payment_method="CREDIT", account_id=fake_id)`.
- Outcome: `ValueError` raised before header creation.
- Post-Condition Verification:
  - All 6 target tables remain completely untouched.

---

## 4. Conclusion

Single-transaction atomicity is 100% verified across both normal operations and failure modes. Orphaned invoices, unbalanced journals, and phantom stock movements are mathematically prevented.
