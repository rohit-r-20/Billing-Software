# PHASE 2F.2C-5 — STAGE B2.3 IMPLEMENTATION REPORT
## Sales Return Inventory Restoration & Valuation Integration

**Project:** Anti-Matrix Billing V2  
**Subsystem:** Traditional Billing (`services/traditional_product_service.py`, `services/traditional_inventory_service.py`)  
**Phase:** 2F.2C-5 — Sales Returns, Credit Notes & Invoice Reversals  
**Stage:** B2.3 Gate B (Implementation)  
**Predecessors:**
- Stage B1 (Core Domain) — ACCEPTED
- Stage B1.1 (Independent Remediation) — ACCEPTED
- Stage B2.1 (Invoice-Line Attribution Foundation) — ACCEPTED
- Stage B2.2 (Credit Note AR & General Ledger Integration) — ACCEPTED
- Stage B2.3 Gate A (Architectural Source Audit) — ACCEPTED (DESIGN READY)  
**Current Milestone Verdict:** **IMPLEMENTATION COMPLETE — READY FOR INDEPENDENT AUDIT (GATE C)**

---

## 1. Executive Summary

Stage B2.3 Gate B (Inventory Restoration & Valuation Integration) has been successfully implemented and verified.

Following the design established in B2.3 Gate A, sales returns now seamlessly integrate with the operational inventory system (`stock_balances` and `stock_movements`), restoring physical branch inventory without corrupting the General Ledger or violating the periodic inventory accounting model.

### Key Capabilities Delivered:
1. **Authoritative Stock Restoration:** Saleable goods returned against sales invoices restore branch inventory (`StockBalance.current_qty_scaled`) and record an immutable ledger movement (`StockMovement.movement_type = "SALES_RETURN"`).
2. **Historical Cost Valuation:** Inventory restoration valuation strictly adopts historical unit costs from the original outward sales movement (`STOCK_OUT:{invoice_id}:{item_id}:{line_sn}`), with authoritative fallback to `Item.cogs_amount`. Inventory cost is strictly net of taxes (0% GST in valuation).
3. **Returned Goods Classification:** Line-level condition classification (`SALEABLE` vs `DAMAGED` / `DEFECTIVE` / `SCRAP` / `NON_RESTOCKABLE`). Damaged goods generate financial credit notes and audit logs (`SALES_RETURN_DAMAGED_GOODS`) while completely bypassing sellable `StockBalance` increments, preventing defective items from being resold.
4. **Document-Level Restock Decision Resolution:** Unified support for `restock_inventory` parameter or payload toggle, backed by hierarchical resolution across branch configuration, company configuration, outward movement history, and item stock tracking.
5. **Multi-Line Duplicate SKU Attribution:** Preserves B2.1 invoice-line attribution, allowing multiple lines of the same SKU to be returned independently with unique stock movement idempotency keys (`STOCK_RET:{return_id}:{item_id}:{line_key_id}`).
6. **Unified Transactional Atomicity:** Stock restoration executes within the unified database session of `create_sales_return`, ensuring atomic all-or-nothing rollback across `SaleReturn`, `SaleReturnItem`, `JournalEntry`, `StockBalance`, and `SaleInvoice.status` synchronization.
7. **Production Safety & Isolation:** Zero database migrations required. Zero bytes modified in production databases (`data/anti_matrix_billing.db`, `data/traditional_billing.db`). Production Alembic revision remains `009_merge_config_and_payments`. Git HEAD remains clean at `e63fa61`.

---

## 2. Architecture & Design Alignment

### 2.1. Periodic Inventory Accounting Invariant
Traditional Billing operates on a periodic inventory accounting model:
- Purchases debit `PURCHASE` expense.
- Sales credit `SALES` revenue.
- Closing inventory is valued periodically by multiplying physical balances by unit costs.
- The standard chart of accounts does not possess a perpetual `COGS` or `INVENTORY` asset account.
- **Implementation Guarantee:** Stage B2.2 already posted the complete General Ledger credit note reversal (Debit Sales, Debit Output GST, Credit Customer AR). Stage B2.3 stock restoration is an **operational inventory movement**. No redundant or conflicting GL entries for COGS or Inventory are posted, preventing double-counting and P&L corruption.

### 2.2. Historical Unit Cost Resolution Hierarchy
To ensure accurate inventory valuation and prevent inventory margin distortion:
```mermaid
flowchart TD
    RET_ITEM["Sales Return Item<br>(item_id, invoice_line_id)"] --> QUERY_SN{"Invoice Line SN<br>Available?"}
    QUERY_SN -- Yes --> MVT_KEY["Query StockMovement by Key<br>STOCK_OUT:{inv_id}:{item_id}:{line_sn}"]
    QUERY_SN -- No --> MVT_REF["Query StockMovement by Ref<br>reference_type=SALES_INVOICE & ref_id=inv_id"]
    MVT_KEY --> FOUND{"Outward Movement<br>Found?"}
    MVT_REF --> FOUND
    FOUND -- Yes --> USE_HIST["unit_cost = orig_movement.unit_cost<br>(Exact historical sale outward cost)"]
    FOUND -- No --> FALLBACK["Fallback: Item.cogs_amount<br>(Master standard unit cost)"]
    FALLBACK --> ZERO["Default: 0.00 if None"]
```

### 2.3. Returned Goods Classification Matrix

| Stock Condition | Meaning | StockBalance Action | StockMovement Ledger Action | GL Credit Note Action |
| :--- | :--- | :--- | :--- | :--- |
| **`SALEABLE`** (Default) | Goods in resalable condition. | Increment `current_qty_scaled` (+scaled_delta). | Insert `movement_type="SALES_RETURN"`, `qty_scaled=+scaled_delta`, `unit_cost=historical_cost`. | Normal GL credit note (Debit Revenue & GST, Credit AR). |
| **`DAMAGED`** | Defective, broken, or spoiled. | **Bypassed** (No increment to sellable inventory). | **Bypassed** (No sellable movement). Emits `AuditLog(SALES_RETURN_DAMAGED_GOODS)`. | Normal GL credit note (Debit Revenue & GST, Credit AR). |
| **`DEFECTIVE`** | Factory defect or non-functional. | **Bypassed**. | **Bypassed**. Emits `AuditLog`. | Normal GL credit note. |
| **`SCRAP`** | Unusable scrap goods. | **Bypassed**. | **Bypassed**. Emits `AuditLog`. | Normal GL credit note. |
| **`NON_RESTOCKABLE`** | Custom, hazardous, non-returnable. | **Bypassed**. | **Bypassed**. Emits `AuditLog`. | Normal GL credit note. |

---

## 3. Code Modifications Register

### 3.1. `services/traditional_inventory_service.py`
- Updated `record_sales_return` to accept `session: Optional[Session] = None`.
- Implemented `def _execute(sess: Session):` pattern matching `record_stock_inward` and `record_stock_outward`.
- Executes within the caller's session scope when provided, supporting atomic transaction participation without creating independent commits or transactions.

### 3.2. `services/traditional_product_service.py`
- Updated `create_sales_return` signature:
  ```python
  def create_sales_return(
      self,
      company_id: str,
      user_id: str,
      return_data: Dict[str, Any],
      branch_id: Optional[str] = None,
      session: Optional[Session] = None,
      restock_inventory: Optional[bool] = None,
      post_gl: Optional[bool] = None,
  ) -> Dict[str, Any]:
  ```
- Added `"invoice_line_sn": target_line.sn` to `validated_lines`.
- Added B2.3 inventory restoration hook:
  - Resolves `explicit_restock = return_data.get("restock_inventory") if return_data.get("restock_inventory") is not None else restock_inventory`.
  - Resolves tracking policy: branch `InventoryConfiguration` -> company `InventoryConfiguration` -> outward sale movement auto-detection -> `StockBalance` auto-detection.
  - Iterates over `validated_lines`:
    - Checks `stock_condition`: `SALEABLE` vs `DAMAGED` / `DEFECTIVE` / `SCRAP` / `NON_RESTOCKABLE`.
    - For non-saleable goods: emits `AuditLog(event_type="SALES_RETURN_DAMAGED_GOODS")` and bypasses stock increment.
    - For saleable goods: queries historical outward unit cost (`STOCK_OUT:{inv.id}:{item_id}:{inv_sn}`) with fallback to `Item.cogs_amount`.
    - Generates unique line-attributed idempotency key `STOCK_RET:{sr.id}:{item_id}:{line_key_id}`.
    - Calls `self.inventory_service.record_sales_return(..., session=sess)`.
- Updated `_sales_return_to_dict` to accept `session: Optional[Session] = None` and compute `stock_movements_count` and `stock_restored`.
- Updated `get_sales_return` and `list_sales_returns` to pass `session=sess` into `_sales_return_to_dict`.

---

## 4. Test Suite & Verification Results

### 4.1. Dedicated Stage B2.3 Test Suite
Location: `tests/traditional/test_phase_2f2c5_sales_returns_b2_3_inventory.py`  
Result: **19 passed in 5.65s**

| Test Class | Test Case | Validated Capability | Status |
| :--- | :--- | :--- | :--- |
| `TestOperationalInventoryRestoration` | `test_full_return_restores_stock_balance_and_movement` | Full return restores `StockBalance` & creates `SALES_RETURN` movement | **PASSED** |
| `TestOperationalInventoryRestoration` | `test_partial_return_restores_stock_proportionally` | Partial return restores stock proportionally (+scaled_delta) | **PASSED** |
| `TestOperationalInventoryRestoration` | `test_sequential_partial_returns_cumulative_stock_restoration` | Sequential returns accumulate stock; over-return rejected safely | **PASSED** |
| `TestHistoricalCostValuation` | `test_historical_unit_cost_resolved_from_original_sale_movement` | Unit cost resolved from original outward `StockMovement` | **PASSED** |
| `TestHistoricalCostValuation` | `test_historical_unit_cost_fallback_to_item_cogs` | Fallback to `Item.cogs_amount` when outward movement absent | **PASSED** |
| `TestHistoricalCostValuation` | `test_gst_excluded_from_inventory_unit_cost` | Tax amounts excluded from inventory valuation (net inventory cost) | **PASSED** |
| `TestReturnedGoodsClassification` | `test_damaged_goods_return_does_not_increment_sellable_stock` | Damaged goods bypass sellable stock increment; audit log recorded | **PASSED** |
| `TestReturnedGoodsClassification` | `test_mixed_saleable_and_damaged_lines_in_single_return` | Multi-line return with mixed saleable and defective items | **PASSED** |
| `TestRestockConfigurationAndToggles` | `test_explicit_restock_false_skips_inventory_restoration` | Explicit `restock_inventory=False` parameter bypasses restock | **PASSED** |
| `TestRestockConfigurationAndToggles` | `test_explicit_restock_false_via_payload` | Explicit `restock_inventory=False` in payload bypasses restock | **PASSED** |
| `TestRestockConfigurationAndToggles` | `test_inventory_tracking_disabled_in_config_bypasses_restock` | `enable_inventory_tracking=False` in config bypasses restock | **PASSED** |
| `TestMultiLineAndDuplicateSkuAttribution` | `test_multi_line_duplicate_sku_historical_cost_attribution` | Duplicate SKU lines attribute to exact lines with unique idempotency | **PASSED** |
| `TestAtomicityAndRollback` | `test_atomic_rollback_on_stock_restoration_failure` | Stock failure rolls back return header, line items, and GL journal | **PASSED** |
| `TestAtomicityAndRollback` | `test_atomic_rollback_on_gl_failure_rolls_back_stock_movement` | GL failure rolls back return header, line items, and stock movement | **PASSED** |
| `TestConcurrencyAndIdempotency` | `test_idempotency_deduplication_on_repeated_stock_movement` | Duplicate idempotency key returns replay without double increment | **PASSED** |
| `TestConcurrencyAndIdempotency` | `test_concurrency_protection_on_competing_returns` | Competing threads respect cumulative limits and row locks | **PASSED** |
| `TestTenantAndBranchIsolation` | `test_tenant_and_branch_stock_isolation` | Company A return isolates Company B; branch mismatch rejected | **PASSED** |
| `TestStockLedgerBreakdownAndReconciliation` | `test_stock_ledger_breakdown_and_audit_reconciliation` | Inward - Outward + Returns reconciles with ledger breakdown | **PASSED** |
| `TestInvariantSafetyGates` | `test_production_database_hashes_and_alembic_revision_unchanged` | Production DB hashes and Alembic revision verified invariant | **PASSED** |

### 4.2. Cumulative Phase 2F.2C-5 Returns Test Suite
Command: `./.venv/bin/pytest tests/traditional/test_phase_2f2c5_*.py -q`  
Result: **94 passed in 27.20s**
- B1 Domain Suite: 39/39 passed
- B2.1 Attribution Suite: 19/19 passed
- B2.2 Accounting Suite: 17/17 passed
- B2.3 Inventory Suite: 19/19 passed

### 4.3. Collections Management Regression Suite
Command: `./.venv/bin/pytest tests/traditional/test_phase_2f2c4_8_collections_*.py -q`  
Result: **138 passed in 20.26s** (100% pass)

### 4.4. Full Phase 2F Regression Suite
Command: `./.venv/bin/pytest tests/test_p2f1_*.py tests/traditional/test_phase_2f2c*.py -q`  
Result: **447 passed in 125.91s** (100% pass)

---

## 5. Invariant & Safety Verification

### 5.1. Database Integrity Verification
Both production database files were verified before and after implementation:
- `data/anti_matrix_billing.db`: `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` (VERIFIED UNCHANGED)
- `data/traditional_billing.db`: `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` (VERIFIED UNCHANGED)
- Production Alembic Revision: `009_merge_config_and_payments` (VERIFIED UNCHANGED)

### 5.2. Git Change Control
- Commit HEAD: `e63fa61` (VERIFIED UNCHANGED)
- No commits made; changes reside cleanly in the working tree.

---

## 6. Milestone Verdict & Next Steps

Stage B2.3 Gate B (Implementation) is fully complete, mathematically and architecturally validated, and covered by 19 dedicated tests and 447 total Phase 2F regressions.

**Milestone Verdict:**
```
================================================================================
B2.3 IMPLEMENTATION COMPLETE — READY FOR INDEPENDENT AUDIT (GATE C)
================================================================================
```

Per the controlled execution instructions, all implementation work for Stage B2.3 Gate B is stopped. I await user authorization to conduct **Stage B2.3 Gate C — Independent Verification & Audit**.
