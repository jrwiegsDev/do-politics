"""Tests for state officials' photos: from official state sites, then from Wikimedia Commons.

Wikidata and Commons are replaced by made-up answers, so nothing is
downloaded. The match rules come first, since a wrong face on the wrong
person is the one mistake the loader must never make.
"""

import hashlib
import io
import urllib.parse
from collections import Counter
from types import SimpleNamespace
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient
from helpers import add_state_office, add_state_official, last_run
from PIL import Image

from app.deps import get_conn
from app.main import app
from ingest import state_photos as sp
from ingest.fetch import IncompleteBody
from ingest.state_photos import Candidate

JPEG = b"\xff\xd8\xff" + b"made-up photo"
PNG = b"\x89PNG\r\n\x1a\n" + b"made-up photo"


def holder(name, codes=("096",), state="17", chamber="lower", person="p1"):
    return {
        "person_id": person,
        "name": name,
        "state_fips": state,
        "chamber": chamber,
        "district_codes": list(codes),
    }


def candidate(name, item="Q1", image="Jane Smith.jpg", district=None):
    return Candidate(item=item, name=sp.name_key(name), image=image, district=district)


def match_one(holders, candidates, place=("17", "lower")):
    """Return the matches and the reasons the others got none."""
    return sp.match(holders, {place: candidates})


# Names


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("Jane Smith", ("jane", "smith", "")),
        ("Jane Q. Smith", ("jane", "smith", "")),
        ('James W. "Bill" Flanigan', ("james", "flanigan", "")),
        ("P. Scott Neville, Jr.", ("scott", "neville", "jr")),
        ("José Peña", ("jose", "pena", "")),
        ("Mary O'Brien-Lee", ("mary", "o'brien-lee", "")),
        ("Robert Smith III", ("robert", "smith", "iii")),
    ],
)
def test_names_written_different_ways_compare_the_same(name, key):
    assert sp.name_key(name) == key


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("096", 96),
        ("04A", 4),
        ("Illinois's 96th House district", 96),
        ("Suffolk", None),
        (None, None),
    ],
)
def test_a_district_compares_by_its_first_number(text, number):
    assert sp.leading_number(text) == number


@pytest.mark.parametrize(
    ("position", "chamber"),
    [
        ("member of the State Senate of Illinois", "upper"),
        ("Nebraska State Senator", "upper"),
        ("member of the Illinois House of Representatives", "lower"),
        ("member of the California State Assembly", "lower"),
        ("member of the Virginia House of Delegates", "lower"),
        ("Ohio state representative", "lower"),
        ("Speaker of the Texas House of Representatives", None),
        ("minority leader of the State Senate of South Dakota", None),
        ("state legislator of the United States", None),
    ],
)
def test_a_position_names_its_chamber(position, chamber):
    assert sp.chamber_of(position) == chamber


def test_wikidatas_answer_is_grouped_by_state_and_chamber():
    def row(label, position, state, image=None, district=None):
        found = {
            "person": {"value": "http://www.wikidata.org/entity/Q7"},
            "personLabel": {"value": label},
            "positionLabel": {"value": position},
            "stateLabel": {"value": state},
        }
        if image:
            found["image"] = {"value": image}
        if district:
            found["districtLabel"] = {"value": district}
        return found

    grouped = sp.candidates_from(
        [
            row(
                "Jane Smith",
                "member of the Illinois House of Representatives",
                "Illinois",
                "http://commons.wikimedia.org/wiki/Special:FilePath/Jane%20Smith.jpg",
                "Illinois's 96th House district",
            ),
            row("Speaker", "Speaker of the Texas House of Representatives", "Texas"),
            row("Pat Lee", "member of the Senate of Puerto Rico", "Puerto Rico"),
        ]
    )

    assert grouped == {
        ("17", "lower"): [Candidate("Q7", ("jane", "smith", ""), "Jane Smith.jpg", 96)]
    }


# Matching


def test_one_person_with_the_same_name_and_seat_is_a_match():
    matches, _ = match_one(
        [holder("Jane Smith")], [candidate("Jane Smith", district=96)]
    )

    assert matches == [
        sp.Match("p1", "Q1", "Jane Smith.jpg", "IL lower 096, Jane Smith")
    ]


def test_nobody_with_that_name_is_no_match():
    matches, reasons = match_one([holder("Jane Smith")], [candidate("Janet Smith")])

    assert matches == []
    assert reasons["no Wikidata person with that name and seat"] == 1


def test_two_wikidata_people_with_the_name_is_no_match():
    candidates = [
        candidate("Jane Smith", item="Q1"),
        candidate("Jane Smith", item="Q2"),
    ]

    matches, reasons = match_one([holder("Jane Smith")], candidates)

    assert matches == []
    assert reasons["more than one person with that name"] == 1


def test_two_legislators_with_the_name_is_no_match_for_either():
    holders = [
        holder("Jane Smith", person="p1"),
        holder("Jane Smith", ("012",), person="p2"),
    ]

    matches, reasons = match_one(holders, [candidate("Jane Smith")])

    assert matches == []
    assert reasons["more than one person with that name"] == 2


def test_a_different_suffix_is_no_match():
    # A father and son can share a name and a chamber.
    matches, _ = match_one([holder("Robert Smith Jr.")], [candidate("Robert Smith")])

    assert matches == []


def test_a_district_wikidata_names_must_be_the_legislators():
    matches, reasons = match_one(
        [holder("Jane Smith")], [candidate("Jane Smith", district=12)]
    )

    assert matches == []
    assert reasons["Wikidata names another district"] == 1


def test_place_named_districts_are_not_compared():
    # Massachusetts: "2nd Bristol" in Wikidata, a map code here.
    ma = ("25", "lower")
    matches, _ = sp.match(
        [holder("Jane Smith", ("112",), state="25")],
        {ma: [candidate("Jane Smith", district=2)]},
    )

    assert [m.person_id for m in matches] == ["p1"]


def test_no_photo_on_wikidata_is_no_match():
    matches, reasons = match_one(
        [holder("Jane Smith")], [candidate("Jane Smith", image=None)]
    )

    assert matches == []
    assert reasons["no photo on Wikidata"] == 1


def test_two_photos_on_wikidata_is_no_match():
    candidates = [
        candidate("Jane Smith", image="Jane Smith.jpg"),
        candidate("Jane Smith", image="Jane Smith 2024.jpg"),
    ]

    matches, reasons = match_one([holder("Jane Smith")], candidates)

    assert matches == []
    assert reasons["more than one photo on Wikidata"] == 1


def test_a_photo_not_named_for_them_is_no_match():
    # A crowd or event picture: the face shown may be someone else's.
    event = candidate("Jane Smith", image="Governor signs the budget (cropped).jpg")

    matches, reasons = match_one([holder("Jane Smith")], [event])

    assert matches == []
    assert reasons["photo's file name lacks their last name"] == 1


def test_another_chambers_namesake_is_no_match():
    matches, _ = sp.match(
        [holder("Jane Smith", chamber="lower")],
        {("17", "upper"): [candidate("Jane Smith")]},
    )

    assert matches == []


# Matching statewide officials, justices, commissioners and board members


@pytest.mark.parametrize(
    ("title", "position", "state", "same"),
    [
        ("Governor", "Governor of Montana", "Montana", True),
        ("Attorney General", "Illinois Attorney General", "Illinois", True),
        ("Comptroller", "New York State Comptroller", "New York", True),
        (
            "Justice of the Supreme Court",
            "Associate Justice of the Colorado Supreme Court",
            "Colorado",
            True,
        ),
        ("Commissioner of Insurance", "Kansas Insurance Commissioner", "Kansas", True),
        ("Lieutenant Governor", "Governor of Ohio", "Ohio", False),
        ("Governor", "Lieutenant Governor of Ohio", "Ohio", False),
        (
            "Justice of the Supreme Court",
            "member of the Wisconsin State Assembly",
            "Wisconsin",
            False,
        ),
        ("Governor", "Governor of West Virginia", "Virginia", False),
    ],
)
def test_a_position_is_the_office_only_when_its_words_are_the_title(
    title, position, state, same
):
    assert sp.same_office(title, position, state) is same


def official_holder(name, title="Governor", state="17", person="p1"):
    return {"person_id": person, "name": name, "state_fips": state, "title": title}


def office_candidate(
    name, position="Governor of Illinois", item="Q1", image="Jane Smith.jpg"
):
    return Candidate(
        item=item, name=sp.name_key(name), image=image, district=None, position=position
    )


def test_wikidatas_office_holders_are_read_with_their_positions():
    rows = [
        {
            "person": {"value": "http://www.wikidata.org/entity/Q9"},
            "personLabel": {"value": "Jane Smith"},
            "positionLabel": {"value": "Governor of Illinois"},
            "image": {
                "value": "http://commons.wikimedia.org/wiki/Special:FilePath/Jane%20Smith.jpg"
            },
        },
        {
            "person": {"value": "http://www.wikidata.org/entity/Q10"},
            "personLabel": {"value": "Pat Lee"},
            "positionLabel": {"value": "Illinois Comptroller"},
        },
    ]

    assert sp.office_candidates_from(rows) == [
        Candidate(
            "Q9", ("jane", "smith", ""), "Jane Smith.jpg", None, "Governor of Illinois"
        ),
        Candidate("Q10", ("pat", "lee", ""), None, None, "Illinois Comptroller"),
    ]


def test_a_governor_shown_in_that_office_is_a_match():
    matches, _ = sp.match_officials(
        [official_holder("Jane Smith")], {"17": [office_candidate("Jane Smith")]}
    )

    assert matches == [
        sp.Match("p1", "Q1", "Jane Smith.jpg", "IL Governor, Jane Smith")
    ]


def test_someone_found_only_through_an_old_seat_is_no_match():
    old_seat = office_candidate(
        "Jane Smith", position="member of the Illinois House of Representatives"
    )

    matches, reasons = sp.match_officials(
        [official_holder("Jane Smith")], {"17": [old_seat]}
    )

    assert matches == []
    assert reasons == Counter({"Wikidata doesn't show them in this office": 1})


def test_an_official_with_a_namesake_in_another_state_office_is_no_match():
    matches, reasons = sp.match_officials(
        [official_holder("Jane Smith")],
        {
            "17": [
                office_candidate("Jane Smith"),
                office_candidate("Jane Smith", "Illinois Comptroller", item="Q2"),
            ]
        },
    )

    assert matches == []
    assert reasons == Counter({"more than one person with that name": 1})


def test_two_officials_with_the_name_is_no_match_for_either():
    matches, _ = sp.match_officials(
        [
            official_holder("Jane Smith"),
            official_holder("Jane Smith", "Comptroller", person="p2"),
        ],
        {"17": [office_candidate("Jane Smith")]},
    )

    assert matches == []


def test_an_official_needs_one_photo_named_for_them():
    group = office_candidate("Jane Smith", image="Inauguration crowd.jpg")

    matches, reasons = sp.match_officials(
        [official_holder("Jane Smith")], {"17": [group]}
    )

    assert matches == []
    assert reasons == Counter({"photo's file name lacks their last name": 1})


def test_someone_in_two_offices_is_matched_through_either_and_counted_once():
    holders = [
        official_holder("Jane Smith", "Secretary of State"),
        official_holder("Jane Smith", "Governor"),
    ]

    matches, reasons = sp.match_officials(
        holders, {"17": [office_candidate("Jane Smith")]}
    )

    assert [m.matched_on for m in matches] == ["IL Governor, Jane Smith"]
    assert reasons == Counter()


# Licenses


def info(
    license_name="CC BY-SA 4.0",
    artist="<a href='x'>Jane Photographer</a>",
    required="true",
    categories="Members of the Illinois House of Representatives|CC-BY-SA-4.0",
):
    meta = {
        "LicenseShortName": {"value": license_name},
        "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0"},
        "Artist": {"value": artist},
        "AttributionRequired": {"value": required},
        "Categories": {"value": categories},
    }
    return {
        "descriptionurl": "https://commons.wikimedia.org/wiki/File:Jane_Smith.jpg",
        "thumburl": "https://upload.wikimedia.org/jane-450px.jpg",
        "extmetadata": meta,
    }


def test_a_free_license_keeps_its_page_license_and_plain_credit():
    assert sp.license_facts(info()) == {
        "source_url": "https://commons.wikimedia.org/wiki/File:Jane_Smith.jpg",
        "image_url": "https://upload.wikimedia.org/jane-450px.jpg",
        "license": "CC BY-SA 4.0",
        "license_url": "https://creativecommons.org/licenses/by-sa/4.0",
        "credit": "Jane Photographer",
    }


@pytest.mark.parametrize("name", ["CC BY 2.0", "CC BY-SA 3.0 us", "CC0"])
def test_these_licenses_are_free(name):
    assert sp.license_facts(info(license_name=name)) is not None


@pytest.mark.parametrize("name", ["Fair use", "CC BY-NC 4.0", "GFDL", ""])
def test_any_other_license_is_left_out(name):
    assert sp.license_facts(info(license_name=name)) is None
    assert sp.refusal(info(license_name=name)) == "license not free to reuse"


def test_a_license_asking_for_credit_with_nobody_to_credit_is_left_out():
    assert sp.license_facts(info(artist="")) is None
    assert sp.refusal(info(artist="")) == "license asks for credit, page names nobody"


def public_domain(categories):
    return info(
        license_name="Public domain",
        artist="",
        required="false",
        categories=categories,
    )


@pytest.mark.parametrize(
    "categories",
    [
        "PD-author|Diane Wheatley",
        "PD-self",
        "Jane Smith|PD-author-FlickrPDM|CC-PD-Mark",
        "PD US Military|Extracted images",
        "PD US National Guard",
        "PD NASA",
    ],
)
def test_public_domain_released_by_the_photographer_or_a_named_agency_is_kept(
    categories,
):
    facts = sp.license_facts(public_domain(categories))

    assert facts is not None
    assert facts["license"] == "Public domain"
    assert facts["credit"] is None


@pytest.mark.parametrize(
    "categories",
    [
        "PD California|Members of the California State Assembly",
        "PD-MAGov",
        "PD Florida",
        "PD US Government",
        "PD US Congress|PD-USGov missing SDC copyright status",
        "PD US Government|PD-MAGov",
        "PD US",
        "PD other reasons",
        "CC-PD-Mark",
        "North Carolina State Senators",
        "",
    ],
)
def test_public_domain_without_a_provable_reason_is_left_out(categories):
    assert sp.license_facts(public_domain(categories)) is None
    assert (
        sp.refusal(public_domain(categories))
        == "public domain without a provable reason"
    )


def test_a_reason_must_be_a_whole_category_name():
    assert (
        sp.license_facts(public_domain("PD-author-unknown|PD US Militaryish")) is None
    )


def test_categories_matter_only_for_public_domain():
    assert sp.license_facts(info(categories="")) is not None


# Loading


@pytest.fixture
def illinois_rep(committing_conn):
    """A state representative from District 96, serving today."""
    house = add_state_office(
        committing_conn,
        "state-house",
        "State Representative",
        "legislature",
        "lower",
    )
    person = add_state_official(
        committing_conn, house, "Jane Smith", district_codes=["096"]
    )
    committing_conn.commit()
    return person


@pytest.fixture
def wikimedia(monkeypatch):
    """Replace Wikidata, Commons and the download; return the downloads asked for."""
    downloads = []
    answer = {"image": JPEG}
    monkeypatch.setattr(
        sp,
        "query_wikidata",
        lambda: [
            {
                "person": {"value": "http://www.wikidata.org/entity/Q42"},
                "personLabel": {"value": "Jane Smith"},
                "positionLabel": {
                    "value": "member of the Illinois House of Representatives"
                },
                "stateLabel": {"value": "Illinois"},
                "image": {
                    "value": "http://commons.wikimedia.org/wiki/Special:FilePath/Jane%20Smith.jpg"
                },
            }
        ],
    )
    monkeypatch.setattr(
        sp, "commons_files", lambda names: {name: info() for name in names}
    )

    def fake_download(url):
        downloads.append(url)
        if isinstance(answer["image"], Exception):
            raise answer["image"]
        return answer["image"], "image/jpeg"

    monkeypatch.setattr(sp, "download_image", fake_download)
    monkeypatch.setattr(sp, "PAUSE_SECONDS", 0)
    # Wikidata rows for offices other than seats, by state FIPS; none unless a test adds them.
    offices: dict = {}
    monkeypatch.setattr(sp, "query_wikidata_offices", lambda: offices)
    return {"downloads": downloads, "answer": answer, "offices": offices}


def stored(conn):
    return conn.execute(
        """
        SELECT person_id::text, content_type, sha256, source, source_url, license,
               license_url, credit, wikidata_id, matched_on
        FROM state_photos
        """
    ).fetchall()


def test_a_matched_photo_is_stored_with_its_proof(
    committing_conn, illinois_rep, wikimedia
):
    tally = sp.load(committing_conn)

    assert tally["stored"] == 1
    assert stored(committing_conn) == [
        (
            illinois_rep,
            "image/jpeg",
            hashlib.sha256(JPEG).hexdigest(),
            "commons",
            "https://commons.wikimedia.org/wiki/File:Jane_Smith.jpg",
            "CC BY-SA 4.0",
            "https://creativecommons.org/licenses/by-sa/4.0",
            "Jane Photographer",
            "Q42",
            "IL lower 096, Jane Smith",
        )
    ]
    run = last_run(committing_conn)
    assert (run["job"], run["status"], run["rows_loaded"]) == (
        "state_photos",
        "succeeded",
        1,
    )


def test_the_same_photo_again_is_not_downloaded_again(
    committing_conn, illinois_rep, wikimedia
):
    sp.load(committing_conn)

    tally = sp.load(committing_conn)

    assert tally["unchanged"] == 1
    assert len(wikimedia["downloads"]) == 1


def test_a_legislator_no_longer_matched_loses_the_photo(
    committing_conn, illinois_rep, wikimedia, monkeypatch
):
    sp.load(committing_conn)
    monkeypatch.setattr(sp, "query_wikidata", list)

    tally = sp.load(committing_conn)

    assert tally["removed"] == 1
    assert stored(committing_conn) == []


def test_a_failed_download_keeps_the_photo_they_had(
    committing_conn, illinois_rep, wikimedia, monkeypatch
):
    sp.load(committing_conn)
    newer = info()
    newer["thumburl"] = "https://upload.wikimedia.org/jane-2026-450px.jpg"
    monkeypatch.setattr(
        sp, "commons_files", lambda names: {name: newer for name in names}
    )
    wikimedia["answer"]["image"] = TimeoutError("timed out")

    tally = sp.load(committing_conn)

    assert tally["download failed"] == 1
    assert len(stored(committing_conn)) == 1


def test_a_photo_whose_license_no_longer_passes_is_removed(
    committing_conn, illinois_rep, wikimedia, monkeypatch
):
    sp.load(committing_conn)
    unproven = info(license_name="Public domain", categories="PD California")
    monkeypatch.setattr(
        sp, "commons_files", lambda names: {name: unproven for name in names}
    )

    tally = sp.load(committing_conn)

    assert tally["public domain without a provable reason"] == 1
    assert tally["removed"] == 1
    assert stored(committing_conn) == []


def test_a_file_commons_does_not_know_is_counted_and_not_stored(
    committing_conn, illinois_rep, wikimedia, monkeypatch
):
    monkeypatch.setattr(sp, "commons_files", lambda names: {})

    tally = sp.load(committing_conn)

    assert tally["file not found on Commons"] == 1
    assert stored(committing_conn) == []


def test_a_governor_shown_in_that_office_gets_a_commons_photo(
    committing_conn, illinois_rep, wikimedia
):
    governor_office = add_state_office(committing_conn, "governor", "Governor")
    governor = add_state_official(committing_conn, governor_office, "Pat Lee")
    committing_conn.commit()
    wikimedia["offices"]["17"] = [
        {
            "person": {"value": "http://www.wikidata.org/entity/Q77"},
            "personLabel": {"value": "Pat Lee"},
            "positionLabel": {"value": "Governor of Illinois"},
            "image": {
                "value": "http://commons.wikimedia.org/wiki/Special:FilePath/Pat%20Lee.jpg"
            },
        }
    ]

    tally = sp.load(committing_conn)

    assert tally["other officials"] == 1
    assert tally["other officials: matched"] == 1
    assert tally["stored"] == 2
    rows = {row[0]: row for row in stored(committing_conn)}
    assert (rows[governor][3], rows[governor][8], rows[governor][9]) == (
        "commons",
        "Q77",
        "IL Governor, Pat Lee",
    )
    assert illinois_rep in rows


def test_a_dry_run_stores_nothing(committing_conn, illinois_rep, wikimedia):
    tally = sp.load(committing_conn, dry_run=True)

    assert tally["matched"] == 1
    assert stored(committing_conn) == []
    assert wikimedia["downloads"] == []


# Showing it


# Photos from state sites


def picture(width, height, kind="JPEG", mode="RGB", color=(40, 90, 140)) -> bytes:
    """A real image of the given size, made in memory."""
    out = io.BytesIO()
    Image.new(mode, (width, height), color).save(out, kind)
    return out.getvalue()


def terms(office_id=1, hosts=("www.ncleg.gov",), **changes):
    return {
        "office_id": office_id,
        "hosts": list(hosts),
        "classification": "public-domain",
        "license": None,
        "license_url": None,
        "credit": None,
        "notice_email": None,
        "no_alterations": False,
        "covers_all_photos": False,
        "terms_url": "https://www.ncleg.gov/terms",
    } | changes


def official(person="p1", office_id=1, portrait=None, image=None, credit=None):
    return {
        "person_id": person,
        "name": "Jane Smith",
        "office_id": office_id,
        "state_fips": "37",
        "slug": "state-house",
        "portrait_url": portrait,
        "portrait_page": portrait and "https://www.ncleg.gov/Members/Biography/H/1",
        "portrait_credit": credit,
        "openstates_image": image,
    }


def test_an_official_portrait_on_a_covered_host_is_chosen():
    portrait = "https://www.ncleg.gov/Members/MemberImage/H/1/High"
    rows = [official(portrait=portrait)]

    [found] = sp.officials_from(rows, [terms(credit="NC General Assembly")])

    assert found.url == portrait
    assert found.page == "https://www.ncleg.gov/Members/Biography/H/1"
    assert found.credit == "NC General Assembly"  # the terms' credit, none of its own
    assert found.matched_on == "official portrait, www.ncleg.gov"


def test_a_portrait_on_a_host_the_terms_do_not_list_is_not_chosen():
    rows = [official(portrait="https://news.example.com/jane.jpg")]

    assert sp.officials_from(rows, [terms()]) == []


def test_an_open_states_image_counts_only_where_terms_cover_every_photo():
    image = "https://www.ncleg.gov/Members/MemberImage/H/1/Low"
    rows = [official(image=image)]

    assert sp.officials_from(rows, [terms(covers_all_photos=False)]) == []
    [found] = sp.officials_from(rows, [terms(covers_all_photos=True)])
    assert found.url == found.page == image
    assert found.matched_on == "Open States image, www.ncleg.gov"


@pytest.mark.parametrize(
    "image",
    [
        "http://www.ncleg.gov/jane.jpg",  # not https
        "https://ncleg.gov/jane.jpg",  # another host than the one listed
        "https://ballotpedia.s3.amazonaws.com/jane.jpg",
    ],
)
def test_an_open_states_image_must_be_https_on_a_listed_host(image):
    rows = [official(image=image)]

    assert sp.officials_from(rows, [terms(covers_all_photos=True)]) == []


def test_terms_cover_only_their_own_office():
    rows = [official(office_id=2, portrait="https://www.ncleg.gov/jane.jpg")]

    assert sp.officials_from(rows, [terms(office_id=1)]) == []


def test_a_person_gets_one_official_photo():
    portrait = "https://www.ncleg.gov/jane.jpg"
    rows = [official(portrait=portrait), official(office_id=2, portrait=portrait)]

    found = sp.officials_from(rows, [terms(), terms(office_id=2)])

    assert len(found) == 1


def test_a_photo_that_may_not_be_altered_is_stored_as_published():
    body = picture(900, 1100)

    assert sp.prepare(body, no_alterations=True) == (body, "image/jpeg")


def test_a_photo_that_may_not_be_altered_must_already_be_under_1_mb():
    body = b"\xff\xd8\xff" + b"x" * 1_000_001

    with pytest.raises(sp.Refused, match="may not be altered is over 1 MB"):
        sp.prepare(body, no_alterations=True)


def test_a_large_photo_is_scaled_to_the_thumbnail_width():
    image, content_type = sp.prepare(picture(1800, 2200, "PNG"), no_alterations=False)

    assert content_type == "image/jpeg"
    with Image.open(io.BytesIO(image)) as scaled:
        assert scaled.size == (450, 550)


def test_a_small_photo_is_stored_as_published():
    body = picture(300, 360, "PNG")

    assert sp.prepare(body, no_alterations=False) == (body, "image/png")


def test_a_scaled_transparent_photo_gets_a_white_background():
    body = picture(900, 900, "PNG", mode="RGBA", color=(0, 0, 0, 0))

    image, _ = sp.prepare(body, no_alterations=False)

    with Image.open(io.BytesIO(image)) as scaled:
        assert scaled.mode == "RGB"
        assert scaled.getpixel((10, 10)) == (255, 255, 255)


def test_anything_but_a_jpeg_or_png_is_refused():
    with pytest.raises(sp.Refused, match="not a JPEG or PNG"):
        sp.prepare(picture(100, 100, "GIF", mode="P", color=1), no_alterations=False)


def test_a_damaged_file_is_refused():
    with pytest.raises(sp.Refused, match="could not be read"):
        sp.prepare(b"\xff\xd8\xff" + b"not really a photo", no_alterations=False)


def test_a_picture_claiming_too_many_pixels_is_refused(monkeypatch):
    monkeypatch.setattr(sp, "MAX_PIXELS", 1_000)

    with pytest.raises(sp.Refused, match="could not be read"):
        sp.prepare(picture(100, 100), no_alterations=False)


@pytest.mark.parametrize(
    ("changes", "license_name"),
    [
        ({"classification": "public-domain"}, "Public domain"),
        ({"classification": "permission-with-conditions"}, "Used with permission"),
        ({"classification": "open-license", "license": "CC BY-SA 4.0"}, "CC BY-SA 4.0"),
    ],
)
def test_an_official_photo_names_its_terms(changes, license_name):
    found = sp.Official(
        person_id="p1",
        url="https://www.ncleg.gov/jane.jpg",
        page="https://www.ncleg.gov/jane",
        credit=None,
        terms=terms(notice_email="it@ncleg.gov", no_alterations=True, **changes),
        matched_on="official portrait, www.ncleg.gov",
    )

    row = sp.official_row(found)

    assert row["license"] == license_name
    assert (row["source"], row["terms_url"]) == ("state", "https://www.ncleg.gov/terms")
    assert (row["notice_email"], row["no_alterations"]) == ("it@ncleg.gov", True)


class OpenRobots:
    """Stands in for robots.txt: every page is open unless listed as closed.

    events records each wait and download in order, so a test can see that
    every download waited its turn first.
    """

    closed: ClassVar[set[str]] = set()
    events: ClassVar[list[tuple[str, str]]] = []

    def __init__(self, pause=0):
        self.pause = pause

    def prime(self, urls):
        pass

    def refused(self, url):
        return "robots.txt disallows this page" if url in self.closed else None

    def wait(self, url):
        self.events.append(("wait", url))

    def follow(self, url):
        self.events.append(("follow", url))


@pytest.fixture
def state_site(committing_conn, illinois_rep, monkeypatch):
    """Cover Jane Smith's office with public-domain terms and give her a portrait."""
    office_id = committing_conn.execute(
        "SELECT office_id FROM state_officials WHERE person_id = %s", [illinois_rep]
    ).fetchone()[0]
    committing_conn.execute(
        """
        INSERT INTO state_photo_terms
            (office_id, hosts, classification, noncommercial_only, no_alterations,
             covers_all_photos, terms_url, quote, read_on, source, notice_email)
        VALUES (%s, '{www.ilga.gov}', 'public-domain', false, false, false,
                'https://www.ilga.gov/terms', 'Public domain.', '2026-12-06', 'test',
                'webmaster@ilga.gov')
        """,
        [office_id],
    )
    committing_conn.execute(
        """
        INSERT INTO state_official_photos (office_id, person_id, url, page, source)
        VALUES (%s, %s, 'https://www.ilga.gov/jane.jpg', 'https://www.ilga.gov/jane',
                'test')
        """,
        [office_id, illinois_rep],
    )
    committing_conn.commit()
    answer = {"body": picture(300, 360)}
    downloads = []

    def fake_read_url(
        request, timeout, max_bytes, before_attempt=None, before_redirect=None
    ):
        if before_attempt is not None:
            before_attempt()
        downloads.append(request.full_url)
        OpenRobots.events.append(("download", request.full_url))
        if isinstance(answer["body"], Exception):
            raise answer["body"]
        return SimpleNamespace(body=answer["body"])

    OpenRobots.closed = set()
    OpenRobots.events = []
    monkeypatch.setattr(sp, "Robots", OpenRobots)
    monkeypatch.setattr(sp, "read_url", fake_read_url)
    monkeypatch.setattr(sp, "OFFICIAL_PAUSE_SECONDS", 0)
    return {"answer": answer, "downloads": downloads}


def stored_source(conn):
    return conn.execute(
        """
        SELECT source, source_url, image_url, license, terms_url, notice_email,
               wikidata_id, matched_on
        FROM state_photos
        """
    ).fetchall()


def test_an_official_photo_comes_before_commons(
    committing_conn, illinois_rep, wikimedia, state_site
):
    tally = sp.load(committing_conn)

    assert tally["official stored"] == 1
    assert stored_source(committing_conn) == [
        (
            "state",
            "https://www.ilga.gov/jane",
            "https://www.ilga.gov/jane.jpg",
            "Public domain",
            "https://www.ilga.gov/terms",
            "webmaster@ilga.gov",
            None,
            "official portrait, www.ilga.gov",
        )
    ]
    assert wikimedia["downloads"] == []  # Commons was never asked for her photo


def test_the_same_official_photo_again_is_not_downloaded_again(
    committing_conn, illinois_rep, wikimedia, state_site
):
    sp.load(committing_conn)

    tally = sp.load(committing_conn)

    assert tally["official unchanged"] == 1
    assert len(state_site["downloads"]) == 1


def test_an_official_photo_robots_txt_closes_falls_back_to_commons(
    committing_conn, illinois_rep, wikimedia, state_site
):
    OpenRobots.closed = {"https://www.ilga.gov/jane.jpg"}

    tally = sp.load(committing_conn)

    assert tally["official photo skipped: robots.txt disallows this page"] == 1
    assert state_site["downloads"] == []
    assert stored_source(committing_conn)[0][0] == "commons"


def test_an_official_photo_that_cant_be_stored_falls_back_to_commons(
    committing_conn, illinois_rep, wikimedia, state_site
):
    state_site["answer"]["body"] = b"GIF89a not allowed"

    tally = sp.load(committing_conn)

    assert tally["official photo is not a JPEG or PNG"] == 1
    assert stored_source(committing_conn)[0][0] == "commons"


def test_each_official_download_waits_its_turn_at_the_site_first(
    committing_conn, illinois_rep, wikimedia, state_site
):
    sp.load(committing_conn)

    assert OpenRobots.events == [
        ("wait", "https://www.ilga.gov/jane.jpg"),
        ("download", "https://www.ilga.gov/jane.jpg"),
    ]


def test_official_photos_are_fetched_one_site_at_a_time_in_turn(monkeypatch):
    def portrait(person, url):
        return sp.Official(person, url, url, None, terms(), "official portrait")

    asked = []

    class Recording(OpenRobots):
        def wait(self, url):
            asked.append(url)

    def times_out(
        request, timeout, max_bytes, before_attempt=None, before_redirect=None
    ):
        if before_attempt is not None:
            before_attempt()
        raise TimeoutError("timed out")

    monkeypatch.setattr(sp, "Robots", Recording)
    monkeypatch.setattr(sp, "read_url", times_out)
    officials = [
        portrait("p1", "https://le.utah.gov/1.jpg"),
        portrait("p2", "https://le.utah.gov/2.jpg"),
        portrait("p3", "https://www.ncleg.gov/3.jpg"),
    ]

    sp.load_officials(None, officials, {}, Counter())

    assert asked == [
        "https://le.utah.gov/1.jpg",
        "https://www.ncleg.gov/3.jpg",
        "https://le.utah.gov/2.jpg",
    ]


def test_an_official_photo_may_redirect_only_to_a_host_its_terms_list():
    followed = []

    class Recording(sp.Robots):
        def follow(self, url):
            followed.append(url)

    found = sp.Official(
        "p1",
        "https://www.ncleg.gov/1.jpg",
        "https://www.ncleg.gov/1",
        None,
        terms(hosts=("www.ncleg.gov",)),
        "official portrait",
    )
    robots = Recording(pause=0)

    sp.follow_official(robots, found, "https://www.ncleg.gov/photos/1.jpg")
    with pytest.raises(sp.RedirectRefused, match="terms don't cover that host"):
        sp.follow_official(robots, found, "https://cdn.example.com/1.jpg")

    assert followed == ["https://www.ncleg.gov/photos/1.jpg"]


def test_an_official_photo_redirected_off_its_terms_falls_back_to_commons(
    committing_conn, illinois_rep, wikimedia, state_site, monkeypatch
):
    def redirects_away(
        request, timeout, max_bytes, before_attempt=None, before_redirect=None
    ):
        assert before_redirect is not None
        before_redirect("https://cdn.example.com/jane.jpg")
        raise AssertionError("a refused redirect must stop the download")

    monkeypatch.setattr(sp, "read_url", redirects_away)

    tally = sp.load(committing_conn)

    assert tally["official photo skipped: redirect refused"] == 1
    assert stored_source(committing_conn)[0][0] == "commons"


def test_a_failed_official_download_keeps_the_photo_they_had(
    committing_conn, illinois_rep, wikimedia, state_site, monkeypatch
):
    sp.load(committing_conn)
    monkeypatch.setattr(
        sp,
        "officials_from",
        lambda rows, terms_rows: [
            sp.Official(
                person_id=illinois_rep,
                url="https://www.ilga.gov/jane-2027.jpg",
                page="https://www.ilga.gov/jane",
                credit=None,
                terms=terms(hosts=("www.ilga.gov",)),
                matched_on="official portrait, www.ilga.gov",
            )
        ],
    )
    state_site["answer"]["body"] = TimeoutError("timed out")

    tally = sp.load(committing_conn)

    assert tally["official download failed"] == 1
    assert stored_source(committing_conn)[0][2] == "https://www.ilga.gov/jane.jpg"


# When Wikimedia can't be read


class FakeAnswer(io.BytesIO):
    """What urlopen returns: a body to read, at the address asked for."""

    url = sp.SPARQL_URL


def test_json_cut_off_partway_is_not_json():
    whole = b'{"results": {"bindings": []}}'

    assert sp.is_json(whole)
    assert not sp.is_json(whole[:-3])
    assert not sp.is_json(b"")


def test_a_wikimedia_answer_cut_off_partway_is_asked_for_again(monkeypatch):
    # 2026-12-06 from Render: status 200, then JSON ending mid-row.
    answers = [FakeAnswer(b'{"results": {"bindings": [{"pers'), FakeAnswer(b"{}")]
    asked = []

    def urlopen(request, timeout, context=None):
        asked.append(request.full_url)
        return answers[len(asked) - 1]

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    monkeypatch.setattr("ingest.fetch.backoff_delay", lambda attempt: 0)

    assert sp.fetch_json(sp.SPARQL_URL) == {}
    assert len(asked) == 2


def cut_off():
    raise IncompleteBody("https://query.wikidata.org/sparql sent an incomplete answer")


@pytest.mark.parametrize(
    "failing", ["query_wikidata", "query_wikidata_offices", "commons_files"]
)
def test_wikimedia_failing_keeps_every_commons_photo(
    committing_conn, illinois_rep, wikimedia, monkeypatch, failing
):
    sp.load(committing_conn)
    before = stored(committing_conn)
    monkeypatch.setattr(sp, failing, lambda *args: cut_off())

    with pytest.raises(sp.WikimediaUnreadable):
        sp.load(committing_conn)

    assert stored(committing_conn) == before


@pytest.mark.parametrize(
    ("failing", "source"),
    [
        ("query_wikidata", "Wikidata"),
        ("query_wikidata_offices", "Wikidata"),
        ("commons_files", "Commons"),
    ],
)
def test_wikimedia_failing_still_stores_official_photos_and_fails_the_run(
    committing_conn, illinois_rep, wikimedia, state_site, monkeypatch, failing, source
):
    monkeypatch.setattr(sp, failing, lambda *args: cut_off())

    with pytest.raises(sp.WikimediaUnreadable):
        sp.load(committing_conn)

    assert [row[0] for row in stored_source(committing_conn)] == ["state"]
    run = last_run(committing_conn)
    assert (run["status"], run["rows_loaded"]) == ("failed", 1)
    assert run["error"] == (
        f"WikimediaUnreadable: {source} could not be read (IncompleteBody); "
        "official photos kept: 1; Commons photos left as they were"
    )


def test_wikidata_gets_three_tries_a_minute_apart(monkeypatch):
    asked = set()

    def read_url(request, timeout, attempts, complete, min_wait):
        asked.add((attempts, min_wait))
        return SimpleNamespace(body=b'{"results": {"bindings": []}}')

    monkeypatch.setattr(sp, "read_url", read_url)
    monkeypatch.setattr(sp, "WIKIDATA_PAUSE_SECONDS", 0)

    assert sp.query_wikidata() == []
    assert asked == {(3, 60.0)}


def test_a_state_query_finds_the_state_by_its_english_name():
    query = sp.state_query("Illinois")

    assert '?state rdfs:label "Illinois"@en .' in query
    # The rest of the query is unchanged: the state still has to be the
    # one the seat's position applies to.
    assert query.replace('  ?state rdfs:label "Illinois"@en .\n', "") == (
        sp.LEGISLATORS_QUERY
    )


@pytest.mark.parametrize("query", [sp.LEGISLATORS_QUERY, sp.OFFICES_QUERY])
def test_a_term_whose_end_is_still_to_come_counts_as_held(query):
    # Wikidata often records a term's end before it comes (Tim Walz,
    # Governor of Minnesota, ends 2027-01-04). Only an end that has passed
    # leaves a statement out; any end at all used to.
    assert "FILTER NOT EXISTS { ?held pq:P582 ?end . FILTER (?end <= NOW()) }" in query
    assert "FILTER NOT EXISTS { ?held pq:P582 ?end }" not in query


def test_wikidata_is_asked_one_state_at_a_time_and_the_answers_joined(monkeypatch):
    asked = []

    def fetch_json(url, attempts, min_wait):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["query"][0]
        name = query.split('rdfs:label "', 1)[1].split('"', 1)[0]
        asked.append(name)
        return {"results": {"bindings": [{"stateLabel": {"value": name}}]}}

    monkeypatch.setattr(sp, "fetch_json", fetch_json)
    monkeypatch.setattr(sp, "WIKIDATA_PAUSE_SECONDS", 0)

    rows = sp.query_wikidata()

    assert len(asked) == 50
    assert asked[0] == "Alabama" and "District of Columbia" not in asked
    assert [row["stateLabel"]["value"] for row in rows] == asked


def test_one_state_wikidata_cant_answer_fails_the_whole_query(monkeypatch):
    calls = []

    def fetch_json(url, attempts, min_wait):
        calls.append(url)
        if len(calls) == 3:
            raise IncompleteBody("cut off")
        return {"results": {"bindings": [{"row": len(calls)}]}}

    monkeypatch.setattr(sp, "fetch_json", fetch_json)
    monkeypatch.setattr(sp, "WIKIDATA_PAUSE_SECONDS", 0)

    with pytest.raises(IncompleteBody):
        sp.query_wikidata()
    assert len(calls) == 3  # it stops there; no partial answer is returned


def test_a_dry_run_reports_what_it_can_when_wikidata_cant_be_read(
    committing_conn, illinois_rep, wikimedia, state_site, monkeypatch
):
    monkeypatch.setattr(sp, "query_wikidata", cut_off)

    tally = sp.load(committing_conn, dry_run=True)

    assert tally["official photos to fetch"] == 1
    assert tally["Wikidata could not be read (IncompleteBody)"] == 1
    assert stored(committing_conn) == []


def test_main_prints_the_tally_then_fails_when_wikidata_cant_be_read(
    monkeypatch, capsys
):
    tally = Counter({"official photos to fetch": 423})
    tally["Wikidata could not be read (HTTPError)"] = 1

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(sp, "connect", Connection)
    monkeypatch.setattr(sp, "load", lambda conn, dry_run: tally)
    monkeypatch.setattr("sys.argv", ["state_photos", "--dry-run"])

    with pytest.raises(SystemExit) as raised:
        sp.main()

    assert "423  official photos to fetch" in capsys.readouterr().out
    assert str(raised.value).startswith("Wikidata could not be read")


def test_a_mistake_of_our_own_is_not_blamed_on_wikimedia(
    committing_conn, illinois_rep, wikimedia, monkeypatch
):
    def broken(bindings):
        raise KeyError("personLabel")

    monkeypatch.setattr(sp, "candidates_from", broken)

    with pytest.raises(KeyError):
        sp.load(committing_conn)


@pytest.fixture
def client(conn):
    app.dependency_overrides[get_conn] = lambda: conn
    yield TestClient(app)
    app.dependency_overrides.clear()


def add_photo(conn, person_id, image=PNG, content_type="image/png", license_url=True):
    conn.execute(
        """
        INSERT INTO state_photos
            (person_id, image, content_type, sha256, source, source_url, image_url,
             license, license_url, credit, wikidata_id, matched_on)
        VALUES (%s, %s, %s, %s, 'commons', 'https://commons.wikimedia.org/wiki/File:Jane_Smith.jpg',
                'https://upload.wikimedia.org/jane.png', 'CC BY 4.0', %s, 'Jane Photographer',
                'Q42', 'IL lower 096, Jane Smith')
        """,
        (
            person_id,
            image,
            content_type,
            hashlib.sha256(image).hexdigest(),
            "https://creativecommons.org/licenses/by/4.0" if license_url else None,
        ),
    )


def a_rep(conn):
    house = add_state_office(
        conn, "state-house", "State Representative", "legislature", "lower"
    )
    return add_state_official(conn, house, "Jane Smith", district_codes=["096"])


def test_a_stored_photo_is_served_with_its_type(client, conn):
    person = a_rep(conn)
    add_photo(conn, person)

    response = client.get(f"/photos/state/{person}")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == PNG
    etag = response.headers["etag"]
    again = client.get(f"/photos/state/{person}", headers={"If-None-Match": etag})
    assert again.status_code == 304


def test_no_photo_stored_is_a_404(client, conn):
    response = client.get("/photos/state/6fa459ea-ee8a-3ca4-894e-db77e160355e")

    assert response.status_code == 404


def test_an_address_that_is_not_a_person_id_is_refused(client):
    assert client.get("/photos/state/not-an-id").status_code == 422


def office_tile(client, person_id) -> str:
    response = client.get(f"/tiles/state-officials/{person_id}")
    assert response.status_code == 200
    return " ".join(response.text.split())


def test_the_office_tile_shows_the_photo_with_its_credit_and_license(client, conn):
    person = a_rep(conn)
    add_photo(conn, person)

    html = office_tile(client, person)

    assert f'src="/photos/state/{person}"' in html
    assert (
        f'aria-describedby="photo-credit-{person}">Photo credit</button>'
        f' <span class="tip-text" id="photo-credit-{person}">'
        "Photo: Jane Photographer,"
    ) in html
    assert 'href="https://creativecommons.org/licenses/by/4.0"' in html
    assert ">CC BY 4.0<" in html
    assert 'href="https://commons.wikimedia.org/wiki/File:Jane_Smith.jpg"' in html


def test_a_license_with_no_address_is_named_without_a_link(client, conn):
    person = a_rep(conn)
    add_photo(conn, person, license_url=False)

    html = office_tile(client, person)

    assert "CC BY 4.0, via" in html


def test_a_credits_closing_period_is_dropped_before_the_comma(client, conn):
    person = a_rep(conn)
    add_photo(conn, person)
    conn.execute(
        "UPDATE state_photos SET credit = 'Jane Photographer assumed (based on copyright claims).'"
    )

    html = office_tile(client, person)

    assert "Photo: Jane Photographer assumed (based on copyright claims), <a" in html
    assert "claims)." not in html


def test_without_a_photo_the_tile_shows_the_silhouette_and_no_credit(client, conn):
    person = a_rep(conn)

    html = office_tile(client, person)

    assert "no-photo" in html
    assert "photo-credit" not in html


def add_state_site_photo(conn, person_id, no_alterations=True, notice_email=None):
    add_photo(conn, person_id)
    conn.execute(
        """
        UPDATE state_photos
        SET source = 'state', source_url = 'https://www.ilga.gov/jane',
            license = 'Used with permission', license_url = NULL, credit = NULL,
            wikidata_id = NULL, terms_url = 'https://www.ilga.gov/terms',
            notice_email = %s, no_alterations = %s
        """,
        [notice_email, no_alterations],
    )


def test_a_state_site_photo_names_the_official_site_and_its_terms(client, conn):
    person = a_rep(conn)
    add_state_site_photo(conn, person, notice_email="webmaster@ilga.gov")

    html = office_tile(client, person)

    assert "Photo, Used with permission, from the" in html
    assert 'href="https://www.ilga.gov/jane"' in html
    assert 'href="https://www.ilga.gov/terms"' in html
    assert 'href="mailto:webmaster@ilga.gov">webmaster@ilga.gov</a>' in html
    assert "Wikimedia Commons" not in html


def test_a_photo_that_may_not_be_altered_is_shown_whole(client, conn):
    person = a_rep(conn)
    add_state_site_photo(conn, person, no_alterations=True)

    html = office_tile(client, person)

    assert 'class="photo-large photo-whole"' in html


def test_a_photo_that_may_be_altered_fills_the_frame(client, conn):
    person = a_rep(conn)
    add_photo(conn, person)

    html = office_tile(client, person)

    assert 'class="photo-large"' in html
    assert "photo-whole" not in html
