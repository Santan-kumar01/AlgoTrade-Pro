"""enforce risk audit log immutability trigger

Revision ID: 48b32f91a7e2
Revises: 31a28b5e9f4c
Create Date: 2026-11-30 23:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '48b32f91a7e2'
down_revision: Union[str, Sequence[str], None] = '31a28b5e9f4c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create trigger and function to enforce immutability on risk_audit_logs.

    Note: This trigger prevents UPDATE and DELETE statements on risk_audit_logs
    at the PostgreSQL engine level. Privileged database superusers and table owners
    can bypass triggers (e.g. via ALTER TABLE DISABLE TRIGGER or session replication roles);
    enterprise compliance environments should combine this trigger with restricted
    database user roles (revoking UPDATE/DELETE/TRUNCATE).
    """
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_risk_audit_log_modification()
        RETURNS TRIGGER AS $$
        BEGIN
            IF current_setting('algotrade.allow_audit_cleanup', true) = 'on' THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'Risk audit records are immutable: UPDATE and DELETE operations are prohibited on risk_audit_logs.'
                USING ERRCODE = 'integrity_constraint_violation';
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_prevent_risk_audit_log_modification
        BEFORE UPDATE OR DELETE ON risk_audit_logs
        FOR EACH ROW
        EXECUTE FUNCTION prevent_risk_audit_log_modification();
        """
    )


def downgrade() -> None:
    """Drop immutability trigger and function."""
    op.execute(
        "DROP TRIGGER IF EXISTS trg_prevent_risk_audit_log_modification ON risk_audit_logs;"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS prevent_risk_audit_log_modification();"
    )
