"""state district maps

state_district_maps lists the official map files a state publishes for a
body's own districts (a court or commission map that splits counties), one
row per map and the day it takes effect. Each district's number is read
from code_field in the file; names gives the state's own name for a
district where the law has one.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-08

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0028"
down_revision: Union[str, Sequence[str], None] = "0027"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        CREATE TABLE state_district_maps (
            state_fips       char(2) NOT NULL,
            chamber          text NOT NULL,      -- the map's name: 'supreme-court'
            takes_effect_on  date NOT NULL,
            url              text NOT NULL,      -- the file
            format           text NOT NULL,      -- 'shapefile-zip'
            layer            text,               -- the .shp to read when the zip holds several
            code_field       text NOT NULL,      -- the attribute holding each district's number
            names            jsonb NOT NULL DEFAULT '{}',  -- {"1": "First Equalization District"}
            source_urls      text[] NOT NULL,    -- the official page offering the file
            source           text NOT NULL,      -- the loaded commit of state-officeholders

            PRIMARY KEY (state_fips, chamber, takes_effect_on),
            CONSTRAINT state_district_maps_format_check
                CHECK (format IN ('shapefile-zip')),
            CONSTRAINT state_district_maps_url_check
                CHECK (url LIKE 'https://%'),
            CONSTRAINT state_district_maps_names_check
                CHECK (jsonb_typeof(names) = 'object'),
            CONSTRAINT state_district_maps_sources_check
                CHECK (cardinality(source_urls) >= 1)
        )
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE state_district_maps")
