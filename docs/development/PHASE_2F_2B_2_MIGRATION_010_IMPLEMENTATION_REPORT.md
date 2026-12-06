# PHASE 2F.2B-2 — MIGRATION 010 IMPLEMENTATION REPORT
**Project:** Alpha Billing V2 — Anti-Matrix  
**Milestone:** Phase 2F.2B-2 — Controlled Migration Implementation & Validation  
**Target Migration:** Revision `010_materialize_purchase_tables`  
**Status:** PASS — VERIFIED ON DISPOSABLE DATABASES  
**Date:** 2026-11-26  

---

## 1. Scope & Execution Boundaries

This report documents the implementation and validation of Alembic migration `010_materialize_purchase_tables`.

- **Target File:** `traditional_migrations/versions/010_materialize_purchase_tables.py`
- **Revises:** `009_merge_config_and_payments`
- **Execution Policy:** Strictly executed against isolated disposable databases created dynamically in pytest `tmp_path`.
- **Production Safety:** Production database `data/traditional_billing.db` was **NOT** migrated and remains at revision `009_merge_config_and_payments`.

---

## 2. Implemented Schema Details

Migration 010 materializes the three pre-defined purchase models from `db/traditional_models.py` L444–558:

### 2.1 `purchase_vouchers`
- **Columns:** `id`, `company_id`, `branch_id`, `godown_id`, `vch_no`, `supplier_invoice_no`, `supplier_invoice_date`, `vch_date`, `supplier_id`, `supplier_name`, `supplier_gstin`, `supplier_address`, `supplier_state`, `place_of_supply`, `payment_type`, `due_date`, `purchase_type`, `narration`, `gross_amount`, `discount_total`, `additional_expenses`, `freight_charges`, `handling_charges`, `taxable_amount`, `cgst_amount`, `sgst_amount`, `igst_amount`, `cess_amount`, `round_off`, `grand_total`, `amount_paid`, `outstanding_balance`, `is_draft`, `is_cancelled`, `created_by`, `created_at`, `updated_at`.
- **Party FK:** `supplier_id REFERENCES accounts(id) ON DELETE SET NULL`. Strict referential integrity to existing Creditor accounts; avoids creating a redundant `suppliers` table.
- **Tenant & Scoping:** `company_id REFERENCES companies(id) ON DELETE CASCADE`, `branch_id REFERENCES branches(id) ON DELETE SET NULL`.
- **Constraints:** `UniqueConstraint('company_id', 'vch_no', name='uq_trad_purchase_vouchers_comp_vchno')`.
- **Indexes:** `ix_purchase_vouchers_company_id`, `ix_purchase_vouchers_branch_id`, `ix_purchase_vouchers_supplier_id`.

### 2.2 `purchase_voucher_items`
- **Columns:** `id`, `voucher_id`, `item_id`, `sn`, `name`, `item_name`, `barcode`, `hsn`, `qty` (Numeric 12,3), `free_qty`, `unit`, `purchase_rate`, `discount_percent`, `discount_amount`, `taxable_amount`, `tax_rate`, `cgst_amount`, `sgst_amount`, `igst_amount`, `cess_amount`, `landed_cost`, `line_total`, `batch_no`, `expiry_date`.
- **Parent Cascade:** `voucher_id REFERENCES purchase_vouchers(id) ON DELETE CASCADE`.
- **Catalog FK:** `item_id REFERENCES items(id) ON DELETE SET NULL`.
- **Indexes:** `ix_purchase_voucher_items_voucher_id`, `ix_purchase_voucher_items_item_id`.

### 2.3 `purchase_price_history`
- **Columns:** `id`, `company_id`, `branch_id`, `item_id`, `supplier_id`, `voucher_id`, `voucher_number`, `supplier_invoice_no`, `purchase_date`, `purchase_rate`, `qty`, `discount_percent`, `tax_rate`, `landed_cost`, `previous_rate`, `is_revision`, `revision_notes`, `created_at`.
- **Composite Indexes:** `ix_trad_pph_lookup`, `ix_trad_pph_item_date`, `ix_trad_pph_voucher`.

---

## 3. Test Verification & Results

Validation was conducted using `tests/traditional/test_phase_2f2b2_migrations.py`:

| Test Case | Description | Method | Result |
|---|---|---|---|
| **Empty DB Materialization** | Materializes 010 on empty database starting from 001. | `command.upgrade(cfg, "010_materialize_purchase_tables")` | **PASS** |
| **Existing DB Materialization** | Materializes 010 on disposable DB with existing accounts and items. | Inserts `PurchaseVoucher` row with `supplier_id` referencing seeded `Account`. | **PASS** |
| **Column & Type Inspection** | Asserts exact presence of `gross_amount`, `grand_total`, `freight_charges`, `supplier_id`. | SQLAlchemy `inspect(engine).get_columns("purchase_vouchers")` | **PASS** |
| **Foreign Key Check** | Asserts `supplier_id` references `accounts` table. | SQLAlchemy `inspect(engine).get_foreign_keys("purchase_vouchers")` | **PASS** |
| **Unique Constraint Check** | Confirms scoped uniqueness on `(company_id, vch_no)`. | SQLAlchemy `inspect(engine).get_unique_constraints("purchase_vouchers")` | **PASS** |
| **Symmetrical Downgrade** | Drops `purchase_price_history`, `purchase_voucher_items`, `purchase_vouchers` in reverse order. | `command.downgrade(cfg, "009_merge_config_and_payments")` | **PASS** |

---

## 4. Evidence & Residual Risks

- **Evidence:** Test execution output confirmed:
  `test_migration_010_purchase_tables_structure_and_constraints PASSED [ 50%]`
- **Residual Risk:** None. The migration is purely additive and adheres 100% to the reconciled ORM model.
