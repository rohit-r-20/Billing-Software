"""013_link_payment_allocations_purchase_fk

Revision ID: 013_link_payment_allocations_purchase_fk
Revises: 012_add_sales_and_purchase_returns
Create Date: 2026-11-26 13:30:00.000000

Adds explicit foreign key constraint linking payment_allocations.purchase_voucher_id
to purchase_vouchers.id ondelete='SET NULL'.
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '013_link_payment_allocations_purchase_fk'
down_revision: Union[str, None] = '012_add_sales_and_purchase_returns'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('payment_allocations') as batch_op:
        batch_op.create_foreign_key(
            'fk_payment_allocations_purchase_voucher',
            'purchase_vouchers',
            ['purchase_voucher_id'],
            ['id'],
            ondelete='SET NULL'
        )


def downgrade() -> None:
    with op.batch_alter_table('payment_allocations') as batch_op:
        batch_op.drop_constraint(
            'fk_payment_allocations_purchase_voucher',
            type_='foreignkey'
        )
