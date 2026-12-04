"""state office ballots, holder terms as date ranges, official contacts

state_offices.partisan becomes ballot, how a seat is filled: party-nominated,
top-two, top-four or nonpartisan.

state_officials.started_on becomes took_office_on, the first day of the
holder's unbroken stretch in the office. term_ends_on becomes terms, a
datemultirange with one range per term, either end open. A holder is in
office on a day its terms contain. A holder with no known term dates has one
range open at both ends.

state_contacts holds official contacts that take the place of a holder's
contact fields, field by field: for whoever holds an office when person_id
is NULL, or for one person in that office.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-04

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0020"
down_revision: Union[str, Sequence[str], None] = "0019"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("ALTER TABLE state_offices ADD COLUMN ballot text")
    op.execute(
        """
        UPDATE state_offices
        SET ballot = CASE WHEN partisan THEN 'party-nominated'
                          ELSE 'nonpartisan' END
        """
    )
    op.execute(
        """
        ALTER TABLE state_offices
            ALTER COLUMN ballot SET NOT NULL,
            ADD CONSTRAINT state_offices_ballot_check CHECK (
                ballot IN ('party-nominated', 'top-two', 'top-four', 'nonpartisan')
            ),
            DROP COLUMN partisan
        """
    )

    op.execute(
        """
        ALTER TABLE state_officials
            RENAME COLUMN started_on TO took_office_on
        """
    )
    # '{(,)}' is one range open at both ends: in office, dates unknown.
    op.execute(
        """
        ALTER TABLE state_officials
            ADD COLUMN terms datemultirange NOT NULL DEFAULT '{(,)}'
        """
    )
    # A known end keeps its old meaning: in office until, not on, that day.
    op.execute(
        """
        UPDATE state_officials
        SET terms = datemultirange(daterange(NULL, term_ends_on))
        WHERE term_ends_on IS NOT NULL
        """
    )
    op.execute(
        """
        ALTER TABLE state_officials
            ALTER COLUMN terms DROP DEFAULT,
            DROP COLUMN term_ends_on
        """
    )

    op.execute(
        """
        CREATE TABLE state_contacts (
            id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            office_id     bigint NOT NULL
                          REFERENCES state_offices (id) ON DELETE CASCADE,
            person_id     uuid,               -- NULL: whoever holds the office
            email         text,
            phone         text,
            website       text,
            contact_form  text,
            source_urls   text[] NOT NULL,
            source        text NOT NULL,      -- the loaded commit of state-officeholders

            -- NULLS NOT DISTINCT: an office has at most one contact for
            -- whoever holds it, as well as one per person.
            CONSTRAINT state_contacts_identity_key
                UNIQUE NULLS NOT DISTINCT (office_id, person_id),
            CONSTRAINT state_contacts_some_check
                CHECK (num_nonnulls(email, phone, website, contact_form) >= 1),
            CONSTRAINT state_contacts_links_check CHECK (
                website LIKE 'https://%' AND contact_form LIKE 'https://%'
            ),
            CONSTRAINT state_contacts_sources_check
                CHECK (cardinality(source_urls) >= 1)
        )
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE state_contacts")

    # A holder whose term has not begun, or has ended, has no place in a
    # table with one end date per row; the next load brings them back after
    # an upgrade.
    op.execute("DELETE FROM state_officials WHERE NOT terms @> current_date")
    op.execute("ALTER TABLE state_officials ADD COLUMN term_ends_on date")
    op.execute(
        """
        UPDATE state_officials
        SET term_ends_on = (
            SELECT upper(term) FROM unnest(terms) AS term
            WHERE term @> current_date
        )
        """
    )
    op.execute("ALTER TABLE state_officials DROP COLUMN terms")
    op.execute(
        """
        ALTER TABLE state_officials
            RENAME COLUMN took_office_on TO started_on
        """
    )

    op.execute("ALTER TABLE state_offices ADD COLUMN partisan boolean")
    op.execute("UPDATE state_offices SET partisan = ballot <> 'nonpartisan'")
    op.execute(
        """
        ALTER TABLE state_offices
            ALTER COLUMN partisan SET NOT NULL,
            DROP CONSTRAINT state_offices_ballot_check,
            DROP COLUMN ballot
        """
    )
