"""state official photos

state_photo_terms holds each official site whose own terms let a public
website show its photos, one row per office the terms cover.
state_official_photos holds the official portraits state-officeholders
lists, for curated holders and for people whose holders come from Open
States. state_officials.image_url keeps the image Open States lists for
a person. state_photos now also stores photos from those official sites,
with the terms page that allows them.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-06

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0025"
down_revision: Union[str, Sequence[str], None] = "0024"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        CREATE TABLE state_photo_terms (
            id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            office_id          bigint NOT NULL
                               REFERENCES state_offices (id) ON DELETE CASCADE,
            hosts              text[] NOT NULL,   -- as image URLs write them: 'www.ncleg.gov'
            classification     text NOT NULL
                               CONSTRAINT state_photo_terms_classification_check
                               CHECK (classification IN
                                   ('public-domain', 'open-license', 'permission-with-conditions')),
            license            text,              -- 'CC BY-SA 4.0', for an open license
            license_url        text,
            conditions         text,              -- the conditions in the site's words
            credit             text,              -- the credit line the terms require
            notice_email       text,              -- an email the terms ask reusers to show
            noncommercial_only boolean NOT NULL,
            no_alterations     boolean NOT NULL,  -- shown as published: never cropped or re-encoded
            covers_all_photos  boolean NOT NULL,  -- true: any image on these hosts counts
            terms_url          text NOT NULL,     -- the page with the terms
            quote              text NOT NULL,     -- the sentence that grants reuse
            read_on            date NOT NULL,
            source             text NOT NULL,     -- the loaded commit of state-officeholders

            CONSTRAINT state_photo_terms_hosts_check CHECK (cardinality(hosts) >= 1),
            CONSTRAINT state_photo_terms_links_check CHECK (
                terms_url LIKE 'https://%' AND license_url LIKE 'https://%'
            )
        )
        """
    )
    op.execute(
        """
        CREATE TABLE state_official_photos (
            id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            office_id  bigint NOT NULL
                       REFERENCES state_offices (id) ON DELETE CASCADE,
            person_id  uuid NOT NULL,       -- state_officials.person_id
            url        text NOT NULL,       -- the image file
            page       text NOT NULL,       -- the official page that offers it
            credit     text,
            source     text NOT NULL,       -- the loaded commit of state-officeholders

            CONSTRAINT state_official_photos_identity_key UNIQUE (office_id, person_id),
            CONSTRAINT state_official_photos_links_check CHECK (
                url LIKE 'https://%' AND page LIKE 'https://%'
            )
        )
        """
    )
    op.execute("ALTER TABLE state_officials ADD COLUMN image_url text")
    op.execute(
        """
        ALTER TABLE state_photos
            ADD COLUMN terms_url text,
            ADD COLUMN notice_email text,
            ADD COLUMN no_alterations boolean NOT NULL DEFAULT false,
            DROP CONSTRAINT state_photos_source_check,
            ADD CONSTRAINT state_photos_source_check
                CHECK (source IN ('commons', 'state')),
            ADD CONSTRAINT state_photos_state_terms_check
                CHECK (source <> 'state' OR terms_url LIKE 'https://%')
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DELETE FROM state_photos WHERE source = 'state'")
    op.execute(
        """
        ALTER TABLE state_photos
            DROP CONSTRAINT state_photos_state_terms_check,
            DROP CONSTRAINT state_photos_source_check,
            ADD CONSTRAINT state_photos_source_check CHECK (source IN ('commons')),
            DROP COLUMN no_alterations,
            DROP COLUMN notice_email,
            DROP COLUMN terms_url
        """
    )
    op.execute("ALTER TABLE state_officials DROP COLUMN image_url")
    op.execute("DROP TABLE state_official_photos")
    op.execute("DROP TABLE state_photo_terms")
