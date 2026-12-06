"""Tests for loading the court and commission maps states publish as shapefiles.

Each test builds a small zip in memory, shaped like the states' files, so
nothing is downloaded.
"""

import io
import tempfile
import zipfile
from datetime import date
from pathlib import Path

import pytest
import shapefile
from helpers import last_run

from app.districts import find_state_districts
from ingest import state_maps
from ingest.state_legislative_districts import FIRST_DATE
from ingest.state_maps import NotTheMap, StateMap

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

# A made-up Illinois map, so the test database's Illinois maps sit beside it:
# two districts side by side over the Capitol.
COURT = StateMap(
    "IL", "appellate-court", "https://example.gov/court.zip", "DISTRICT", "test"
)
CAPITOL = (-89.6548, 39.7984)
DISTRICTS = [
    ("1", (-90.0, 39.5, -89.65, 40.0)),
    ("2", (-89.65, 39.5, -89.3, 40.0)),
]


def map_zip(districts=DISTRICTS, prj=NAD83, field="DISTRICT", kind="C", leave_out=()):
    """Return a zip shaped like a state's shapefile download."""
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder) / "COURT21-1"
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
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as zf:
            for extension in ("shp", "shx", "dbf", "prj"):
                if extension not in leave_out:
                    zf.write(
                        base.with_suffix(f".{extension}"), f"COURT21-1.{extension}"
                    )
    return archive.getvalue()


def stored(conn):
    return conn.execute(
        """
        SELECT code, geoid, name, effective_from, source
        FROM districts
        WHERE level = 'state' AND chamber = 'appellate-court'
        ORDER BY code
        """
    ).fetchall()


def test_a_maps_districts_become_rows_numbered_as_holders_write_them():
    rows = state_maps.read_map(COURT, map_zip())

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
            "source": "state-shapefile:COURT21-1",
        }
        for code in ("1", "2")
    ]


def test_a_district_number_stored_as_a_number_reads_the_same():
    # Louisiana's files hold the district as a number field.
    rows = state_maps.read_map(COURT, map_zip(kind="N"))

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


def test_a_map_in_feet_or_meters_is_refused():
    with pytest.raises(NotTheMap, match="not in NAD83 longitude and latitude"):
        state_maps.read_map(COURT, map_zip(prj=STATE_PLANE))


def test_a_zip_missing_the_projection_is_refused():
    with pytest.raises(NotTheMap, match="no prj file"):
        state_maps.read_map(COURT, map_zip(leave_out=("prj",)))


def test_a_district_listed_twice_is_refused():
    twice = [DISTRICTS[0], ("1", DISTRICTS[1][1])]

    with pytest.raises(NotTheMap, match="district 1 more than once"):
        state_maps.read_map(COURT, map_zip(districts=twice))


def test_a_map_loads_as_one_run_and_the_lookup_finds_it(committing_conn):
    count = state_maps.load_map(committing_conn, COURT, map_zip())

    assert count == 2
    assert [row[0] for row in stored(committing_conn)] == ["1", "2"]
    found = find_state_districts(committing_conn, *CAPITOL, date(2026, 12, 6))
    assert [(d["chamber"], d["code"]) for d in found][-1] == ("appellate-court", "1")
    run = last_run(committing_conn)
    assert (run["job"], run["source"], run["status"], run["rows_loaded"]) == (
        "state_maps",
        "IL/appellate-court",
        "succeeded",
        2,
    )


def test_loading_a_new_file_replaces_the_map_whole(committing_conn):
    state_maps.load_map(committing_conn, COURT, map_zip())

    state_maps.load_map(committing_conn, COURT, map_zip(districts=DISTRICTS[:1]))

    assert [row[0] for row in stored(committing_conn)] == ["1"]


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
        state_maps.load_map(committing_conn, COURT, map_zip())

    assert stored(committing_conn) == []
    assert last_run(committing_conn)["status"] == "failed"


def test_a_download_that_is_not_a_zip_is_refused(monkeypatch):
    class Page:
        body = b"<html>Please try again later</html>"

    monkeypatch.setattr(state_maps, "read_url", lambda *args, **kwargs: Page())

    with pytest.raises(NotTheMap, match="did not send a zip file"):
        state_maps.download("https://example.gov/court.zip")


def test_every_listed_map_is_for_an_office_elected_by_district():
    # Each chamber must be a map name offices use, never a legislature's.
    assert {m.chamber for m in state_maps.MAPS} <= {
        "public-service-commission",
        "supreme-court",
    }
    assert len({(m.postal, m.chamber) for m in state_maps.MAPS}) == len(state_maps.MAPS)
