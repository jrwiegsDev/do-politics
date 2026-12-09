"""Write "What this office does" and "How this reaches you" for state offices, with Claude.

This spends money from the monthly API credit. Nothing here runs from the web
app: every request is sent by one of these commands, run by hand. The key is
read from ANTHROPIC_API_KEY.

Usage:
    uv run --env-file .env python -m ingest.office_copy estimate
    uv run --env-file .env python -m ingest.office_copy sample --office IL/comptroller
    uv run --env-file .env python -m ingest.office_copy submit --budget 15
    uv run --env-file .env python -m ingest.office_copy collect msgbatch_...
    uv run --env-file .env python -m ingest.office_copy review
    uv run --env-file .env python -m ingest.office_copy revise --budget 1

estimate counts tokens, which is free, and prints the most the requests could
cost. sample sends requests one at a time, for tuning the prompt; submit
sends them through the Batch API at half price, and collect stores the
answers once the batch has ended. sample and submit refuse to send anything
when the most it could cost is over --budget dollars. The budget code and
prices are the bill summaries' own (ingest.summaries).

Each statewide office and legislative chamber is written from the official
pages it cites, as stored by ingest.office_sources. Claude may use only
those words, so each office's text is built here: a short page goes in
whole, and from a long one, such as a whole constitution, only the passages
that name the office, with a few lines around each, until the office has
MAX_SOURCE_CHARS. sources_hash is the hash of exactly that text, so an
office is written again only when its words change, or for a new prompt or
model, never twice from the same words. The words change when a cited page
is added, when a page becomes readable or stops being readable, or when a
page fetched again reads differently.

Each part comes back as a list of sentences and is stored joined into one
text. An answer with more than MAX_SENTENCES sentences or MAX_WORDS words
in a part, or with a semicolon, is not stored, so the next run writes that
office again; a revision may be as long as the approved text it changes.

A new draft supersedes the office's older drafts that no one has reviewed,
so review shows one draft per office. An office with approved text is not
written again when its words change: the approved text stays, and the run
names the office as changed since approval. Naming an office with --office
writes it again on purpose.

review shows each draft with the pages it came from, to approve or reject,
each with an optional note, and revise rewrites to those notes as the bill
summaries' revise does: an approved description with a note gets a revision
changing only what the note asks (the approved text stays live until the
revision is approved); a rejected draft, when nothing else stands for the
office, is redrafted from its pages with the rejected text and its note; a
rejected revision with a note gets another try at revising the approved text,
and without one the approved text stays. Each rewrite points back to the row
it answers, which is rewritten once. The site shows an approved office's two
sections, and a draft's "What this office does" marked as not yet reviewed;
"How this reaches you" waits for approval, and a rejected one is never shown.
"""

import argparse
import hashlib
import json
import re
from decimal import Decimal

import anthropic
from psycopg.rows import dict_row

from ingest.db import connect
from ingest.office_prompt import (
    PROMPT_VERSION,
    REDRAFT_PROMPT_VERSION,
    REDRAFT_SYSTEM_PROMPT,
    RETRY_PROMPT_VERSION,
    RETRY_SYSTEM_PROMPT,
    REVISION_PROMPT_VERSION,
    REVISION_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
)
from ingest.runs import record_run
from ingest.summaries import (
    DEFAULT_MODEL,
    EFFORT,
    MAX_TOKENS,
    PRICES,
    OverBudget,
    actual_cost,
    check_budget,
    local_time,
    marked_changes,
    measure,
    worst_case_cost,
)

JOB = "office_copy"
DEFAULT_BUDGET = 2.0

# A page this short goes in whole: an office's own "about" page, a section of
# law. Longer pages are cut down to the passages that name the office.
WHOLE_PAGE_CHARS = 8_000
# The most source text one office gets, about 10,000 tokens.
MAX_SOURCE_CHARS = 40_000
# Around each line that names the office: the heading usually sits just
# above it, and the duties run on below it.
LINES_BEFORE = 2
LINES_AFTER = 6
GAP = "[...]"

# Words a chamber goes by in constitutions and statutes, beyond its title.
CHAMBER_TERMS = {
    "state-senate": ("Senate", "Senator", "Senators"),
    "state-house": (
        "House of Representatives",
        "House of Delegates",
        "Assembly",
        "Representative",
        "Representatives",
        "Delegate",
        "Delegates",
    ),
    "legislature": ("Legislature", "Senator", "Senators"),
}

# The answer is JSON with exactly these two texts, so each lands in its own column.
# Each part comes back as a list of sentences, so the writer plans one
# sentence at a time. Structured outputs can't cap how long a list or a
# string is, so answer_problems() checks the limits before anything is stored.
SENTENCES = {"type": "array", "items": {"type": "string"}}
OUTPUT_FORMAT = {
    "type": "json_schema",
    "schema": {
        "type": "object",
        "properties": {
            "what_it_does": SENTENCES,
            "how_it_reaches_you": SENTENCES,
        },
        "required": ["what_it_does", "how_it_reaches_you"],
        "additionalProperties": False,
    },
}

PARTS = (
    ("what_it_does", "What this office does"),
    ("how_it_reaches_you", "How this reaches you"),
)
MAX_SENTENCES = 3
# The prompt asks for at most 100 words a part. The check allows ten more,
# so an answer a few words long is stored rather than thrown away and paid
# for again (Joe, 2026-12-09: 49 of 390 answers came back at 101 to 123).
MAX_WORDS = 110

# A sentence ends at ".", "!" or "?", with any closing quote or bracket, then
# a space and a capital letter or digit, unless the word before is an
# abbreviation ("Art. IV", "Sec. 5", "St. Louis") or initials ("U.S. Senate").
SENTENCE_END = re.compile(r"""(\S*?)[.!?]["')\]]*\s+(?=["'(]?[A-Z0-9])""")
ABBREVIATIONS = frozenset(
    {
        "art", "arts", "sec", "secs", "no", "nos", "ch", "cl", "para", "amend",
        "const", "stat", "ann", "rev", "dept", "st", "mt", "ft", "gen", "gov",
        "lt", "rep", "sen", "jr", "sr", "dr", "mr", "mrs", "ms", "co", "inc",
        "corp", "vs", "etc", "approx",
    }
)  # fmt: skip

# IL/comptroller: the state's postal code and the office's slug.
OFFICE_ARGUMENT = re.compile(r"[A-Z]{2}/[a-z0-9-]+")

# A batch answer comes back with only the ID it was sent with, so the ID
# carries what is needed to store it: o<office id>-h<sources hash, first
# 16>-p<prompt version>. IDs are capped at 64 characters, so collect checks
# the hash prefix against the office's text as it is then.
CUSTOM_ID = re.compile(r"o(\d+)-h([0-9a-f]{16})-p([0-9a-f]+)")

# How many members an office has, from DoPolitics' own office data, and how
# many hold it today, which members_line checks the count against.
#
# A district office's seats are counted from the state's named districts when
# they cover the map: New Hampshire's 203 named districts, overlapping
# "floterial" ones included, give its 400 seats, where the 164 Census
# districts don't. A named district with a seat label (Idaho's "10A", "10B")
# is one seat, and its district is the one its code names. Names with no district (Maine's nonvoting tribal seats) don't
# count. Otherwise the seats are counted over the map's districts in force
# today, matching seats_by_district with or without leading zeros (Maryland's
# map has "01A", its seats "1A").
OFFICE_SIZE_SQL = """
LEFT JOIN LATERAL (
    SELECT
        CASE
            WHEN office.district_chamber IS NULL THEN office.seats
            WHEN named.covered >= mapped.districts THEN named.seats
            ELSE mapped.seats
        END AS seats_total,
        CASE
            WHEN office.district_chamber IS NULL THEN NULL
            WHEN named.covered >= mapped.districts THEN named.districts
            ELSE mapped.districts
        END AS districts,
        serving.holders
    FROM (
        SELECT count(*) AS covered,
               count(DISTINCT CASE WHEN name.seat_label IS NOT NULL
                                   THEN name.codes::text ELSE name.name END) AS districts,
               sum(CASE WHEN name.seat_label IS NOT NULL THEN 1
                        ELSE coalesce((office.seats_by_district ->> name.name)::int,
                                      office.seats)
                   END) AS seats
        FROM state_district_names AS name
        WHERE name.state_fips = office.state_fips
          AND name.chamber = office.district_chamber
          AND cardinality(name.codes) >= 1
    ) AS named,
    (
        SELECT count(*) AS districts,
               sum(coalesce((office.seats_by_district ->> map.code)::int,
                            (office.seats_by_district ->> ltrim(map.code, '0'))::int,
                            office.seats)) AS seats
        FROM (
            SELECT DISTINCT district.code
            FROM districts AS district
            WHERE district.state_fips = office.state_fips
              AND ((office.district_chamber = 'congressional'
                    AND district.level = 'federal' AND district.chamber = 'house')
                   OR (district.level = 'state'
                       AND district.chamber = office.district_chamber))
              AND district.effective_from <= current_date
              AND (district.effective_to IS NULL OR district.effective_to > current_date)
        ) AS map
    ) AS mapped,
    (
        SELECT count(*) AS holders
        FROM state_officials AS holder
        WHERE holder.office_id = office.id
          AND holder.terms @> current_date
    ) AS serving
) AS size ON true
"""

OFFICES_SQL = f"""
SELECT office.id AS office_id, state.postal, state.name AS state_name,
       office.slug, office.title, office.category, office.district_chamber,
       office.term_years, office.source_urls, office.seats_by_district <> '{{}}' AS uneven,
       size.seats_total, size.districts, size.holders
FROM state_offices AS office
JOIN states AS state ON state.fips = office.state_fips
{OFFICE_SIZE_SQL}
WHERE (%(offices)s::text[] IS NULL
       OR state.postal || '/' || office.slug = ANY (%(offices)s))
  AND (%(states)s::text[] IS NULL OR state.postal = ANY (%(states)s))
  AND (%(office_id)s::bigint IS NULL OR office.id = %(office_id)s)
ORDER BY state.postal, office.slug;
"""

PAGES_SQL = """
SELECT url, text
FROM state_source_pages
WHERE url = ANY (%(urls)s)
  AND status = 'ok';
"""

# What has been written for each office's words: one row per original.
WRITTEN_SQL = """
SELECT office_id, sources_hash, prompt_version, model, status
FROM state_office_copy
WHERE revised_from IS NULL;
"""

# With no conflict target, DO NOTHING covers both unique indexes: one
# original per office, text, prompt and model, and one rewrite per row.
INSERT_SQL = """
INSERT INTO state_office_copy (
    office_id, sources_hash, source_urls, what_it_does, how_it_reaches_you,
    model, prompt_version, input_tokens, output_tokens, cost_usd, revised_from
)
VALUES (
    %(office_id)s, %(sources_hash)s, %(source_urls)s, %(what_it_does)s,
    %(how_it_reaches_you)s, %(model)s, %(prompt_version)s, %(input_tokens)s,
    %(output_tokens)s, %(cost_usd)s, %(revised_from)s
)
ON CONFLICT DO NOTHING
RETURNING id;
"""

# A new original replaces the office's drafts no one has reviewed yet, so
# review shows one draft per office. Approved and rejected rows stay as
# decided.
SUPERSEDE_SQL = """
UPDATE state_office_copy
SET status = 'superseded'
WHERE office_id = %(office_id)s
  AND status = 'draft'
  AND id <> %(id)s;
"""

# An approved description with a note is live as it is, and the note says
# what to change. It is due for a revision until it has one, whatever that
# revision's fate, so a rejected revision is not tried again every run.
REVISIONS_DUE_SQL = """
SELECT 'revision' AS kind, p.id AS revised_from, p.office_id,
       p.what_it_does, p.how_it_reaches_you, p.review_note,
       NULL::text AS rejected_what, NULL::text AS rejected_how,
       NULL::text AS rejection_note
FROM state_office_copy AS p
WHERE p.status = 'approved'
  AND p.review_note IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM state_office_copy AS c WHERE c.revised_from = p.id)
ORDER BY p.reviewed_at;
"""

# An office's newest decision is the one a rewrite answers, so only its newest
# rejection counts.
NEWEST_REJECTION_CTE = """
WITH newest_rejection AS (
    SELECT DISTINCT ON (office_id) *
    FROM state_office_copy
    WHERE status = 'rejected'
    ORDER BY office_id, reviewed_at DESC, id DESC
)
"""

# A rejected revision with a note asks for another try at the approved text
# that is live (the newest approved row), when that text is older than the
# rejected revision and no draft is waiting. Without a note, the approved
# text stays as it is.
RETRIES_DUE_SQL = (
    NEWEST_REJECTION_CTE
    + """
SELECT 'retry' AS kind, r.id AS revised_from, a.office_id,
       a.what_it_does, a.how_it_reaches_you, a.review_note,
       r.what_it_does AS rejected_what, r.how_it_reaches_you AS rejected_how,
       r.review_note AS rejection_note
FROM newest_rejection AS r
JOIN LATERAL (
    SELECT *
    FROM state_office_copy
    WHERE office_id = r.office_id AND status = 'approved'
    ORDER BY generated_at DESC, id DESC
    LIMIT 1
) AS a ON true
WHERE r.revised_from IS NOT NULL
  AND r.review_note IS NOT NULL
  AND (r.generated_at, r.id) > (a.generated_at, a.id)
  AND NOT EXISTS (SELECT 1 FROM state_office_copy AS c WHERE c.revised_from = r.id)
  AND NOT EXISTS (
      SELECT 1 FROM state_office_copy AS d
      WHERE d.office_id = r.office_id AND d.status = 'draft'
  )
ORDER BY r.reviewed_at;
"""
)

# A rejected row is redrafted when nothing else stands for its office: no
# approved text and no draft waiting. The redraft points back to it.
REDRAFTS_DUE_SQL = (
    NEWEST_REJECTION_CTE
    + """
SELECT 'redraft' AS kind, r.id AS revised_from, r.office_id,
       NULL::text AS what_it_does, NULL::text AS how_it_reaches_you,
       NULL::text AS review_note,
       r.what_it_does AS rejected_what, r.how_it_reaches_you AS rejected_how,
       r.review_note AS rejection_note
FROM newest_rejection AS r
WHERE NOT EXISTS (SELECT 1 FROM state_office_copy AS c WHERE c.revised_from = r.id)
  AND NOT EXISTS (
      SELECT 1 FROM state_office_copy AS o
      WHERE o.office_id = r.office_id AND o.status IN ('approved', 'draft')
  )
ORDER BY r.reviewed_at;
"""
)

# Rewrites come first, each with the row it answers (its parent) and the
# approved text live on the site, if any.
DRAFTS_SQL = """
SELECT copy.id, copy.office_id, copy.what_it_does, copy.how_it_reaches_you,
       copy.model, copy.cost_usd, copy.source_urls, copy.review_note,
       copy.revised_from,
       parent.status AS parent_status, parent.what_it_does AS parent_what,
       parent.how_it_reaches_you AS parent_how, parent.review_note AS parent_note,
       parent.reviewed_at AS parent_reviewed_at,
       live.what_it_does AS live_what, live.how_it_reaches_you AS live_how,
       live.review_note AS live_note,
       state.name AS state_name, office.title
FROM state_office_copy AS copy
JOIN state_offices AS office ON office.id = copy.office_id
JOIN states AS state ON state.fips = office.state_fips
LEFT JOIN state_office_copy AS parent ON parent.id = copy.revised_from
LEFT JOIN LATERAL (
    SELECT what_it_does, how_it_reaches_you, review_note
    FROM state_office_copy
    WHERE office_id = copy.office_id AND status = 'approved'
    ORDER BY generated_at DESC, id DESC
    LIMIT 1
) AS live ON true
WHERE copy.status = 'draft'
ORDER BY copy.revised_from IS NULL, state.postal, office.slug, copy.generated_at;
"""

# Keeps the earlier note when no new one is given.
REVIEW_SQL = """
UPDATE state_office_copy
SET status = %(status)s,
    review_note = coalesce(%(note)s, review_note),
    reviewed_at = now()
WHERE id = %(id)s
  AND status = 'draft';
"""


# "Commissioner of the General Land Office": what the office is of.
TITLE_OF = re.compile(r"\b(?:of|for) (?:the )?(.+)$")


def search_terms(office: dict) -> list[str]:
    """Return the words that name the office in its sources, longest first.

    Its title ("Commissioner of the General Land Office"), what the title
    is of when that is two words or more ("General Land Office", but never
    just "State"), its slug as words ("land commissioner"), and for a
    chamber the words constitutions use for it.
    """
    terms = {office["title"], office["slug"].replace("-", " ")}
    of = TITLE_OF.search(office["title"])
    if of and len(of.group(1).split()) >= 2:
        terms.add(of.group(1))
    terms.update(CHAMBER_TERMS.get(office["slug"], ()))
    return sorted(terms, key=len, reverse=True)


def naming(office: dict) -> re.Pattern[str]:
    """Return a pattern that finds any search term as whole words.

    The words of a term may be joined by spaces or a hyphen, since
    Connecticut's constitution writes "lieutenant-governor".
    """
    words = "|".join(
        r"[\s-]+".join(re.escape(word) for word in term.split())
        for term in search_terms(office)
    )
    return re.compile(rf"\b(?:{words})\b", re.IGNORECASE)


def excerpt(text: str, pattern: re.Pattern[str]) -> str:
    """Return the lines that match, each with the lines around it, "[...]" between.

    Windows that touch or overlap are joined, so no line appears twice.
    Returns "" when nothing matches.
    """
    lines = text.splitlines()
    windows: list[list[int]] = []
    for number, line in enumerate(lines):
        if not pattern.search(line):
            continue
        start = max(0, number - LINES_BEFORE)
        end = min(len(lines), number + LINES_AFTER + 1)
        if windows and start <= windows[-1][1]:
            windows[-1][1] = max(windows[-1][1], end)
        else:
            windows.append([start, end])
    if not windows:
        return ""

    parts = ["\n".join(lines[start:end]) for start, end in windows]
    text_out = f"\n{GAP}\n".join(parts)
    if windows[0][0] > 0:
        text_out = f"{GAP}\n{text_out}"
    if windows[-1][1] < len(lines):
        text_out = f"{text_out}\n{GAP}"
    return text_out


def source_text(office: dict, pages: list[tuple[str, str]]) -> tuple[str, list[str]]:
    """Return the text Claude is given for an office, and the pages it holds.

    pages are (url, text) in the order the office cites them. Short pages
    are taken first, whole, then the passages naming the office from long
    ones, until MAX_SOURCE_CHARS, so a short page always fits. A long page
    that never names the office is left out, and the last piece is cut at a
    line to fit. What fits is then given in the order the office cites it,
    each in a <source> tag with its address, so the page an office lists
    first, such as the law that sets its powers, leads: a short page on one
    program placed first would steer the writing toward that program.
    """
    pattern = naming(office)
    short = [(url, text) for url, text in pages if len(text) <= WHOLE_PAGE_CHARS]
    long = [
        (url, excerpt(text, pattern))
        for url, text in pages
        if len(text) > WHOLE_PAGE_CHARS
    ]
    pieces, used, total = [], [], 0
    for url, body in short + [(url, body) for url, body in long if body]:
        piece = f'<source url="{url}">\n{body}\n</source>'
        room = MAX_SOURCE_CHARS - total
        if len(piece) > room:
            cut = body[: max(0, room - len(url) - 40)].rsplit("\n", 1)[0]
            if not cut:
                break
            piece = f'<source url="{url}">\n{cut}\n{GAP}\n</source>'
        pieces.append(piece)
        used.append(url)
        total += len(piece) + 2
        if total >= MAX_SOURCE_CHARS:
            break
    cited = {url: place for place, (url, _) in enumerate(pages)}
    fitted = sorted(zip(used, pieces, strict=True), key=lambda pair: cited[pair[0]])
    return "\n\n".join(piece for _, piece in fitted), [url for url, _ in fitted]


def with_sources(conn, office: dict) -> dict | None:
    """Return the office with its source text, pages and hash, or None if no page is readable."""
    rows = conn.execute(PAGES_SQL, {"urls": office["source_urls"]}).fetchall()
    texts = dict(rows)
    pages = [(url, texts[url]) for url in office["source_urls"] if url in texts]
    if not pages:
        return None
    text, used = source_text(office, pages)
    if not used:
        return None
    sources_hash = hashlib.sha256(text.encode()).hexdigest()
    return office | {
        "source_text": text,
        "used_urls": used,
        "sources_hash": sources_hash,
    }


def find_offices(
    conn,
    offices: list[str] | None = None,
    states: list[str] | None = None,
    office_id: int | None = None,
) -> list[dict]:
    """Return the statewide offices and chambers asked for, in state and slug order."""
    params = {"offices": offices, "states": states, "office_id": office_id}
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(OFFICES_SQL, params).fetchall()


def offices_to_write(
    conn,
    model: str,
    limit: int | None = None,
    offices: list[str] | None = None,
    states: list[str] | None = None,
) -> list[dict]:
    """Return the offices whose current words have no answer yet from this prompt and model.

    An office with no readable page is left out and named. An office with
    approved text, by any prompt and from any words, is done unless named in
    offices, so it can be written again on purpose; one whose words changed
    since is named as changed since approval.
    """
    written = conn.execute(WRITTEN_SQL).fetchall()
    tried = {(row[0], row[1], row[2], row[3]) for row in written}
    approved: dict[int, set[str]] = {}
    for row in written:
        if row[4] == "approved":
            approved.setdefault(row[0], set()).add(row[1])

    due, without, changed = [], [], []
    for office in find_offices(conn, offices, states):
        ready = with_sources(conn, office)
        name = f"{office['postal']}/{office['slug']}"
        if ready is None:
            without.append(name)
            continue
        key = (ready["office_id"], ready["sources_hash"])
        if (*key, PROMPT_VERSION, model) in tried:
            continue
        if offices is None and ready["office_id"] in approved:
            if ready["sources_hash"] not in approved[ready["office_id"]]:
                changed.append(name)
            continue
        due.append(ready)
    if without:
        print(f"No readable page yet, so not written: {', '.join(without)}")
    if changed:
        print(
            "Words changed since approval, so the approved text stays and is not"
            f" written again: {', '.join(changed)}"
        )
    return due[:limit]


# Shares of a whole body a vote can need, each the fewest members that make it.
SHARES = (
    ("a majority", lambda n: n // 2 + 1),
    ("three-fifths", lambda n: -(-3 * n // 5)),
    ("two-thirds", lambda n: -(-2 * n // 3)),
    ("three-fourths", lambda n: -(-3 * n // 4)),
)

# A count is trusted when the people serving today fit it: never more holders
# than seats, and no more empty seats than a few vacancies explain.
MOST_VACANT_SHARE = 0.06
MOST_VACANT_SEATS = 2

NUMBER_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}


def members_total(office: dict) -> int | None:
    """Return how many members the office has, or None for one holder or a count in doubt."""
    total, holders = office.get("seats_total"), office.get("holders")
    if total is None or total < 2 or holders is None:
        return None
    vacant = total - holders
    if vacant < 0 or vacant > max(MOST_VACANT_SEATS, total * MOST_VACANT_SHARE):
        return None
    return total


def members_lines(office: dict) -> str:
    """Return the office's size and the members each share of it takes, or "" when unknown.

    The arithmetic is done here so the model never has to: "a two-thirds
    vote of 65 members" is 44, not 43.
    """
    total = members_total(office)
    if total is None:
        return ""
    districts = office.get("districts")
    if districts and not office.get("uneven") and total % districts == 0:
        each = total // districts
        how = (
            f", {NUMBER_WORDS.get(each, str(each))} from each of {districts} districts"
        )
    elif districts:
        # Maryland's 141 delegates come from 47 districts, some split into
        # subdistricts on the map, so a count of map districts would mislead.
        how = ", from districts that elect different numbers of members"
    else:
        how = ""
    shares = ", ".join(
        f"{name} is {count}" for name, count in ((n, f(total)) for n, f in SHARES)
    )
    return f"Members: {total}{how}\nOf all {total} members: {shares}\n"


def user_message(office: dict) -> str:
    """Return what Claude is given: state, title, how it is filled, its size, sources."""
    where = "by district" if office["district_chamber"] else "statewide"
    term = f", for {office['term_years']}-year terms" if office["term_years"] else ""
    return (
        f"State: {office['state_name']}\n"
        f"Office: {office['title']}\n"
        f"Elected {where}{term}\n"
        f"{members_lines(office)}\n"
        f"{office['source_text']}"
    )


def request_params(office: dict, model: str) -> dict:
    """Return the request for one office. A single call and a batch send the same one."""
    return {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": user_message(office)}],
        "output_config": {"effort": EFFORT, "format": OUTPUT_FORMAT},
    }


def build_requests(client, offices: list[dict], model: str):
    """Return the request for each office and how many input tokens each holds."""
    if model not in PRICES:
        raise ValueError(f"No price is known for {model}.")
    requests = [request_params(office, model) for office in offices]
    return requests, measure(client, requests, model)


def estimate(client, offices: list[dict], model: str) -> None:
    """Print the most the offices could cost each way. Counting is free; nothing is sent."""
    _, tokens = build_requests(client, offices, model)
    print(f"One at a time: at most ${worst_case_cost(tokens, model, batch=False):.2f}")
    print(f"Batch API:     at most ${worst_case_cost(tokens, model, batch=True):.2f}")


def read_answer(message) -> dict | None:
    """Return the two texts from an answer, or None if it stopped short or was declined.

    Each part's sentences are joined with spaces into one text.
    """
    if message.stop_reason != "end_turn":
        return None
    text = next((block.text for block in message.content if block.type == "text"), "")
    answer = json.loads(text)
    return {
        part: " ".join(
            sentence.strip() for sentence in answer[part] if sentence.strip()
        )
        for part, _ in PARTS
    }


def split_sentences(text: str) -> list[str]:
    """Return a text's sentences, split where SENTENCE_END finds one ending."""
    sentences, start = [], 0
    for match in SENTENCE_END.finditer(text):
        word = match.group(1).lstrip("\"'(").lower()
        if word in ABBREVIATIONS or "." in word or (len(word) == 1 and word.isalpha()):
            continue
        sentences.append(text[start : match.end()].strip())
        start = match.end()
    rest = text[start:].strip()
    return [*sentences, rest] if rest else sentences


def answer_problems(answer: dict, revising: dict | None = None) -> list[str]:
    """Return how an answer breaks the length rules, or [] when it keeps them.

    Each part has at most MAX_SENTENCES sentences and MAX_WORDS words, and no
    semicolon. A revision keeps the sentences its note doesn't touch, word
    for word, so it may be as long as the approved text it revises (given as
    revising), never longer.
    """
    problems = []
    for part, label in PARTS:
        text, most_sentences, most_words = answer[part], MAX_SENTENCES, MAX_WORDS
        semicolon_allowed = False
        if revising is not None:
            old = revising[part]
            most_sentences = max(most_sentences, len(split_sentences(old)))
            most_words = max(most_words, len(old.split()))
            semicolon_allowed = ";" in old
        sentences, words = len(split_sentences(text)), len(text.split())
        if sentences > most_sentences:
            problems.append(f"{label} has {sentences} sentences, over {most_sentences}")
        if words > most_words:
            problems.append(f"{label} has {words} words, over {most_words}")
        if ";" in text and not semicolon_allowed:
            problems.append(f"{label} has a semicolon")
    return problems


def why_not_stored(message, revising: dict | None = None) -> str | None:
    """Return why an answer can't be stored, or None when it can."""
    answer = read_answer(message)
    if answer is None:
        return f"the answer ended with {message.stop_reason}"
    return ", ".join(answer_problems(answer, revising)) or None


def store(
    conn,
    office: dict,
    prompt_version: str,
    message,
    cost: Decimal,
    revised_from: int | None = None,
    revising: dict | None = None,
) -> bool:
    """Store one answer as a draft, and return whether a new row was written.

    revised_from is the row a rewrite answers, and revising the approved
    text a revision changes. Nothing is stored for an answer that was cut
    short or declined, one over the length rules, or one already stored. A
    new original supersedes the office's other unreviewed drafts.
    """
    answer = read_answer(message)
    if answer is None or answer_problems(answer, revising):
        return False
    row = conn.execute(
        INSERT_SQL,
        answer
        | {
            "office_id": office["office_id"],
            "sources_hash": office["sources_hash"],
            "source_urls": office["used_urls"],
            "model": message.model,
            "prompt_version": prompt_version,
            "input_tokens": message.usage.input_tokens,
            "output_tokens": message.usage.output_tokens,
            "cost_usd": cost,
            "revised_from": revised_from,
        },
    ).fetchone()
    if row is None:
        return False
    if revised_from is None:
        conn.execute(SUPERSEDE_SQL, {"office_id": office["office_id"], "id": row[0]})
    return True


def show(answer: dict) -> None:
    """Print the two texts of an answer or a draft."""
    print(f"\nWhat this office does:\n{answer['what_it_does']}")
    print(f"\nHow this reaches you:\n{answer['how_it_reaches_you']}\n", flush=True)


def sample(conn, client, offices: list[dict], model: str, budget: float) -> Decimal:
    """Write up the offices one request at a time, storing each answer as it arrives.

    Nothing is sent if they could cost more than budget. Each answer is
    committed on its own, so one already paid for is kept even if a later
    request fails. Returns what the requests cost.
    """
    requests, tokens = build_requests(client, offices, model)
    check_budget(tokens, model, batch=False, budget=budget)
    spent = Decimal(0)
    with record_run(conn, JOB, model) as run:
        for office, request in zip(offices, requests, strict=True):
            message = client.messages.create(**request)
            cost = actual_cost(message.usage, model, batch=False)
            spent += cost
            run.rows_loaded += store(conn, office, PROMPT_VERSION, message, cost)
            run.commit(conn)
            print(f"{office['postal']}/{office['slug']}: ${cost:.4f}", flush=True)
            reason = why_not_stored(message)
            if reason is not None:
                print(f"  Not stored: {reason}.")
            answer = read_answer(message)
            if answer is not None:
                show(answer)
    print(f"Spent ${spent:.4f}.")
    return spent


def custom_id(office: dict) -> str:
    """Return the ID a batch request is sent with, which comes back with its answer."""
    return f"o{office['office_id']}-h{office['sources_hash'][:16]}-p{PROMPT_VERSION}"


def submit(client, offices: list[dict], model: str, budget: float) -> str:
    """Send the offices as one batch at half price, and return the batch's ID."""
    requests, tokens = build_requests(client, offices, model)
    check_budget(tokens, model, batch=True, budget=budget)
    batch = client.messages.batches.create(
        requests=[
            {"custom_id": custom_id(office), "params": request}
            for office, request in zip(offices, requests, strict=True)
        ]
    )
    return batch.id


def collect(conn, client, batch_id: str) -> Decimal | None:
    """Store a finished batch's answers as drafts and return what the batch cost.

    Returns None, storing nothing, while the batch is still running. An
    answer is stored only if its office's words are still the ones it was
    written from; running collect again stores nothing twice.
    """
    batch = client.messages.batches.retrieve(batch_id)
    if batch.processing_status != "ended":
        print(f"Batch {batch_id} is {batch.processing_status}. Try again later.")
        return None

    spent = Decimal(0)
    with record_run(conn, JOB, f"batch {batch_id}") as run:
        for result in client.messages.batches.results(batch_id):
            match = CUSTOM_ID.fullmatch(result.custom_id)
            if match is None:
                print(f"  {result.custom_id}: not an ID this command sends, skipped")
                continue
            if result.result.type != "succeeded":
                print(f"  {result.custom_id}: {result.result.type}, nothing stored")
                continue

            office_id, hash_start, prompt_version = match.groups()
            message = result.result.message
            cost = actual_cost(message.usage, message.model, batch=True)
            spent += cost
            found = find_offices(conn, office_id=int(office_id))
            office = with_sources(conn, found[0]) if found else None
            if office is None or not office["sources_hash"].startswith(hash_start):
                print(
                    f"  {result.custom_id}: its words changed since it was sent, "
                    "not stored"
                )
                continue
            run.rows_loaded += store(conn, office, prompt_version, message, cost)
            reason = why_not_stored(message)
            if reason is not None:
                print(f"  {result.custom_id}: not stored, {reason}")
    print(f"The batch cost ${spent:.4f}. {run.rows_loaded} new drafts stored.")
    return spent


def rewrites_due(conn, limit: int | None = None) -> list[dict]:
    """Return the rewrites due, oldest decision first, each with its office's text.

    Revisions of approved text with a note, then other tries at a rejected
    revision, then redrafts of rejected drafts. An office with no readable
    page now is left out.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        rows = [
            *cur.execute(REVISIONS_DUE_SQL).fetchall(),
            *cur.execute(RETRIES_DUE_SQL).fetchall(),
            *cur.execute(REDRAFTS_DUE_SQL).fetchall(),
        ]
    due = []
    for row in rows:
        found = find_offices(conn, office_id=row["office_id"])
        office = with_sources(conn, found[0]) if found else None
        if office is not None:
            due.append(office | row)
    return due[:limit]


# The instructions each kind of rewrite is written under, and their version.
REWRITE_PROMPTS = {
    "revision": (REVISION_SYSTEM_PROMPT, REVISION_PROMPT_VERSION),
    "retry": (RETRY_SYSTEM_PROMPT, RETRY_PROMPT_VERSION),
    "redraft": (REDRAFT_SYSTEM_PROMPT, REDRAFT_PROMPT_VERSION),
}


def texts(what: str, how: str) -> str:
    """Return the two texts as the JSON Claude answers in, sentence by sentence, for quoting back to it."""
    return json.dumps(
        {
            "what_it_does": split_sentences(what),
            "how_it_reaches_you": split_sentences(how),
        },
        indent=2,
    )


def rewrite_params(row: dict, model: str) -> dict:
    """Return the request for one rewrite, given what it answers.

    A revision gets the approved text and its note; another try gets those
    plus the rejected revision and the note on it; a redraft gets the
    rejected text and its note, if any.
    """
    content = user_message(row)
    if row["kind"] != "redraft":
        approved = texts(row["what_it_does"], row["how_it_reaches_you"])
        content += (
            f"\n\n<approved_text>\n{approved}\n</approved_text>\n"
            f"\n<editor_note>\n{row['review_note']}\n</editor_note>"
        )
    if row["kind"] != "revision":
        rejected = texts(row["rejected_what"], row["rejected_how"])
        content += f"\n\n<rejected_text>\n{rejected}\n</rejected_text>"
        if row["rejection_note"]:
            content += (
                f"\n\n<rejection_note>\n{row['rejection_note']}\n</rejection_note>"
            )
    system, _ = REWRITE_PROMPTS[row["kind"]]
    return request_params(row, model) | {
        "system": system,
        "messages": [{"role": "user", "content": content}],
    }


def revise(conn, client, rows: list[dict], model: str, budget: float) -> Decimal:
    """Write each rewrite that is due, one at a time, storing each as a draft that points back.

    Nothing is sent if they could cost more than budget. Returns what the
    requests cost.
    """
    if model not in PRICES:
        raise ValueError(f"No price is known for {model}.")
    requests = [rewrite_params(row, model) for row in rows]
    tokens = measure(client, requests, model)
    check_budget(tokens, model, batch=False, budget=budget)
    spent = Decimal(0)
    with record_run(conn, JOB, f"{model} rewrites") as run:
        for row, request in zip(rows, requests, strict=True):
            message = client.messages.create(**request)
            cost = actual_cost(message.usage, model, batch=False)
            spent += cost
            _, prompt_version = REWRITE_PROMPTS[row["kind"]]
            # A revision, or another try at one, changes the approved text.
            revising = None if row["kind"] == "redraft" else row
            run.rows_loaded += store(
                conn, row, prompt_version, message, cost, row["revised_from"], revising
            )
            run.commit(conn)
            print(f"{row['postal']}/{row['slug']}, {row['kind']}: ${cost:.4f}")
            reason = why_not_stored(message, revising)
            if reason is not None:
                print(f"  Not stored: {reason}.")
            answer = read_answer(message)
            if answer is not None and revising is None:
                show(answer)
            elif answer is not None:
                show_changes(row["what_it_does"], row["how_it_reaches_you"], answer)
    print(f"Spent ${spent:.4f}.")
    return spent


def show_changes(old_what: str, old_how: str, new: dict) -> None:
    """Print new texts with what changed from the old ones marked."""
    print("\nChanges marked [-removed-] {+added+}:")
    print(f"\nWhat this office does:\n{marked_changes(old_what, new['what_it_does'])}")
    print(
        "\nHow this reaches you:\n"
        f"{marked_changes(old_how, new['how_it_reaches_you'])}\n",
        flush=True,
    )


def rewrite_kind(draft: dict) -> str | None:
    """Return what a draft rewrites: a revision, another try at one, a redraft, or None."""
    if draft["revised_from"] is None:
        return None
    if draft["parent_status"] == "approved":
        return "revision"
    return "retry" if draft["live_what"] is not None else "redraft"


def show_rewrite(draft: dict, kind: str) -> None:
    """Print a rewrite under the decision and note it answers."""
    decided = local_time(draft["parent_reviewed_at"])
    if kind == "revision":
        print(f'Revision. Approved {decided}, with note: "{draft["parent_note"]}"')
        show_changes(draft["parent_what"], draft["parent_how"], draft)
    elif kind == "retry":
        print(
            f'Another try at a revision. The note on the approved text: "{draft["live_note"]}"'
        )
        print(
            f'The last try was rejected {decided}, with note: "{draft["parent_note"]}"'
        )
        show_changes(draft["live_what"], draft["live_how"], draft)
    else:
        note = draft["parent_note"]
        why = f'with note: "{note}"' if note else "with no note"
        print(f"Redraft. The last draft was rejected {decided}, {why}")
        show(draft)


CHOICES = "[a]pprove, [r]eject, [v]iew sources, [s]kip, [q]uit"


def review(conn, ask=input) -> int:
    """Show each draft with the pages it came from and record the decision.

    a approves, r rejects, v prints the source text the draft was written
    from, s skips to the next, q stops. Each decision is committed as it is
    made, so stopping partway loses nothing. Returns how many were decided.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        drafts = cur.execute(DRAFTS_SQL).fetchall()

    decided = 0
    for number, draft in enumerate(drafts, start=1):
        print(f"\n[{number} of {len(drafts)}] {draft['state_name']}: {draft['title']}")
        print(f"Written by {draft['model']} for ${draft['cost_usd']:.4f} from:")
        for url in draft["source_urls"]:
            print(f"  {url}")
        kind = rewrite_kind(draft)
        if kind is None:
            show(draft)
        else:
            show_rewrite(draft, kind)
        if draft["review_note"]:
            print(f"Earlier note: {draft['review_note']}")

        choice = ask(f"{CHOICES}: ").strip().lower()
        while choice == "v":
            office = with_sources(
                conn, find_offices(conn, office_id=draft["office_id"])[0]
            )
            print(office["source_text"] if office else "No readable page now.")
            choice = ask(f"\n{CHOICES}: ").strip().lower()
        if choice == "q":
            break
        if choice not in ("a", "r"):
            continue

        if draft["review_note"]:
            note = ask("Note (Enter keeps the earlier one): ").strip() or None
        else:
            note = ask("Note (Enter for none): ").strip() or None
        status = "approved" if choice == "a" else "rejected"
        conn.execute(REVIEW_SQL, {"id": draft["id"], "status": status, "note": note})
        conn.commit()
        decided += 1

    print(f"\n{decided} decided, {len(drafts) - decided} still drafts.")
    return decided


def office_argument(value: str) -> str:
    """Accept an office named as postal code and slug, such as IL/comptroller."""
    if not OFFICE_ARGUMENT.fullmatch(value):
        raise argparse.ArgumentTypeError(f"{value!r} is not like IL/comptroller")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    for name in ("estimate", "sample", "submit"):
        command = commands.add_parser(name)
        command.add_argument("--model", choices=sorted(PRICES), default=DEFAULT_MODEL)
        command.add_argument("--limit", type=int, help="stop after this many offices")
        command.add_argument(
            "--office",
            action="append",
            type=office_argument,
            help="only this office, such as IL/comptroller; give it more than once for more",
        )
        command.add_argument(
            "--state",
            action="append",
            help="only this state's offices, such as IL; give it more than once for more",
        )
        command.add_argument(
            "--budget",
            type=float,
            default=DEFAULT_BUDGET,
            help=f"refuse if the most it could cost is over this, in dollars "
            f"(default {DEFAULT_BUDGET})",
        )
    collect_command = commands.add_parser("collect")
    collect_command.add_argument("batch_id")
    commands.add_parser("review")
    revise_command = commands.add_parser("revise")
    revise_command.add_argument(
        "--model", choices=sorted(PRICES), default=DEFAULT_MODEL
    )
    revise_command.add_argument("--limit", type=int, help="stop after this many")
    revise_command.add_argument(
        "--budget",
        type=float,
        default=DEFAULT_BUDGET,
        help=f"refuse if the most it could cost is over this, in dollars "
        f"(default {DEFAULT_BUDGET})",
    )
    args = parser.parse_args()

    with connect() as conn:
        if args.command == "review":
            review(conn)
            return

        client = anthropic.Anthropic()
        if args.command == "collect":
            collect(conn, client, args.batch_id)
            return
        if args.command == "revise":
            rows = rewrites_due(conn, args.limit)
            if not rows:
                print(
                    "No approved description with a note, and no rejected one, is waiting."
                )
                return
            print(
                f"Prompt versions: revision {REVISION_PROMPT_VERSION}, "
                f"another try {RETRY_PROMPT_VERSION}, redraft {REDRAFT_PROMPT_VERSION}; "
                f"model {args.model}."
            )
            try:
                revise(conn, client, rows, args.model, args.budget)
            except OverBudget as exc:
                raise SystemExit(str(exc)) from None
            return

        offices = offices_to_write(
            conn, args.model, args.limit, args.office, args.state
        )
        print(f"Prompt version {PROMPT_VERSION}, model {args.model}.")
        try:
            if args.command == "estimate":
                estimate(client, offices, args.model)
            elif args.command == "sample":
                sample(conn, client, offices, args.model, args.budget)
            else:
                batch_id = submit(client, offices, args.model, args.budget)
                print(f"Submitted batch {batch_id}. Collect it with:")
                print(f"  python -m ingest.office_copy collect {batch_id}")
        except OverBudget as exc:
            raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
