"""010_materialize_purchase_tables

Revision ID: 010_materialize_purchase_tables
Revises: 009_merge_config_and_payments
Create Date: 2026-11-26 12:00:00.000000

Materializes the canonical Traditional Billing purchase schema:
- purchase_vouchers
- purchase_voucher_items
- purchase_price_history
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '010_materialize_purchase_tables'
down_revision: Union[str, None] = '009_merge_config_and_payments'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Create purchase_vouchers table
    op.create_table(
        'purchase_vouchers',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('branch_id', sa.String(length=36), nullable=True),
        sa.Column('godown_id', sa.String(length=36), nullable=True),
        sa.Column('vch_no', sa.String(length=50), nullable=False),
        sa.Column('supplier_invoice_no', sa.String(length=100), nullable=False),
        sa.Column('supplier_invoice_date', sa.String(length=20), nullable=False),
        sa.Column('vch_date', sa.String(length=20), nullable=False),
        sa.Column('supplier_id', sa.String(length=36), nullable=True),
        sa.Column('supplier_name', sa.String(length=255), nullable=False),
        sa.Column('supplier_gstin', sa.String(length=20), nullable=True),
        sa.Column('supplier_address', sa.Text(), nullable=True),
        sa.Column('supplier_state', sa.String(length=100), server_default='Tamilnadu', nullable=True),
        sa.Column('place_of_supply', sa.String(length=100), server_default='Tamilnadu', nullable=True),
        sa.Column('payment_type', sa.String(length=50), server_default='CREDIT', nullable=True),
        sa.Column('due_date', sa.String(length=20), nullable=True),
        sa.Column('purchase_type', sa.String(length=50), server_default='GST Purchase', nullable=True),
        sa.Column('narration', sa.Text(), nullable=True),
        sa.Column('gross_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('discount_total', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('additional_expenses', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('freight_charges', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('handling_charges', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('taxable_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('cgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('sgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('igst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('cess_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('round_off', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('grand_total', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('amount_paid', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('outstanding_balance', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('is_draft', sa.Integer(), server_default='0', nullable=True),
        sa.Column('is_cancelled', sa.Integer(), server_default='0', nullable=True),
        sa.Column('created_by', sa.String(length=100), server_default='Admin', nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['supplier_id'], ['accounts.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id', 'vch_no', name='uq_trad_purchase_vouchers_comp_vchno'),
    )
    op.create_index('ix_purchase_vouchers_company_id', 'purchase_vouchers', ['company_id'], unique=False)
    op.create_index('ix_purchase_vouchers_branch_id', 'purchase_vouchers', ['branch_id'], unique=False)
    op.create_index('ix_purchase_vouchers_supplier_id', 'purchase_vouchers', ['supplier_id'], unique=False)

    # 2. Create purchase_voucher_items table
    op.create_table(
        'purchase_voucher_items',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('voucher_id', sa.String(length=36), nullable=False),
        sa.Column('item_id', sa.String(length=36), nullable=True),
        sa.Column('sn', sa.Integer(), server_default='1', nullable=True),
        sa.Column('name', sa.String(length=255), nullable=True),
        sa.Column('item_name', sa.String(length=255), nullable=True),
        sa.Column('barcode', sa.String(length=100), nullable=True),
        sa.Column('hsn', sa.String(length=50), nullable=True),
        sa.Column('qty', sa.Numeric(precision=12, scale=3), nullable=False),
        sa.Column('free_qty', sa.Numeric(precision=12, scale=3), server_default='0.000', nullable=True),
        sa.Column('unit', sa.String(length=20), server_default='Pcs.', nullable=True),
        sa.Column('purchase_rate', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('discount_percent', sa.Numeric(precision=5, scale=2), server_default='0.00', nullable=True),
        sa.Column('discount_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('taxable_amount', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('tax_rate', sa.Numeric(precision=5, scale=2), server_default='18.00', nullable=True),
        sa.Column('cgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('sgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('igst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('cess_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('landed_cost', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('line_total', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('batch_no', sa.String(length=100), nullable=True),
        sa.Column('expiry_date', sa.String(length=20), nullable=True),
        sa.ForeignKeyConstraint(['voucher_id'], ['purchase_vouchers.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['item_id'], ['items.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_purchase_voucher_items_voucher_id', 'purchase_voucher_items', ['voucher_id'], unique=False)
    op.create_index('ix_purchase_voucher_items_item_id', 'purchase_voucher_items', ['item_id'], unique=False)

    # 3. Create purchase_price_history table
    op.create_table(
        'purchase_price_history',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('branch_id', sa.String(length=36), nullable=True),
        sa.Column('item_id', sa.String(length=36), nullable=False),
        sa.Column('supplier_id', sa.String(length=36), nullable=True),
        sa.Column('voucher_id', sa.String(length=36), nullable=False),
        sa.Column('voucher_number', sa.String(length=50), nullable=False),
        sa.Column('supplier_invoice_no', sa.String(length=100), nullable=True),
        sa.Column('purchase_date', sa.String(length=20), nullable=False),
        sa.Column('purchase_rate', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('qty', sa.Numeric(precision=12, scale=3), nullable=False),
        sa.Column('discount_percent', sa.Numeric(precision=5, scale=2), server_default='0.00', nullable=True),
        sa.Column('tax_rate', sa.Numeric(precision=5, scale=2), server_default='0.00', nullable=True),
        sa.Column('landed_cost', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('previous_rate', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=True),
        sa.Column('is_revision', sa.Integer(), server_default='0', nullable=True),
        sa.Column('revision_notes', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['item_id'], ['items.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['voucher_id'], ['purchase_vouchers.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_purchase_price_history_company_id', 'purchase_price_history', ['company_id'], unique=False)
    op.create_index('ix_purchase_price_history_branch_id', 'purchase_price_history', ['branch_id'], unique=False)
    op.create_index('ix_purchase_price_history_item_id', 'purchase_price_history', ['item_id'], unique=False)
    op.create_index('ix_purchase_price_history_supplier_id', 'purchase_price_history', ['supplier_id'], unique=False)
    op.create_index('ix_purchase_price_history_voucher_id', 'purchase_price_history', ['voucher_id'], unique=False)
    op.create_index('ix_trad_pph_lookup', 'purchase_price_history', ['company_id', 'item_id', 'supplier_id', 'purchase_date'], unique=False)
    op.create_index('ix_trad_pph_item_date', 'purchase_price_history', ['company_id', 'item_id', 'purchase_date'], unique=False)
    op.create_index('ix_trad_pph_voucher', 'purchase_price_history', ['voucher_id'], unique=False)


def downgrade() -> None:
    # Drop in exact reverse dependency order
    op.drop_table('purchase_price_history')
    op.drop_table('purchase_voucher_items')
    op.drop_table('purchase_vouchers')
