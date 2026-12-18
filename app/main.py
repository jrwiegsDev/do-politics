"""The DoPolitics API."""

import os
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel

from app.address import Address
from app.assets import STATIC_DIR, FingerprintedStaticFiles
from app.bills import BillType, find_bill
from app.deps import Borrow, Conn, get_borrow, get_conn, lifespan, lookup_wait  # noqa: F401

# get_conn is imported so that `from app.main import get_conn` keeps working.
from app.errors import server_error
from app.geocoder import GeocoderUnavailable, geocode
from app.logs import add_request_ids
from app.lookup import lookup
from app.members import find_member
from app.pages import router as pages_router
from app.photos import etag_for, etag_matches, find_photo, find_state_photo
from app.security import add_security_headers
from app.usage import count_lookup
from app.votes import ALL_CATEGORIES, FINAL_CATEGORIES, find_recent_votes

# FastAPI's interactive API docs (/docs and /redoc) load their scripts and
# styles from a CDN, and the privacy policy says the site loads nothing from
# other sites, so they are served only off Render: on a laptop and in CI.
# Render sets RENDER=true on its servers. /openapi.json, the API's
# description, stays everywhere: it is plain JSON from this site.
ON_RENDER = os.environ.get("RENDER") == "true"

app = FastAPI(
    title="DoPolitics",
    lifespan=lifespan,
    docs_url=None if ON_RENDER else "/docs",
    redoc_url=None if ON_RENDER else "/redoc",
)
app.add_exception_handler(Exception, server_error)
add_security_headers(app)
# Added last, so it runs first: every request gets an ID and a log line,
# whatever happens inside.
add_request_ids(app)

# The stylesheet and the HTMX script are served from our own folder, so a
# visitor's browser never has to ask another site for anything. Pages link
# them with a fingerprint (app/assets.py), so browsers can keep them a year.
app.mount("/static", FingerprintedStaticFiles(directory=STATIC_DIR), name="static")
app.include_router(pages_router)


class SummaryOut(BaseModel):
    """One official summary of a bill, as the API sends it."""

    version_code: str
    action_on: date
    action_desc: str
    summary_text: str


class ActionOut(BaseModel):
    """One major step a bill has taken, as the API sends it."""

    acted_on: date
    action_text: str


class BillOut(BaseModel):
    """A bill, its official summaries and its major steps, as the API sends them.

    Only the fields named here, in SummaryOut and in ActionOut are ever
    sent, whatever the query returned. That is what keeps a summary's
    original HTML off the wire.
    """

    congress: int
    bill_type: str
    bill_number: int
    title: str
    policy_area: str | None
    sponsor_bioguide_id: str
    sponsor_name: str
    introduced_on: date
    latest_action_on: date | None
    latest_action: str | None
    source_url: str
    summaries: list[SummaryOut]
    actions: list[ActionOut]


# HEAD as well as GET: Render and uptime monitors check with either. The HEAD
# route is left out of the API docs, which list each operation once.
@app.head("/health", include_in_schema=False)
@app.get("/health")
def health(conn: Conn) -> dict:
    """Report that the API is up and can reach the database."""
    conn.execute("SELECT 1")
    return {"status": "ok"}


@app.post("/lookup")
def lookup_address(address: Address, borrow: Borrow, request: Request) -> dict:
    """Return the district and the members of Congress for a street address.

    The address is the request body. It is used once and never stored. Each
    visitor gets a few lookups a minute; past that, the answer is 429 with
    Retry-After, and the Census is not asked.
    """
    # A database connection is borrowed only for each count and for the
    # lookup itself, never while the Census is being asked (see get_borrow).
    # Each HTTPException is raised after its with block has committed the
    # count; raised inside the block, it would roll the count back.
    wait = lookup_wait(request)
    if wait is not None:
        with borrow() as conn:
            count_lookup(conn, "rate_limited")
        raise HTTPException(
            status_code=429,
            detail=f"Too many lookups. Try again in {wait} seconds.",
            headers={"Retry-After": str(wait)},
        )

    try:
        point = geocode(address)
    except GeocoderUnavailable:
        with borrow() as conn:
            count_lookup(conn, "unavailable")
        raise HTTPException(
            status_code=503,
            detail="The address service is unavailable. Try again shortly.",
        )

    if point is None:
        with borrow() as conn:
            count_lookup(conn, "not_found")
        raise HTTPException(status_code=404, detail="That address could not be found.")

    longitude, latitude = point
    with borrow() as conn:
        result = lookup(conn, longitude, latitude)
        if result is None:
            count_lookup(conn, "no_district")
        else:
            count_lookup(conn, "found", result["district"]["state_fips"])

    if result is None:
        raise HTTPException(
            status_code=404, detail="That address is not in a congressional district."
        )
    return result


@app.get("/members/{bioguide_id}/votes")
def member_votes(
    conn: Conn,
    bioguide_id: Annotated[str, Path(pattern=r"^[A-Z]\d{6}$")],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    show: Literal["final", "all"] = "final",
) -> dict:
    """Return a member's most recent votes, newest first.

    A Bioguide ID is a public identifier, so it can be part of the address.
    By default only final votes on legislation and nominations are returned;
    show=all adds procedural votes.
    """
    member = find_member(conn, bioguide_id)
    if member is None:
        raise HTTPException(
            status_code=404, detail="No member of Congress has that ID."
        )

    categories = ALL_CATEGORIES if show == "all" else FINAL_CATEGORIES
    votes = find_recent_votes(conn, bioguide_id, limit, categories)
    # summary_only says why a word search found a bill. The API takes no
    # words, so it would always be false here, and it is left off.
    for vote in votes:
        if vote["bill"]:
            del vote["bill"]["summary_only"]
    return {"member": member, "votes": votes}


# How long a browser may reuse a photo before asking again: a day. Asking
# again costs little, because an unchanged photo is answered with 304.
PHOTO_MAX_AGE = 86400


@app.get("/photos/{bioguide_id}.jpg", response_class=Response)
def photo(
    conn: Conn,
    bioguide_id: Annotated[str, Path(pattern=r"^[A-Z]\d{6}$")],
    if_none_match: Annotated[str | None, Header()] = None,
) -> Response:
    """Return a member's photo, or 304 Not Modified when the browser already has it.

    The ETag is the photo's SHA-256, so it changes exactly when the image does.
    """
    found = find_photo(conn, bioguide_id)
    if found is None:
        raise HTTPException(
            status_code=404, detail="No photo is stored for that member."
        )

    image, sha256 = found
    headers = {
        "ETag": etag_for(sha256),
        "Cache-Control": f"public, max-age={PHOTO_MAX_AGE}",
    }
    if etag_matches(if_none_match, sha256):
        return Response(status_code=304, headers=headers)
    return Response(image, media_type="image/jpeg", headers=headers)


@app.get("/photos/state/{person_id}", response_class=Response)
def state_photo(
    conn: Conn,
    person_id: UUID,
    if_none_match: Annotated[str | None, Header()] = None,
) -> Response:
    """Return a state official's photo, or 304 Not Modified when the browser already has it.

    A Commons photo can be a JPEG or a PNG, so the address has no extension
    and the stored type is sent. Its license and credit are on the office tile.
    """
    found = find_state_photo(conn, person_id)
    if found is None:
        raise HTTPException(
            status_code=404, detail="No photo is stored for that official."
        )

    image, sha256, content_type = found
    headers = {
        "ETag": etag_for(sha256),
        "Cache-Control": f"public, max-age={PHOTO_MAX_AGE}",
    }
    if etag_matches(if_none_match, sha256):
        return Response(status_code=304, headers=headers)
    return Response(image, media_type=content_type, headers=headers)


@app.get("/bills/{congress}/{bill_type}/{bill_number}", response_model=BillOut)
def bill(
    conn: Conn,
    congress: Annotated[int, Path(ge=1)],
    bill_type: BillType,
    bill_number: Annotated[int, Path(ge=1)],
) -> dict:
    """Return a bill, its official summaries and its major steps.

    Each summary describes the bill at the stage it names, such as
    'Passed Senate', newest stage first. A bill with no official summary has
    an empty list. The major steps run oldest first, as the Library of
    Congress records them, and include passage by voice vote.
    """
    found = find_bill(conn, congress, bill_type, bill_number)
    if found is None:
        raise HTTPException(
            status_code=404, detail="No bill with that number is stored."
        )

    return found
