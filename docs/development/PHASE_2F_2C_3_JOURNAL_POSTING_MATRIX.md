# Phase 2F.2C-3 — Traditional Sales Journal Posting Matrix

**Milestone:** Phase 2F.2C-3: Automated General Ledger & Journal Integration  
**Component:** Journal Posting Matrix & Double-Entry Scenarios  
**Status:** VALIDATED  
**Date:** 2026-11-26  

---

## 1. Scenario Posting Matrix

| Scenario # | Scenario Description | Sale Type | Payment Mode | Accounts Debited | Accounts Credited | Line Count | Status |
| :---: | :--- | :--- | :--- | :--- | :--- | :---: | :---: |
| **S1** | Intrastate Cash Sale (18% GST) | `L/GST-18%` | `CASH` | `CASH` (118.00) | `SALES` (100.00)<br>`OUTPUT_CGST` (9.00)<br>`OUTPUT_SGST` (9.00) | 4 | `PAID` |
| **S2** | Interstate Cash Sale (18% IGST) | `I/GST-18%` | `CASH` | `CASH` (118.00) | `SALES` (100.00)<br>`OUTPUT_IGST` (18.00) | 3 | `PAID` |
| **S3** | Exempt / Zero-GST Cash Sale | `Exempt` | `CASH` | `CASH` (150.00) | `SALES` (150.00) | 2 | `PAID` |
| **S4** | Intrastate Credit Sale (Sundry Debtor) | `L/GST-18%` | `CREDIT` | `(Debtor Acc)` (236.00) | `SALES` (200.00)<br>`OUTPUT_CGST` (18.00)<br>`OUTPUT_SGST` (18.00) | 4 | `UNPAID` |
| **S5** | Bank Sale with Designated Account | `L/GST-18%` | `BANK` | `(Bank Acc)` (118.00) | `SALES` (100.00)<br>`OUTPUT_CGST` (9.00)<br>`OUTPUT_SGST` (9.00) | 4 | `PAID` |
| **S6** | Sale with Upward Round-off (+0.47) | `L/GST-18%` | `CASH` | `CASH` (118.00) | `SALES` (99.60)<br>`OUTPUT_CGST` (8.96)<br>`OUTPUT_SGST` (8.97)<br>`ROUND_OFF` (0.47) | 5 | `PAID` |
| **S7** | Sale with Downward Round-off (-0.12) | `L/GST-18%` | `CASH` | `CASH` (118.00)<br>`ROUND_OFF` (0.12) | `SALES` (100.10)<br>`OUTPUT_CGST` (9.01)<br>`OUTPUT_SGST` (9.01) | 5 | `PAID` |
| **S8** | Multi-Item with Line Discounts | `L/GST-18%` | `CASH` | `CASH` (1333.00)<br>`ROUND_OFF` (0.40) | `SALES` (1130.00)<br>`OUTPUT_CGST` (101.70)<br>`OUTPUT_SGST` (101.70) | 5 | `PAID` |
| **S9** | Explicit GL Bypass (`post_gl=False`) | `L/GST-18%` | `CASH` | *(None - Skipped)* | *(None - Skipped)* | 0 | `PAID` |

---

## 2. Mathematical Balancing Formula

For every posted journal entry $J$:

$$\text{Total Debit} = \sum_{l \in \text{Lines}} l.\text{debit}$$
$$\text{Total Credit} = \sum_{l \in \text{Lines}} l.\text{credit}$$
$$\text{Total Debit} = \text{Total Credit} > 0$$

Database Check Constraint:
```sql
CONSTRAINT chk_journal_entries_total_balanced CHECK (total_debit = total_credit)
```
Any mismatch triggers an immediate database-level `IntegrityError` and transaction abort.

---

## 3. Metadata Linkage

Every `JournalEntry` contains:
- `voucher_type`: `"SALES"`
- `reference_type`: `"SALES_INVOICE"`
- `reference_id`: `SaleInvoice.id`
- `idempotency_key`: `f"SALES_JOURNAL:{SaleInvoice.id}"`
- `status`: `"POSTED"`
