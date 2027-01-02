"""Find a point's state legislators and statewide officials, and one official's tile.

A holder is shown on a day their terms contain: terms is a datemultirange,
one range per term, so a holder-elect appears on the day their term begins
and a holder whose term has ended drops out the same day, between loads.
"""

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
# district in their own chamber. A statewide official, and a commission,
# court or board elected statewide, is found for everyone in the state. A
# commission, court or board elected by district (a board can be elected by
# the state's U.S. House districts, passed in as chamber 'congressional') is
# found the same way as a legislator, once
# the point has a district on its map; a seat on it the whole state elects
# (Nebraska's Chief Justice, no district codes) shows with the rest of its
# court. Until its map exists, the whole body waits, never shown with every
# district's members as a stand-in (Joe, 2026-12-05 and 2026-12-06, B2). An
# office with nobody serving today has no rows to join, so it is left out
# here; FIND_UPDATING_OFFICES_SQL finds the ones whose term has just ended.
FIND_STATE_OFFICIALS_SQL = """
SELECT office.category, office.title, office.ballot, holder.person_id, holder.name,
       holder.party, holder.seat_label, office.id AS office_id, office.slug,
       office.district_chamber,
       CASE WHEN photo.person_id IS NOT NULL
            THEN '/photos/state/' || holder.person_id END AS photo_path,
       coalesce(photo.no_alterations, false) AS photo_whole,
       false AS vacant, false AS updating
FROM state_offices AS office
JOIN state_officials AS holder ON holder.office_id = office.id
LEFT JOIN state_photos AS photo ON photo.person_id = holder.person_id
WHERE office.state_fips = %(state_fips)s
  AND holder.terms @> %(on_date)s::date
  AND (
      office.category = 'statewide'
      OR (office.category IN ('commission', 'court', 'board')
          AND office.district_chamber IS NULL)
      OR (
          office.category IN ('commission', 'court', 'board')
          AND EXISTS (
              SELECT 1
              FROM unnest(%(chambers)s::text[], %(codes)s::text[])
                  AS district (chamber, code)
              WHERE district.chamber = office.district_chamber
                AND (holder.district_codes IS NULL
                     OR district.code = ANY (holder.district_codes))
          )
      )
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
-- office_order() puts the offices in order; this orders each one's holders.
ORDER BY
    office.title,
    holder.seat_label NULLS FIRST,
    holder.name;
"""

# A legislature seat state-officeholders shows is vacant (an override, where
# Open States still lists someone who left), found like a legislator: one of
# its codes is the point's district in its chamber. It has the same columns
# as a holder, with nobody in them. A seat with someone stored and serving is
# not vacant: the Open States loader fills one when Open States lists someone
# who took office after the vacancy began (apply_overrides). In a district with
# several seats, an override that names who left (replaces) is one empty seat
# beside the others, so it shows while the district has fewer people serving,
# and vacancies already counted, than seats.
FIND_VACANT_SEATS_SQL = """
SELECT office.category, office.title, office.ballot, NULL::uuid AS person_id,
       NULL::text AS name, NULL::text AS party, seat.seat_label,
       office.id AS office_id, office.slug, office.district_chamber,
       NULL::text AS photo_path, false AS photo_whole, true AS vacant,
       false AS updating
FROM state_openstates_overrides AS seat
JOIN state_offices AS office ON office.id = seat.office_id
WHERE office.state_fips = %(state_fips)s
  AND seat.kind = 'vacant'
  AND seat.applies @> %(on_date)s::date
  AND EXISTS (
      SELECT 1
      FROM unnest(%(chambers)s::text[], %(codes)s::text[])
          AS district (chamber, code)
      WHERE district.chamber = office.district_chamber
        AND district.code = ANY (seat.district_codes)
  )
  AND (
      SELECT count(*)
      FROM state_officials AS holder
      WHERE holder.office_id = seat.office_id
        AND holder.district_codes && seat.district_codes
        AND holder.seat_label IS NOT DISTINCT FROM seat.seat_label
        AND holder.terms @> %(on_date)s::date
  ) + (
      SELECT count(*)
      FROM state_openstates_overrides AS counted
      WHERE counted.office_id = seat.office_id
        AND counted.district = seat.district
        AND counted.kind = 'vacant'
        AND counted.applies @> %(on_date)s::date
        AND counted.id < seat.id
  ) < CASE
      WHEN seat.replaces IS NULL THEN 1
      ELSE coalesce((office.seats_by_district ->> seat.district)::int, office.seats)
  END;
"""

# An office elected statewide, or a commission, court or board, where somebody
# stored has ended their term and nobody is serving: the new term's holder is
# not loaded yet. It is shown as being updated, not left out (Joe, 2026-12-17).
# An office nobody has held yet has no ended term, so it stays out. A body
# elected by district is looked at only for the point's own district. A
# legislature's seats are found by FIND_UNLISTED_SEATS_SQL instead: its loader
# drops a legislator whose term has ended, so no ended term is left to find.
FIND_UPDATING_OFFICES_SQL = """
WITH reaching AS (
    SELECT office.id, holder.terms
    FROM state_offices AS office
    JOIN state_officials AS holder ON holder.office_id = office.id
    WHERE office.state_fips = %(state_fips)s
      AND office.category <> 'legislature'
      AND (
          office.district_chamber IS NULL
          OR EXISTS (
              SELECT 1
              FROM unnest(%(chambers)s::text[], %(codes)s::text[])
                  AS district (chamber, code)
              WHERE district.chamber = office.district_chamber
                AND (holder.district_codes IS NULL
                     OR district.code = ANY (holder.district_codes))
          )
      )
)
SELECT office.category, office.title, office.ballot, NULL::uuid AS person_id,
       NULL::text AS name, NULL::text AS party, NULL::text AS seat_label,
       office.id AS office_id, office.slug, office.district_chamber,
       NULL::text AS photo_path, false AS photo_whole, false AS vacant,
       true AS updating
FROM state_offices AS office
JOIN reaching ON reaching.id = office.id
GROUP BY office.id
HAVING bool_or(upper(reaching.terms) <= %(on_date)s::date)
   AND NOT bool_or(reaching.terms @> %(on_date)s::date);
"""

# A legislature seat in the point's districts with nobody listed, and nothing
# from state-officeholders saying it is vacant. Open States may not list the
# new member yet, or the seat may be vacant and we don't know: the page says
# only that we are updating it. One row for each empty seat. Where a chamber's
# districts differ in seats (seats_by_district, kept by the name Open States
# writes, not by map code), a district counts as one seat, so it is found only
# when nobody at all is listed there.
FIND_UNLISTED_SEATS_SQL = """
SELECT office.category, office.title, office.ballot, NULL::uuid AS person_id,
       NULL::text AS name, NULL::text AS party, NULL::text AS seat_label,
       office.id AS office_id, office.slug, office.district_chamber,
       NULL::text AS photo_path, false AS photo_whole, false AS vacant,
       true AS updating
FROM state_offices AS office
JOIN unnest(%(chambers)s::text[], %(codes)s::text[]) AS district (chamber, code)
  ON district.chamber = office.district_chamber
CROSS JOIN LATERAL (
    SELECT (
        SELECT count(*)
        FROM state_officials AS holder
        WHERE holder.office_id = office.id
          AND district.code = ANY (holder.district_codes)
          AND holder.terms @> %(on_date)s::date
    ) + (
        SELECT count(*)
        FROM state_openstates_overrides AS seat
        WHERE seat.office_id = office.id
          AND seat.kind = 'vacant'
          AND district.code = ANY (seat.district_codes)
          AND seat.applies @> %(on_date)s::date
    ) AS seats
) AS known
CROSS JOIN LATERAL generate_series(
    known.seats + 1,
    CASE WHEN office.seats_by_district = '{}' THEN office.seats ELSE 1 END
)
WHERE office.state_fips = %(state_fips)s
  AND office.category = 'legislature';
"""

# One holder serving today, with their office's facts. A person can hold
# rows in two offices whose terms follow one another (an attorney general
# elected governor); only one of them is serving on any day.
#
# Each contact field comes from the person's official contact if there is
# one, then the office's (for whoever holds it), then the holder's own row
# from Open States: coalesce() returns its first value that is not NULL.
#
# A notice says these contacts are known to be out of date: for this person,
# for their seat, or for whoever holds the office. contacts_checked_on is NULL
# without one. An overdue notice still shows, since the detail is still wrong.
#
# The first ARRAY(...) subquery names each district the seat covers on
# today's map (for a seat elected by the state's U.S. House districts, the
# congressional map); the scalar subquery picks the end of the term covering
# today. A range stops before its upper day. For a curated holder that is the
# day the next term begins, shown as it is; for one from Open States it is the
# day after the last, so a day comes off to give Open States' own date.
FIND_STATE_OFFICIAL_SQL = """
SELECT holder.person_id, holder.name, holder.party, holder.seat_label,
       holder.took_office_on, holder.next_election, holder.next_election_kind,
       coalesce(for_person.phone, for_office.phone, holder.phone) AS phone,
       holder.office_address,
       coalesce(for_person.email, for_office.email, holder.email) AS email,
       coalesce(for_person.website, for_office.website, holder.website) AS website,
       coalesce(for_person.contact_form, for_office.contact_form,
                holder.contact_form) AS contact_form,
       holder.source_urls AS holder_sources,
       coalesce(for_person.source_urls, '{}') || coalesce(for_office.source_urls, '{}')
           || coalesce(notice.source_urls, '{}') AS contact_sources,
       notice.checked_on AS contacts_checked_on,
       office.id AS office_id, office.state_fips, office.title, office.category,
       office.ballot, office.selection, office.term_years,
       office.source_urls AS office_sources,
       CASE WHEN photo.person_id IS NOT NULL
            THEN '/photos/state/' || holder.person_id END AS photo_path,
       photo.credit AS photo_credit, photo.license AS photo_license,
       photo.license_url AS photo_license_url, photo.source_url AS photo_page,
       photo.source AS photo_source, photo.terms_url AS photo_terms_url,
       photo.notice_email AS photo_notice_email,
       coalesce(photo.no_alterations, false) AS photo_whole,
       (
           SELECT upper(term) - CASE holder.source WHEN 'openstates' THEN 1 ELSE 0 END
           FROM unnest(holder.terms) AS term
           WHERE term @> %(on_date)s::date
       ) AS term_ends_on,
       ARRAY(
           SELECT district.name
           FROM districts AS district
           WHERE district.state_fips = office.state_fips
             AND (
                 (district.level = 'state'
                  AND district.chamber = office.district_chamber)
                 OR (office.district_chamber = 'congressional'
                     AND district.level = 'federal'
                     AND district.chamber = 'house')
             )
             AND district.code = ANY (holder.district_codes)
             AND district.effective_from <= %(on_date)s
             AND (district.effective_to IS NULL OR district.effective_to > %(on_date)s)
           ORDER BY district.code
       ) AS district_names
FROM state_officials AS holder
JOIN state_offices AS office ON office.id = holder.office_id
LEFT JOIN state_contacts AS for_person
       ON for_person.office_id = office.id
      AND for_person.person_id = holder.person_id
LEFT JOIN state_contacts AS for_office
       ON for_office.office_id = office.id
      AND for_office.person_id IS NULL
LEFT JOIN LATERAL (
    SELECT checked_on, source_urls
    FROM state_notices
    WHERE office_id = office.id
      AND about = 'contact'
      AND (
          person_id = holder.person_id
          OR (district_codes = holder.district_codes
              AND seat_label IS NOT DISTINCT FROM holder.seat_label)
          OR (person_id IS NULL AND district_codes IS NULL)
      )
    ORDER BY checked_on DESC
    LIMIT 1
) AS notice ON true
LEFT JOIN state_photos AS photo ON photo.person_id = holder.person_id
WHERE holder.person_id = %(person_id)s
  AND holder.terms @> %(on_date)s::date
ORDER BY office.id
LIMIT 1;
"""

# Seats on the office's body that voters do not fill, in the file's order.
FIND_OTHER_MEMBERS_SQL = """
SELECT count, how, chosen_by, title, voting, source_urls
FROM state_other_members
WHERE office_id = %(office_id)s
ORDER BY position;
"""

FIND_ACTION_LINKS_SQL = """
SELECT label, url
FROM state_action_links
WHERE office_id = %(office_id)s
ORDER BY position;
"""


# State senate before state house.
CHAMBER_ORDER = {"upper": 1, "lower": 2}

# Commissions before courts: they set the rates on the reader's bills.
# Boards (education, universities) come after the courts.
CATEGORY_ORDER = {"statewide": 1, "commission": 2, "court": 3}

# The offices that lead their section; the rest follow by title.
SLUG_ORDER = {
    "supreme-court": 1,
    "governor": 1,
    "lieutenant-governor": 2,
    "attorney-general": 3,
    "secretary-of-state": 4,
}


def office_order(row: dict) -> tuple:
    """Return the key that sorts a found row by its office's place on the page."""
    return (
        CHAMBER_ORDER.get(row["district_chamber"], 3),
        CATEGORY_ORDER.get(row["category"], 4),
        SLUG_ORDER.get(row["slug"], 5),
        row["title"],
    )


def find_state_officials(
    conn: psycopg.Connection,
    state_fips: str,
    state_districts: list[dict],
    on_date: date | None = None,
    congressional: dict | None = None,
) -> dict | None:
    """Return the state legislators and statewide officials for a point's districts.

    congressional is the point's U.S. House district (code and name), for
    boards elected by it.

    None means this state's offices are not loaded yet. Otherwise a dict of
    "legislature" and "statewide" lists, each holder a dict of category,
    title, ballot, person_id, name, party, seat_label, vacant (a legislature
    seat shown as vacant has no person, name or party) and updating (a
    statewide office whose term has ended, with nobody in it yet, or a
    legislature seat with nobody listed), and
    "courts_and_commissions": each commission, court or board, as a dict of
    its name, category, holders and district, commissions first and boards
    last. district is the name of the point's district on the body's map,
    for a body elected by district ("Third Judicial District"), else None.
    A body is "updating", with no holders, once every term here has ended.
    """
    districts = list(state_districts)
    if congressional is not None:
        districts.append({"chamber": "congressional", **congressional})
    params = {
        "state_fips": state_fips,
        "chambers": [district["chamber"] for district in districts],
        "codes": [district["code"] for district in districts],
        "on_date": on_date or today_in_washington(),
    }
    with conn.cursor(row_factory=dict_row) as cur:
        loaded = cur.execute(STATE_HAS_OFFICES_SQL, params).fetchone()
        if not (loaded and loaded["loaded"]):
            return None
        rows = cur.execute(FIND_STATE_OFFICIALS_SQL, params).fetchall()
        vacant = cur.execute(FIND_VACANT_SEATS_SQL, params).fetchall()
        updating = cur.execute(FIND_UPDATING_OFFICES_SQL, params).fetchall()
        unlisted = cur.execute(FIND_UNLISTED_SEATS_SQL, params).fetchall()

    # sorted() keeps the query's order within an office, so a vacant seat, or
    # one with nobody listed, goes after the holders of its chamber.
    rows = sorted(rows + vacant + updating + unlisted, key=office_order)

    # A point is in one district per court or commission map.
    district_names = {district["chamber"]: district["name"] for district in districts}
    bodies: dict[int, dict] = {}
    for row in rows:
        if row["category"] in ("commission", "court", "board"):
            body = bodies.setdefault(
                row["office_id"],
                {
                    "name": body_name(row["slug"]),
                    "category": row["category"],
                    "holders": [],
                    "district": district_names.get(row["district_chamber"]),
                    "updating": row["updating"],
                },
            )
            if not row["updating"]:
                body["holders"].append(row)
    for row in rows:
        del row["office_id"], row["slug"], row["district_chamber"]
    return {
        "legislature": [row for row in rows if row["category"] == "legislature"],
        "statewide": [row for row in rows if row["category"] == "statewide"],
        "courts_and_commissions": list(bodies.values()),
    }


# Words a body's name keeps in lower case: "Court of Criminal Appeals".
MINOR_WORDS = {"of", "the", "and", "for"}


def body_name(slug: str) -> str:
    """Name a commission or court from its slug: "court-of-criminal-appeals" -> "Court of Criminal Appeals"."""
    words = slug.split("-")
    return " ".join(
        word if position and word in MINOR_WORDS else word.capitalize()
        for position, word in enumerate(words)
    )


def members(body: dict) -> str:
    """Say how many sit on a body today: "7 justices", "1 commissioner", "9 judges", "2 members"."""
    count = len(body["holders"])
    if body["category"] == "commission":
        noun = "commissioner"
    elif body["category"] == "board":
        noun = "member"
    elif body["holders"][0]["title"].startswith("Judge"):
        noun = "judge"
    else:
        noun = "justice"
    return f"{count} {noun}" + ("" if count == 1 else "s")


# The description an office tile shows: the newest approved row, else the
# newest draft, never a rejected one, as the bill tile picks its summary.
# "How this reaches you" comes only with approval. (It is passed to the
# template as "description", not "copy": Jinja would find a dict's own copy()
# method first.)
OFFICE_COPY_SQL = """
SELECT what_it_does,
       CASE WHEN status = 'approved' THEN how_it_reaches_you END AS how_it_reaches_you,
       status = 'approved' AS reviewed
FROM state_office_copy
WHERE office_id = %(office_id)s
  AND status IN ('approved', 'draft')
ORDER BY status = 'approved' DESC, generated_at DESC, id DESC
LIMIT 1;
"""


def find_state_official(
    conn: psycopg.Connection,
    person_id: str,
    on_date: date | None = None,
) -> dict | None:
    """Return one state official serving on the day, their office, its links and copy, or None."""
    params = {"person_id": person_id, "on_date": on_date or today_in_washington()}
    with conn.cursor(row_factory=dict_row) as cur:
        official = cur.execute(FIND_STATE_OFFICIAL_SQL, params).fetchone()
        if official is None:
            return None
        office = {"office_id": official["office_id"]}
        links = cur.execute(FIND_ACTION_LINKS_SQL, office).fetchall()
        others = cur.execute(FIND_OTHER_MEMBERS_SQL, office).fetchall()
        description = cur.execute(OFFICE_COPY_SQL, office).fetchone()

    return official | {
        "actions": links,
        "other_members": [
            other_member_sentence(member, official["category"]) for member in others
        ],
        "other_member_sources": [
            url for member in others for url in member["source_urls"]
        ],
        "description": description,
    }


# The word for a body's seats in "The board also has ...".
BODY_WORDS = {"board": "board", "commission": "commission", "court": "court"}


def other_member_sentence(member: dict, category: str) -> str:
    """Say in one sentence who else sits on a body, beside the seats voters fill.

    "The board also has 3 members appointed by the Governor." The who comes
    ready to show from state-officeholders ("the Governor"); an ex officio
    seat names its office ("The Lieutenant Governor also sits on the board").
    A seat without a vote says so.
    """
    body = BODY_WORDS.get(category, "body")
    count = member["count"]
    if member["how"] == "ex_officio":
        title = member["title"]
        verb = "sits" if count == 1 else "sit"
        vote = "" if member["voting"] else ", without a vote"
        return f"{title[:1].upper()}{title[1:]} also {verb} on the {body}{vote}."
    plural = "" if count == 1 else "s"
    kind = "nonvoting " if not member["voting"] else ""
    if member["how"] == "student":
        kind += "student "
    how = "appointed by" if member["how"] == "appointed" else "chosen by"
    return (
        f"The {body} also has {count} {kind}member{plural} {how} {member['chosen_by']}."
    )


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
