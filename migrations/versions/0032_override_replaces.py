"""override replaces

In a district with several seats, replaces names the one Open States person
whose role an override takes over, so the district's other members stay.
NULL is the rule for a district with one seat: the override replaces whoever
Open States lists there.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-31

"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0032"
down_revision: Union[str, Sequence[str], None] = "0031"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        ALTER TABLE state_openstates_overrides
            ADD COLUMN replaces uuid  -- the Open States person whose role is over
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("ALTER TABLE state_openstates_overrides DROP COLUMN replaces")
