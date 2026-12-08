"""state openstates overrides

state_openstates_overrides holds legislature seats where Open States lags
or is wrong, as state-officeholders lists them: for a span of days, the
seat is vacant, or a named person holds it. One row per seat and span.
A holder row carries the person and any contacts an official roster
prints; a vacant row carries neither.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-07

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0026"
down_revision: Union[str, Sequence[str], None] = "0025"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        CREATE TABLE state_openstates_overrides (
            id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            office_id       bigint NOT NULL
                            REFERENCES state_offices (id) ON DELETE CASCADE,
            district        text NOT NULL,       -- as Open States writes it: '12'
            district_codes  text[] NOT NULL,     -- the seat on the office's map: '{012}'
            seat_label      text,                -- 'Seat A'
            kind            text NOT NULL,       -- 'vacant' or 'holder'
            applies         daterange NOT NULL,  -- [since, until)
            person_id       uuid,
            name            text,
            party           text,                -- in Open States' words: 'Democratic'
            phone           text,
            office_address  text,
            email           text,
            website         text,
            contact_form    text,
            source_urls     text[] NOT NULL,     -- the official pages that show it
            source          text NOT NULL,       -- the loaded commit of state-officeholders

            CONSTRAINT state_openstates_overrides_kind_check
                CHECK (kind IN ('vacant', 'holder')),
            CONSTRAINT state_openstates_overrides_person_check
                CHECK ((kind = 'holder') = (person_id IS NOT NULL AND name IS NOT NULL)),
            CONSTRAINT state_openstates_overrides_vacant_check
                CHECK (
                    kind = 'holder'
                    OR num_nonnulls(person_id, name, party, phone, office_address,
                                    email, website, contact_form) = 0
                ),
            CONSTRAINT state_openstates_overrides_applies_check
                CHECK (NOT lower_inf(applies)),
            CONSTRAINT state_openstates_overrides_sources_check
                CHECK (cardinality(source_urls) >= 1)
        )
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE state_openstates_overrides")
