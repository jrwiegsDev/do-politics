"""board districts and other members

state_district_parts gains upper_districts: a district made of state Senate
districts (Kansas's State Board of Education), as the upper chamber's map
writes them. Exactly one of counties, house_districts and upper_districts
is filled.

state_other_members holds the seats on an elected body that voters do not
fill (appointed, ex officio, student or other seats), one row per kind of
seat, in the order state-officeholders lists them.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-07

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0027"
down_revision: Union[str, Sequence[str], None] = "0026"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        ALTER TABLE state_district_parts
            ADD COLUMN upper_districts text[] NOT NULL DEFAULT '{}',  -- districts.code of the upper chamber
            DROP CONSTRAINT state_district_parts_one_kind_check,
            ADD CONSTRAINT state_district_parts_one_kind_check
                CHECK (
                    (cardinality(counties) >= 1)::int
                    + (cardinality(house_districts) >= 1)::int
                    + (cardinality(upper_districts) >= 1)::int = 1
                )
        """
    )
    op.execute(
        """
        CREATE TABLE state_other_members (
            office_id    bigint NOT NULL
                         REFERENCES state_offices (id) ON DELETE CASCADE,
            position     integer NOT NULL,     -- the order in the file, from 0
            count        integer NOT NULL,     -- how many such seats
            how          text NOT NULL,        -- 'appointed', 'ex_officio', 'student' or 'other'
            chosen_by    text,                 -- ready to show: 'the Governor'
            title        text,                 -- an ex officio seat's office: 'the Lieutenant Governor'
            voting       boolean NOT NULL,
            source_urls  text[] NOT NULL,

            PRIMARY KEY (office_id, position),
            CONSTRAINT state_other_members_count_check CHECK (count >= 1),
            CONSTRAINT state_other_members_how_check
                CHECK (how IN ('appointed', 'ex_officio', 'student', 'other')),
            CONSTRAINT state_other_members_who_check
                CHECK (
                    CASE how
                        WHEN 'ex_officio' THEN title IS NOT NULL
                        ELSE chosen_by IS NOT NULL AND title IS NULL
                    END
                ),
            CONSTRAINT state_other_members_sources_check
                CHECK (cardinality(source_urls) >= 1)
        )
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE state_other_members")
    op.execute(
        """
        ALTER TABLE state_district_parts
            DROP CONSTRAINT state_district_parts_one_kind_check,
            DROP COLUMN upper_districts,
            ADD CONSTRAINT state_district_parts_one_kind_check
                CHECK ((cardinality(counties) >= 1) <> (cardinality(house_districts) >= 1))
        """
    )
