"""Find the state legislators and statewide officials for a point's districts."""

import psycopg
from psycopg.rows import dict_row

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
SELECT office.category, office.title, holder.name, holder.party, holder.seat_label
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


def find_state_officials(
    conn: psycopg.Connection,
    state_fips: str,
    state_districts: list[dict],
) -> dict | None:
    """Return the state legislators and statewide officials for a point's districts.

    None means this state's offices are not loaded yet. Otherwise a dict of
    "legislature" and "statewide" lists, each holder a dict of category,
    title, name, party and seat_label.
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
