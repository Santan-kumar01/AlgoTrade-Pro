"""Reserve the immutable-ledger revision for the hash-chain migration."""

from typing import Sequence, Union

revision: str = "85cfc3538a48"
down_revision: Union[str, Sequence[str], None] = "73a021bbe1b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Immutability is installed after historical hash backfill."""
    pass


def downgrade() -> None:
    """No schema changes are performed by this revision."""
    pass
