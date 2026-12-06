"""015_add_collections_management

Revision ID: 015_add_collections_management
Revises: 014_add_customer_credit_profiles
Create Date: 2026-11-28 20:40:00.000000

Phase 2F.2C-4.8: Collections Management & Receivables Follow-up (Gate B1).
Creates relational foundation for operational collections management:
- collection_activities
- promises_to_pay
- promise_to_pay_invoices (multi-invoice promise allocations)
- promise_status_history (immutable transition audit trail)
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '015_add_collections_management'
down_revision: Union[str, None] = '014_add_customer_credit_profiles'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Create collection_activities table
    op.create_table(
        'collection_activities',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('branch_id', sa.String(length=36), nullable=True),
        sa.Column('customer_account_id', sa.String(length=36), nullable=False),
        sa.Column('invoice_id', sa.String(length=36), nullable=True),
        sa.Column('invoice_reference', sa.String(length=100), nullable=True),
        sa.Column('activity_type', sa.String(length=30), server_default='CALL', nullable=False),
        sa.Column('contact_method', sa.String(length=30), server_default='PHONE', nullable=False),
        sa.Column('contact_person', sa.String(length=100), nullable=True),
        sa.Column('contact_phone', sa.String(length=30), nullable=True),
        sa.Column('outcome', sa.String(length=50), nullable=False),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('activity_date', sa.String(length=10), nullable=False),
        sa.Column('activity_timestamp', sa.DateTime(), nullable=False),
        sa.Column('next_followup_date', sa.String(length=10), nullable=True),
        sa.Column('assigned_user_id', sa.String(length=36), nullable=True),
        sa.Column('recorded_by_user_id', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['customer_account_id'], ['accounts.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['invoice_id'], ['sales_invoices.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['assigned_user_id'], ['users.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['recorded_by_user_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('collection_activities') as batch_op:
        batch_op.create_index('ix_coll_act_company', ['company_id'], unique=False)
        batch_op.create_index('ix_coll_act_customer', ['company_id', 'customer_account_id'], unique=False)
        batch_op.create_index('ix_coll_act_next_followup', ['company_id', 'next_followup_date'], unique=False)
        batch_op.create_index('ix_coll_act_assigned', ['company_id', 'assigned_user_id'], unique=False)
        batch_op.create_index('ix_coll_act_date', ['company_id', 'activity_date'], unique=False)
        batch_op.create_index('ix_coll_act_invoice', ['invoice_id'], unique=False)

    # 2. Create promises_to_pay table
    op.create_table(
        'promises_to_pay',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('branch_id', sa.String(length=36), nullable=True),
        sa.Column('customer_account_id', sa.String(length=36), nullable=False),
        sa.Column('invoice_id', sa.String(length=36), nullable=True),
        sa.Column('activity_id', sa.String(length=36), nullable=True),
        sa.Column('promised_amount', sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column('promise_date', sa.String(length=10), nullable=False),
        sa.Column('status', sa.String(length=30), server_default='PENDING', nullable=False),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('rescheduled_from_promise_id', sa.String(length=36), nullable=True),
        sa.Column('rescheduled_to_promise_id', sa.String(length=36), nullable=True),
        sa.Column('rescheduled_reason', sa.Text(), nullable=True),
        sa.Column('reschedule_count', sa.Integer(), server_default='0', nullable=False),
        sa.Column('cancelled_reason', sa.Text(), nullable=True),
        sa.Column('cancelled_at', sa.DateTime(), nullable=True),
        sa.Column('cancelled_by_user_id', sa.String(length=36), nullable=True),
        sa.Column('resolved_receipt_id', sa.String(length=36), nullable=True),
        sa.Column('resolved_date', sa.String(length=10), nullable=True),
        sa.Column('resolved_amount', sa.Numeric(precision=15, scale=2), nullable=True),
        sa.Column('resolution_notes', sa.Text(), nullable=True),
        sa.Column('assigned_user_id', sa.String(length=36), nullable=True),
        sa.Column('created_by_user_id', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['branch_id'], ['branches.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['customer_account_id'], ['accounts.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['invoice_id'], ['sales_invoices.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['activity_id'], ['collection_activities.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['rescheduled_from_promise_id'], ['promises_to_pay.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['rescheduled_to_promise_id'], ['promises_to_pay.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['cancelled_by_user_id'], ['users.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['resolved_receipt_id'], ['customer_receipts.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['assigned_user_id'], ['users.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('promises_to_pay') as batch_op:
        batch_op.create_index('ix_ptp_company', ['company_id'], unique=False)
        batch_op.create_index('ix_ptp_customer', ['company_id', 'customer_account_id'], unique=False)
        batch_op.create_index('ix_ptp_status_date', ['company_id', 'status', 'promise_date'], unique=False)
        batch_op.create_index('ix_ptp_assigned', ['company_id', 'assigned_user_id'], unique=False)
        batch_op.create_index('ix_ptp_receipt', ['resolved_receipt_id'], unique=False)
        batch_op.create_index('ix_ptp_invoice', ['invoice_id'], unique=False)
        batch_op.create_index('ix_ptp_resched_from', ['rescheduled_from_promise_id'], unique=False)

    # 3. Create promise_to_pay_invoices table (multi-invoice breakdown)
    op.create_table(
        'promise_to_pay_invoices',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('promise_id', sa.String(length=36), nullable=False),
        sa.Column('invoice_id', sa.String(length=36), nullable=False),
        sa.Column('allocated_amount', sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['promise_id'], ['promises_to_pay.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['invoice_id'], ['sales_invoices.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('promise_to_pay_invoices') as batch_op:
        batch_op.create_index('ix_ptp_inv_promise', ['promise_id'], unique=False)
        batch_op.create_index('ix_ptp_inv_invoice', ['invoice_id'], unique=False)
        batch_op.create_index('ix_ptp_inv_lookup', ['promise_id', 'invoice_id'], unique=False)

    # 4. Create promise_status_history table (immutable transition audit log)
    op.create_table(
        'promise_status_history',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('promise_id', sa.String(length=36), nullable=False),
        sa.Column('from_status', sa.String(length=30), nullable=False),
        sa.Column('to_status', sa.String(length=30), nullable=False),
        sa.Column('action', sa.String(length=50), nullable=False),
        sa.Column('action_by_user_id', sa.String(length=36), nullable=True),
        sa.Column('action_timestamp', sa.DateTime(), nullable=False),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['promise_id'], ['promises_to_pay.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['action_by_user_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('promise_status_history') as batch_op:
        batch_op.create_index('ix_ptp_hist_promise', ['promise_id'], unique=False)
        batch_op.create_index('ix_ptp_hist_timeline', ['promise_id', 'action_timestamp'], unique=False)


def downgrade() -> None:
    # Drop tables in reverse order
    op.drop_table('promise_status_history')
    op.drop_table('promise_to_pay_invoices')
    op.drop_table('promises_to_pay')
    op.drop_table('collection_activities')
