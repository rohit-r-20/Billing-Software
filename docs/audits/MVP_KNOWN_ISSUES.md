# Anti-Matrix Billing V2 — Known Issues, Deferred Items & Release Limitations

**Date:** 2026-12-03  
**Verdict:** `READY WITH DOCUMENTED LIMITATIONS`

---

## 1. Environment & Platform Limitations
1. **Physical 2 GB RAM Hardware & Windows OS Not Tested (`NOT TESTED`):**
   - Performance and RSS/CPU measurements were captured on a macOS arm64 development machine running QtWebEngine in `QT_QPA_PLATFORM=offscreen` mode (`~291 MB` combined Python + Chromium RSS, `0.0%` settled idle CPU).
   - Real interactive rendering, Windows `win32` native window/printer dialogs (`QPrinterInfo`, `ReportLab` spooling), and behavior under real OS memory pressure on a physical **2 GB RAM Windows/macOS computer** must be validated before claiming verified 2 GB compatibility.
2. **Production Databases Remain at Pre-MVP Revisions Until Controlled Deployment:**
   - `data/traditional_billing.db` intentionally remains untouched at Alembic revision `009_merge_config_and_payments`.
   - Before live release on production data, an authorized operator must back up `data/traditional_billing.db`, upgrade Alembic to head `018_add_quotations` (which creates `purchase_vouchers`, `sales_invoice_items`, returns, collections, refunds, and `quotations`), and run `scripts/backfill_sales_invoice_items.py` for historical invoice `001`.

## 2. Deferred Functional Workflows (Outside MVP Core Scope)
1. **Traditional Purchase Return (Debit Note) & Purchase Modify UI (`js`/`web_bridge.py`):**
   - `Modify` button on `#view-purchase-list` is intentionally hidden in Traditional mode; Purchase Return UI continues to await dedicated Traditional Purchase Return IPC/service integration.
2. **Traditional Sales Return (Credit Note), Credit Application, Customer Refund & Sales Modify UI (`js`/`web_bridge.py`):**
   - All backend financial/inventory/AR/refund logic in `services/traditional_product_service.py` and `services/traditional_payment_service.py` is implemented and passing (`2F.2C-5`), but `desktop/web_bridge.py` slots and frontend UI views are deferred post-MVP.
3. **Traditional Financial Reports Routing (`view-reports`):**
   - `generateActiveReport()` routes `customer_outstanding` and `reconciliation` to Traditional backend, whereas legacy daily sales / GST / P&L report tabs still invoke Fast Billing `reporting_service.py`.

## 3. Superseded Historical Tests Requiring Decision Before CI Gating
The following 4 pre-Purchase-MVP tests in untouched historical files fail strictly because they assert obsolete pre-Migration-010/013 behavior that has now been legitimately implemented:
1. `tests/traditional/test_traditional_web_bridge_payments.py::test_web_bridge_supplier_payment_lifecycle` (`assert "pending" in bills_res["data"]["message"]`) — expects old stub instead of live `get_supplier_bills_for_payment()` schema.
2. `tests/traditional/test_traditional_e2e_integration_qa.py::test_purchase_module_contract_and_forward_compatibility` (`assert "pending" in bills["message"]`) — expects old stub with nonexistent UUID supplier.
3. `tests/traditional/test_traditional_dashboard.py::test_real_purchase_transactions_produce_correct_totals` — runs raw `CREATE TABLE purchase_vouchers (...)`, failing because Migration `010` now creates `purchase_vouchers`.
4. `tests/traditional/test_traditional_payment_models.py::test_nullable_future_purchase_voucher_reference` — inserts a fake `purchase_voucher_id` that Migration `013`'s foreign key rejects under `PRAGMA foreign_keys = ON`.
