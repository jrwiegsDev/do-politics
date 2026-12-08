"""Checks on render.yaml, the Blueprint Render deploys the services from."""

import importlib.util
import re
from pathlib import Path

BLUEPRINT = (Path(__file__).resolve().parent.parent / "render.yaml").read_text()


def start_command(job: str) -> str:
    """Return the startCommand of the named service in render.yaml."""
    after_name = BLUEPRINT.split(f"name: {job}\n", 1)[1]
    match = re.search(r"startCommand: (.+)", after_name)
    assert match is not None, f"{job} has no startCommand"
    return match.group(1)


def test_every_module_a_service_starts_exists():
    # A misspelled module would only show up as a failed run at night.
    modules = re.findall(r"python -m ([\w.]+)", BLUEPRINT)

    assert modules
    assert [m for m in modules if importlib.util.find_spec(m) is None] == []


def test_the_state_job_loads_offices_then_maps_then_places_legislators():
    # The maps are built and downloaded from the lists the first step
    # stores, and the job fails if any of the four steps did.
    command = start_command("load-state-officials")

    steps = re.findall(r"python -m ([\w.]+)", command)
    assert steps == [
        "ingest.curated_offices",
        "ingest.built_districts",
        "ingest.state_maps",
        "ingest.openstates_people",
    ]
    assert command.endswith(
        "&& test $curated -eq 0 && test $built -eq 0 && test $maps -eq 0"
    )
