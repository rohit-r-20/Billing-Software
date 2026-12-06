# Phase 2F.2C-3 — Traditional Sales Account Mapping Report

**Milestone:** Phase 2F.2C-3: Automated General Ledger & Journal Integration  
**Component:** Chart of Accounts & Mapping Rules  
**Status:** VALIDATED  
**Date:** 2026-11-26  

---

## 1. Overview & Account Mapping Architecture

Traditional Sales journal entries debit asset accounts (Cash, Bank, Customer Receivables) and credit revenue/liability accounts (Sales, Output GST, Round-Off).

The system enforces rigorous account resolution through standard codes ensured by `TraditionalAccountingService.ensure_standard_accounts()`, dynamic debtor accounts created under "Sundry Debtors", and designated bank accounts.

---

## 2. Standard Accounts & Group Hierarchy

| Standard Code | Account Name | Account Type | Natural Balance | Account Group Code | Group Nature |
| :--- | :--- | :--- | :---: | :--- | :--- |
| `CASH` | Cash in Hand | Cash | Debit (DR) | `GRP_CASH` | ASSET |
| `SALES` | General Sales | Sales | Credit (CR) | `GRP_SALES` | INCOME |
| `OUTPUT_CGST` | Output CGST | Liability | Credit (CR) | `GRP_OUTPUT_GST` | LIABILITY |
| `OUTPUT_SGST` | Output SGST | Liability | Credit (CR) | `GRP_OUTPUT_GST` | LIABILITY |
| `OUTPUT_IGST` | Output IGST | Liability | Credit (CR) | `GRP_OUTPUT_GST` | LIABILITY |
| `ROUND_OFF` | Round Off Account | Expense | Either (DR/CR) | `GRP_INDIRECT_EXPENSES` | EXPENSE |
| *(Customer ID)* | *(Party / Debtor Name)* | Sundry Debtors | Debit (DR) | `GRP_SUNDRY_DEBTORS` | ASSET |
| *(Bank Acc ID)* | *(Designated Bank Name)* | Bank | Debit (DR) | `GRP_BANK_ACCOUNTS` | ASSET |

---

## 3. Account Resolution Logic

### 3.1 Debit Leg Resolution (Who Pays / Owes)

1. **Cash Sales (`payment_method="CASH"` or default):**
   - Look up company account with `code="CASH"`.
   - Debited with full grand total (`total_due`).
2. **Bank / Digital Sales (`payment_method in ["BANK", "UPI", "CARD", "NEFT", "RTGS", "CHEQUE"]`):**
   - If `bank_account_id` is supplied and valid in the company, debits `bank_account_id`.
   - If not supplied, falls back to `CASH` account.
3. **Credit Sales (`payment_method="CREDIT"` or `is_credit=True`):**
   - Requires explicit `account_id` referencing a valid, active debtor `Account` record.
   - Debited with full grand total (`total_due`).
   - If `account_id` is missing or inactive, raises `ValueError` before invoice persistence.

### 3.2 Credit Leg Resolution (Revenue & Tax)

1. **Sales Revenue (`SALES`):**
   - Credited with invoice net taxable amount (`taxable_amount`).
   - Discounts (percentage or flat) reduce the taxable amount prior to journal credit.
2. **Output GST (`OUTPUT_CGST`, `OUTPUT_SGST`, `OUTPUT_IGST`):**
   - **Intrastate Sales (`sale_type` starts with `L/GST`):** Credited to `OUTPUT_CGST` (50% of tax) and `OUTPUT_SGST` (50% of tax).
   - **Interstate Sales (`sale_type` starts with `I/GST`):** Credited to `OUTPUT_IGST` (100% of tax).
   - **Exempt / Zero-Rated Sales (`sale_type` is `Exempt` or `0%`):** No GST lines created.
3. **Round-Off (`ROUND_OFF`):**
   - If `round_off > 0.00` (e.g. upward rounding to nearest rupee): Credited to `ROUND_OFF`.
   - If `round_off < 0.00` (e.g. downward rounding to nearest rupee): Debited to `ROUND_OFF` (`abs(round_off)`).
   - If `round_off == 0.00`: No round-off line created.

---

## 4. Multi-Tenant Scoping

All accounts are strictly scoped by `company_id`. The journal posting service verifies that all accounts in the entry belong to the transaction's `company_id`. Cross-tenant account references are prevented by foreign key constraints and application-level verification.
