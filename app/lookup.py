"""Find the districts and the officials for a point."""

from datetime import date

import psycopg

from app.districts import find_district, find_state_districts
from app.officials import find_officials, find_updating_seats
from app.state_officials import find_state_officials


def lookup(
    conn: psycopg.Connection,
    longitude: float,
    latitude: float,
    on_date: date | None = None,
) -> dict | None:
    """Return the district, members of Congress, state districts and state officials.

    None means the point is in no congressional district. A vacant House
    seat gives a result whose "representative" is None. "updating" says which
    empty seats wait for a new term's members instead: how many "senators",
    and whether the "representative". "state_officials" is None while the
    point's state has no offices loaded.
    """
    district = find_district(conn, longitude, latitude, on_date)
    if district is None:
        return None

    state_fips, code, name = district
    officials = find_officials(conn, state_fips, code, on_date)
    senators = [o for o in officials if o["chamber"] == "senate"]
    representatives = [o for o in officials if o["chamber"] == "house"]
    updating = find_updating_seats(conn, state_fips, code, on_date)
    if representatives:
        updating["representative"] = False
    state_districts = find_state_districts(conn, longitude, latitude, on_date)

    return {
        "district": {"state_fips": state_fips, "code": code, "name": name},
        "senators": senators,
        "representative": representatives[0] if representatives else None,
        "updating": updating,
        "state_districts": state_districts,
        "state_officials": find_state_officials(
            conn,
            state_fips,
            state_districts,
            on_date,
            congressional={"code": code, "name": name},
        ),
    }
