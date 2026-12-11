"""Alarms that come due while a real Home Assistant runs, as automations see them."""

from datetime import UTC, datetime, timedelta
import json
import re
from zoneinfo import ZoneInfo

import pytest

from tests.e2e.harness import HomeAssistant, wait_for

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(900)]

ZONE = ZoneInfo("Europe/Berlin")
RECEIVED_TRIGGER_SINCE = (2026, 11)
LINE = re.compile(r"\[e2e\] E2E (\{.*\})")


def _ics(time: datetime) -> str:
    return time.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _local(time: datetime) -> str:
    return time.astimezone(ZONE).strftime("%Y-%m-%d %H:%M:%S")


def _alarm(trigger: str) -> str:
    return (
        "BEGIN:VALARM\r\nACTION:DISPLAY\r\nDESCRIPTION:x\r\n"
        f"TRIGGER{trigger}\r\nEND:VALARM\r\n"
    )


def _event(summary: str, start: datetime, extra: str = "") -> str:
    end = start + timedelta(minutes=30)
    return (
        f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//e2e//EN\r\nBEGIN:VEVENT\r\n"
        f"UID:{summary}\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:{summary}\r\n"
        f"DTSTART:{_ics(start)}\r\nDTEND:{_ics(end)}\r\n{extra}"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )


def _todo(summary: str, due: datetime, extra: str = "") -> str:
    return (
        f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//e2e//EN\r\nBEGIN:VTODO\r\n"
        f"UID:{summary}\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:{summary}\r\n"
        f"DUE:{_ics(due)}\r\n{extra}"
        "END:VTODO\r\nEND:VCALENDAR\r\n"
    )


def _automation(hass: HomeAssistant, name: str, trigger: dict, message: str) -> None:
    hass.post(
        f"/api/config/automation/config/{name}",
        {
            "alias": name,
            "triggers": [trigger],
            "conditions": [
                {
                    "condition": "template",
                    "value_template": "{{ trigger.platform != 'state' or "
                    "trigger.from_state is not none and trigger.to_state.state "
                    "not in ['unknown', 'unavailable'] }}",
                }
            ],
            "actions": [
                {
                    "action": "system_log.write",
                    "data": {"level": "warning", "logger": "e2e", "message": message},
                }
            ],
        },
    )
    wait_for(lambda: (hass.state(f"automation.{name}") or {}).get("state") == "on")


def _entity_automations(hass: HomeAssistant) -> dict[str, str]:
    """Automations on event.iven_reminders, the way the running version offers.

    Returns the automation that tells of each event type.
    """
    seen = (
        "E2E {{ {'via': '%s', 'type': trigger.to_state.attributes.event_type, "
        "'summary': trigger.to_state.attributes.summary} | tojson }}"
    )
    version = hass.get("/api/config")["version"].split(".")
    if (int(version[0]), int(version[1])) < RECEIVED_TRIGGER_SINCE:
        trigger = {"trigger": "state", "entity_id": "event.iven_reminders"}
        _automation(hass, "on_state", trigger, seen % "on_state")
        return dict.fromkeys(("event", "todo"), "on_state")
    for kind in ("event", "todo"):
        trigger = {
            "trigger": "event.received",
            "target": {"entity_id": "event.iven_reminders"},
            "options": {"event_type": [kind]},
        }
        _automation(hass, f"received_{kind}", trigger, seen % f"received_{kind}")
    return {"event": "received_event", "todo": "received_todo"}


def _seen(hass: HomeAssistant) -> list[dict]:
    """What the automations wrote, one entry per run."""
    return [json.loads(match[1]) for match in LINE.finditer(hass.logs())]


def _bus(hass: HomeAssistant) -> list[tuple[str, str]]:
    return [
        (run["entity_id"], run["summary"])
        for run in _seen(hass)
        if run["via"] == "on_bus"
    ]


def _entity(hass: HomeAssistant) -> list[tuple[str, str, str]]:
    return [
        (run["via"], run["type"], run["summary"])
        for run in _seen(hass)
        if run["via"] != "on_bus"
    ]


def test_alarms_of_events_and_to_dos_reach_automations(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    hass.set_time_zone("Europe/Berlin")
    via = _entity_automations(hass)
    _automation(
        hass,
        "on_bus",
        {"trigger": "event", "event_type": "ha_caldav_reminder"},
        "E2E {{ dict(trigger.event.data, via='on_bus') | tojson }}",
    )
    iven = radicale.make_calendar("iven", "Iven")
    tasks = radicale.make_calendar("tasks", "Tasks", ("VTODO",))
    now = datetime.now(ZONE).replace(microsecond=0)
    events_due = now + timedelta(seconds=90)
    todos_due = now + timedelta(seconds=120)
    start = events_due + timedelta(minutes=3)
    iven.add_event(_event("Soon", start, _alarm(":-PT3M")))
    iven.add_event(_event("Dropped", start, "STATUS:CANCELLED\r\n" + _alarm(":-PT3M")))
    iven.add_todo(
        _todo("Bins", todos_due + timedelta(minutes=2), _alarm(";RELATED=END:-PT2M"))
    )
    tasks.add_todo(
        _todo("Plants", todos_due + timedelta(minutes=2), _alarm(";RELATED=END:-PT2M"))
    )
    hass.add_entry()
    hass.call(
        "ha_caldav.create_event",
        {
            "entity_id": "calendar.iven",
            "summary": "Call",
            "start_date_time": _local(events_due + timedelta(minutes=2)),
            "end_date_time": _local(events_due + timedelta(minutes=30)),
            "alarms": [2],
        },
    )
    hass.call(
        "ha_caldav.create_todo",
        {
            "entity_id": "todo.iven",
            "item": "Post",
            "alarms": [{"at": _local(todos_due)}],
        },
    )
    assert datetime.now(ZONE) < events_due - timedelta(seconds=20), "setup too slow"

    assert hass.state("event.iven_reminders")["attributes"]["event_types"] == [
        "event",
        "todo",
    ]
    assert hass.state("event.tasks_reminders")["attributes"]["event_types"] == ["todo"]

    bus = [
        ("calendar.iven", "Call"),
        ("calendar.iven", "Soon"),
        ("todo.iven", "Bins"),
        ("todo.iven", "Post"),
        ("todo.tasks", "Plants"),
    ]
    entity = [
        (via["event"], "event", "Call"),
        (via["event"], "event", "Soon"),
        (via["todo"], "todo", "Bins"),
        (via["todo"], "todo", "Post"),
    ]
    wait_for(
        lambda: set(_bus(hass)) >= set(bus) and set(_entity(hass)) >= set(entity),
        300,
        5,
        "the reminders",
    )
    assert sorted(_bus(hass)) == bus
    assert sorted(_entity(hass)) == entity
    alarms = {run["summary"]: run["alarm"] for run in _seen(hass) if "alarm" in run}
    assert alarms["Call"]["minutes_before"] == 2
    assert alarms["Post"]["at"] == todos_due.isoformat()
    plants = hass.state("event.tasks_reminders")["attributes"]
    assert plants["event_type"] == "todo"
    assert plants["summary"] == "Plants"
    assert hass.problems() == []
