"""add a CHECK on districts.level: federal, state or county

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-03

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0017"
down_revision: Union[str, Sequence[str], None] = "0016"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        ALTER TABLE districts
            ADD CONSTRAINT districts_level_check
            CHECK (level IN ('federal', 'state', 'county'))
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("ALTER TABLE districts DROP CONSTRAINT districts_level_check")
