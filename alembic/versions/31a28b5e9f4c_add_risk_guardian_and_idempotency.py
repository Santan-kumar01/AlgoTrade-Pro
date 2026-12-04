"""add risk guardian and idempotency

Revision ID: 31a28b5e9f4c
Revises: 13fdc0eaed1e
Create Date: 2026-11-30 22:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '31a28b5e9f4c'
down_revision: Union[str, Sequence[str], None] = '13fdc0eaed1e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema to add Risk Guardian models, idempotency and indexes."""
    # 1. Add idempotency_key and composite index to transactions
    op.add_column('transactions', sa.Column('idempotency_key', sa.String(length=64), nullable=True))
    op.create_unique_constraint(
        op.f('uq_transactions_wallet_idempotency_key'),
        'transactions',
        ['wallet_id', 'idempotency_key']
    )
    op.create_index(
        op.f('ix_transactions_wallet_created_at'),
        'transactions',
        ['wallet_id', 'created_at'],
        unique=False
    )

    # 2. Create risk_policies table
    op.create_table(
        'risk_policies',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=True),
        sa.Column('is_global', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('max_order_notional', sa.Numeric(precision=20, scale=8), server_default=sa.text('50000.00000000'), nullable=False),
        sa.Column('max_asset_exposure_pct', sa.Numeric(precision=5, scale=2), server_default=sa.text('30.00'), nullable=False),
        sa.Column('daily_loss_limit', sa.Numeric(precision=20, scale=8), server_default=sa.text('10000.00000000'), nullable=False),
        sa.Column('max_trades_per_minute', sa.Integer(), server_default=sa.text('10'), nullable=False),
        sa.Column('consecutive_loss_threshold', sa.Integer(), server_default=sa.text('3'), nullable=False),
        sa.Column('cooldown_period_seconds', sa.Integer(), server_default=sa.text('300'), nullable=False),
        sa.Column('duplicate_order_window_seconds', sa.Integer(), server_default=sa.text('5'), nullable=False),
        sa.Column('max_price_deviation_pct', sa.Numeric(precision=5, scale=2), server_default=sa.text('5.00'), nullable=False),
        sa.Column('max_quote_age_seconds', sa.Integer(), server_default=sa.text('60'), nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(
            '(is_global = TRUE AND user_id IS NULL) OR (is_global = FALSE AND user_id IS NOT NULL)',
            name=op.f('ck_risk_policies_global_or_user')
        ),
        sa.CheckConstraint('max_order_notional > 0', name=op.f('ck_risk_policies_max_order_notional_positive')),
        sa.CheckConstraint('max_asset_exposure_pct > 0 AND max_asset_exposure_pct <= 100', name=op.f('ck_risk_policies_max_asset_exposure_pct_valid')),
        sa.CheckConstraint('daily_loss_limit > 0', name=op.f('ck_risk_policies_daily_loss_limit_positive')),
        sa.CheckConstraint('max_trades_per_minute > 0', name=op.f('ck_risk_policies_max_trades_per_minute_positive')),
        sa.CheckConstraint('consecutive_loss_threshold > 0', name=op.f('ck_risk_policies_consecutive_loss_threshold_positive')),
        sa.CheckConstraint('cooldown_period_seconds > 0', name=op.f('ck_risk_policies_cooldown_period_seconds_positive')),
        sa.CheckConstraint('duplicate_order_window_seconds >= 0', name=op.f('ck_risk_policies_duplicate_order_window_seconds_non_negative')),
        sa.CheckConstraint('max_price_deviation_pct > 0 AND max_price_deviation_pct <= 100', name=op.f('ck_risk_policies_max_price_deviation_pct_valid')),
        sa.CheckConstraint('max_quote_age_seconds > 0', name=op.f('ck_risk_policies_max_quote_age_seconds_positive')),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_risk_policies_user_id_users'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_risk_policies'))
    )
    op.create_index(
        'uq_risk_policies_global',
        'risk_policies',
        ['is_global'],
        unique=True,
        postgresql_where=sa.text('is_global = true')
    )
    op.create_index(
        'uq_risk_policies_user_id',
        'risk_policies',
        ['user_id'],
        unique=True,
        postgresql_where=sa.text('is_global = false')
    )

    # 3. Create risk_audit_logs table
    op.create_table(
        'risk_audit_logs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('wallet_id', sa.Uuid(), nullable=False),
        sa.Column('asset_id', sa.Uuid(), nullable=False),
        sa.Column('order_type', sa.String(length=4), nullable=False),
        sa.Column('requested_quantity', sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column('requested_price', sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column('execution_price', sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column('total_notional', sa.Numeric(precision=28, scale=8), nullable=False),
        sa.Column('decision', sa.String(length=10), nullable=False),
        sa.Column('violated_rules', sa.JSON(), nullable=False),
        sa.Column('risk_metadata', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['asset_id'], ['assets.id'], name=op.f('fk_risk_audit_logs_asset_id_assets'), ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_risk_audit_logs_user_id_users'), ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['wallet_id'], ['wallets.id'], name=op.f('fk_risk_audit_logs_wallet_id_wallets'), ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_risk_audit_logs'))
    )
    op.create_index(op.f('ix_risk_audit_logs_created_at'), 'risk_audit_logs', ['created_at'], unique=False)
    op.create_index(op.f('ix_risk_audit_logs_decision'), 'risk_audit_logs', ['decision'], unique=False)
    op.create_index(op.f('ix_risk_audit_logs_user_id'), 'risk_audit_logs', ['user_id'], unique=False)
    op.create_index(op.f('ix_risk_audit_logs_wallet_id'), 'risk_audit_logs', ['wallet_id'], unique=False)
    op.create_index(op.f('ix_risk_audit_logs_asset_id'), 'risk_audit_logs', ['asset_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('risk_audit_logs')
    op.drop_table('risk_policies')
    op.drop_index(op.f('ix_transactions_wallet_created_at'), table_name='transactions')
    op.drop_constraint(op.f('uq_transactions_wallet_idempotency_key'), 'transactions', type_='unique')
    op.drop_column('transactions', 'idempotency_key')
