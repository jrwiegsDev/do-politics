"""state photos

state_photos holds one photo per state official, with what proves it may
be shown: the page it came from, its license, whom to credit, and how the
photo was matched to the person. A Commons photo also names the Wikidata
item it was found through.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-06

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0024"
down_revision: Union[str, Sequence[str], None] = "0023"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        CREATE TABLE state_photos (
            person_id     uuid PRIMARY KEY,          -- state_officials.person_id
            image         bytea NOT NULL
                          CONSTRAINT state_photos_image_size_check
                          CHECK (octet_length(image) BETWEEN 1 AND 1000000),
            content_type  text NOT NULL
                          CONSTRAINT state_photos_content_type_check
                          CHECK (content_type IN ('image/jpeg', 'image/png')),
            sha256        text NOT NULL              -- hex digest of image
                          CONSTRAINT state_photos_sha256_check
                          CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            source        text NOT NULL
                          CONSTRAINT state_photos_source_check
                          CHECK (source IN ('commons')),
            source_url    text NOT NULL,             -- the photo's own page: its Commons file page
            image_url     text NOT NULL,             -- where the image was downloaded
            license       text NOT NULL,             -- 'CC BY-SA 4.0', 'Public domain'
            license_url   text,                      -- the license's text; none for public domain
            credit        text,                      -- whom to credit: 'Jane Smith'
            wikidata_id   text                       -- 'Q12345', the item the photo was found through
                          CONSTRAINT state_photos_wikidata_id_check
                          CHECK (wikidata_id ~ '^Q[0-9]+$'),
            matched_on    text NOT NULL,             -- how it was matched: 'IL lower 096, Jane Smith'
            updated_at    timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT state_photos_commons_item_check
                CHECK (source <> 'commons' OR wikidata_id IS NOT NULL)
        )
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE state_photos")
