"""Updates, a second CalDAV integration and renames, seen by a real Home Assistant."""

import io
from pathlib import Path
import re
import subprocess
import tarfile

from caldav.elements import dav
import pytest

from tests.e2e.harness import CODE, ROOT, HomeAssistant, Radicale, docker, wait_for

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(900)]

PACKAGES = """
import glob, os, sysconfig
site = sysconfig.get_paths()["purelib"]
for name in ("caldav", "icalendar", "vobject"):
    for path in sorted(glob.glob(f"{site}/{name}-*.dist-info")):
        print(os.path.basename(path), os.stat(path).st_mtime_ns)
"""


def _last_release(target: Path) -> Path:
    tag = subprocess.run(
        ["git", "-C", str(ROOT), "describe", "--tags", "--abbrev=0"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    archive = subprocess.run(
        ["git", "-C", str(ROOT), "archive", tag, "custom_components"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(target, filter="data")
    return target / "custom_components"


def _restarted(hass: HomeAssistant, entry: str, code: Path | None = None) -> None:
    hass.restart(code)
    wait_for(lambda: hass.entry_state(entry) == "loaded", 120, 2, "entry")


def _items(hass: HomeAssistant, entity_id: str) -> list[str]:
    found = hass.call("todo.get_items", {"entity_id": entity_id}, response=True)
    return [item["summary"] for item in found[entity_id]["items"]]


def _poll_every_minute(hass: HomeAssistant, entry: str) -> None:
    result = hass.set_options(entry, "account", {"scan_interval": 1})
    assert result["type"] == "create_entry", result
    wait_for(lambda: hass.entry_state(entry) == "loaded", what="reload")


def _home_reads(radicale: Radicale) -> int:
    return radicale.logs().count("PROPFIND request for '/jane/' with depth '1'")


def test_an_account_from_the_last_release_keeps_everything_after_the_update(
    prefix, radicale, tmp_path
) -> None:
    radicale.make_calendar("household", "Household", ("VTODO",))
    radicale.make_calendar("work", "Work", ("VEVENT",))
    hass = HomeAssistant(prefix, prefix, code=_last_release(tmp_path))
    entry = hass.add_entry()
    entities = hass.entities()
    assert {"todo.household", "calendar.work"} <= set(entities)
    area = hass.ws_result({"type": "config/area_registry/create", "name": "Pantry"})
    hass.ws_result(
        {
            "type": "config/entity_registry/update",
            "entity_id": "todo.household",
            "area_id": area["area_id"],
        }
    )

    _restarted(hass, entry, CODE)
    _restarted(hass, entry)
    kept = hass.entities()
    assert set(entities) <= set(kept)
    assert not [entity for entity in kept if re.search(r"_\d+$", entity)]
    assert hass.template("{{ area_name('todo.household') }}") == "Pantry"
    assert all(hass.state(entity)["state"] != "unavailable" for entity in entities)

    spoken = hass.ws_result(
        {"type": "conversation/process", "text": "add milk to household"}
    )
    assert spoken["response"]["response_type"] == "action_done", spoken
    assert "milk" in [item.lower() for item in _items(hass, "todo.household")]

    _poll_every_minute(hass, entry)
    radicale.make_calendar("shopping", "Shopping", ("VTODO",))
    wait_for(lambda: hass.state("todo.shopping"), 150, 3, "new list")
    assert hass.problems() == []


def test_core_caldav_on_the_same_account_leaves_the_packages_alone(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("household", "Household", ("VTODO",))
    radicale.make_calendar("work", "Work", ("VEVENT",))
    shipped = docker("exec", hass.name, "python3", "-c", PACKAGES)
    core = hass.add_entry(handler="caldav")
    entry = hass.add_entry()
    assert hass.entities("caldav")
    calendar, todo = sorted(e for e in hass.entities() if e.startswith(("cal", "todo")))

    hass.call(
        "calendar.create_event",
        {
            "entity_id": calendar,
            "summary": "Planning",
            "start_date_time": "2027-03-01 10:00:00",
            "end_date_time": "2027-03-01 11:00:00",
        },
    )
    hass.call("todo.add_item", {"entity_id": todo, "item": "Milk"})
    assert _items(hass, todo) == ["Milk"]
    stored = [
        str(e.icalendar_component["SUMMARY"])
        for e in radicale.calendar("work").events()
    ]
    assert stored == ["Planning"]

    for _ in range(2):
        _restarted(hass, entry)
        assert docker("exec", hass.name, "python3", "-c", PACKAGES) == shipped
        wait_for(lambda: hass.entry_state(core) == "loaded", 60, 2, "core entry")
    assert hass.state(calendar)["state"] != "unavailable"
    assert hass.state(todo)["state"] == "1"
    assert hass.problems() == []


def test_renames_reach_the_other_side_and_reload_only_once(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    calendar = radicale.make_calendar("iven", "Iven", ("VEVENT",))
    entry = hass.add_entry()
    _poll_every_minute(hass, entry)

    calendar.set_properties([dav.DisplayName("Iven privat")])
    wait_for(
        lambda: hass.state("calendar.iven")["attributes"]["friendly_name"]
        == "Iven privat",
        150, 3, "rename from the server",
    )  # fmt: skip

    hass.ws_result(
        {
            "type": "config/entity_registry/update",
            "entity_id": "calendar.iven",
            "name": "Family",
        }
    )
    wait_for(
        lambda: radicale.calendar("iven").get_display_name() == "Family",
        30, what="rename on the server",
    )  # fmt: skip
    wait_for(
        lambda: hass.state("calendar.iven")["attributes"]["friendly_name"]
        == "Family",
        60, what="name taken back from the server",
    )  # fmt: skip
    record = hass.ws_result(
        {"type": "config/entity_registry/get", "entity_id": "calendar.iven"}
    )
    assert record["name"] is None
    assert record["original_name"] == "Family"

    wait_for(lambda: hass.entry_state(entry) == "loaded", what="reload")
    since = hass.state("calendar.iven")["last_changed"]
    polls = _home_reads(radicale)
    wait_for(lambda: _home_reads(radicale) >= polls + 2, 180, 5, "two more polls")
    assert hass.state("calendar.iven")["last_changed"] == since
    assert radicale.calendar("iven").get_display_name() == "Family"
    assert hass.problems() == []
