# Anti-Matrix Billing V2 — Supported Import Formats & Adapter Matrix

**Date:** `2026-12-04`  
**Module:** `services/data_import_parsers.py`

---

## 1. File Formats Verified & Implemented

| Format | Parser Implementation | Supported Features | Security & Size Guards | Explicit Unsupported / Rejections |
|---|---|---|---|---|
| **CSV (`.csv`)** | Python stdlib `csv` (`Sniffer` delimiter detection for `,`, `;`, `\t`, `\|`) | UTF-8 BOM (`utf-8-sig`), fallback `cp1252`/`latin-1`, quoted fields, header deduplication, blank row skip, 1-based line numbers | Max `25 MB`; path normalization + basename check; HTML/CSV export formula escaping | Binary files, zero-header files, >50,000 rows per file cap |
| **Microsoft Excel (`.xlsx`)** | Pure stdlib `zipfile` + hardened `xml.etree.ElementTree` (`openpyxl` not installed in `.venv`) | Multi-sheet detection (`xl/workbook.xml`), `sharedStrings.xml`, inline strings, numeric & Excel `1900`-epoch serial date detection, empty column normalization | Max `25 MB` compressed / `50 MB` uncompressed XML (ZIP bomb rejection); rejects DTD/ENTITY inside XML parts | Legacy binary `.xls` rejected with instruction to re-save as `.xlsx` or `.csv`; macro `.xlsm` rejected |
| **XML (`.xml`)** | Hardened `xml.etree.ElementTree` with pre-parse DTD scan | Auto-detects repeating record elements (e.g., `<ROW>`, `<ITEM>`, `<LEDGER>`, `<VOUCHER>`, `<RECORD>`, `<TALLYMESSAGE>`) and flattens nested child attributes cleanly | Rejects `<!DOCTYPE`, `<!ENTITY`, external `SYSTEM`/`PUBLIC` refs (XXE / entity-expansion protection); max `25 MB` & bounded depth (`64`) | Arbitrary binary files, DTD-bearing XML |

---

## 2. Source Software Adapters

| Source Software | Verification Status | Adapter Behavior |
|---|---|---|
| **CSV (`.csv`)** | **Fully Verified** | Direct tabular header analysis + synonym auto-mapping across all 11 business categories. |
| **Microsoft Excel (`.xlsx`)** | **Fully Verified** | Direct sheet-by-sheet header analysis + synonym auto-mapping across all 11 business categories. |
| **Generic XML (`.xml`)** | **Fully Verified** | Direct repeating-node extraction + header analysis + synonym auto-mapping. |
| **Tally / TallyPrime** | **Requires Anonymised Export Samples for Full Certification** | Recognizes standard Tally XML envelope root (`<ENVELOPE>`) / tabular CSV-XLSX Tally exports when explicit fields match verified mapping rules. **No live Tally sample XML/XLSX files exist in repo.** Fails closed on proprietary `.900` / `.TSF` binary DB files (`Tally binary database files are unsupported; export XML or Excel/CSV from Tally`). |
| **BUSY** | **Requires Anonymised Export Samples for Full Certification** | Inspects CSV/XLSX/XML BUSY exports via header/structure detection and explicit field mapping. **No live BUSY export samples exist in repo.** Fails closed on binary `.bds` / Access `.mdb` files (`BUSY binary database files are unsupported; export Excel/CSV/XML from BUSY`). |

---

## 3. Data Categories vs Engine Compatibility

| Category | Traditional Billing (`TraditionalDatabaseManager`) | Fast Billing POS (`DatabaseManager`) |
|---|---|---|
| `company_config` (Profile, GSTIN, PAN, State, FY, Numbering) | **Supported** (with conflict guard) | `pos_config` subset (`company_configs`) |
| `branches_godowns` (Warehouses/Godowns/Single Branch) | **Supported** (tracks `godowns` / validates `BR01`) | `godowns` / default branch |
| `tax_config` (GST/Tax defaults) | **Supported** (`gst_tax_configurations`) | JSON `fast_gst_tax_configurations.json` |
| `chart_of_accounts` (Ledgers & Groups) | **Supported** (`accounts`, `account_groups`, `account_group_mappings`) | **Blocked** (`UNSUPPORTED_IN_FAST_BILLING`) |
| `customers` | **Supported** (`Account` `Debtor`/`Both` + `CustomerCreditProfile`) | **Supported** (`accounts` Debtor) |
| `suppliers` | **Supported** (`Account` `Creditor`/`Sundry Creditors`) | **Supported** (`suppliers`) |
| `products` (Items, SKUs, Barcodes, Prices, HSN, GST%) | **Supported** (`items`, `item_barcodes`) | **Supported** (`items`, `item_barcodes`) |
| `opening_balances` (Asset/Liability/Equity cut-off) | **Supported** (`OPENING` JournalEntry via `post_opening_balances`) | **Blocked** (`UNSUPPORTED_IN_FAST_BILLING`) |
| `opening_stock` | **Supported** (`StockBalance` + `StockMovement` `OPENING` via `TraditionalInventoryService`) | **Supported** (`stock_balances` + `stock_movements` `OPENING`) |
| `purchase_vouchers` | **Supported** (`PurchaseVoucher`, `PurchaseVoucherItem`, AP ledger) | **Blocked in Phase 1 Migration Centre** (or explicit unsupported note) |
| `sales_invoices` | **Supported** (`SaleInvoice`, `SaleInvoiceItem`) | **Blocked** (use legacy JSON POS import if needed) |
| `returns` (Sales Return / Purchase Return) | **Supported** (`SaleReturn` / `PurchaseReturn` historical rows) | **Blocked** |
| `receipts_payments` (Allocations + Unallocated) | **Supported** (`CustomerReceipt`/`ReceiptAllocation`, `SupplierPayment`/`PaymentAllocation`) | **Blocked** |
| `journals` (Journal, Contra, Debit/Credit, Adjustments) | **Supported** (`JournalEntry` + `JournalEntryLine`, strict `DR == CR`) | **Blocked** |
| `quotations` / `other_historical` | `quotations` **Supported** (`Quotation`/`QuotationItem`); Orders/Delivery Notes/Cost Centres -> **Explicit Unsupported Archive Report** | **Archived as Unsupported** |
