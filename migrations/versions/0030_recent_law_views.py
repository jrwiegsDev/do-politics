"""recent law views

bill_view_counts.opened_from can be 'recent' as well as 'search' and
'votes': a bill opened from Bill Search's list of the newest laws.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-12

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0030"
down_revision: Union[str, Sequence[str], None] = "0029"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        ALTER TABLE bill_view_counts
            DROP CONSTRAINT bill_view_counts_opened_from_check,
            ADD CONSTRAINT bill_view_counts_opened_from_check
                CHECK (opened_from IN ('search', 'recent', 'votes'))
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    # Going back, a recent law's views are search views again: they are
    # added to that day's search row for the bill, then removed.
    op.execute(
        """
        INSERT INTO bill_view_counts (day, bill_id, opened_from, views)
        SELECT day, bill_id, 'search', views
        FROM bill_view_counts
        WHERE opened_from = 'recent'
        ON CONFLICT (day, bill_id, opened_from)
        DO UPDATE SET views = bill_view_counts.views + EXCLUDED.views
        """
    )
    op.execute("DELETE FROM bill_view_counts WHERE opened_from = 'recent'")
    op.execute(
        """
        ALTER TABLE bill_view_counts
            DROP CONSTRAINT bill_view_counts_opened_from_check,
            ADD CONSTRAINT bill_view_counts_opened_from_check
                CHECK (opened_from IN ('search', 'votes'))
        """
    )
