"""state notices

state_notices holds what the site knows is out of date but can't correct yet,
as state-officeholders lists it: for one person in an office, for one seat
(whoever holds it), or for an office with a single seat. about says which
detail is wrong ('contact').

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-29

"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0031"
down_revision: Union[str, Sequence[str], None] = "0030"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        CREATE TABLE state_notices (
            id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            office_id       bigint NOT NULL
                            REFERENCES state_offices (id) ON DELETE CASCADE,
            person_id       uuid,            -- one person's details
            district_codes  text[],          -- or one seat's, on the office's map: '{006}'
            seat_label      text,            -- 'Seat A'
            about           text NOT NULL,   -- 'contact'; a word the site doesn't know is not shown
            checked_on      date NOT NULL,   -- shown as "Last checked"
            recheck_by      date NOT NULL,   -- when to look again; the notice stays after it
            source_urls     text[] NOT NULL, -- the official pages that show the detail is wrong
            source          text NOT NULL,   -- the loaded commit of state-officeholders

            -- NULLS NOT DISTINCT: an office has at most one notice about a
            -- thing for whoever holds it, as well as one per person or seat.
            CONSTRAINT state_notices_identity_key
                UNIQUE NULLS NOT DISTINCT
                    (office_id, person_id, district_codes, seat_label, about),
            CONSTRAINT state_notices_person_or_seat_check
                CHECK (num_nonnulls(person_id, district_codes) <= 1),
            CONSTRAINT state_notices_seat_check
                CHECK (seat_label IS NULL OR district_codes IS NOT NULL),
            CONSTRAINT state_notices_recheck_check
                CHECK (recheck_by > checked_on),
            CONSTRAINT state_notices_sources_check
                CHECK (cardinality(source_urls) >= 1)
        )
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE state_notices")
