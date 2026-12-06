"""012_add_sales_and_purchase_returns

Revision ID: 012_add_sales_and_purchase_returns
Revises: 011_add_sales_invoice_items
Create Date: 2026-11-26 13:00:00.000000

Creates normalized parent and child return tables:
- sales_returns
- sales_return_items
- purchase_returns
- purchase_return_items
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '012_add_sales_and_purchase_returns'
down_revision: Union[str, None] = '011_add_sales_invoice_items'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Create sales_returns table
    op.create_table(
        'sales_returns',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('branch_id', sa.String(length=36), nullable=False),
        sa.Column('financial_year', sa.String(length=20), nullable=False),
        sa.Column('voucher_number', sa.String(length=50), nullable=False),
        sa.Column('return_date', sa.String(length=20), nullable=False),
        sa.Column('original_invoice_id', sa.String(length=36), nullable=True),
        sa.Column('account_id', sa.String(length=36), nullable=True),
        sa.Column('party_name', sa.String(length=255), nullable=False),
        sa.Column('narration', sa.Text(), nullable=True),
        sa.Column('taxable_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('cgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('sgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('igst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('round_off', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('grand_total', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('journal_id', sa.String(length=36), nullable=True),
        sa.Column('status', sa.String(length=20), server_default='POSTED', nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['original_invoice_id'], ['sales_invoices.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['account_id'], ['accounts.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['journal_id'], ['journal_entries.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id', 'financial_year', 'voucher_number', name='uq_sales_returns_comp_fy_vch'),
    )
    op.create_index('ix_sales_returns_company_id', 'sales_returns', ['company_id'], unique=False)
    op.create_index('ix_sales_returns_branch_id', 'sales_returns', ['branch_id'], unique=False)
    op.create_index('ix_sales_returns_original_invoice_id', 'sales_returns', ['original_invoice_id'], unique=False)
    op.create_index('ix_sales_returns_account_id', 'sales_returns', ['account_id'], unique=False)
    op.create_index('ix_sales_returns_comp_date', 'sales_returns', ['company_id', 'return_date'], unique=False)

    # 2. Create sales_return_items table
    op.create_table(
        'sales_return_items',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('return_id', sa.String(length=36), nullable=False),
        sa.Column('item_id', sa.String(length=36), nullable=True),
        sa.Column('item_name', sa.String(length=255), nullable=False),
        sa.Column('quantity', sa.Numeric(precision=12, scale=3), nullable=False),
        sa.Column('rate', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('taxable_amount', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('tax_rate', sa.Numeric(precision=5, scale=2), server_default='0.00', nullable=True),
        sa.Column('cgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('sgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('igst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('line_total', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.ForeignKeyConstraint(['return_id'], ['sales_returns.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['item_id'], ['items.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_sales_return_items_return_id', 'sales_return_items', ['return_id'], unique=False)
    op.create_index('ix_sales_return_items_item_id', 'sales_return_items', ['item_id'], unique=False)

    # 3. Create purchase_returns table
    op.create_table(
        'purchase_returns',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('branch_id', sa.String(length=36), nullable=False),
        sa.Column('financial_year', sa.String(length=20), nullable=False),
        sa.Column('voucher_number', sa.String(length=50), nullable=False),
        sa.Column('return_date', sa.String(length=20), nullable=False),
        sa.Column('original_voucher_id', sa.String(length=36), nullable=True),
        sa.Column('supplier_id', sa.String(length=36), nullable=True),
        sa.Column('supplier_name', sa.String(length=255), nullable=False),
        sa.Column('narration', sa.Text(), nullable=True),
        sa.Column('taxable_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('cgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('sgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('igst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('round_off', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('grand_total', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('journal_id', sa.String(length=36), nullable=True),
        sa.Column('status', sa.String(length=20), server_default='POSTED', nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['original_voucher_id'], ['purchase_vouchers.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['supplier_id'], ['accounts.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['journal_id'], ['journal_entries.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id', 'financial_year', 'voucher_number', name='uq_purchase_returns_comp_fy_vch'),
    )
    op.create_index('ix_purchase_returns_company_id', 'purchase_returns', ['company_id'], unique=False)
    op.create_index('ix_purchase_returns_branch_id', 'purchase_returns', ['branch_id'], unique=False)
    op.create_index('ix_purchase_returns_original_voucher_id', 'purchase_returns', ['original_voucher_id'], unique=False)
    op.create_index('ix_purchase_returns_supplier_id', 'purchase_returns', ['supplier_id'], unique=False)
    op.create_index('ix_purchase_returns_comp_date', 'purchase_returns', ['company_id', 'return_date'], unique=False)

    # 4. Create purchase_return_items table
    op.create_table(
        'purchase_return_items',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('return_id', sa.String(length=36), nullable=False),
        sa.Column('item_id', sa.String(length=36), nullable=True),
        sa.Column('item_name', sa.String(length=255), nullable=False),
        sa.Column('quantity', sa.Numeric(precision=12, scale=3), nullable=False),
        sa.Column('purchase_rate', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('taxable_amount', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('tax_rate', sa.Numeric(precision=5, scale=2), server_default='0.00', nullable=True),
        sa.Column('cgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('sgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('igst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('line_total', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.ForeignKeyConstraint(['return_id'], ['purchase_returns.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['item_id'], ['items.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_purchase_return_items_return_id', 'purchase_return_items', ['return_id'], unique=False)
    op.create_index('ix_purchase_return_items_item_id', 'purchase_return_items', ['item_id'], unique=False)


def downgrade() -> None:
    op.drop_table('purchase_return_items')
    op.drop_table('purchase_returns')
    op.drop_table('sales_return_items')
    op.drop_table('sales_returns')
