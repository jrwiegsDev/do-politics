"""Find a point's state legislators and statewide officials, and one official's tile."""

from datetime import date
from urllib.parse import urlsplit

import psycopg
from psycopg.rows import dict_row

from ingest.congress import today_in_washington

STATE_HAS_OFFICES_SQL = """
SELECT EXISTS (
    SELECT 1 FROM state_offices WHERE state_fips = %(state_fips)s
) AS loaded;
"""

# A legislator is found when one of their district codes is the point's
# district in their own chamber. A statewide official is found for everyone
# in the state. An office with nobody loaded has no rows to join, so it is
# left out: that is a gap in our data, not a vacancy.
FIND_STATE_OFFICIALS_SQL = """
SELECT office.category, office.title, holder.person_id, holder.name, holder.party,
       holder.seat_label
FROM state_offices AS office
JOIN state_officials AS holder ON holder.office_id = office.id
WHERE office.state_fips = %(state_fips)s
  AND (
      office.category = 'statewide'
      OR (
          office.category = 'legislature'
          AND EXISTS (
              SELECT 1
              FROM unnest(%(chambers)s::text[], %(codes)s::text[])
                  AS district (chamber, code)
              WHERE district.chamber = office.district_chamber
                AND district.code = ANY (holder.district_codes)
          )
      )
  )
ORDER BY
    CASE office.district_chamber WHEN 'upper' THEN 1 WHEN 'lower' THEN 2 ELSE 3 END,
    CASE office.slug
        WHEN 'governor' THEN 1
        WHEN 'lieutenant-governor' THEN 2
        WHEN 'attorney-general' THEN 3
        WHEN 'secretary-of-state' THEN 4
        ELSE 5
    END,
    office.title,
    holder.seat_label NULLS FIRST,
    holder.name;
"""

# One holder with their office's facts. The ARRAY(...) subquery names each
# district the seat covers on today's map: one for most seats, several for a
# New Hampshire floterial seat, none for a statewide office. A person who
# held two offices at once would match twice; the oldest office is kept.
FIND_STATE_OFFICIAL_SQL = """
SELECT holder.person_id, holder.name, holder.party, holder.seat_label,
       holder.started_on, holder.term_ends_on, holder.next_election,
       holder.next_election_kind, holder.phone, holder.office_address,
       holder.email, holder.website, holder.contact_form,
       holder.source_urls AS holder_sources,
       office.id AS office_id, office.state_fips, office.title, office.category,
       office.partisan, office.selection, office.term_years,
       office.source_urls AS office_sources,
       ARRAY(
           SELECT district.name
           FROM districts AS district
           WHERE district.level = 'state'
             AND district.state_fips = office.state_fips
             AND district.chamber = office.district_chamber
             AND district.code = ANY (holder.district_codes)
             AND district.effective_from <= %(on_date)s
             AND (district.effective_to IS NULL OR district.effective_to > %(on_date)s)
           ORDER BY district.code
       ) AS district_names
FROM state_officials AS holder
JOIN state_offices AS office ON office.id = holder.office_id
WHERE holder.person_id = %(person_id)s
ORDER BY office.id
LIMIT 1;
"""

FIND_ACTION_LINKS_SQL = """
SELECT label, url
FROM state_action_links
WHERE office_id = %(office_id)s
ORDER BY position;
"""


def find_state_officials(
    conn: psycopg.Connection,
    state_fips: str,
    state_districts: list[dict],
) -> dict | None:
    """Return the state legislators and statewide officials for a point's districts.

    None means this state's offices are not loaded yet. Otherwise a dict of
    "legislature" and "statewide" lists, each holder a dict of category,
    title, person_id, name, party and seat_label.
    """
    params = {
        "state_fips": state_fips,
        "chambers": [district["chamber"] for district in state_districts],
        "codes": [district["code"] for district in state_districts],
    }
    with conn.cursor(row_factory=dict_row) as cur:
        loaded = cur.execute(STATE_HAS_OFFICES_SQL, params).fetchone()
        if not (loaded and loaded["loaded"]):
            return None
        rows = cur.execute(FIND_STATE_OFFICIALS_SQL, params).fetchall()

    return {
        "legislature": [row for row in rows if row["category"] == "legislature"],
        "statewide": [row for row in rows if row["category"] == "statewide"],
    }


def find_state_official(
    conn: psycopg.Connection,
    person_id: str,
    on_date: date | None = None,
) -> dict | None:
    """Return one state official, their office and its action links, or None."""
    params = {"person_id": person_id, "on_date": on_date or today_in_washington()}
    with conn.cursor(row_factory=dict_row) as cur:
        official = cur.execute(FIND_STATE_OFFICIAL_SQL, params).fetchone()
        if official is None:
            return None
        links = cur.execute(
            FIND_ACTION_LINKS_SQL, {"office_id": official["office_id"]}
        ).fetchall()

    return official | {"actions": links}


OPEN_STATES_FILES = "https://github.com/openstates/people/"


def source_links(holder_sources: list[str], office_sources: list[str]) -> list[dict]:
    """Name the sources of an office tile, one link per site, https links only.

    A holder from Open States lists its person file first, then the pages
    Open States read (Ballotpedia and others); only the person file is kept,
    since the tile cites official pages. The file is named "Open States";
    any other source is named by its host without "www.", such as
    "lrb.ilga.gov", and a second page on the same site is left out.
    """
    if holder_sources and holder_sources[0].startswith(OPEN_STATES_FILES):
        holder_sources = holder_sources[:1]

    links = []
    labels = set()
    for url in [*holder_sources, *office_sources]:
        if not url.startswith("https://"):
            continue
        if url.startswith(OPEN_STATES_FILES):
            label = "Open States"
        else:
            label = (urlsplit(url).hostname or url).removeprefix("www.")
        if label in labels:
            continue
        labels.add(label)
        links.append({"label": label, "url": url})
    return links
