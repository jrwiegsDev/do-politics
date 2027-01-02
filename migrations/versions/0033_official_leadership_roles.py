"""official leadership roles

Every leadership role each sitting member has held, with its dates, so each
year's pay follows the role held that year. officials.leadership_titles
held only today's titles; nothing reads it from this revision on, and a
later one drops it, once no running version of the app still asks for it.

The titles already stored are copied over, so leaders' pay stays right
until the next officials load replaces them with the whole history. All of
them began with the 119th Congress.

Revision ID: 0033
Revises: 0032
Create Date: 2027-01-02

"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0033"
down_revision: Union[str, Sequence[str], None] = "0032"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        CREATE TABLE official_leadership_roles (
            bioguide_id  text NOT NULL
                         REFERENCES officials (bioguide_id) ON DELETE CASCADE,
            position     smallint NOT NULL,  -- 0 is the first role listed
            title        text NOT NULL,      -- 'Speaker of the House'
            starts_on    date NOT NULL,
            ends_on      date,               -- NULL while the role is held

            PRIMARY KEY (bioguide_id, position),
            CONSTRAINT official_leadership_roles_position_check
                CHECK (position >= 0),
            CONSTRAINT official_leadership_roles_dates_check
                CHECK (ends_on > starts_on)
        )
        """
    )
    op.execute(
        """
        INSERT INTO official_leadership_roles
            (bioguide_id, position, title, starts_on)
        SELECT bioguide_id, listed.number - 1, listed.title, DATE '2025-01-03'
        FROM officials,
             unnest(leadership_titles) WITH ORDINALITY AS listed (title, number)
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE official_leadership_roles")
