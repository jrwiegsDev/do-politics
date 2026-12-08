"""Tests for loading the court and commission maps states publish as shapefiles.

Each test builds a small zip in memory, shaped like the states' files, so
nothing is downloaded. The list of maps comes from state_district_maps, as
ingest/curated_offices.py writes it.
"""

import io
import tempfile
import zipfile
from datetime import date
from pathlib import Path

import pytest
import shapefile
from helpers import last_run
from psycopg.types.json import Jsonb

from app.districts import find_state_districts
from ingest import state_maps
from ingest.office_sources import Robots
from ingest.state_legislative_districts import FIRST_DATE
from ingest.state_maps import MapFile, NotTheMap, Refused, StateMap

# pyshp's own writer leaves the small .dbf files these tests write longer
# than their header says, which its reader warns about. The four real state
# files read without that warning (checked 2026-12-06).
pytestmark = pytest.mark.filterwarnings("ignore::shapefile.PossiblyCorruptFileHeader")

NAD83 = (
    'GEOGCS["GCS_North_American_1983",DATUM["D_North_American_1983",'
    'SPHEROID["GRS_1980",6378137,298.257222101]],PRIMEM["Greenwich",0],'
    'UNIT["Degree",0.017453292519943295]]'
)
STATE_PLANE = 'PROJCS["NAD_1983_StatePlane_Illinois_East_FIPS_1201_Feet",GEOGCS[...]]'

URL = "https://example.gov/court.zip"
NEW_URL = "https://example.gov/court-2027.zip"
REDRAWN_ON = date(2027, 12, 1)


def court_file(
    url=URL, layer=None, field="DISTRICT", names=None, start=FIRST_DATE, end=None
):
    return MapFile(url, layer, field, names or {}, start, end)


# A made-up Illinois map, so the test database's Illinois maps sit beside it:
# two districts side by side over the Capitol.
COURT = StateMap("17", "appellate-court", (court_file(),))
CAPITOL = (-89.6548, 39.7984)
DISTRICTS = [
    ("1", (-90.0, 39.5, -89.65, 40.0)),
    ("2", (-89.65, 39.5, -89.3, 40.0)),
]
# The redrawn map moves the line east, still with the Capitol in District 1.
REDRAWN = [
    ("1", (-90.0, 39.5, -89.5, 40.0)),
    ("2", (-89.5, 39.5, -89.3, 40.0)),
]


def write_layer(folder, stem, districts, prj, field, kind):
    """Write one shapefile into folder and return its files' paths."""
    base = Path(folder) / stem
    writer = shapefile.Writer(str(base), shapeType=shapefile.POLYGON)
    with writer:
        if kind == "N":
            writer.field(field, "N", size=10)
        else:
            writer.field(field, "C", size=10)
        for code, (west, south, east, north) in districts:
            ring = [(west, south), (west, north), (east, north), (east, south)]
            writer.poly([[*ring, ring[0]]])
            writer.record(int(code) if kind == "N" else code)
    base.with_suffix(".prj").write_text(prj)
    return base


def map_zip(
    districts=DISTRICTS,
    prj=NAD83,
    field="DISTRICT",
    kind="C",
    leave_out=(),
    layers=("COURT21-1",),
):
    """Return a zip shaped like a state's shapefile download, one map per layer.

    layers is a tuple of names, each holding districts, or a dict of each
    layer's own districts.
    """
    if not isinstance(layers, dict):
        layers = dict.fromkeys(layers, districts)
    with tempfile.TemporaryDirectory() as folder:
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as zf:
            for stem, its_districts in layers.items():
                base = write_layer(folder, stem, its_districts, prj, field, kind)
                for extension in ("shp", "shx", "dbf", "prj"):
                    if extension not in leave_out:
                        zf.write(
                            base.with_suffix(f".{extension}"), f"{stem}.{extension}"
                        )
    return archive.getvalue()


def list_map(conn, url=URL, start=FIRST_DATE, names=None, chamber="appellate-court"):
    """List a map file in state_district_maps, as the curated loader does."""
    conn.execute(
        """
        INSERT INTO state_district_maps
            (state_fips, chamber, takes_effect_on, url, format, code_field, names,
             source_urls, source)
        VALUES ('17', %(chamber)s, %(start)s, %(url)s, 'shapefile-zip', 'DISTRICT',
                %(names)s, '{https://example.gov/maps}', 'test')
        """,
        {"chamber": chamber, "start": start, "url": url, "names": Jsonb(names or {})},
    )
    conn.commit()


def stored(conn):
    return conn.execute(
        """
        SELECT code, name, effective_from, effective_to, source
        FROM districts
        WHERE level = 'state' AND chamber = 'appellate-court'
        ORDER BY effective_from, code
        """
    ).fetchall()


def court_on(conn, day):
    """The appellate district the lookup finds at the Capitol on a day, or None."""
    found = find_state_districts(conn, *CAPITOL, day)
    courts = [d for d in found if d["chamber"] == "appellate-court"]
    return courts[0]["code"] if courts else None


# Reading a file


def test_a_maps_districts_become_rows_numbered_as_holders_write_them():
    rows = state_maps.read_map(COURT, COURT.files[0], map_zip())

    assert [
        {key: value for key, value in row.items() if key != "boundary"} for row in rows
    ] == [
        {
            "level": "state",
            "chamber": "appellate-court",
            "state_fips": "17",
            "code": code,
            "geoid": f"17-appellate-court-{code}",
            "name": f"District {code}",
            "effective_from": FIRST_DATE,
            "effective_to": None,
            "source": f"state-shapefile:{URL}",
        }
        for code in ("1", "2")
    ]


def test_a_district_takes_the_states_own_name_where_the_file_gives_one():
    named = court_file(names={"1": "First Appellate District"})

    rows = state_maps.read_map(COURT, named, map_zip())

    assert [row["name"] for row in rows] == ["First Appellate District", "District 2"]


def test_a_district_number_stored_as_a_number_reads_the_same():
    # Louisiana's files hold the district as a number field.
    rows = state_maps.read_map(COURT, COURT.files[0], map_zip(kind="N"))

    assert [row["code"] for row in rows] == ["1", "2"]


@pytest.mark.parametrize(
    ("value", "code"), [("2", "2"), ("02", "2"), ("2.0", "2"), (" 7 ", "7"), (3, "3")]
)
def test_district_numbers_are_written_plainly(value, code):
    assert state_maps.district_code(value) == code


@pytest.mark.parametrize("value", ["2A", "0", "1.5"])
def test_a_district_that_is_not_a_whole_number_is_refused(value):
    with pytest.raises((NotTheMap, ValueError)):
        state_maps.district_code(value)


def test_a_map_without_the_listed_field_is_refused():
    with pytest.raises(NotTheMap, match="no field DIST_NUM"):
        state_maps.read_map(COURT, court_file(field="DIST_NUM"), map_zip())


def test_a_map_in_feet_or_meters_is_refused():
    with pytest.raises(NotTheMap, match="not in NAD83 longitude and latitude"):
        state_maps.read_map(COURT, COURT.files[0], map_zip(prj=STATE_PLANE))


def test_a_zip_missing_the_projection_is_refused():
    with pytest.raises(NotTheMap, match="no prj file"):
        state_maps.read_map(COURT, COURT.files[0], map_zip(leave_out=("prj",)))


def test_a_district_listed_twice_is_refused():
    twice = [DISTRICTS[0], ("1", DISTRICTS[1][1])]

    with pytest.raises(NotTheMap, match="district 1 more than once"):
        state_maps.read_map(COURT, COURT.files[0], map_zip(districts=twice))


def test_a_zip_holding_several_maps_must_name_its_layer():
    archive = map_zip(layers=("COURT21-1", "COURT21-2"))

    with pytest.raises(NotTheMap, match="holds 2 maps .* must name the layer"):
        state_maps.read_map(COURT, COURT.files[0], archive)


def test_the_named_layer_is_the_one_read():
    archive = map_zip(layers={"COURT21-1": DISTRICTS[:1], "COURT21-2": DISTRICTS})

    first = state_maps.read_map(COURT, court_file(layer="COURT21-1"), archive)
    second = state_maps.read_map(COURT, court_file(layer="COURT21-2"), archive)

    assert [row["code"] for row in first] == ["1"]
    assert [row["code"] for row in second] == ["1", "2"]


def test_a_layer_the_zip_does_not_hold_is_refused():
    with pytest.raises(NotTheMap, match="no layer SUP27"):
        state_maps.read_map(COURT, court_file(layer="SUP27"), map_zip())


# The list of maps


def test_each_listed_file_applies_until_the_next_ones_day(committing_conn):
    list_map(committing_conn)
    list_map(committing_conn, url=NEW_URL, start=REDRAWN_ON, names={"1": "First"})

    assert state_maps.listed_maps(committing_conn) == [
        StateMap(
            "17",
            "appellate-court",
            (
                court_file(end=REDRAWN_ON),
                court_file(url=NEW_URL, names={"1": "First"}, start=REDRAWN_ON),
            ),
        )
    ]
    assert state_maps.listed_maps(committing_conn)[0].name == "IL/appellate-court"


# Loading


def test_a_map_loads_as_one_run_and_the_lookup_finds_it(committing_conn):
    count = state_maps.load_map(committing_conn, COURT, [map_zip()])

    assert count == 2
    assert [row[0] for row in stored(committing_conn)] == ["1", "2"]
    assert court_on(committing_conn, date(2026, 12, 8)) == "1"
    run = last_run(committing_conn)
    assert (run["job"], run["source"], run["status"], run["rows_loaded"]) == (
        "state_maps",
        "IL/appellate-court",
        "succeeded",
        2,
    )


def test_a_redrawn_map_takes_over_on_its_day(committing_conn):
    redrawn = StateMap(
        "17",
        "appellate-court",
        (court_file(end=REDRAWN_ON), court_file(url=NEW_URL, start=REDRAWN_ON)),
    )
    # A point between the old line and the new one changes district.
    between = (-89.6, 39.8)

    state_maps.load_map(committing_conn, redrawn, [map_zip(), map_zip(REDRAWN)])

    assert [(r[0], r[2], r[3]) for r in stored(committing_conn)] == [
        ("1", FIRST_DATE, REDRAWN_ON),
        ("2", FIRST_DATE, REDRAWN_ON),
        ("1", REDRAWN_ON, None),
        ("2", REDRAWN_ON, None),
    ]
    before = find_state_districts(committing_conn, *between, date(2027, 11, 30))
    after = find_state_districts(committing_conn, *between, REDRAWN_ON)
    assert [d["code"] for d in before if d["chamber"] == "appellate-court"] == ["2"]
    assert [d["code"] for d in after if d["chamber"] == "appellate-court"] == ["1"]


def test_loading_a_new_file_replaces_the_map_whole(committing_conn):
    state_maps.load_map(committing_conn, COURT, [map_zip()])

    state_maps.load_map(committing_conn, COURT, [map_zip(districts=DISTRICTS[:1])])

    assert [row[0] for row in stored(committing_conn)] == ["1"]


def test_rows_from_before_the_list_are_replaced_when_the_map_loads(committing_conn):
    # Production's Louisiana and Nebraska maps were stored under the file's
    # name before state-officeholders listed them.
    old = StateMap("17", "appellate-court", (court_file(),))
    state_maps.load_map(committing_conn, old, [map_zip()])
    committing_conn.execute(
        "UPDATE districts SET source = 'state-shapefile:COURT21-1'"
        " WHERE chamber = 'appellate-court'"
    )
    committing_conn.commit()
    assert not state_maps.is_current(committing_conn, COURT)

    state_maps.load_map(committing_conn, COURT, [map_zip()])

    assert {row[4] for row in stored(committing_conn)} == {f"state-shapefile:{URL}"}


def test_a_map_built_from_county_parts_is_left_to_the_builder(committing_conn):
    committing_conn.execute(
        """
        INSERT INTO state_district_parts
            (state_fips, chamber, code, takes_effect_on, counties, source_urls, source)
        VALUES ('17', 'appellate-court', '1', '2025-01-01', '{17167}',
                '{https://example.gov}', 'test')
        """
    )
    committing_conn.commit()

    with pytest.raises(NotTheMap, match="lists county parts"):
        state_maps.load_map(committing_conn, COURT, [map_zip()])

    assert stored(committing_conn) == []
    assert last_run(committing_conn)["status"] == "failed"


# Nightly runs


def test_a_map_stored_from_its_listed_files_is_current(committing_conn):
    assert not state_maps.is_current(committing_conn, COURT)

    state_maps.load_map(committing_conn, COURT, [map_zip()])

    assert state_maps.is_current(committing_conn, COURT)
    moved = StateMap("17", "appellate-court", (court_file(url=NEW_URL),))
    assert not state_maps.is_current(committing_conn, moved)
    redrawn = StateMap(
        "17",
        "appellate-court",
        (court_file(end=REDRAWN_ON), court_file(url=NEW_URL, start=REDRAWN_ON)),
    )
    assert not state_maps.is_current(committing_conn, redrawn)


def test_a_current_maps_names_are_brought_up_to_date(committing_conn):
    state_maps.load_map(committing_conn, COURT, [map_zip()])
    named = StateMap(
        "17", "appellate-court", (court_file(names={"2": "Second District"}),)
    )

    renamed = state_maps.rename_districts(committing_conn, named)

    assert renamed == 1
    assert [(r[0], r[1]) for r in stored(committing_conn)] == [
        ("1", "District 1"),
        ("2", "Second District"),
    ]
    # A name taken out of the file goes back to "District 2".
    assert state_maps.rename_districts(committing_conn, COURT) == 1
    assert stored(committing_conn)[1][1] == "District 2"


def test_a_map_no_longer_listed_loses_its_districts(committing_conn):
    state_maps.load_map(committing_conn, COURT, [map_zip()])
    other = StateMap("17", "supreme-court", (court_file(),))
    state_maps.load_map(committing_conn, other, [map_zip()])
    list_map(committing_conn, chamber="supreme-court")

    removed = state_maps.delete_unlisted(committing_conn)

    assert removed == ["IL/appellate-court"]
    assert stored(committing_conn) == []
    left = committing_conn.execute(
        "SELECT count(*) FROM districts WHERE chamber = 'supreme-court'"
    ).fetchone()
    assert left == (2,)


def test_rows_from_before_the_list_are_never_deleted_as_unlisted(committing_conn):
    # Until the Louisiana and Nebraska files are listed, their maps stay.
    state_maps.load_map(committing_conn, COURT, [map_zip()])
    committing_conn.execute(
        "UPDATE districts SET source = 'state-shapefile:COURT21-1'"
        " WHERE chamber = 'appellate-court'"
    )
    committing_conn.commit()

    assert state_maps.delete_unlisted(committing_conn) == []
    assert len(stored(committing_conn)) == 2


# Downloading


class Allows(Robots):
    """A Robots that reads no robots.txt, never waits, and gives one answer."""

    def __init__(self, refusal=None):
        super().__init__(pause=0)
        self.refusal = refusal

    def prime(self, urls):
        pass

    def refused(self, url):
        return self.refusal

    def wait(self, url):
        pass

    def follow(self, url):
        pass


def test_a_download_that_is_not_a_zip_is_refused(monkeypatch):
    class Page:
        body = b"<html>Please try again later</html>"

    monkeypatch.setattr(state_maps, "read_url", lambda *args, **kwargs: Page())

    with pytest.raises(NotTheMap, match="did not send a zip file"):
        state_maps.download(URL, Allows())


def test_a_file_robots_txt_closes_is_never_asked_for(monkeypatch):
    def asked(*args, **kwargs):
        raise AssertionError("the file was requested")

    monkeypatch.setattr(state_maps, "read_url", asked)
    closed = Allows("robots.txt disallows this page for DoPolitics")

    with pytest.raises(Refused, match="disallows this page for DoPolitics"):
        state_maps.download(URL, closed)
