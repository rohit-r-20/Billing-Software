"""016_link_sales_return_items_invoice_line_fk

Revision ID: 016_link_sales_return_items_invoice_line_fk
Revises: 015_add_collections_management
Create Date: 2026-11-29 12:30:00.000000

Phase 2F.2C-5 Stage B2.1: Sales Return Invoice-Line Attribution Foundation.
Adds invoice_line_id to sales_return_items referencing sales_invoice_items.id
with ondelete='SET NULL' to resolve Limitation L-1.
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '016_link_sales_return_items_invoice_line_fk'
down_revision: Union[str, None] = '015_add_collections_management'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('sales_return_items', schema=None) as batch_op:
        batch_op.add_column(sa.Column('invoice_line_id', sa.String(length=36), nullable=True))
        batch_op.create_foreign_key(
            'fk_sales_return_items_invoice_line_id',
            'sales_invoice_items',
            ['invoice_line_id'],
            ['id'],
            ondelete='SET NULL'
        )
        batch_op.create_index('ix_sales_return_items_invoice_line_id', ['invoice_line_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('sales_return_items', schema=None) as batch_op:
        batch_op.drop_index('ix_sales_return_items_invoice_line_id')
        batch_op.drop_constraint('fk_sales_return_items_invoice_line_id', type_='foreignkey')
        batch_op.drop_column('invoice_line_id')
