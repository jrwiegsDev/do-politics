"""Tests for the local refresh's own logic. Render and Docker are never called."""

import sys

import pytest

from scripts import refresh_local
from scripts.refresh_local import (
    NOT_COPIED,
    before_sql,
    behind,
    download,
    dump_command,
    dumped_tables,
    parse_counts,
)

LISTING = """\
; Archive created at 2026-12-30 17:00:00 UTC
4433; 0 18846 TABLE DATA public bills dopolitics
4440; 0 21519 TABLE DATA public members dopolitics
4450; 0 0 SEQUENCE SET public bills_id_seq dopolitics
"""


def test_only_counts_that_differ_are_listed_and_the_uncopied_are_marked():
    live = parse_counts("bills 21060\ndistricts 90\nvotes 5\n\npostgis 3.6.2 (x)\n")
    local = parse_counts("bills 519\ndistricts 80\nvotes 5\n\npostgis 3.6.4 (x)\n")

    lines = behind(local, live)

    assert [line.split() for line in lines] == [
        ["bills", "21060", "519"],
        ["districts", "90", "80", "(not", "copied)"],
    ]


def test_the_dump_leaves_out_the_maps_and_photos_and_uses_our_postgres_version():
    command = dump_command(18)

    assert "/usr/lib/postgresql/18/bin/pg_dump" in command
    assert "--data-only" in command
    for table in NOT_COPIED:
        assert f"--exclude-table=public.{table}" in command


def test_the_tables_to_empty_are_the_ones_the_dump_holds():
    assert dumped_tables(LISTING) == ["bills", "members"]
    sql = before_sql(["bills", "votes", "members"])
    assert "TRUNCATE public.bills, public.votes;" in sql
    assert "DELETE FROM public.members;" in sql


@pytest.mark.parametrize("tables", [[], ["bills"], ["members", "districts"]])
def test_a_dump_with_the_wrong_tables_empties_nothing(tables):
    with pytest.raises(RuntimeError, match="wrong tables"):
        before_sql(tables)


def test_every_table_left_alone_exists_and_only_photos_refer_to_a_copied_one(conn):
    # A new table is copied unless listed. One left alone that refers to a
    # copied table needs its own step, as member_photos has.
    tables = {
        name
        for (name,) in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        )
    }
    links = conn.execute(
        """
        SELECT conrelid::regclass::text, confrelid::regclass::text
        FROM pg_constraint WHERE contype = 'f'
        """
    ).fetchall()

    assert set(NOT_COPIED) <= tables
    assert {
        (table, target)
        for table, target in links
        if table in NOT_COPIED and target not in NOT_COPIED
    } == {("member_photos", "members")}


def python(code: str) -> tuple[str, ...]:
    return (sys.executable, "-c", code)


def test_a_download_is_saved_whole(tmp_path):
    out = tmp_path / "x"

    assert download(python("print('a' * 9, end='')"), out, limit=10) == 9
    assert out.read_text() == "a" * 9


def test_a_download_past_the_limit_is_stopped(tmp_path):
    endless = "import sys\nwhile True: sys.stdout.write('a' * 1000)"

    with pytest.raises(RuntimeError, match="passed 0 MB"):
        download(python(endless), tmp_path / "x", limit=100_000)


def test_a_failed_download_says_why(tmp_path):
    with pytest.raises(RuntimeError, match="not logged in"):
        download(python("raise SystemExit('not logged in')"), tmp_path / "x", limit=10)


@pytest.mark.parametrize(
    ("argv", "live_migration", "stops"),
    [([], "0031", False), (["--apply"], "0030", True)],
)
def test_nothing_is_copied_without_apply_or_across_migrations(
    monkeypatch, argv, live_migration, stops
):
    monkeypatch.setattr(sys, "argv", ["refresh_local", *argv])
    monkeypatch.setattr(refresh_local, "start_docker", lambda: None)
    monkeypatch.setattr(
        refresh_local,
        "run",
        lambda *command: (
            f"migration {live_migration if command[0] == 'render' else '0031'}\n"
        ),
    )

    def never(*args):
        raise AssertionError("copied")

    monkeypatch.setattr(refresh_local, "download", never)
    monkeypatch.setattr(refresh_local, "replace_tables", never)

    if stops:
        with pytest.raises(SystemExit, match="Nothing changed"):
            refresh_local.main()
    else:
        refresh_local.main()
