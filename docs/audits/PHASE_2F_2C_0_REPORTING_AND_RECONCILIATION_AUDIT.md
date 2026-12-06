# PHASE 2F.2C-0 — REPORTING AND RECONCILIATION AUDIT
## Sales Register, Statutory GST Compliance & Ledger-to-Subledger Reconciliation

**Milestone:** Phase 2F.2C-0: Traditional Sales-to-GL Read-Only Workflow Audit  
**Author:** Anti-Matrix Core Engineering Architecture Team  
**Date:** 2026-11-26  
**Status:** COMPLETE & AUTHORITATIVE  
**Database Integrity:** Verified Unchanged (`data/traditional_billing.db`, `data/anti_matrix_billing.db`)

---

## 1. Executive Summary

This audit assesses the reporting infrastructure, statutory compliance extraction (GSTR-1), and financial reconciliation mechanisms for Traditional Sales Invoices in Alpha Billing V2.

### Critical Defect Register
1. **Sales Register Black Hole:** The primary user interface screen for reviewing sales bills (`view-sales-list`) invokes `window.backend.listVouchers()` (`app.js:7996`). This RPC calls `billing_service.list_vouchers()` which exclusively queries the Fast Billing database (`data/anti_matrix_billing.db`). Traditional sales bills saved to `traditional_billing.db` are **completely invisible** in the Sales Register.
2. **Statutory GSTR-1 Blindness:** `ReportingService.get_gst_summary()` (`services/reporting_service.py:111`) queries `sales_vouchers` from Fast Billing. It contains zero queries for Traditional Billing's `sales_invoices` or `sales_invoice_items`. A business using Traditional Billing has zero automated GST reporting.
3. **P&L and Balance Sheet Distortion:** `TraditionalAccountingService` generates Day Book, General Ledger, Trial Balance, P&L, and Balance Sheet exclusively from `journal_entries` and `journal_entry_lines`. Because traditional sales do not post journal entries, all traditional sales revenue and debtors are missing from these financial statements.
4. **Permanent Subledger Mismatch:** `TraditionalFinancialReconciliationService.reconcile_customer_ar()` reports an automatic 100% mismatch for every customer billed through Traditional Billing.

---

## 2. Sales Register UI Disconnect Analysis

### 2.1 The Code Path in `app.js`
In `app.js` (lines 7992–8037):
```javascript
function renderSalesRegister() {
  salesRegisterTbody.innerHTML = "";
  
  if (window.backend && activeCompany) {
    window.backend.listVouchers(activeCompany.id, (resp) => {
      try {
        const r = JSON.parse(resp);
        if (r.success && Array.isArray(r.data) && r.data.length > 0) {
          salesRegisterCount.textContent = `Total Bills: ${r.data.length}`;
          ...
```
And in `desktop/web_bridge.py` (lines 837–842):
```python
@pyqtSlot(str, result=str)
def listVouchers(self, company_id: str) -> str:
    auth_cid = self._require_authorized_company(company_id)
    vouchers = billing_service.list_vouchers(auth_cid)
    return json.dumps({"success": True, "data": vouchers}, default=str)
```
`billing_service` is an instance of `BillingService` from `services/billing_service.py` connected to `db_manager` (Fast Billing SQLite database).

### 2.2 Operational Consequence
When an operator saves a Traditional Sales Invoice:
- The backend assigns voucher number (e.g. `INV-001`) and saves it to `sales_invoices` in `traditional_billing.db`.
- The UI triggers `renderSalesRegister()`.
- `listVouchers()` executes `SELECT * FROM sales_vouchers WHERE company_id = ?` against `anti_matrix_billing.db`.
- Invoice `INV-001` is not present in that database.
- The UI displays: `"No sales bills recorded yet. Click '+ New Sales Bill' to create Bill #001."`
- The operator assumes the invoice was lost and re-enters the transaction, causing phantom duplicate voucher numbers and confused operators.

---

## 3. Statutory GST Reporting Audit (GSTR-1 Requirements)

Indian GST regulations require GSTR-1 returns to be segmented into specific categories. Traditional Billing's schema (enhanced in Migrations 010–013) possesses the raw data required, but lacks the reporting extraction queries:

### 3.1 GSTR-1 Table Mapping Matrix

| GSTR-1 Table | Category | Traditional DB Source Tables & Conditions | Current System Availability |
|---|---|---|---|
| **Table 4 (B2B)** | Sales to Registered Dealers | `sales_invoices` JOIN `accounts` ON `accounts.gstin IS NOT NULL AND accounts.gstin != ''`. | **MISSING** (No query exists) |
| **Table 5 (B2C Large)** | Inter-state Sales > ₹2.5 Lakh to unregistered buyers | `sales_invoices` WHERE `sale_type LIKE 'I/GST%'` AND `grand_total > 250000` AND (`account_id IS NULL` OR `accounts.gstin IS NULL`). | **MISSING** (No query exists) |
| **Table 7 (B2C Small)** | Intra-state sales + Inter-state $\le$ ₹2.5 Lakh to unregistered buyers | `sales_invoices` WHERE NOT B2B and NOT B2C Large, aggregated by Tax Rate. | **MISSING** (No query exists) |
| **Table 9B (CDNR / CDNUR)** | Credit / Debit Notes issued to registered / unregistered buyers | `sales_returns` JOIN `sales_return_items`. | **MISSING** (No query exists) |
| **Table 12 (HSN Summary)** | Itemized summary of goods sold by HSN code, UQC, quantity, and tax | `sales_invoice_items` GROUP BY `hsn`, `unit`, `tax_rate`. | **READY IN SCHEMA** (Migration 011 created columns, but write path needs activation) |
| **Table 13 (Document Summary)** | Serial numbering: start, end, total count, and cancelled count | `sales_invoices` GROUP BY `series`, `financial_year`. | **MISSING** (No query exists) |

---

## 4. General Ledger Financial Statements Audit

`TraditionalAccountingService` provides the following reporting endpoints:
1. `get_general_ledger(company_id, account_id, ...)`: Extracts running ledger entries from `journal_entry_lines`.
2. `get_day_book(company_id, date, ...)`: Extracts daily vouchers.
3. `get_trial_balance(company_id, ...)`: Generates two-column or four-column Trial Balance across all active accounts.
4. `get_profit_and_loss(company_id, ...)`: Computes Trading Account (Sales, Opening Stock, Purchases, Direct Expenses, Closing Stock) and Operating P&L.
5. `get_balance_sheet(company_id, ...)`: Computes Assets (Current, Fixed) vs Liabilities & Equity.
6. `get_receivables_report(company_id, ...)`: Computes Sundry Debtors aging and balances.

### Audit Verification:
Because sales invoices do not trigger `record_sales_journal()`:
- `get_general_ledger()` for `SALES` (Account Code: `SALES`) yields zero entries.
- `get_profit_and_loss()` displays ₹0.00 for Sales Income.
- `get_trial_balance()` shows zero turnover.
- Financial auditability is completely compromised.

---

## 5. Subledger vs. General Ledger Reconciliation Engine

`TraditionalFinancialReconciliationService` (`services/traditional_financial_reconciliation_service.py`) provides automated integrity verification:

### 5.1 `reconcile_customer_ar(company_id, customer_account_id, as_of_date)`
- Queries `Account` (type: `Debtor` or `Both`).
- Computes `net_gl_ar` from General Ledger.
- Computes `subledger_net` from `SaleInvoice` outstanding minus `CustomerReceipt` unallocated advances.
- Evaluates:
  $$\text{diff} = \text{net\_gl\_ar} - \text{subledger\_net}$$
- Under current conditions:
  - $\text{net\_gl\_ar} = 0.00$
  - $\text{subledger\_net} = \text{Grand Total of Invoices}$
  - $\text{diff} = -\text{Grand Total}$
  - `is_balanced = False`
  - `mismatched_count` equals the number of billed customers.

### 5.2 `reconcile_cash_and_bank(company_id, as_of_date)`
- Compares GL Cash-in-Hand balance with recorded cash vouchers.
- Because cash sales do not debit Cash-in-Hand in GL, the physical cash drawer does not match the accounting book balance.

### 5.3 `detect_orphan_or_duplicate_journals(company_id)`
- Verifies that every journal entry with `reference_type = 'SALES_INVOICE'` points to an existing `SaleInvoice`.
- Because zero sales journals currently exist, this check reports 0 orphans, but only due to total absence of posting.

---

## 6. Audit Conclusion & Phase 2F.2C-6 Remediation Plan

To resolve reporting and reconciliation failures:
1. **Traditional Sales Register RPC:** Implement `traditional_listSaleInvoices(filters)` in `web_bridge.py` and update `renderSalesRegister()` in `app.js` to call it when `isTrad` is true.
2. **Traditional GST Extraction Service:** Implement `get_traditional_gst_summary()` and `get_traditional_gstr1_report()` querying `sales_invoices`, `sales_invoice_items`, and `sales_returns`.
3. **Automated Reconciliation Verification:** Once Phases 2F.2C-1 through 2F.2C-4 are implemented, `reconcile_customer_ar()` must run in continuous integration tests to guarantee $\text{diff} = 0.00$ across all customer accounts.
