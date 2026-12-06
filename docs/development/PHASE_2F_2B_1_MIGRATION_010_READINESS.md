# PHASE 2F.2B-1 — MIGRATION 010 READINESS ASSESSMENT
**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** Phase 2F.2B-1 — Migration Readiness & Pre-Implementation Validation  
**Target Migration:** Revision `010_materialize_purchase_tables`  
**Status:** READINESS VALIDATED — READY FOR IMPLEMENTATION  
**Date:** 2026-11-26  

---

## 1. Executive Summary

Migration `010_materialize_purchase_tables` materializes the pre-defined ORM models for purchases (`purchase_vouchers`, `purchase_voucher_items`, and `purchase_price_history`) in the Traditional Billing database (`data/traditional_billing.db`).

This assessment validates the technical readiness of Migration 010 against the live Traditional database schema, the canonical ORM definitions in `db/traditional_models.py`, existing service contracts, and SQLite dialect constraints.

**Readiness Decision:** **READY**  
The proposed migration materializes pre-existing, fully reconciled ORM definitions without creating incompatible or redundant structures.

---

## 2. Live Schema vs ORM Baseline Inspection

Inspection of `data/traditional_billing.db` via `sqlite_master` confirms:
- `purchase_vouchers`: **Does not exist** in live schema (Count = 0).
- `purchase_voucher_items`: **Does not exist** in live schema (Count = 0).
- `purchase_price_history`: **Does not exist** in live schema (Count = 0).

In `db/traditional_models.py` (L444–558), all three models are defined:
- `class PurchaseVoucher(TraditionalBase)` (`__tablename__ = "purchase_vouchers"`)
- `class PurchaseVoucherItem(TraditionalBase)` (`__tablename__ = "purchase_voucher_items"`)
- `class PurchasePriceHistory(TraditionalBase)` (`__tablename__ = "purchase_price_history"`)

Because these tables do not yet exist in the live database, Migration 010 is a **purely additive DDL operation**. It requires no data migration, no table reconstruction, and carries **zero historical data loss risk**.

---

## 3. Detailed Structural & Column Validation

### 3.1 `purchase_vouchers` Table Validation

| Property / Column | Proposed Migration Specification | Canonical ORM Model (`traditional_models.py` L444) | Verification Status | Notes |
|---|---|---|---|---|
| Table Name | `purchase_vouchers` | `purchase_vouchers` | **VERIFIED** | Exact match |
| Primary Key | `id VARCHAR(36)` | `id = Column(String(36), primary_key=True, default=generate_uuid)` | **VERIFIED** | UUID string PK |
| Tenant Scoping | `company_id VARCHAR(36) NOT NULL` | `company_id = Column(String(36), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)` | **VERIFIED** | Strict cascade FK |
| Branch Scoping | `branch_id VARCHAR(36) NULL` | `branch_id = Column(String(36), ForeignKey("branches.id", ondelete="SET NULL"), nullable=True, index=True)` | **VERIFIED** | Multi-branch support |
| Sequence / Number | `vch_no VARCHAR(50) NOT NULL` | `vch_no = Column(String(50), nullable=False)` | **VERIFIED** | Voucher number |
| Vendor Bill Ref | `supplier_invoice_no VARCHAR(100)` | `supplier_invoice_no = Column(String(100), nullable=False)` | **VERIFIED** | Vendor bill number |
| Vendor Bill Date | `supplier_invoice_date VARCHAR(20)`| `supplier_invoice_date = Column(String(20), nullable=False)` | **VERIFIED** | Text date (DD-MM-YYYY) |
| Voucher Date | `vch_date VARCHAR(20) NOT NULL` | `vch_date = Column(String(20), nullable=False)` | **VERIFIED** | Posting date |
| **Supplier Reference** | **`supplier_id VARCHAR(36) NULL`** | **`supplier_id = Column(String(36), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True, index=True)`** | **VERIFIED** | **Strict FK to `accounts.id` (Creditor party). No redundant table.** |
| Supplier Name | `supplier_name VARCHAR(255) NOT NULL` | `supplier_name = Column(String(255), nullable=False)` | **VERIFIED** | Snapshot string |
| Supplier GSTIN | `supplier_gstin VARCHAR(20) NULL` | `supplier_gstin = Column(String(20), nullable=True)` | **VERIFIED** | GSTIN string |
| Monetary Totals | `gross_amount Numeric(12,2)` | `gross_amount = Column(Numeric(12, 2), default=0.0, nullable=True)` | **VERIFIED** | Exact decimal precision |
| Freight / Handling | `freight_charges Numeric(12,2)` | `freight_charges = Column(Numeric(12, 2), default=0.0, nullable=True)` | **VERIFIED** | Aligned with ORM |
| Tax Totals | `taxable_amount`, `cgst_amount`, `sgst_amount`, `igst_amount`, `cess_amount` | `Numeric(12,2)` on all tax fields | **VERIFIED** | Full GST breakdown |
| Grand Total | `grand_total Numeric(12,2) NOT NULL` | `grand_total = Column(Numeric(12, 2), default=0.0, nullable=False)` | **VERIFIED** | Non-nullable total |
| Settlement Fields | `amount_paid`, `outstanding_balance` | `Numeric(12,2)` defaults to 0.0 | **VERIFIED** | Liability tracking |
| Draft / Status | `is_draft INTEGER`, `is_cancelled INTEGER` | `is_draft = Column(Integer, default=0)`, `is_cancelled = Column(Integer, default=0)` | **VERIFIED** | SQLite integer boolean |
| Timestamps | `created_at DATETIME`, `updated_at DATETIME` | `created_at = Column(UTCDateTime, default=utc_now, nullable=False)` | **VERIFIED** | UTC timestamp |
| Unique Constraint | `uq_trad_purchase_vouchers_comp_vchno` | `UniqueConstraint("company_id", "vch_no", name="uq_trad_purchase_vouchers_comp_vchno")` | **VERIFIED** | Scoped unique number |

### 3.2 `purchase_voucher_items` Table Validation

| Property / Column | Proposed Migration Specification | Canonical ORM Model (`traditional_models.py` L494) | Verification Status | Notes |
|---|---|---|---|---|
| Primary Key | `id VARCHAR(36)` | `id = Column(String(36), primary_key=True, default=generate_uuid)` | **VERIFIED** | UUID PK |
| Parent FK | `voucher_id VARCHAR(36) NOT NULL` | `voucher_id = Column(String(36), ForeignKey("purchase_vouchers.id", ondelete="CASCADE"), nullable=False, index=True)` | **VERIFIED** | Cascades with voucher |
| Item FK | `item_id VARCHAR(36) NULL` | `item_id = Column(String(36), ForeignKey("items.id", ondelete="SET NULL"), nullable=True, index=True)` | **VERIFIED** | Soft item reference |
| Quantity | `qty NUMERIC(12,3) NOT NULL` | `qty = Column(Numeric(12, 3), nullable=False)` | **VERIFIED** | 3 decimal precision |
| Unit Rate | `purchase_rate NUMERIC(12,2) NOT NULL`| `purchase_rate = Column(Numeric(12, 2), default=0.0, nullable=False)` | **VERIFIED** | Unit cost |
| Line Total | `line_total NUMERIC(12,2) NOT NULL` | `line_total = Column(Numeric(12, 2), default=0.0, nullable=False)` | **VERIFIED** | Total line amount |
| Batch Tracking | `batch_no VARCHAR(100)`, `expiry_date VARCHAR(20)` | `batch_no = Column(String(100), nullable=True)`, `expiry_date = Column(String(20), nullable=True)` | **VERIFIED** | Optional batch info |

### 3.3 `purchase_price_history` Table Validation

| Property / Column | Proposed Migration Specification | Canonical ORM Model (`traditional_models.py` L526) | Verification Status | Notes |
|---|---|---|---|---|
| Primary Key | `id VARCHAR(36)` | `id = Column(String(36), primary_key=True)` | **VERIFIED** | UUID PK |
| Scoping & FKs | `company_id`, `branch_id`, `item_id`, `voucher_id` | Cascade on company/item/voucher, set null on branch | **VERIFIED** | Multi-level indexes |
| Composite Indexes | `ix_trad_pph_lookup`, `ix_trad_pph_item_date`, `ix_trad_pph_voucher` | Defined in `__table_args__` L554–557 | **VERIFIED** | Optimized query indexes |

---

## 4. Discrepancy & Conflict Analysis

1. **Party Master Relationship (Resolved):**
   - Discrepancy: The earlier Phase 2F.2A Blueprint proposed a separate `suppliers` table.
   - Reconciliation: Confirmed that `PurchaseVoucher.supplier_id` references `accounts.id`. Traditional Billing uses `accounts` (`account_type='CREDITOR'`) as the canonical party master. No separate `suppliers` table will be created.
   - Status: **CONFIRMED COMPATIBLE**.

2. **Column Names & Monetary Precision (Resolved):**
   - Discrepancy: Blueprint had proposed `subtotal`, `total_amount`, `freight_amount`, and `NUMERIC(15,2)`.
   - Reconciliation: Migration 010 adopts `gross_amount`, `grand_total`, `freight_charges`, and `Numeric(12,2)` to match `traditional_models.py` exactly.
   - Status: **CONFIRMED COMPATIBLE**.

3. **Multi-Tenancy & Isolation:**
   - All three tables carry `company_id` with `ondelete="CASCADE"`.
   - `UniqueConstraint("company_id", "vch_no")` guarantees per-tenant sequence uniqueness.
   - Status: **CONFIRMED SAFE**.

---

## 5. Migration Safety Assessment

| Safety Dimension | Finding | Assessment |
|---|---|---|
| **Impact on Existing Data** | Zero historical rows exist in target tables. Parent tables (`companies`, `branches`, `accounts`, `items`) are read-only referenced. | **VERIFIED SAFE** |
| **Idempotency** | Alembic version table (`traditional_alembic_version`) guarantees single execution. | **VERIFIED SAFE** |
| **Downgrade Safety** | Reverse drop order (`purchase_price_history` -> `purchase_voucher_items` -> `purchase_vouchers`) cleanly eliminates schema changes. | **VERIFIED SAFE** |
| **Fast DB Isolation** | Target is strictly `data/traditional_billing.db`. Fast DB (`data/anti_matrix_billing.db`) is not touched. | **VERIFIED SAFE** |

---

## 6. Readiness Decision

- **Migration 010 Status:** **READY**
- **Action Required Before Implementation:** Ensure `traditional_migrations/env.py` registers the SQLite foreign key event listener so that FK constraints are active during migration.
