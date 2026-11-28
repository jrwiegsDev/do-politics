"""add bill_summaries.summary_search, a summary's words as searchable words, with a GIN index

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-28

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0016"
down_revision: Union[str, Sequence[str], None] = "0015"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        ALTER TABLE bill_summaries
            ADD COLUMN summary_search tsvector
            GENERATED ALWAYS AS (to_tsvector('english', summary_text)) STORED
        """
    )
    op.execute(
        "CREATE INDEX bill_summaries_search_idx ON bill_summaries USING GIN (summary_search)"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP INDEX bill_summaries_search_idx")
    op.execute("ALTER TABLE bill_summaries DROP COLUMN summary_search")
