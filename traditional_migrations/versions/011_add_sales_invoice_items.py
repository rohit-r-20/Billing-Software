"""011_add_sales_invoice_items

Revision ID: 011_add_sales_invoice_items
Revises: 010_materialize_purchase_tables
Create Date: 2026-11-26 12:30:00.000000

Creates normalized child table for sales line items:
- sales_invoice_items
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '011_add_sales_invoice_items'
down_revision: Union[str, None] = '010_materialize_purchase_tables'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'sales_invoice_items',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('invoice_id', sa.String(length=36), nullable=False),
        sa.Column('item_id', sa.String(length=36), nullable=True),
        sa.Column('sn', sa.Integer(), server_default='1', nullable=True),
        sa.Column('item_name', sa.String(length=255), nullable=False),
        sa.Column('barcode', sa.String(length=100), nullable=True),
        sa.Column('hsn', sa.String(length=50), nullable=True),
        sa.Column('quantity', sa.Numeric(precision=12, scale=3), nullable=False),
        sa.Column('unit', sa.String(length=20), server_default='Pcs.', nullable=True),
        sa.Column('rate', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('discount_percent', sa.Numeric(precision=5, scale=2), server_default='0.00', nullable=True),
        sa.Column('discount_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('taxable_amount', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('tax_rate', sa.Numeric(precision=5, scale=2), server_default='0.00', nullable=True),
        sa.Column('cgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('sgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('igst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('line_total', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('batch_no', sa.String(length=100), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['invoice_id'], ['sales_invoices.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['item_id'], ['items.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.CheckConstraint('quantity > 0', name='chk_sii_qty_positive'),
        sa.CheckConstraint('line_total >= 0', name='chk_sii_line_total_non_neg'),
    )
    op.create_index('ix_sales_invoice_items_invoice_id', 'sales_invoice_items', ['invoice_id'], unique=False)
    op.create_index('ix_sales_invoice_items_item_id', 'sales_invoice_items', ['item_id'], unique=False)


def downgrade() -> None:
    op.drop_table('sales_invoice_items')
