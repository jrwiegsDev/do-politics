"""state district parts

state_district_parts holds, for each state and map, what each district is
made of from a given day: whole counties, or districts of the state's lower
chamber. One row per district and start day, so a redrawn district keeps
its older list beside the new one. Exactly one of counties and
house_districts is filled.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-06

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0023"
down_revision: Union[str, Sequence[str], None] = "0022"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        CREATE TABLE state_district_parts (
            state_fips       char(2) NOT NULL,          -- '17'
            chamber          text NOT NULL,             -- the map, as in districts.chamber: 'supreme-court'
            code             text NOT NULL,             -- the district as holders write it: '1'
            takes_effect_on  date NOT NULL,             -- the first day this list applies
            name             text,                      -- 'First Judicial District'
            counties         text[] NOT NULL DEFAULT '{}',  -- districts.geoid of county rows: '17031'
            house_districts  text[] NOT NULL DEFAULT '{}',  -- districts.code of the lower chamber
            source_urls      text[] NOT NULL,           -- the statute or official list
            source           text NOT NULL,             -- the loaded commit of state-officeholders

            PRIMARY KEY (state_fips, chamber, code, takes_effect_on),
            CONSTRAINT state_district_parts_one_kind_check
                CHECK ((cardinality(counties) >= 1) <> (cardinality(house_districts) >= 1))
        )
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE state_district_parts")
