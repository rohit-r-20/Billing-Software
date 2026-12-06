"""017_add_credit_note_allocations_and_refunds

Revision ID: 017_add_credit_note_allocations_and_refunds
Revises: 016_link_sales_return_items_invoice_line_fk
Create Date: 2026-11-30 10:35:00.000000

Phase 2F.2C-5 Stage B2.4: Customer Credit Application & Refund Settlement.
Creates:
1. credit_note_allocations: tracks allocation of unapplied sales return store credit
   to other customer sales invoices with full provenance, status, and reversals.
2. customer_refunds: tracks cash/bank payout settlement of customer return credit
   with voucher numbering, payment account attribution, journal linkage, and reversals.
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '017_add_credit_note_allocations_and_refunds'
down_revision: Union[str, None] = '016_link_sales_return_items_invoice_line_fk'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Create credit_note_allocations table
    op.create_table(
        'credit_note_allocations',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('company_id', sa.String(length=36), sa.ForeignKey('companies.id', ondelete='CASCADE'), nullable=False),
        sa.Column('branch_id', sa.String(length=36), sa.ForeignKey('branches.id', ondelete='CASCADE'), nullable=False),
        sa.Column('return_id', sa.String(length=36), sa.ForeignKey('sales_returns.id', ondelete='CASCADE'), nullable=False),
        sa.Column('invoice_id', sa.String(length=36), sa.ForeignKey('sales_invoices.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('allocation_date', sa.String(length=20), nullable=True),
        sa.Column('allocated_amount', sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column('status', sa.String(length=20), server_default='POSTED', nullable=False),
        sa.Column('reversal_of_id', sa.String(length=36), sa.ForeignKey('credit_note_allocations.id', ondelete='SET NULL'), nullable=True),
        sa.Column('reversal_reason', sa.Text(), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('idempotency_key', sa.String(length=100), nullable=True),
        sa.Column('created_by', sa.String(length=36), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('company_id', 'idempotency_key', name='uq_credit_note_alloc_comp_idemp'),
        sa.CheckConstraint('allocated_amount > 0', name='chk_credit_note_alloc_amt_pos'),
    )
    op.create_index('ix_credit_note_alloc_company_id', 'credit_note_allocations', ['company_id'], unique=False)
    op.create_index('ix_credit_note_alloc_return_id', 'credit_note_allocations', ['return_id'], unique=False)
    op.create_index('ix_credit_note_alloc_invoice_id', 'credit_note_allocations', ['invoice_id'], unique=False)
    op.create_index('ix_credit_note_alloc_comp_ret', 'credit_note_allocations', ['company_id', 'return_id'], unique=False)
    op.create_index('ix_credit_note_alloc_comp_inv', 'credit_note_allocations', ['company_id', 'invoice_id'], unique=False)

    # 2. Create customer_refunds table
    op.create_table(
        'customer_refunds',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('company_id', sa.String(length=36), sa.ForeignKey('companies.id', ondelete='CASCADE'), nullable=False),
        sa.Column('branch_id', sa.String(length=36), sa.ForeignKey('branches.id', ondelete='CASCADE'), nullable=False),
        sa.Column('voucher_number', sa.String(length=50), nullable=False),
        sa.Column('financial_year', sa.String(length=20), nullable=False),
        sa.Column('refund_date', sa.String(length=20), nullable=False),
        sa.Column('customer_account_id', sa.String(length=36), sa.ForeignKey('accounts.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('payment_account_id', sa.String(length=36), sa.ForeignKey('accounts.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('payment_method', sa.String(length=50), server_default='CASH', nullable=False),
        sa.Column('amount', sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column('source_return_id', sa.String(length=36), sa.ForeignKey('sales_returns.id', ondelete='SET NULL'), nullable=True),
        sa.Column('reference_number', sa.String(length=100), nullable=True),
        sa.Column('reference_date', sa.String(length=20), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('journal_id', sa.String(length=36), sa.ForeignKey('journal_entries.id', ondelete='SET NULL'), nullable=True),
        sa.Column('status', sa.String(length=20), server_default='POSTED', nullable=False),
        sa.Column('reversal_of_id', sa.String(length=36), sa.ForeignKey('customer_refunds.id', ondelete='SET NULL'), nullable=True),
        sa.Column('reversal_reason', sa.Text(), nullable=True),
        sa.Column('idempotency_key', sa.String(length=100), nullable=True),
        sa.Column('created_by', sa.String(length=36), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('company_id', 'financial_year', 'voucher_number', name='uq_customer_refunds_comp_fy_vch'),
        sa.UniqueConstraint('company_id', 'idempotency_key', name='uq_customer_refunds_comp_idemp'),
        sa.CheckConstraint('amount > 0', name='chk_customer_refund_amt_pos'),
    )
    op.create_index('ix_customer_refunds_company_id', 'customer_refunds', ['company_id'], unique=False)
    op.create_index('ix_customer_refunds_comp_cust', 'customer_refunds', ['company_id', 'customer_account_id'], unique=False)
    op.create_index('ix_customer_refunds_comp_date', 'customer_refunds', ['company_id', 'refund_date'], unique=False)
    op.create_index('ix_customer_refunds_source_return', 'customer_refunds', ['source_return_id'], unique=False)
    op.create_index('ix_customer_refunds_journal_id', 'customer_refunds', ['journal_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_customer_refunds_journal_id', table_name='customer_refunds')
    op.drop_index('ix_customer_refunds_source_return', table_name='customer_refunds')
    op.drop_index('ix_customer_refunds_comp_date', table_name='customer_refunds')
    op.drop_index('ix_customer_refunds_comp_cust', table_name='customer_refunds')
    op.drop_index('ix_customer_refunds_company_id', table_name='customer_refunds')
    op.drop_table('customer_refunds')

    op.drop_index('ix_credit_note_alloc_comp_inv', table_name='credit_note_allocations')
    op.drop_index('ix_credit_note_alloc_comp_ret', table_name='credit_note_allocations')
    op.drop_index('ix_credit_note_alloc_invoice_id', table_name='credit_note_allocations')
    op.drop_index('ix_credit_note_alloc_return_id', table_name='credit_note_allocations')
    op.drop_index('ix_credit_note_alloc_company_id', table_name='credit_note_allocations')
    op.drop_table('credit_note_allocations')
