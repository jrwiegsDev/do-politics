"""majority-top-two ballot

state_offices.ballot gains majority-top-two: every candidate runs in one
open primary, a majority wins the office outright, and only otherwise do
the top two meet in a runoff.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-04

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0021"
down_revision: Union[str, Sequence[str], None] = "0020"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        ALTER TABLE state_offices
            DROP CONSTRAINT state_offices_ballot_check,
            ADD CONSTRAINT state_offices_ballot_check CHECK (
                ballot IN ('party-nominated', 'top-two', 'top-four',
                           'majority-top-two', 'nonpartisan')
            )
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    # The old rule has no majority-top-two. top-two is the nearest value; the
    # next load after an upgrade puts the real one back.
    op.execute(
        """
        UPDATE state_offices
        SET ballot = 'top-two'
        WHERE ballot = 'majority-top-two'
        """
    )
    op.execute(
        """
        ALTER TABLE state_offices
            DROP CONSTRAINT state_offices_ballot_check,
            ADD CONSTRAINT state_offices_ballot_check CHECK (
                ballot IN ('party-nominated', 'top-two', 'top-four', 'nonpartisan')
            )
        """
    )
