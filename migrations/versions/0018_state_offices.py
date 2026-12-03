"""add state_offices, state_officials and state_action_links

state_offices holds each state's elected offices, state_officials the people
who hold them, and state_action_links the official pages where a resident
can act on an office. An office is elected statewide when district_chamber
is NULL, and otherwise by the districts rows of that chamber in its state.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-03

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0018"
down_revision: Union[str, Sequence[str], None] = "0017"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        CREATE TABLE state_offices (
            id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            state_fips         char(2) NOT NULL,   -- '17'
            slug               text NOT NULL,      -- 'comptroller'
            title              text NOT NULL,      -- 'Comptroller'
            category           text NOT NULL,      -- which section of the tile
            seats              integer NOT NULL,   -- per district, or in total
            district_chamber   text,               -- NULL: statewide; 'upper', 'supreme-court'
            seats_by_district  jsonb NOT NULL DEFAULT '{}',  -- {"1": 3}
            partisan           boolean NOT NULL,
            selection          text NOT NULL,      -- how a new holder is chosen
            term_years         integer NOT NULL,
            holders_from       text NOT NULL,      -- where its holders come from
            source_urls        text[] NOT NULL,
            source             text NOT NULL,      -- the loaded commit of state-officeholders
            updated_at         timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT state_offices_identity_key UNIQUE (state_fips, slug),
            CONSTRAINT state_offices_category_check CHECK (
                category IN ('legislature', 'statewide', 'commission', 'court', 'board')
            ),
            CONSTRAINT state_offices_seats_check CHECK (seats >= 1),
            CONSTRAINT state_offices_selection_check
                CHECK (selection IN ('contested', 'retention')),
            CONSTRAINT state_offices_term_check CHECK (term_years BETWEEN 1 AND 15),
            CONSTRAINT state_offices_holders_from_check
                CHECK (holders_from IN ('openstates', 'curated')),
            CONSTRAINT state_offices_sources_check CHECK (cardinality(source_urls) >= 1)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE state_officials (
            id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            person_id           uuid NOT NULL,      -- the same person keeps the same id
            office_id           bigint NOT NULL
                                REFERENCES state_offices (id) ON DELETE CASCADE,
            district_code       text,               -- districts.code; NULL when statewide
            seat_label          text,               -- 'Place 2'
            name                text NOT NULL,
            party               text,               -- NULL on a nonpartisan office
            started_on          date NOT NULL,
            term_ends_on        date,
            next_election       date,
            next_election_kind  text,               -- 'retention' for a sitting judge
            source              text NOT NULL,      -- 'curated' or 'openstates'
            source_urls         text[] NOT NULL,
            updated_at          timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT state_officials_identity_key UNIQUE (person_id, office_id),
            CONSTRAINT state_officials_kind_check
                CHECK (next_election_kind IN ('contested', 'retention')),
            CONSTRAINT state_officials_source_check
                CHECK (source IN ('curated', 'openstates'))
        )
        """
    )
    # The lookup finds an office's holders for one district at a time.
    op.execute(
        """
        CREATE INDEX state_officials_district_idx
            ON state_officials (office_id, district_code)
        """
    )
    op.execute(
        """
        CREATE TABLE state_action_links (
            office_id  bigint NOT NULL
                       REFERENCES state_offices (id) ON DELETE CASCADE,
            position   smallint NOT NULL,  -- 0 is shown first
            label      text NOT NULL,
            url        text NOT NULL,

            PRIMARY KEY (office_id, position),
            CONSTRAINT state_action_links_url_check CHECK (url LIKE 'https://%')
        )
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE state_action_links")
    op.execute("DROP TABLE state_officials")
    op.execute("DROP TABLE state_offices")
