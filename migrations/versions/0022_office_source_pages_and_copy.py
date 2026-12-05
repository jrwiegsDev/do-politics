"""office source pages and copy

state_source_pages holds the text of each official page an office cites,
one row per address, since several offices can cite one page (a state
constitution). status says whether the text could be used: ok, or why
not.

state_office_copy holds Claude's two sections for an office, "What this
office does" and "How this reaches you", with the same review and
revision columns as generated_summaries. sources_hash names the source
text a row was written from.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-04

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0022"
down_revision: Union[str, Sequence[str], None] = "0021"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        CREATE TABLE state_source_pages (
            url           text PRIMARY KEY,
            status        text NOT NULL
                          CONSTRAINT state_source_pages_status_check
                          CHECK (status IN ('ok', 'robots', 'failed', 'unsupported', 'empty')),
            content_type  text,
            text          text,                -- the page's words, extracted
            sha256        text,                -- of text
            error         text,                -- why a page could not be used
            fetched_at    timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT state_source_pages_url_check
                CHECK (url LIKE 'https://%' OR url LIKE 'http://%'),
            CONSTRAINT state_source_pages_text_check
                CHECK ((status = 'ok') = (text IS NOT NULL AND sha256 IS NOT NULL))
        )
        """
    )
    op.execute(
        """
        CREATE TABLE state_office_copy (
            id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            office_id            bigint NOT NULL
                                 REFERENCES state_offices (id) ON DELETE CASCADE,
            sources_hash         text NOT NULL,
            source_urls          text[] NOT NULL,  -- the pages it was written from
            what_it_does         text NOT NULL,
            how_it_reaches_you   text NOT NULL,
            model                text NOT NULL,
            prompt_version       text NOT NULL,
            status               text NOT NULL DEFAULT 'draft'
                                 CONSTRAINT state_office_copy_status_check
                                 CHECK (status IN ('draft', 'approved', 'rejected')),
            review_note          text,
            reviewed_at          timestamptz,
            input_tokens         integer NOT NULL,
            output_tokens        integer NOT NULL,  -- includes thinking
            cost_usd             numeric(10, 6) NOT NULL,
            generated_at         timestamptz NOT NULL DEFAULT now(),
            revised_from         bigint REFERENCES state_office_copy (id)
                                 ON DELETE CASCADE,  -- the approved row this rewrites

            CONSTRAINT state_office_copy_reviewed_check
                CHECK ((status = 'draft') = (reviewed_at IS NULL)),
            CONSTRAINT state_office_copy_sources_check
                CHECK (cardinality(source_urls) >= 1)
        )
        """
    )
    # As for generated_summaries: one original per office, source text,
    # prompt and model; each row can be revised once.
    op.execute(
        """
        CREATE UNIQUE INDEX state_office_copy_identity_key
            ON state_office_copy (office_id, sources_hash, prompt_version, model)
            WHERE revised_from IS NULL
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX state_office_copy_revised_from_key
            ON state_office_copy (revised_from)
            WHERE revised_from IS NOT NULL
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE state_office_copy")
    op.execute("DROP TABLE state_source_pages")
