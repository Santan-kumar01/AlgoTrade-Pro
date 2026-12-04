"""merge risk guardian and transaction hash chain heads

Revision ID: 91213ee20a1b
Revises: 116f38b6906f, d75f559d8352
Create Date: 2026-12-03 21:32:43.823059

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '91213ee20a1b'
down_revision: Union[str, Sequence[str], None] = ('116f38b6906f', 'd75f559d8352')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
