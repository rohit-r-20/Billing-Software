"""018_add_quotations

Revision ID: 018_add_quotations
Revises: 017_add_credit_note_allocations_and_refunds
Create Date: 2026-12-03 07:35:00.000000

Creates separate Traditional Billing Quotation tables (`quotations` & `quotation_items`)
with strict status lifecycle checks (`DRAFT`, `SENT`, `ACCEPTED`, `REJECTED`, `EXPIRED`,
`CONVERTED`), acceptance commercial snapshot storage, and atomic Sales Invoice conversion
linkage (`converted_invoice_id`).
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '018_add_quotations'
down_revision: Union[str, None] = '017_add_credit_note_allocations_and_refunds'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'quotations',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('company_id', sa.String(length=36), sa.ForeignKey('companies.id', ondelete='CASCADE'), nullable=False),
        sa.Column('branch_id', sa.String(length=36), sa.ForeignKey('branches.id', ondelete='CASCADE'), nullable=False),
        sa.Column('financial_year', sa.String(length=20), nullable=False),
        sa.Column('series', sa.String(length=20), server_default='Main', nullable=False),
        sa.Column('sequence_number', sa.Integer(), nullable=False),
        sa.Column('quotation_number', sa.String(length=50), nullable=False),
        sa.Column('quotation_date', sa.String(length=20), nullable=False),
        sa.Column('valid_until', sa.String(length=20), nullable=True),
        sa.Column('account_id', sa.String(length=36), sa.ForeignKey('accounts.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('party_name', sa.String(length=255), nullable=False),
        sa.Column('customer_category', sa.String(length=50), server_default='Direct Customer', nullable=True),
        sa.Column('sale_type', sa.String(length=50), server_default='L/GST-18%', nullable=False),
        sa.Column('payment_terms', sa.String(length=50), server_default='CASH', nullable=True),
        sa.Column('reference_no', sa.String(length=100), nullable=True),
        sa.Column('narration', sa.Text(), nullable=True),
        sa.Column('subtotal', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('discount_total', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('taxable_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('cgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('sgst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('igst_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('round_off_amount', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('grand_total', sa.Numeric(precision=12, scale=2), server_default='0.00', nullable=False),
        sa.Column('status', sa.String(length=20), server_default='DRAFT', nullable=False),
        sa.Column('sent_at', sa.DateTime(), nullable=True),
        sa.Column('accepted_at', sa.DateTime(), nullable=True),
        sa.Column('accepted_by', sa.String(length=100), nullable=True),
        sa.Column('acceptance_snapshot_json', sa.Text(), nullable=True),
        sa.Column('rejected_at', sa.DateTime(), nullable=True),
        sa.Column('rejection_reason', sa.Text(), nullable=True),
        sa.Column('expired_at', sa.DateTime(), nullable=True),
        sa.Column('converted_invoice_id', sa.String(length=36), sa.ForeignKey('sales_invoices.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('converted_invoice_number', sa.String(length=50), nullable=True),
        sa.Column('converted_at', sa.DateTime(), nullable=True),
        sa.Column('converted_by', sa.String(length=36), nullable=True),
        sa.Column('conversion_idempotency_key', sa.String(length=100), nullable=True),
        sa.Column('idempotency_key', sa.String(length=100), nullable=True),
        sa.Column('created_by', sa.String(length=36), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            'company_id', 'branch_id', 'financial_year', 'series', 'quotation_number',
            name='uq_quotations_scope_vch_no',
        ),
        sa.UniqueConstraint(
            'company_id', 'branch_id', 'financial_year', 'series', 'sequence_number',
            name='uq_quotations_scope_seq_no',
        ),
        sa.UniqueConstraint('company_id', 'idempotency_key', name='uq_quotations_comp_idemp'),
        sa.UniqueConstraint('company_id', 'converted_invoice_id', name='uq_quotations_conv_inv'),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'SENT', 'ACCEPTED', 'REJECTED', 'EXPIRED', 'CONVERTED')",
            name='chk_quotations_status',
        ),
    )
    op.create_index('ix_quotations_company_id', 'quotations', ['company_id'], unique=False)
    op.create_index('ix_quotations_branch_id', 'quotations', ['branch_id'], unique=False)
    op.create_index('ix_quotations_account_id', 'quotations', ['account_id'], unique=False)
    op.create_index('ix_quotations_status', 'quotations', ['status'], unique=False)
    op.create_index('ix_quotations_converted_invoice_id', 'quotations', ['converted_invoice_id'], unique=False)
    op.create_index('ix_quotations_comp_date', 'quotations', ['company_id', 'quotation_date'], unique=False)

    op.create_table(
        'quotation_items',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('quotation_id', sa.String(length=36), sa.ForeignKey('quotations.id', ondelete='CASCADE'), nullable=False),
        sa.Column('item_id', sa.String(length=36), sa.ForeignKey('items.id', ondelete='SET NULL'), nullable=True),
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
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint('quantity > 0', name='chk_qi_qty_positive'),
        sa.CheckConstraint('line_total >= 0', name='chk_qi_line_total_non_neg'),
    )
    op.create_index('ix_quotation_items_quotation_id', 'quotation_items', ['quotation_id'], unique=False)
    op.create_index('ix_quotation_items_item_id', 'quotation_items', ['item_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_quotation_items_item_id', table_name='quotation_items')
    op.drop_index('ix_quotation_items_quotation_id', table_name='quotation_items')
    op.drop_table('quotation_items')

    op.drop_index('ix_quotations_comp_date', table_name='quotations')
    op.drop_index('ix_quotations_converted_invoice_id', table_name='quotations')
    op.drop_index('ix_quotations_status', table_name='quotations')
    op.drop_index('ix_quotations_account_id', table_name='quotations')
    op.drop_index('ix_quotations_branch_id', table_name='quotations')
    op.drop_index('ix_quotations_company_id', table_name='quotations')
    op.drop_table('quotations')
