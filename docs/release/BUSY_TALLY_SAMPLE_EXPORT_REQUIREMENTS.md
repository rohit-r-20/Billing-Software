# BUSY & Tally / TallyPrime — Anonymised Sample Export Requirements for Migration Certification

**Date:** `2026-12-04`  
**Purpose:** Define the exact anonymised sample files needed from external live **Tally / TallyPrime** and **BUSY** installations to replace unverified structural assumptions (`DATA_IMPORT_SUPPORTED_FORMATS.md`) with verified adapter behavior before certifying Migration Centre production compatibility.

*(Strict Engineering Rule: No undocumented XML tags or BUSY report headers will be guessed or invented before inspecting these samples.)*

---

## 1. Required Tally / TallyPrime Anonymised Sample Exports

*(Note existing Tally version — e.g., `TallyPrime 3.x / 4.x / 5.x` or `Tally.ERP 9 Rel 6.6` — and confirm GST enabled + Financial Year)*

| # | Export Name | How to Export in Tally / TallyPrime | Preferred Format | Exact Business Records Covered | Verification Goal |
|---|---|---|---|---|---|
| **T1** | **Master Data (All Accounting & Inventory Masters)** | `Gateway of Tally -> Chart of Accounts (or Display More Reports -> List of Accounts) -> Alt+E (Export) -> All Masters -> File Format: XML` | `.xml` | Groups (custom + built-in), Ledgers (`Sundry Debtors`, `Sundry Creditors`, `Cash`, `Bank`, `Sales`, `Purchase`, `Duties & Taxes` with GSTIN/State/Opening Balance `DR/CR`), Stock Groups, Units, Godowns, Stock Items (`HSN`, `GST %`, `Opening Qty`, `Opening Rate`, `Opening Value`) | Map exact `<TALLYMESSAGE>` child tags (`<GROUP>`, `<LEDGER>`, `<STOCKITEM>`, `<UNIT>`, `<GODOWN>`), attribute/tag capitalization, nested `<OPENINGBALANCE>` signage convention (negative DR vs positive CR in Tally XML), and `<GSTDETAILS.LIST>` nesting. |
| **T2** | **DayBook / Vouchers Export (Full Sample FY Slice)** | `Gateway -> Display -> Day Book -> Alt+F2 (1-week or 1-month representative slice) -> Alt+E (Export) -> XML (Detailed / All Vouchers)` | `.xml` | At least 2–3 examples each of: `Sales` (B2B GST + B2C Cash + multi-item + discount), `Purchase` (supplier bill no/date + GST + freight), `Credit Note` (Sales Return), `Debit Note` (Purchase Return), `Receipt` (bill-by-bill `Agst Ref` + `On Account`), `Payment` (`Agst Ref` + advance), `Journal`, and `Contra` | Build dedicated Tally `<VOUCHER>` flattener separating header fields (`DATE`, `VOUCHERNUMBER`, `PARTYLEDGERNAME`, `REFERENCE`) cleanly from nested `ALLINVENTORYENTRIES.LIST` and `ALLLEDGERENTRIES.LIST` / `BILLALLOCATIONS.LIST` rows without losing tax/discount splits. |
| **T3** | **Tabular Opening Trial Balance & Stock Summary** *(Cross-check baseline)* | `Trial Balance -> Alt+E -> Excel (.xlsx)` & `Stock Summary -> Alt+E -> Excel (.xlsx)` | `.xlsx` + `.csv` | Opening & Closing Trial Balance totals (`DR`/`CR`), item-wise closing qty & valuation | Verify header row offsets (Tally Excel exports often include company title header lines rows 1–6 before table headers!) and provide ground-truth totals for Quantitative Reconciliation. |
| **T4** | **Bills Receivable & Bills Payable Outstanding** *(Optional if migrating bill-wise open balances)* | `Display -> Statements of Accounts -> Outstandings -> Receivables / Payables -> Alt+E -> Excel/XML` | `.xlsx` or `.xml` | Customer & supplier bill-wise pending invoices (`Ref No`, `Date`, `Pending Amount`) | Verify opening bill-by-bill allocation parity if post-cutoff receipts settle pre-cutoff bills. |

---

## 2. Required BUSY Accounting Software Anonymised Sample Exports

*(Note existing BUSY edition & version — e.g., `BUSY 18 / BUSY 21 Standard or Enterprise` — and GST regime)*

| # | Export Name | Source Menu in BUSY | Preferred Format | Exact Business Records Covered | Verification Goal |
|---|---|---|---|---|---|
| **B1** | **Account Master Export** | `Administration -> Masters -> Account -> List -> Print/Export` (or Account Group/Ledger Grid Export) | `.xlsx` AND `.csv` | Account Name, Alias/Code, Parent Group, Opening Balance (`Dr`/`Cr`), Address, State, GSTIN, PAN, Mobile, Email, Credit Limit/Days | Verify exact BUSY column header names, multi-row report banner offsets, and how BUSY splits amount + `Dr`/`Cr` columns. |
| **B2** | **Item / Stock Master + Opening Stock** | `Administration -> Masters -> Item -> List -> Export` | `.xlsx` AND `.csv` | Item Name, Alias/SKU, Barcode, Item Group, Main Unit, HSN/SAC, Tax Category / GST%, Sale Price, Purchase Price, MRP, Min Stock, Opening Qty & Opening Value | Verify exact column spellings and whether BUSY encodes tax-inclusive vs exclusive prices per Item Master column. |
| **B3** | **Purchase Register / Voucher Export (Item & Tax Wise)** | `Display -> Account Books / GST Registers -> Purchase Register (Item-Wise / Bill-Wise Export)` | `.xlsx` AND `.csv` | Voucher Date, Vch/Bill No, Party Name, Party GSTIN, Purchase Type (`L/GST-18%`, `I/GST-18%`, etc.), Item Name/Code, Qty, Unit, Rate, Discount, Taxable Amt, CGST/SGST/IGST/Cess, Bill Sundry (`Freight`/`Round Off`), Net Total | Verify how BUSY formats multi-line voucher exports (repeated voucher header vs blank continuation rows on line 2+!) and Bill Sundry distribution. |
| **B4** | **Sales Register / Invoice Export (Item & Tax Wise)** | `Display -> Account Books / GST Registers -> Sales Register (Item-Wise)` | `.xlsx` AND `.csv` | Voucher Date, Series, Invoice No, Customer Name, Cash/Credit mode, Item, Qty, Rate, Discount, Taxable Amt, Tax Split, Bill Sundry, Invoice Total | Verify series formatting, continuation row grouping, and GST rounding conventions. |
| **B5** | **Credit Note (Sales Return) & Debit Note (Purchase Return)** | `Display -> Sales Return / Purchase Return Register -> Export` | `.xlsx` OR `.csv` | Return Date, Return No, Original Invoice No/Date, Party Name, Item, Qty, Rate, Tax Split, Return Reason | Confirm exact original invoice reference format for FK/matching linkage. |
| **B6** | **Payment, Receipt, Journal & Contra Registers** | `Display -> Account Books -> Payment / Receipt / Journal / Contra Register -> Export` | `.xlsx` OR `.csv` | Date, Voucher No, Account/Party, Mode (`Cash`/`Bank`/`NEFT`), Debit/Credit or Amount, Short Narration, Against Bill Reference | Map exact ledger/bill-adjustment structure into `receipts_payments` and `journals`. |
| **B7** | **BUSY XML Voucher / Master Sample** *(Only if XML export workflow will be used)* | BUSY Data Export XML | `.xml` | Any sample master + voucher XML export | Verify BUSY's exact XML schema tags before enabling BUSY XML adapter certification. |

---

## 3. Mandatory Anonymisation & Packaging Checklist Before Supplying Samples

Before placing any external BUSY or Tally sample export inside a dedicated test fixture directory (e.g., `fixtures/migration_samples_anonymised/` — **never** commit live customer PII to Git):
1. **Replace Real Parties & Staff:** Pseudonymize business names, customer/supplier names, addresses, phone numbers, email IDs, and bank account numbers.
2. **Synthesize Identifiers Safely:** Replace real `GSTIN` (`15` chars) and `PAN` (`10` chars) with format-valid synthetic values (e.g. `33AABCU9603R1ZM`) if GSTIN validation is being exercised.
3. **Preserve Structure & Arithmetic Exactness:** Do **NOT** delete banner header rows, footer total rows, empty continuation cells, tax/freight rows, decimal places, or negative/credit signage — preserve exact formatting as exported by BUSY / Tally!
4. **Provide Ground-Truth Totals Sheet (`expected_totals.txt` or screenshot values):** Supply the source software's own `Trial Balance Total (DR/CR)`, `Total Stock Qty & Value`, `Sales Register Total`, and `Purchase Register Total` for the anonymised slice so Phase 2 Track D tests can prove exact `0.00` variance reconciliation end-to-end.
