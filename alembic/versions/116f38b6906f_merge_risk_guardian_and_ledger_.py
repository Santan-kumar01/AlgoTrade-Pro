"""merge risk guardian and ledger immutability heads

Revision ID: 116f38b6906f
Revises: 85cfc3538a48, 48b32f91a7e2
Create Date: 2026-12-03 00:22:04.665849

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '116f38b6906f'
down_revision: Union[str, Sequence[str], None] = ('85cfc3538a48', '48b32f91a7e2')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
