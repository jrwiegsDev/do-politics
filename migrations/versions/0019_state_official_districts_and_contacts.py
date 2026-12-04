"""state officials over several districts, contact fields, district names

state_officials.district_code becomes district_codes, a list of district
codes, because one seat can cover several map districts (a New Hampshire
floterial district sits over several base districts). NULL still means the
office is statewide. started_on may be NULL, for a person whose source gives
no start date. The contact fields match the officials table, plus email.

state_district_names holds, for each state and map, how a source names a
district that is not a plain number and which district codes it stands for.
An empty list is a seat with no district on the map, and needs a note.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-03

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0019"
down_revision: Union[str, Sequence[str], None] = "0018"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        ALTER TABLE state_officials
            ALTER COLUMN district_code TYPE text[]
                USING CASE WHEN district_code IS NULL THEN NULL
                           ELSE ARRAY[district_code] END
        """
    )
    op.execute(
        """
        ALTER TABLE state_officials
            RENAME COLUMN district_code TO district_codes
        """
    )
    op.execute(
        """
        ALTER TABLE state_officials
            ALTER COLUMN started_on DROP NOT NULL,
            ADD CONSTRAINT state_officials_district_codes_check
                CHECK (cardinality(district_codes) >= 1),
            ADD COLUMN phone           text,
            ADD COLUMN office_address  text,
            ADD COLUMN email           text,
            ADD COLUMN website         text,
            ADD COLUMN contact_form    text
        """
    )
    op.execute(
        """
        CREATE TABLE state_district_names (
            state_fips  char(2) NOT NULL,   -- '25'
            chamber     text NOT NULL,      -- the map, as in districts.chamber
            name        text NOT NULL,      -- as the source writes it: 'First Essex'
            codes       text[] NOT NULL,    -- districts.code values
            seat_label  text,               -- 'Seat A'
            note        text,               -- why a seat has no district
            source      text NOT NULL,      -- the loaded commit of state-officeholders

            PRIMARY KEY (state_fips, chamber, name),
            CONSTRAINT state_district_names_note_check
                CHECK (cardinality(codes) >= 1 OR note IS NOT NULL)
        )
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE state_district_names")
    # People with no start date cannot stay once started_on is required
    # again; the next load brings them back after an upgrade.
    op.execute("DELETE FROM state_officials WHERE started_on IS NULL")
    op.execute(
        """
        ALTER TABLE state_officials
            DROP COLUMN contact_form,
            DROP COLUMN website,
            DROP COLUMN email,
            DROP COLUMN office_address,
            DROP COLUMN phone,
            DROP CONSTRAINT state_officials_district_codes_check,
            ALTER COLUMN started_on SET NOT NULL
        """
    )
    op.execute(
        """
        ALTER TABLE state_officials
            RENAME COLUMN district_codes TO district_code
        """
    )
    # A seat over several districts keeps only the first.
    op.execute(
        """
        ALTER TABLE state_officials
            ALTER COLUMN district_code TYPE text USING district_code[1]
        """
    )
