# ALPHA BILLING V2 — PURCHASE COMPLETION REGISTER

**Document:** Workstream 3 Deliverable (Product Ownership & Completion Initiative)  
**Audit Mode:** Strictly Read-Only Code & Test Inspection  
**Baseline HEAD Commit:** `e63fa619f8c885ca7ef9719ddbb23c86adc734d8`  
**Audit Date:** 2026-11-25  

---

## 1. Executive Architectural Overview

The Purchase subsystem operates across a **split-brain dual-database architecture** between Fast Billing (`db/database.py`, `db/migrations/*.sql`) and Traditional Billing (`db/traditional_database.py`, `traditional_migrations/versions/*`):
1. `PurchaseService._get_db_and_company_id` (`services/purchase_service.py:54-86`) checks primary Fast `db` first, whereas `SupplierService._get_db_and_company_id` (`services/supplier_service.py:72-110`) checks `traditional_db_manager` first.
2. `traditional_migrations/versions/` lacks Alembic migrations for `purchase_vouchers`, `purchase_voucher_items`, `purchase_price_history`, `purchase_returns`, `purchase_return_items`, `suppliers`, `godowns`, and `stock_batches`.
3. `PurchaseService` executes Fast-Billing-shaped SQL into `voucher_sequences`, `stock_movements`, and `journal_entries` when running in Traditional mode, silently swallowing SQL errors while `TraditionalAccountingService.record_purchase_journal` and `TraditionalInventoryService.record_stock_inward` remain uncalled, and `TraditionalPaymentService` uses Traditional `accounts` rather than `suppliers`.

*Note: Phase 2E.2 standardized all monetary Decimal quantization (`ROUND_HALF_UP`) and eliminated the duplicate `PURCHASE_RETURN` journal insertion bug found in `services/purchase_service.py:2037-2140`. Remaining architectural, UI, and Traditional-mode integration findings from the Workstream 3 audit are documented in full below.*

---

## 2. Classification Matrix (All 13 Purchase Functional Areas)

| # | Functional Area | Status | Priority | Primary Blocker / Gap |
| :-: | :--- | :--- | :---: | :--- |
| 1 | Purchase Entry | `PARTIALLY COMPLETE` | **P0/P1** | Traditional DB missing purchase migrations/journal integration; custom voucher numbering bypassed on save; `sub-add-ocr` targets wrong modal ID |
| 2 | Supplier Invoice Details | `PARTIALLY COMPLETE` | **P0/P1** | Conflicting unique constraints across SQL/ORM; duplicate check skipped on modify; `validate_gstin` never called; no UI fields for supplier GSTIN/state |
| 3 | Supplier Selection | `PARTIALLY COMPLETE` | **P0** | Two disconnected stores (`suppliers` vs Traditional `accounts`); inverted DB routing order; `credit_limit` never enforced |
| 4 | Product & Quantity Entry | `PARTIALLY COMPLETE` | **P0/P1** | `loadCatalogueItemsForPurchase` Fast-only; JS field mismatches (`purc_price` vs `purchase_price`); missing `expiry_date` input; no per-godown balances |
| 5 | Purchase Tax (GST / ITC) | `PARTIALLY COMPLETE` | **P0/P1** | UI `calcPurchaseTotals` never computes IGST; `PurchaseService` ignores `GstTaxConfiguration` (RCM, Cess, Composition, Inclusive rate, Non-GST suppression) |
| 6 | Purchase Pricing & Landed Cost | `PARTIALLY COMPLETE` | **P0/P1** | UI banner & history modal read wrong JSON keys (`source`, `last_purchase_date`, `voucher_no`, `discount_pct`), breaking rate provenance UI |
| 7 | Stock Receipt (Movements / WAC) | `PARTIALLY COMPLETE` | **P0/P1** | Traditional `stock_movements` insert fails silently (`qty` vs `qty_scaled`); `InventoryService` Fast-only; returns ignored in dynamic WAC |
| 8 | Purchase Returns | `PARTIALLY COMPLETE` | **P0/P1** | Duplicate journal fixed in 2E.2, but Traditional schema missing, no negative-stock guard, `outstanding_balance` not updated, no Register UI |
| 9 | Debit Notes | `PARTIALLY COMPLETE` | **P1** | Standalone `Dr. Note (w/o Items)` is placeholder; `_get_purchase_return_record` Fast-only & drops IGST; no Print button on return workspace |
| 10 | Supplier Payments | `PARTIALLY COMPLETE` | **P0/P1** | `get_supplier_bills_for_payment` stubbed (`"Friend 2 pending"`); `create_supplier_payment` ignores `purchase_vouchers`; no Fast DB supplier payment |
| 11 | Supplier Outstanding Balances | `PARTIALLY COMPLETE` | **P0** | Split-brain AP (`suppliers.current_balance` vs GL AP); `openSupplierLedgerModal` reads wrong JSON keys; dashboard payables hardcoded `None` |
| 12 | Purchase Modify & Cancellation | `PARTIALLY COMPLETE` | **P0** | `openModifyPurchaseVoucher` resets rates/discounts/dates/payment modes via wrong keys; `modify_purchase_voucher` wipes `amount_paid` & ignores returns |
| 13 | Purchase Reports | `PARTIALLY COMPLETE` | **P0/P1** | `renderPurchaseRegister` reads `paid_amount`/`voucher_date`; `#view-reports` calls `traditional_getSupplierOutstanding("", ...)`; Purchase analytics & ITC reports missing |

---

## 3. Detailed Register by Area

### 3.1 Purchase Entry (`PARTIALLY COMPLETE` — **P0/P1**)
- **Current Implementation:** `#view-purchase-entry` (`index.html:2321-2509`) with supplier/godown/items/freight/handling, OCR import (`#modal-invoice-ocr`), and backend `PurchaseService.create_purchase_voucher`.
- **Source Files & Functions:** `app.js:12927-12990, 13473-13609, 14557-14665`, `js/navigation.js:150-161, 325, 729-735`, `desktop/web_bridge.py:972-990, 1515-1521`, `services/purchase_service.py:54-86, 149-293, 484-929`, `services/ocr_service.py:27-74`.
- **Backend & DB Dependencies:** `purchase_vouchers`, `purchase_voucher_items`, `voucher_sequences`, `ocr_invoice_drafts`, `journal_entries`, `journal_entry_lines`, `audit_logs`.
- **Existing Tests:** `tests/test_purchase_module_complete.py`, `tests/test_enterprise_erp_backend.py`, `tests/test_p2b_voucher_workspaces.py`.
- **Missing Functionality & Defects:**
  1. `traditional_migrations/versions/` lacks migrations for `purchase_vouchers` and `purchase_voucher_items`. Traditional journal insertion uses Fast columns and swallows errors instead of calling `TraditionalAccountingService.record_purchase_journal`.
  2. `_allocate_purchase_voucher_number` (`purchase_service.py:214-293`) ignores `voucher_numbering_service` custom format (`PUR-{seq:06d}` hardcoded) while preview `get_next_purchase_voucher_number` (`195-208`) honors it (with hardcoded `"2026-2027"`/`"BR01"`).
  3. Sidebar link `sub-add-ocr` (`js/navigation.js:325`) targets non-existent `modalId: "modal-ocr"` instead of `modal-invoice-ocr`; OCR populates neither Traditional DB nor supplier dropdown.
  4. `is_draft` and `due_date` lack UI controls; `validate_period_is_open` is never checked.
- **Business Decisions Required:** Confirm Traditional DB purchase migration ownership & whether Draft Purchase Vouchers and Due Date fields belong in UI.
- **Acceptance Criteria:** Purchase creation posts atomically to active DB (including `TraditionalAccountingService` & `TraditionalInventoryService` in Traditional mode), honors configured voucher numbering, and resolves OCR supplier + modal navigation cleanly.

### 3.2 Supplier Invoice Details (`PARTIALLY COMPLETE` — **P0/P1**)
- **Current Implementation:** Captures `supplier_invoice_no` & `supplier_invoice_date` (`index.html:2353-2359`) with `check_duplicate_supplier_invoice` (`purchase_service.py:295-323`).
- **Existing Tests:** `tests/test_enterprise_erp_backend.py`, `tests/test_gst_tax_configuration.py`.
- **Missing Functionality & Defects:** Conflicting unique rules across SQL (`(company_id, supplier_name, supplier_invoice_no, supplier_invoice_date)`), Fast ORM (`(company_id, supplier_id, supplier_invoice_no)`), and Traditional ORM (no constraint); duplicate check skipped during `modify_purchase_voucher`; `gst_tax_config_service.validate_gstin` never invoked; UI lacks inputs for `supplier_gstin`, `supplier_state`, and `place_of_supply`.
- **Business Decisions Required:** Standardize unique supplier bill key (`(company, supplier, inv_no)` vs including `inv_date`), and strict GSTIN validation rules.
- **Acceptance Criteria:** Duplicate bill check catches conflicts cleanly on create and modify without raw `IntegrityError`; supplier GSTIN & state/PoS editable and validated when supplied.

### 3.3 Supplier Selection (`PARTIALLY COMPLETE` — **P0**)
- **Current Implementation:** Supplier dropdown (`#pur-supplier-select`), standalone `#view-supplier-master`, quick-add `#modal-supplier-form`, backed by `SupplierService` & auto-registration inside `PurchaseService`.
- **Existing Tests:** `tests/test_supplier_company_context_and_phone.py`, `tests/test_p2d1_supplier_master_navigation.py`, `tests/test_permanent_party_masters.py`.
- **Missing Functionality & Defects:** `SupplierService` uses `suppliers` while `TraditionalPaymentService` uses `accounts` (`Creditor`/`Both`); creating Creditor in Traditional Account Master does not sync to `suppliers`; `SupplierService` and `PurchaseService` resolve Traditional vs Fast DB in opposite precedence orders; `save_supplier` returns stale `op_bal` as `current_balance` on edit; modal lacks `contact_person`, `pincode`, `payment_terms`, bank fields, and `is_active`; `credit_limit` never checked; changing supplier on UI does not refresh rates/IGST.
- **Business Decisions Required:** Consolidate supplier master onto one authoritative store per mode and decide credit-limit enforcement behavior.
- **Acceptance Criteria:** Supplier Master, Purchase Entry, Supplier Payments, and AP Outstandings share a single synchronized supplier record per company/mode.

### 3.4 Product & Quantity Entry (`PARTIALLY COMPLETE` — **P0/P1**)
- **Current Implementation:** Grid supports qty, `free_qty`, cost rate, discount %, GST %, batch no, godown dropdown, barcode scan.
- **Existing Tests:** `tests/test_purchase_module_complete.py`, `tests/test_migration_008_and_godown_repair.py`.
- **Missing Functionality & Defects:** `loadCatalogueItemsForPurchase` queries Fast DB `catalogue_service.search_items` even in Traditional mode; JS field mismatches (`purchase_price`/`cost_price` vs `purc_price`, `barcode` vs `barcodes`, `tax_rate` vs `tax_category`); `selectProductFromModal` falls back to `sales_price` instead of `getLatestPurchaseRate`; `expiry_date` input missing despite table header `Batch / Exp`; `stock_balances` tracks only `(branch_id, item_id)` (not per godown); `unit_conversions` ignored; `hsn` hardcoded `""` on save; `stock_batches` ignored on modify/return.
- **Business Decisions Required:** Per-godown inventory tracking & multi-UOM purchase conversion scope; batch/expiry mandatory enforcement tied to `InventoryConfiguration`.
- **Acceptance Criteria:** Product autocomplete works in both modes with accurate default cost rates, HSN persisted on lines, `expiry_date` captured, and godown selection safely resolved.

### 3.5 Purchase Tax (GST & ITC) (`PARTIALLY COMPLETE` — **P0/P1**)
- **Current Implementation:** `calculate_purchase_taxes_and_landed_costs` (`purchase_service.py:346-482`) computes CGST+SGST vs IGST using company vs supplier state with `Decimal` `ROUND_HALF_UP` (standardized in Phase 2E.2).
- **Missing Functionality & Defects:** UI `calcPurchaseTotals` (`app.js:13255-13308`) always computes 50/50 CGST+SGST (`totalIgst` stays 0); `PurchaseService` ignores `GstTaxConfiguration` flags (`default_tax_mode` inclusive/exclusive, `enable_rcm`, `enable_cess`, `registration_type`, `hsn_enforcement_mode`); `Non-GST Purchase` still computes tax if line `tax_rate > 0`; `cess_amount` hardcoded `0.0`.
- **Business Decisions Required:** Required GST features for Purchase V2: Reverse Charge Mechanism (RCM), Composition/Exempt supplier tax suppression, Cess, ineligible ITC capitalization, and tax-inclusive purchase rates.
- **Acceptance Criteria:** UI live tax preview matches backend intra/inter-state split and tax-inclusive/Non-GST rules cleanly.

### 3.6 Purchase Pricing & Landed Cost (`PARTIALLY COMPLETE` — **P0/P1**)
- **Current Implementation:** 3-tier `get_latest_purchase_rate` (`same_supplier_history` -> `cross_supplier_history` -> `item_master_default`), pro-rata freight/handling apportionment into `landed_cost`, and audit table `purchase_price_history` (`008` migration).
- **Existing Tests:** `tests/test_purchase_module_complete.py`, `tests/test_migration_008_and_godown_repair.py`, `tests/test_p2e2_financial_rounding_standardization.py`.
- **Missing Functionality & Defects:** UI `renderRatePrecedenceBanner` and `openItemPurchasePriceHistoryModal` read mismatched keys (`source`, `last_purchase_date`, `voucher_no`, `discount_pct` instead of `precedence`, `last_date`, `last_vch_no`, `voucher_number`, `discount_percent`), causing blank/wrong provenance UI; no GST on freight/handling; `items.purc_price`/`cogs_amount` never synced.
- **Business Decisions Required:** Taxability of purchase freight/handling; automatic update vs manual override of `items.purc_price`/`cogs_amount` on purchase post.
- **Acceptance Criteria:** Rate precedence banner and price history modal display accurate voucher numbers, dates, discounts, and landed costs.

### 3.7 Stock Receipt (`PARTIALLY COMPLETE` — **P0/P1**)
- **Current Implementation:** Updates `stock_balances` (`qty + free_qty`) & `stock_movements` (`unit_cost = landed_cost`) in Fast DB; dynamic WAC in `InventoryService`.
- **Missing Functionality & Defects:** Traditional DB `stock_movements` insert fails silently (`qty` column vs `qty_scaled`); `InventoryService` hardcoded to Fast DB; `PURCHASE_RETURN` cost adjustments excluded from `get_stock_summary` WAC; no per-godown balances.
- **Business Decisions Required:** Route Traditional stock receipts through `TraditionalInventoryService.record_stock_inward`; confirm WAC adjustment rules on returns/modifications.
- **Acceptance Criteria:** Every non-draft Purchase increases branch stock and writes a verified `PURCHASE` movement ledger record in active DB.

### 3.8 Purchase Returns (`PARTIALLY COMPLETE` — **P0/P1**)
- **Current Implementation:** `#view-purchase-return` & `PurchaseService.create_purchase_return` validate linked invoice/company/branch/supplier, enforce cumulative return line quotas, enforce manager authorization & audit logging on ad-hoc returns, deduct stock, adjust `suppliers.current_balance`, and (fixed in Phase 2E.2) quantize `ROUND_HALF_UP`, preserve `IGST`, and post **one** balanced reversal journal.
- **Existing Tests:** `tests/test_p2d3_purchase_return_workspace.py`, `tests/test_p2d3_cumulative_return_enforcement.py`, `tests/test_p2e2_financial_rounding_standardization.py`.
- **Missing Functionality & Defects:** Missing `purchase_returns`/`purchase_return_items` in Traditional migrations; no negative-stock / on-hand check before deducting stock on return; linked returns do not decrement `purchase_vouchers.outstanding_balance`; missing `listPurchaseReturns` register UI and original-invoice picker modal on `#view-purchase-return`; JS delimiter bug (`app.js:15510` splits `" (₹"`) and legacy `postPurchaseReturn` lacks `username`/`role`.
- **Business Decisions Required:** Negative-stock blocking policy for returns; linked `purchase_vouchers.outstanding_balance` reduction vs standalone Debit Note knock-off.
- **Acceptance Criteria:** Invoice picker loads returnable lines cleanly; return cannot exceed available stock or returnable invoice qty; Purchase Return Register lists all posted returns; Traditional DB schema aligned.

### 3.9 Debit Notes (`PARTIALLY COMPLETE` — **P1**)
- **Current Implementation:** Inventory-backed `purchase_returns` print via `VoucherPrintService._get_purchase_return_record`. Standalone `Dr. Note (w/o Items)` (`js/navigation.js:221-226`) is a placeholder.
- **Missing Functionality & Defects:** Standalone financial Debit Note without items is `MISSING`; `_get_purchase_return_record` (`voucher_print_service.py:480-576`) queries Fast DB only & omits IGST; no Print button on `#view-purchase-return`.
- **Business Decisions Required:** Accounting & GST requirements for financial Debit Notes without stock impact.
- **Acceptance Criteria:** Debit Note print works across both DBs with IGST support; `#view-purchase-return` exposes Print/PDF button.

### 3.10 Supplier Payments (`PARTIALLY COMPLETE` — **P0/P1**)
- **Current Implementation:** Traditional `#view-supplier-payment` & `TraditionalPaymentService` handle on-account supplier disbursements, GL posting (`record_supplier_payment`), idempotency, closed-period locking, and reversals.
- **Missing Functionality & Defects:** Bill-by-bill allocation (`get_supplier_bills_for_payment`) is explicitly stubbed (`"Purchase module integration pending (Friend 2)"`), `#view-supplier-payment` (`app.js:18171`) hardcodes `allocations: []`, and `create_supplier_payment` ignores `purchase_vouchers.outstanding_balance` and `suppliers.current_balance`. Fast Billing mode lacks any Supplier Payment workflow.
- **Business Decisions Required:** Complete bill-by-bill AP allocation & Fast DB supplier payment parity.
- **Acceptance Criteria:** Supplier Payments load unpaid `purchase_vouchers`, prevent over-allocation, atomically decrement `purchase_vouchers.outstanding_balance`, post balanced AP journals, and reconcile with `Supplier Outstanding`.

### 3.11 Supplier Outstanding Balances (`PARTIALLY COMPLETE` — **P0**)
- **Current Implementation:** `SupplierService.get_supplier_ledger` (Fast DB `suppliers` + `purchase_vouchers` + `purchase_returns`, Decimal-hardened in Phase 2E.2) vs `TraditionalAccountingService.get_payables_report` & `reconcile_supplier_ap` (Traditional GL).
- **Missing Functionality & Defects:** Split-brain balance divergence between `suppliers.current_balance` (updated by purchases/returns) and Traditional GL AP (updated by payments); `openSupplierLedgerModal` (`app.js:14039-14079`) reads wrong keys (`data.current_balance`, `data.transactions`, `voucher_no`, `particulars`) rendering blank rows & ₹0.00; `get_supplier_ledger` omits `supplier_payments`; `traditional_dashboard_service.py:354-357` hardcodes `payables = None`.
- **Business Decisions Required:** Unify single AP subledger/GL source of truth across Purchases, Returns, and Payments.
- **Acceptance Criteria:** Creating a Purchase increases, Payment decreases, and Return decreases the exact same AP figure across Dashboard KPI, Supplier Master, `#view-supplier-outstanding`, Supplier Ledger Modal, and Trial Balance.

### 3.12 Purchase Modifications & Cancellation (`PARTIALLY COMPLETE` — **P0**)
- **Current Implementation:** `delete_purchase_voucher` & `cancel_purchase_voucher` strictly blocked; `modify_purchase_voucher` exists in Fast DB.
- **Existing Tests:** `tests/test_purchase_module_complete.py`.
- **Missing Functionality & Defects:**
  1. `openModifyPurchaseVoucher` (`app.js:13638-13676`) resets rates (`cost_rate` vs `purchase_rate`), discounts (`discount_pct` vs `discount_percent`), dates (`voucher_date` vs `vch_date`), and payment type (`payment_mode` vs `payment_type`) to blank/0/CREDIT!
  2. `modify_purchase_voucher` (`purchase_service.py:931-1328`) wipes existing `amount_paid`, ignores `purchase_returns` (can reduce qty below already-returned qty!), uses inconsistent credit account name (`"Supplier - {name}"` vs `"{name}"`), hard-deletes audit movements/journals instead of reversing, skips duplicate invoice check, and ignores `data["supplier_id"]`.
- **Business Decisions Required:** Rules for modifying purchases after partial payment/return; whether drafts can be deleted or posted purchases support controlled cancellation.
- **Acceptance Criteria:** Loading a purchase for edit populates every field intact; modifying enforces return/payment floors, checks duplicate bills, preserves paid amount, and maintains consistent GL account naming.

### 3.13 Purchase Reports (`PARTIALLY COMPLETE` — **P0/P1**)
- **Current Implementation:** `#view-purchase-list` (`list_purchase_vouchers`) exists; `AccountingService.get_day_book` lists purchases.
- **Missing Functionality & Defects:**
  1. `renderPurchaseRegister` (`app.js:13759, 13775`) reads `paid_amount` & `voucher_date` instead of `amount_paid` & `vch_date` -> Paid shows ₹0.00 and Status shows UNPAID on all bills!
  2. `#view-reports` (`app.js:9727-9741`) calls `traditional_getSupplierOutstanding("", ...)` causing failure and `renderSupplierOutstandingReport` (`10407-10459`) expects an Array rather than `{ suppliers, total_payable }`.
  3. Zero Purchase reports exist in `REPORT_DEFINITIONS` (`app.js:9461`) or `ReportingService` (no Purchase Register summary, Supplier-wise Purchase, Item Purchase trend, or Input Tax Credit / GSTR-2/3B summary).
  4. `traditional_dashboard_service.py:200-236` queries non-existent `purchase_vouchers` columns (`total_amount`, `voucher_number`, `tax_amount`, `status`).
- **Business Decisions Required:** Confirm V2 Purchase & ITC reporting requirements in `#view-reports`.
- **Acceptance Criteria:** `#view-purchase-list` renders accurate Paid/Balance/Status & dates; `#view-reports` loads Supplier Outstanding cleanly and provides Purchase + ITC registers for both modes.
