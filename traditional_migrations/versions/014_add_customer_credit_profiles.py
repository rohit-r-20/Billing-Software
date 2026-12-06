"""014_add_customer_credit_profiles

Revision ID: 014_add_customer_credit_profiles
Revises: 013_link_payment_allocations_purchase_fk
Create Date: 2026-11-28 18:50:00.000000

Phase 2F.2C-4.7: Customer Credit Management & Receivables Risk Controls.
Creates customer_credit_profiles table scoped by (company_id, customer_account_id).
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '014_add_customer_credit_profiles'
down_revision: Union[str, None] = '013_link_payment_allocations_purchase_fk'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'customer_credit_profiles',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('customer_account_id', sa.String(length=36), nullable=False),
        sa.Column('is_credit_eligible', sa.Boolean(), server_default='1', nullable=False),
        sa.Column('credit_limit', sa.Numeric(precision=15, scale=2), server_default='0.00', nullable=False),
        sa.Column('is_unlimited', sa.Boolean(), server_default='0', nullable=False),
        sa.Column('credit_days', sa.Integer(), server_default='0', nullable=False),
        sa.Column('is_credit_hold', sa.Boolean(), server_default='0', nullable=False),
        sa.Column('hold_reason', sa.Text(), nullable=True),
        sa.Column('enforcement_mode', sa.String(length=30), server_default='WARNING', nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['customer_account_id'], ['accounts.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('company_id', 'customer_account_id', name='uq_cust_credit_profile_scope'),
    )
    with op.batch_alter_table('customer_credit_profiles') as batch_op:
        batch_op.create_index('ix_cust_credit_profile_lookup', ['company_id', 'customer_account_id'], unique=False)
        batch_op.create_index('ix_cust_credit_profile_company', ['company_id'], unique=False)
        batch_op.create_index('ix_cust_credit_profile_account', ['customer_account_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('customer_credit_profiles') as batch_op:
        batch_op.drop_index('ix_cust_credit_profile_account')
        batch_op.drop_index('ix_cust_credit_profile_company')
        batch_op.drop_index('ix_cust_credit_profile_lookup')
    op.drop_table('customer_credit_profiles')
