# Phase 2F.2C-5 — Stage B2.4 Migration 017 Report
## Credit Note Allocations & Customer Refunds

**Project:** Anti-Matrix Billing V2  
**Milestone:** Phase 2F.2C-5 — Sales Returns, Credit Notes & Invoice Reversals  
**Migration File:** `traditional_migrations/versions/017_add_credit_note_allocations_and_refunds.py`  
**Revision ID:** `017_add_credit_note_allocations_and_refunds`  
**Revises:** `016_link_sales_return_items_invoice_line_fk`  
**Creation Date:** 2026-11-30  
**Verification Status:** VERIFIED (Disposable Upgrades & Downgrades Passed)  

---

## 1. Migration Purpose & Lineage

Migration 017 materializes the data structures necessary to track customer credit note allocations and customer refund disbursements.

### Lineage
- **Downstream of:** `016_link_sales_return_items_invoice_line_fk`
- **Revises:** `016_link_sales_return_items_invoice_line_fk`
- **Branch:** Traditional Billing Alembic sequence (`traditional_alembic.ini`)

---

## 2. Table Specifications

### 2.1 Table: `credit_note_allocations`

Tracks the allocation of return-generated credit note amounts against specific sales invoices.

```sql
CREATE TABLE credit_note_allocations (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    branch_id VARCHAR(36) NOT NULL,
    sales_return_id VARCHAR(36) NOT NULL,
    invoice_id VARCHAR(36) NOT NULL,
    allocation_date VARCHAR(10) NOT NULL,
    allocated_amount NUMERIC(15, 2) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'POSTED',
    reversal_reason TEXT,
    created_at DATETIME NOT NULL,
    created_by VARCHAR(36) NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(company_id) REFERENCES companies (id) ON DELETE RESTRICT,
    FOREIGN KEY(sales_return_id) REFERENCES sales_returns (id) ON DELETE RESTRICT,
    FOREIGN KEY(invoice_id) REFERENCES sales_invoices (id) ON DELETE RESTRICT,
    CONSTRAINT chk_cna_amount_pos CHECK (allocated_amount > 0),
    CONSTRAINT chk_cna_status CHECK (status IN ('POSTED', 'REVERSED'))
);
```

#### Indexes
- `ix_cna_company_return` on `(company_id, sales_return_id)`
- `ix_cna_company_invoice` on `(company_id, invoice_id)`

---

### 2.2 Table: `customer_refunds`

Tracks the disbursement of cash or bank refunds against return-generated credit notes.

```sql
CREATE TABLE customer_refunds (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    branch_id VARCHAR(36) NOT NULL,
    sales_return_id VARCHAR(36) NOT NULL,
    customer_account_id VARCHAR(36) NOT NULL,
    voucher_number VARCHAR(50) NOT NULL,
    financial_year VARCHAR(20) NOT NULL,
    refund_date VARCHAR(10) NOT NULL,
    payment_mode VARCHAR(10) NOT NULL,
    payment_account_id VARCHAR(36) NOT NULL,
    amount NUMERIC(15, 2) NOT NULL,
    reference_no VARCHAR(100),
    narration TEXT,
    status VARCHAR(20) NOT NULL DEFAULT 'POSTED',
    journal_entry_id VARCHAR(36),
    reversal_reason TEXT,
    created_at DATETIME NOT NULL,
    created_by VARCHAR(36) NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(company_id) REFERENCES companies (id) ON DELETE RESTRICT,
    FOREIGN KEY(sales_return_id) REFERENCES sales_returns (id) ON DELETE RESTRICT,
    FOREIGN KEY(customer_account_id) REFERENCES accounts (id) ON DELETE RESTRICT,
    FOREIGN KEY(payment_account_id) REFERENCES accounts (id) ON DELETE RESTRICT,
    FOREIGN KEY(journal_entry_id) REFERENCES journal_entries (id) ON DELETE RESTRICT,
    CONSTRAINT uq_customer_refund_voucher UNIQUE (company_id, branch_id, financial_year, voucher_number),
    CONSTRAINT chk_cr_amount_pos CHECK (amount > 0),
    CONSTRAINT chk_cr_payment_mode CHECK (payment_mode IN ('CASH', 'BANK')),
    CONSTRAINT chk_cr_status CHECK (status IN ('POSTED', 'REVERSED'))
);
```

#### Indexes
- `ix_cr_company_return` on `(company_id, sales_return_id)`
- `ix_cr_company_customer` on `(company_id, customer_account_id)`
- `ix_cr_voucher` on `(company_id, voucher_number)`

---

## 3. Reversibility & Downgrade Safety

The `downgrade()` function drops all created indexes, constraints, and tables in strict reverse order:
1. Drop indexes for `customer_refunds`.
2. Drop table `customer_refunds`.
3. Drop indexes for `credit_note_allocations`.
4. Drop table `credit_note_allocations`.

Tested on isolated SQLite disposable databases: Clean upgrade, clean downgrade, and clean re-upgrade verified without schema drift.

---

## 4. Production Database Isolation

- Migration 017 has **NOT** been applied to `data/traditional_billing.db` or `data/anti_matrix_billing.db`.
- Production Alembic version remains strictly at `009_merge_config_and_payments`.
- Database SHA-256 hashes verified identical to baseline.
