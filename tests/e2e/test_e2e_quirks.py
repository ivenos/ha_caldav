"""Server quirks from user reports, imitated by Radicale or a proxy in front of it."""

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import time

import pytest

from tests.e2e.harness import HomeAssistant, Radicale, docker, wait_for

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(900)]

FRONT = "http://front.example.com:5232/"

LISTEN = """
import asyncio, json, sys, time
import aiohttp

async def main(token, steps):
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect("http://127.0.0.1:8123/api/websocket") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": token})
            assert (await ws.receive_json())["type"] == "auth_ok"
            pushes, results = [], {}

            async def read():
                async for raw in ws:
                    message = json.loads(raw.data)
                    if message["type"] == "event" and message["id"] == 1:
                        events = message["event"]["events"] or []
                        pushes.append(sorted(e["summary"] for e in events))
                    elif message["type"] == "result":
                        results[message["id"]] = message

            reader = asyncio.create_task(read())
            out = []
            for number, (command, expected) in enumerate(steps, 1):
                seen = len(pushes)
                await ws.send_json({"id": number, **command})
                deadline = time.monotonic() + 20
                while number not in results or (
                    expected is not None and expected not in pushes[seen:]
                ):
                    if time.monotonic() > deadline:
                        break
                    await asyncio.sleep(0.2)
                out.append({"result": results.get(number), "pushes": pushes[seen:]})
            reader.cancel()
            print(json.dumps(out))

asyncio.run(main(sys.argv[1], json.loads(sys.stdin.readline())))
"""

APPLE = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Apple Inc.//iOS 18.0//EN
CALSCALE:GREGORIAN
BEGIN:VEVENT
UID:{uid}
DTSTAMP:20261001T100000Z
DTSTART:{start:%Y%m%dT%H%M%SZ}
DTEND:{end:%Y%m%dT%H%M%SZ}
SUMMARY:{summary}
LOCATION:Somewhere 12\\, 04109 Leipzig
BEGIN:VALARM
ACTION:DISPLAY
DESCRIPTION:Reminder
TRIGGER:-PT30M
END:VALARM
END:VEVENT
END:VCALENDAR
"""


def _at(days: int, hour: int = 9) -> datetime:
    return (datetime.now(UTC) + timedelta(days=days)).replace(
        hour=hour, minute=0, second=0, microsecond=0
    )


def _create(hass: HomeAssistant, entity_id: str, summary: str, start: datetime):
    hass.call(
        "ha_caldav.create_event",
        {
            "entity_id": entity_id,
            "summary": summary,
            "start_date_time": start.isoformat(),
            "end_date_time": (start + timedelta(hours=1)).isoformat(),
        },
    )


def _uid(hass: HomeAssistant, entity_id: str, text: str) -> str:
    found = hass.call(
        "ha_caldav.search_events",
        {"entity_id": entity_id, "text": text},
        response=True,
    )
    return found[entity_id]["events"][0]["uid"]


def _summaries(radicale: Radicale, slug: str) -> list[str]:
    return sorted(
        str(event.icalendar_component["SUMMARY"])
        for event in radicale.calendar(slug).events()
    )


def _description(radicale: Radicale, slug: str, uid: str) -> str:
    event = radicale.calendar(slug).event_by_uid(uid)
    return str(event.icalendar_component.get("DESCRIPTION", ""))


def _proxy(prefix: str, hass: HomeAssistant, *modes: str) -> str:
    name = f"{prefix}-proxy"
    docker(
        "create", "--name", name, "--network", prefix,
        "--network-alias", "front.example.com", "--network-alias", "shard.example.com",
        "python:3.14-slim", "python3", "-u", "/proxy.py", *modes,
    )  # fmt: skip
    docker("cp", str(Path(__file__).with_name("proxies.py")), f"{name}:/proxy.py")
    docker("start", name)
    probe = f"import urllib.request; urllib.request.urlopen({FRONT!r}, timeout=5)"
    wait_for(lambda: docker("exec", hass.name, "python3", "-c", probe) == "", 30)
    return name


def _requests(proxy: str) -> list[list[str]]:
    return [
        line.split()[1:]
        for line in docker("logs", proxy).splitlines()
        if line.startswith("REQ ")
    ]


def _listen(hass: HomeAssistant, steps: list[tuple[dict, list[str] | None]]):
    out = docker(
        "exec", "-i", hass.name, "python3", "-c", LISTEN, hass.token,
        stdin=json.dumps(steps) + "\n",
    )  # fmt: skip
    return json.loads(out)


def test_events_another_app_edited_can_still_be_changed_and_deleted(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("work", "Work", ("VEVENT",))
    entry = hass.add_entry()
    _create(hass, "calendar.work", "Near", _at(2))
    _create(hass, "calendar.work", "Far", _at(30))
    near, far = _uid(hass, "calendar.work", "Near"), _uid(hass, "calendar.work", "Far")
    hass.call(
        "calendar.get_events",
        {
            "entity_id": "calendar.work",
            "start_date_time": _at(-1, 0).isoformat(),
            "end_date_time": _at(60, 0).isoformat(),
        },
        response=True,
    )
    for uid in (near, far):
        event = radicale.calendar("work").event_by_uid(uid)
        event.data = event.data.replace("SUMMARY:", "SUMMARY:Phone ")
        event.save()

    for attempt in range(3):
        uid = _uid(hass, "calendar.work", "Far")
        hass.call(
            "ha_caldav.update_event",
            {"entity_id": "calendar.work", "uid": uid, "description": f"far {attempt}"},
        )
    assert _description(radicale, "work", far) == "far 2"
    hass.call("ha_caldav.delete_event", {"entity_id": "calendar.work", "uid": far})
    assert _summaries(radicale, "work") == ["Phone Near"]

    for attempt in range(2):
        uid = _uid(hass, "calendar.work", "Near")
        hass.call(
            "ha_caldav.update_event",
            {
                "entity_id": "calendar.work",
                "uid": uid,
                "description": f"near {attempt}",
            },
        )
    assert _description(radicale, "work", near) == "near 1"
    hass.call("homeassistant.reload_config_entry", {"entry_id": entry})
    wait_for(lambda: hass.entry_state(entry) == "loaded", what="reload")
    hass.call(
        "ha_caldav.update_event",
        {"entity_id": "calendar.work", "uid": near, "description": "after reload"},
    )
    assert _description(radicale, "work", near) == "after reload"
    assert hass.problems() == []


def test_the_calendar_view_gets_each_write_pushed(home_assistant, radicale) -> None:
    hass = home_assistant
    radicale.make_calendar("work", "Work", ("VEVENT",))
    hass.add_entry()
    day = _at(1)
    subscribe = {
        "type": "calendar/event/subscribe",
        "entity_id": "calendar.work",
        "start": _at(-1, 0).isoformat(),
        "end": _at(30, 0).isoformat(),
    }
    if not hass.ws(subscribe)[0]["success"]:
        pytest.skip("This Home Assistant has no calendar/event/subscribe")
    panel = {
        "summary": "Panel",
        "dtstart": day.isoformat(),
        "dtend": (day + timedelta(hours=1)).isoformat(),
    }
    created = _listen(
        hass,
        [
            (subscribe, []),
            (
                {
                    "type": "calendar/event/create",
                    "entity_id": "calendar.work",
                    "event": panel,
                },
                ["Panel"],
            ),
            (
                {
                    "type": "call_service",
                    "domain": "ha_caldav",
                    "service": "create_event",
                    "service_data": {
                        "entity_id": "calendar.work",
                        "summary": "Service",
                        "start_date_time": (day + timedelta(hours=2)).isoformat(),
                        "end_date_time": (day + timedelta(hours=3)).isoformat(),
                    },
                },
                ["Panel", "Service"],
            ),
        ],
    )
    assert [step["result"]["success"] for step in created] == [True] * 3
    assert ["Panel"] in created[1]["pushes"]
    assert ["Panel", "Service"] in created[2]["pushes"]

    uid = _uid(hass, "calendar.work", "Panel")
    changed = _listen(
        hass,
        [
            (subscribe, ["Panel", "Service"]),
            (
                {
                    "type": "calendar/event/update",
                    "entity_id": "calendar.work",
                    "uid": uid,
                    "event": {**panel, "summary": "Panel renamed"},
                },
                ["Panel renamed", "Service"],
            ),
            (
                {
                    "type": "calendar/event/delete",
                    "entity_id": "calendar.work",
                    "uid": uid,
                },
                ["Service"],
            ),
        ],
    )
    assert [step["result"]["success"] for step in changed] == [True] * 3
    assert ["Panel renamed", "Service"] in changed[1]["pushes"]
    assert ["Service"] in changed[2]["pushes"]
    assert hass.problems() == []


def test_a_calendar_home_on_another_host_is_read_and_written_there(
    prefix, home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("home", "Home", ("VEVENT",))
    radicale.make_calendar("empty", "Empty", ("VEVENT",))
    radicale.calendar("home").save_event(
        APPLE.format(uid="dentist", start=_at(1), end=_at(1, 10), summary="Dentist")
    )
    proxy = _proxy(prefix, hass, "shard")
    hass.add_entry(url=FRONT)
    for entity_id in ("calendar.home", "calendar.empty"):
        assert hass.state(entity_id)["state"] != "unavailable"
    events = hass.call(
        "calendar.get_events",
        {
            "entity_id": "calendar.home",
            "start_date_time": _at(0, 0).isoformat(),
            "end_date_time": _at(3, 0).isoformat(),
        },
        response=True,
    )
    assert [e["summary"] for e in events["calendar.home"]["events"]] == ["Dentist"]

    _create(hass, "calendar.home", "Split", _at(2))
    uid = _uid(hass, "calendar.home", "Split")
    hass.call(
        "ha_caldav.update_event",
        {"entity_id": "calendar.home", "uid": uid, "description": "moved"},
    )
    assert _description(radicale, "home", uid) == "moved"
    hass.call("ha_caldav.delete_event", {"entity_id": "calendar.home", "uid": uid})
    assert _summaries(radicale, "home") == ["Dentist"]

    hosts = {
        host
        for host, method, path, *_ in _requests(proxy)
        if method != "PROPFIND" and path.startswith("/jane/")
    }
    assert hosts == {"shard.example.com"}
    assert hass.problems() == []


def test_changes_by_uid_skip_reading_the_whole_calendar_where_uid_search_is_refused(
    prefix, home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("home", "Home", ("VEVENT",))
    dav = radicale.client()
    for number in range(5):
        start = datetime(2015, 1, 5 + number, 10, tzinfo=UTC)
        dav.put(
            f"{radicale.url}jane/home/imported-{number}.ics",
            APPLE.format(
                uid=f"SEED-{number}",
                start=start,
                end=start + timedelta(hours=1),
                summary=f"Old appointment {number}",
            ),
            {"Content-Type": "text/calendar; charset=utf-8"},
        )
    proxy = _proxy(prefix, hass, "shard", "refuse-uid")
    hass.add_entry(url=FRONT)

    _create(hass, "calendar.home", "Probe", _at(2))
    uid = _uid(hass, "calendar.home", "Probe")
    seen = len(_requests(proxy))
    hass.call(
        "ha_caldav.update_event",
        {"entity_id": "calendar.home", "uid": uid, "description": "changed"},
    )
    assert _description(radicale, "home", uid) == "changed"
    hass.call("ha_caldav.delete_event", {"entity_id": "calendar.home", "uid": uid})
    assert "Probe" not in _summaries(radicale, "home")
    asked = [kind for *_, kind, _ in _requests(proxy)[seen:]]
    assert "uid" in asked
    assert "everything" not in asked

    hass.call(
        "ha_caldav.update_event",
        {"entity_id": "calendar.home", "uid": "SEED-3", "description": "changed"},
    )
    assert _description(radicale, "home", "SEED-3") == "changed"
    hass.call("ha_caldav.delete_event", {"entity_id": "calendar.home", "uid": "SEED-3"})
    assert "Old appointment 3" not in _summaries(radicale, "home")
    assert hass.problems() == []


@pytest.mark.parametrize("mode", ["trickle", "trickle-length"])
def test_setup_finishes_when_the_delegation_lookup_never_ends(
    prefix, home_assistant, radicale, mode
) -> None:
    hass = home_assistant
    radicale.make_calendar("home", "Home", ("VEVENT",))
    proxy = _proxy(prefix, hass, mode)
    entry = hass.add_entry(url=FRONT)
    assert hass.state("calendar.home")["state"] != "unavailable"
    assert "trickled" in [kind for *_, kind, _ in _requests(proxy)]

    flow = hass.post("/api/config/config_entries/options/flow", {"handler": entry})
    started = time.monotonic()
    step = hass.post(
        f"/api/config/config_entries/options/flow/{flow['flow_id']}",
        {"next_step_id": "account"},
    )
    assert time.monotonic() - started < 50
    labels = [
        option["label"]
        for field in step["data_schema"]
        if field["name"] == "calendars"
        for option in field["selector"]["select"]["options"]
    ]
    assert labels == ["Home"]
    assert hass.problems() == []


def test_a_calendar_without_a_name_gets_one_without_asking_the_server_again(
    prefix, home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("named", "Named", ("VEVENT",))
    radicale.client().mkcalendar(f"{radicale.url}jane/nameless/")
    proxy = _proxy(prefix, hass, "unnamed")
    entry = hass.add_entry(url=FRONT)
    names = {
        entity_id: hass.state(entity_id)["attributes"]["friendly_name"]
        for entity_id in hass.entities()
        if entity_id.startswith(("calendar.", "todo."))
    }
    assert set(names.values()) == {"Named", "CalDAV"}, names

    def asked() -> int:
        return sum(
            method == "PROPFIND" and path == "/jane/nameless/"
            for _, method, path, *_ in _requests(proxy)
        )

    before = asked()
    for _ in range(3):
        hass.get("/api/states")
        hass.ws_result({"type": "config/entity_registry/list"})
    hass.get(f"/api/diagnostics/config_entry/{entry}")
    assert asked() == before
    assert hass.problems() == []
