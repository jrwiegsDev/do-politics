"""superseded office copy

A state_office_copy draft can be superseded: a newer original for the same
office replaced it before anyone reviewed it. A superseded row is not
reviewed, so reviewed_at stays NULL for it as for a draft.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-09

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0029"
down_revision: Union[str, Sequence[str], None] = "0028"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        ALTER TABLE state_office_copy
            DROP CONSTRAINT state_office_copy_status_check,
            ADD CONSTRAINT state_office_copy_status_check
                CHECK (status IN ('draft', 'approved', 'rejected', 'superseded')),
            DROP CONSTRAINT state_office_copy_reviewed_check,
            ADD CONSTRAINT state_office_copy_reviewed_check
                CHECK ((status IN ('draft', 'superseded')) = (reviewed_at IS NULL))
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    # A superseded row was never reviewed, so going back it is a draft again.
    op.execute("UPDATE state_office_copy SET status = 'draft' WHERE status = 'superseded'")
    op.execute(
        """
        ALTER TABLE state_office_copy
            DROP CONSTRAINT state_office_copy_status_check,
            ADD CONSTRAINT state_office_copy_status_check
                CHECK (status IN ('draft', 'approved', 'rejected')),
            DROP CONSTRAINT state_office_copy_reviewed_check,
            ADD CONSTRAINT state_office_copy_reviewed_check
                CHECK ((status = 'draft') = (reviewed_at IS NULL))
        """
    )
