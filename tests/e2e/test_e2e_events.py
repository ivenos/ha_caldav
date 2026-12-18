"""Events and series written and read through a real Home Assistant."""

from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, date, datetime
import re
from typing import Any
from zoneinfo import ZoneInfo

from icalendar import Calendar as ICalendar, Event as ICalEvent
import pytest

from tests.e2e.harness import (
    USERNAME,
    HomeAssistant,
    Radicale,
    ServiceError,
    docker,
    wait_for,
)

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(900)]

BERLIN = ZoneInfo("Europe/Berlin")
NEW_YORK = ZoneInfo("America/New_York")

BERLIN_WITHOUT_SUMMER = (
    "BEGIN:VTIMEZONE\r\nTZID:Europe/Berlin\r\nBEGIN:STANDARD\r\n"
    "DTSTART:19701025T030000\r\nTZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\n"
    "END:STANDARD\r\nEND:VTIMEZONE\r\n"
)
WINTER = (
    "BEGIN:VEVENT\r\nUID:winter\r\nDTSTAMP:20260901T000000Z\r\n"
    "DTSTART;TZID=Europe/Berlin:20271201T090000\r\n"
    "DTEND;TZID=Europe/Berlin:20271201T100000\r\nSUMMARY:Winter\r\nEND:VEVENT\r\n"
)
SUMMER = (
    "BEGIN:VEVENT\r\nUID:summer\r\nDTSTAMP:20260901T000000Z\r\n"
    "DTSTART;TZID=Europe/Berlin:20270706T090000\r\n"
    "DTEND;TZID=Europe/Berlin:20270706T100000\r\nSUMMARY:Dentist\r\nEND:VEVENT\r\n"
)
WEEKLY = (
    "BEGIN:VEVENT\r\nUID:weekly\r\nDTSTAMP:20260901T000000Z\r\n"
    "DTSTART:20270707T070000Z\r\nDTEND:20270707T073000Z\r\n"
    "RRULE:FREQ=WEEKLY;COUNT=3\r\nSUMMARY:Standup\r\nEND:VEVENT\r\n"
)

ESCAPED_EVENT = "\r\n".join(
    [
        "BEGIN:VEVENT",
        "UID:escaped",
        "DTSTAMP:20270101T000000Z",
        "DTSTART:20270706T070000Z",
        "DTEND:20270706T080000Z",
        r"SUMMARY:Backup to \\\\nas\\new",
        r"DESCRIPTION;LANGUAGE=de:Copy to C:\\New",
        "X-ALT-DESC;FMTTYPE=text/html:<p>Copy</p>",
        r'LOCATION;ALTREP="https://example.com/room":Room \\nas',
        "GEO:52.520008;13.404954",
        "END:VEVENT",
        "",
    ]
)
ESCAPED_TODO = "\r\n".join(
    [
        "BEGIN:VTODO",
        "UID:escaped-todo",
        "DTSTAMP:20270101T000000Z",
        "SUMMARY:Milk",
        r"DESCRIPTION;LANGUAGE=de:Copy to C:\\New",
        "X-ALT-DESC;FMTTYPE=text/html:<p>Copy</p>",
        "END:VTODO",
        "",
    ]
)


def _settled(read: Callable[[], Any], expected: Any, timeout: float = 30) -> Any:
    """Poll read until it returns expected or time runs out, and return its value."""
    last = None

    def check() -> bool:
        nonlocal last
        last = read()
        return last == expected

    with suppress(TimeoutError):
        wait_for(check, timeout)
    return last


def _panel(hass: HomeAssistant, entity_id: str, start: str, end: str) -> list[dict]:
    """The events the calendar panel gets for a window, sorted by start."""
    events = hass.get(f"/api/calendars/{entity_id}?start={start}&end={end}")
    return sorted(events, key=lambda event: _moment(event["start"]))


def _moment(value: dict) -> datetime:
    if "dateTime" in value:
        return datetime.fromisoformat(value["dateTime"])
    return datetime.combine(date.fromisoformat(value["date"]), datetime.min.time(), UTC)


def _shown(hass: HomeAssistant, entity_id: str, start: str, end: str) -> list[tuple]:
    """Summary and start of each event the panel shows, starts as instants."""
    return [
        (event["summary"], _moment(event["start"]))
        for event in _panel(hass, entity_id, start, end)
    ]


def _search(hass: HomeAssistant, entity_id: str, **data: Any) -> list[dict]:
    response = hass.call(
        "ha_caldav.search_events", {"entity_id": entity_id, **data}, response=True
    )
    return response[entity_id]["events"]


def _stored(radicale: Radicale, slug: str, uid: str) -> ICalEvent:
    """The master event of an item as the server holds it."""
    item = radicale.calendar(slug).get_object_by_uid(uid)
    events = ICalendar.from_ical(item.data).walk("VEVENT")
    return next(event for event in events if "RECURRENCE-ID" not in event)


def _editor(hass: HomeAssistant, command: str, **data: Any) -> None:
    hass.ws_result({"type": f"calendar/event/{command}", **data})


def _create(
    hass: HomeAssistant, summary: str, start: str, end: str, **extra: Any
) -> None:
    hass.call(
        "ha_caldav.create_event",
        {
            "entity_id": "calendar.work",
            "summary": summary,
            "start_date_time": start,
            "end_date_time": end,
            **extra,
        },
    )


def _put(radicale: Radicale, slug: str, name: str, body: str) -> None:
    """Store an item as another app wrote it, byte for byte."""
    text = f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//e2e//EN\r\n{body}"
    radicale.client().put(
        f"{radicale.url}{USERNAME}/{slug}/{name}",
        text + "END:VCALENDAR\r\n",
        {"Content-Type": "text/calendar"},
    )


def test_deleting_an_occurrence_the_rest_of_a_series_or_a_whole_event(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("work", "Work", ("VEVENT",))
    hass.add_entry()
    _create(
        hass,
        "Standup",
        "2027-03-01T09:00:00Z",
        "2027-03-01T09:15:00Z",
        rrule="FREQ=WEEKLY;COUNT=4",
    )
    _create(hass, "Dentist", "2027-03-03T10:00:00Z", "2027-03-03T11:00:00Z")
    standup = _search(hass, "calendar.work", text="Standup")[0]["uid"]
    dentist = _search(hass, "calendar.work", text="Dentist")[0]["uid"]

    def shown() -> list[tuple]:
        return _shown(
            hass, "calendar.work", "2027-02-01T00:00:00Z", "2027-05-01T00:00:00Z"
        )

    def at(day: int, hour: int = 9) -> datetime:
        return datetime(2027, 3, day, hour, tzinfo=UTC)

    hass.call(
        "ha_caldav.delete_event",
        {
            "entity_id": "calendar.work",
            "uid": standup,
            "recurrence_id": "2027-03-08T09:00:00+00:00",
        },
    )
    expected = [
        ("Standup", at(1)),
        ("Dentist", at(3, 10)),
        ("Standup", at(15)),
        ("Standup", at(22)),
    ]
    assert _settled(shown, expected) == expected

    hass.call(
        "ha_caldav.delete_event",
        {
            "entity_id": "calendar.work",
            "uid": standup,
            "recurrence_id": "2027-03-15T09:00:00+00:00",
            "recurrence_range": "THISANDFUTURE",
        },
    )
    expected = [("Standup", at(1)), ("Dentist", at(3, 10))]
    assert _settled(shown, expected) == expected

    with pytest.raises(ServiceError, match="recurrence_range needs recurrence_id"):
        hass.call(
            "ha_caldav.delete_event",
            {
                "entity_id": "calendar.work",
                "uid": dentist,
                "recurrence_range": "THISANDFUTURE",
            },
        )
    assert shown() == expected

    hass.call("ha_caldav.delete_event", {"entity_id": "calendar.work", "uid": dentist})
    expected = [("Standup", at(1))]
    assert _settled(shown, expected) == expected
    assert len(radicale.calendar("work").get_events()) == 1

    with pytest.raises(ServiceError, match="That item is not on the server"):
        hass.call(
            "ha_caldav.delete_event", {"entity_id": "calendar.work", "uid": "nope"}
        )
    assert hass.problems("That item is not on the server") == []


def test_the_calendar_editor_changes_a_series_from_one_of_its_occurrences(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    hass.set_time_zone("Europe/Berlin")
    radicale.make_calendar("iven", "Iven")
    hass.add_entry()

    def starts() -> list[str]:
        events = _panel(
            hass, "calendar.iven", "2027-10-01T00:00:00Z", "2027-11-30T00:00:00Z"
        )
        return [event["start"]["dateTime"] for event in events]

    _editor(
        hass,
        "create",
        entity_id="calendar.iven",
        event={
            "summary": "Standup",
            "dtstart": "2027-10-04T09:00:00+02:00",
            "dtend": "2027-10-04T10:00:00+02:00",
            "rrule": "FREQ=WEEKLY;UNTIL=20271101T080000",
        },
    )
    expected = [
        "2027-10-04T09:00:00+02:00",
        "2027-10-11T09:00:00+02:00",
        "2027-10-18T09:00:00+02:00",
        "2027-10-25T09:00:00+02:00",
        "2027-11-01T09:00:00+01:00",
    ]
    assert _settled(starts, expected) == expected
    occurrences = _panel(
        hass, "calendar.iven", "2027-10-01T00:00:00Z", "2027-11-30T00:00:00Z"
    )
    uid = occurrences[0]["uid"]
    assert _stored(radicale, "iven", uid)["RRULE"]["UNTIL"] == [
        datetime(2027, 11, 1, 8, tzinfo=UTC)
    ]

    _editor(
        hass,
        "delete",
        entity_id="calendar.iven",
        uid=uid,
        recurrence_id=occurrences[1]["recurrence_id"],
    )
    expected = [expected[0], *expected[2:]]
    assert _settled(starts, expected) == expected

    _editor(
        hass,
        "update",
        entity_id="calendar.iven",
        uid=uid,
        recurrence_id=occurrences[0]["recurrence_id"],
        recurrence_range="THISANDFUTURE",
        event={
            "summary": "Standup",
            "dtstart": "2027-10-04T10:00:00+02:00",
            "dtend": "2027-10-04T11:00:00+02:00",
            "rrule": "FREQ=WEEKLY;BYDAY=MO;UNTIL=20271101T090000",
        },
    )
    expected = [
        "2027-10-04T10:00:00+02:00",
        "2027-10-18T10:00:00+02:00",
        "2027-10-25T10:00:00+02:00",
        "2027-11-01T10:00:00+01:00",
    ]
    assert _settled(starts, expected) == expected
    stored = _stored(radicale, "iven", uid)
    assert stored["RRULE"]["UNTIL"] == [datetime(2027, 11, 1, 9, tzinfo=UTC)]
    assert [day.dt for day in stored["EXDATE"].dts] == [
        datetime(2027, 10, 11, 8, tzinfo=UTC)
    ]

    third = _panel(
        hass, "calendar.iven", "2027-10-01T00:00:00Z", "2027-11-30T00:00:00Z"
    )[2]
    _editor(
        hass,
        "update",
        entity_id="calendar.iven",
        uid=uid,
        recurrence_id=third["recurrence_id"],
        recurrence_range="THISANDFUTURE",
        event={
            "summary": "Standup",
            "dtstart": "2027-10-25T10:00:00+02:00",
            "dtend": "2027-10-25T11:00:00+02:00",
        },
    )
    expected = expected[:3]
    assert _settled(starts, expected) == expected

    found = _search(
        hass,
        "calendar.iven",
        text="Standup",
        start="2027-10-01T00:00:00+02:00",
        end="2027-11-30T00:00:00+01:00",
    )
    assert sorted((event["start"], event["recurrence_id"]) for event in found) == [
        ("2027-10-04T10:00:00+02:00", "2027-10-04 10:00:00+02:00"),
        ("2027-10-18T10:00:00+02:00", "2027-10-18 10:00:00+02:00"),
        ("2027-10-25T10:00:00+02:00", None),
    ]
    assert hass.problems() == []


def test_the_calendar_editor_keeps_a_moved_occurrence_while_the_series_changes(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    hass.set_time_zone("Europe/Berlin")
    radicale.make_calendar("iven", "Iven")
    hass.add_entry()

    def panel() -> list[dict]:
        return _panel(
            hass, "calendar.iven", "2027-10-01T00:00:00Z", "2028-01-31T00:00:00Z"
        )

    def starts() -> list[str]:
        return [event["start"]["dateTime"][5:16] for event in panel()]

    def at(start: str) -> dict:
        return next(
            event for event in panel() if event["start"]["dateTime"].startswith(start)
        )

    def edit(start: str, event: dict, **extra: Any) -> None:
        occurrence = at(start)
        _editor(
            hass,
            "update",
            entity_id="calendar.iven",
            uid=occurrence["uid"],
            recurrence_id=occurrence["recurrence_id"],
            event={"summary": "Standup", **event},
            **extra,
        )

    _editor(
        hass,
        "create",
        entity_id="calendar.iven",
        event={
            "summary": "Standup",
            "dtstart": "2027-10-04T09:00:00+02:00",
            "dtend": "2027-10-04T10:00:00+02:00",
            "rrule": "FREQ=WEEKLY;UNTIL=20271101T080000",
        },
    )
    expected = [
        "10-04T09:00",
        "10-11T09:00",
        "10-18T09:00",
        "10-25T09:00",
        "11-01T09:00",
    ]
    assert _settled(starts, expected) == expected

    edit(
        "2027-10-11T09:00",
        {"dtstart": "2027-10-11T14:00:00+02:00", "dtend": "2027-10-11T15:00:00+02:00"},
    )
    third = at("2027-10-18T09:00")
    _editor(
        hass,
        "delete",
        entity_id="calendar.iven",
        uid=third["uid"],
        recurrence_id=third["recurrence_id"],
    )
    expected = ["10-04T09:00", "10-11T14:00", "10-25T09:00", "11-01T09:00"]
    assert _settled(starts, expected) == expected

    edit(
        "2027-10-04T09:00",
        {
            "dtstart": "2027-10-04T09:00:00+02:00",
            "dtend": "2027-10-04T10:00:00+02:00",
            "rrule": "FREQ=WEEKLY;BYDAY=MO;UNTIL=20271206T080000",
        },
        recurrence_range="THISANDFUTURE",
    )
    mondays = ["11-08T09:00", "11-15T09:00", "11-22T09:00", "11-29T09:00"]
    expected = [*expected, *mondays, "12-06T09:00"]
    assert _settled(starts, expected) == expected

    edit(
        "2027-11-01T09:00",
        {
            "dtstart": "2027-11-02T09:00:00+01:00",
            "dtend": "2027-11-02T10:00:00+01:00",
            "rrule": "FREQ=WEEKLY;BYDAY=TU;UNTIL=20271207T080000",
        },
        recurrence_range="THISANDFUTURE",
    )
    tuesdays = [f"{day}T09:00" for day in ("11-02", "11-09", "11-16", "11-23")]
    tuesdays += ["11-30T09:00", "12-07T09:00"]
    expected = ["10-04T09:00", "10-11T14:00", "10-25T09:00", *tuesdays]
    assert _settled(starts, expected) == expected

    edit(
        "2027-10-11T14:00",
        {"dtstart": "2027-10-11T14:00:00+02:00", "dtend": "2027-10-11T15:00:00+02:00"},
        recurrence_range="THISANDFUTURE",
    )
    expected = ["10-04T09:00", "10-11T14:00", *tuesdays]
    assert _settled(starts, expected) == expected
    assert not at("2027-10-11T14:00").get("rrule")
    assert hass.problems() == []


def test_the_actions_stay_and_the_account_retries_when_the_server_is_down_at_start(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("iven", "Iven")
    entry = hass.add_entry()

    docker("stop", radicale.name)
    hass.restart()
    wait_for(lambda: hass.entry_state(entry) == "setup_retry", 120, 2, "retry")
    services = {item["domain"]: item["services"] for item in hass.get("/api/services")}
    assert "create_event" in services.get("ha_caldav", {})

    docker("start", radicale.name)
    wait_for(lambda: hass.entry_state(entry) == "loaded", 300, 5, "loaded again")
    assert hass.state("calendar.iven")["state"] == "off"
    assert hass.problems() == []


def test_an_event_in_another_time_zone_keeps_attachments_and_alarms(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    hass.set_time_zone("Europe/Berlin")
    radicale.make_calendar("iven", "Iven")
    docker(
        "exec", hass.name, "sh", "-c",
        "mkdir -p /config/www && echo 'hello world' > /config/www/note.txt",
    )  # fmt: skip
    hass.add_entry()

    hass.call(
        "ha_caldav.create_event",
        {
            "entity_id": "calendar.iven",
            "summary": "Call",
            "start_date_time": "2027-11-08 09:00:00",
            "end_date_time": "2027-11-08 10:00:00",
            "time_zone": "America/New_York",
            "rrule": "FREQ=WEEKLY;COUNT=3",
            "status": "tentative",
            "attachments": [
                "https://example.com/agenda.pdf",
                {"path": "/config/www/note.txt", "media_type": "text/plain"},
            ],
            "alarms": [15, {"at": "2027-11-07 18:00:00", "action": "audio"}],
        },
    )
    found = _search(
        hass, "calendar.iven", start="2027-11-01 00:00:00", end="2027-11-30 00:00:00"
    )
    assert [event["start"] for event in found] == [
        "2027-11-08T15:00:00+01:00",
        "2027-11-15T15:00:00+01:00",
        "2027-11-22T15:00:00+01:00",
    ]
    first = found[0]
    shown = _panel(
        hass, "calendar.iven", "2027-11-08T00:00:00Z", "2027-11-09T00:00:00Z"
    )
    assert [(event["start"], event["rrule"]) for event in shown] == [
        ({"dateTime": "2027-11-08T15:00:00+01:00"}, "FREQ=WEEKLY;COUNT=3")
    ]
    assert first["status"] == "TENTATIVE"
    assert first["alarms"] == [
        {"minutes_before": 15, "action": "DISPLAY", "description": "Reminder"},
        {"at": "2027-11-07T18:00:00+01:00", "action": "AUDIO"},
    ]
    stored = _stored(radicale, "iven", first["uid"])
    assert stored["DTSTART"].params["TZID"] == "America/New_York"
    assert stored["DTSTART"].dt == datetime(2027, 11, 8, 9, tzinfo=NEW_YORK)
    link, note = stored["ATTACH"]
    assert link == "https://example.com/agenda.pdf"
    assert note.params["FMTTYPE"] == "text/plain"
    assert note.params["FILENAME"] == "note.txt"
    assert note == "aGVsbG8gd29ybGQK"
    assert sorted(
        str(alarm["TRIGGER"].to_ical(), "ascii") for alarm in stored.walk("VALARM")
    ) == [
        "-PT15M",
        "20271107T170000Z",
    ]

    hass.call(
        "ha_caldav.create_event",
        {
            "entity_id": "calendar.iven",
            "summary": "Offset",
            "start_date_time": "2027-11-11T09:00:00+01:00",
            "end_date_time": "2027-11-11T10:00:00+01:00",
        },
    )
    offset = _stored(
        radicale, "iven", _search(hass, "calendar.iven", text="Offset")[0]["uid"]
    )
    assert offset["DTSTART"].params["TZID"] == "Europe/Berlin"
    assert offset["DTSTART"].dt == datetime(2027, 11, 11, 9, tzinfo=BERLIN)

    hass.call(
        "ha_caldav.delete_event",
        {
            "entity_id": "calendar.iven",
            "uid": first["uid"],
            "recurrence_id": "2027-11-15T09:00:00-05:00",
        },
    )
    hass.call(
        "ha_caldav.update_event",
        {
            "entity_id": "calendar.iven",
            "uid": first["uid"],
            "start_date": "2027-11-08",
            "end_date": "2027-11-09",
        },
    )
    found = _search(
        hass,
        "calendar.iven",
        text="Call",
        start="2027-11-01 00:00:00",
        end="2027-11-30 00:00:00",
    )
    assert [(event["start"], event["end"]) for event in found] == [
        ("2027-11-08", "2027-11-09"),
        ("2027-11-22", "2027-11-23"),
    ]
    stored = _stored(radicale, "iven", first["uid"])
    assert [day.dt for day in stored["EXDATE"].dts] == [date(2027, 11, 15)]

    bad = {
        "entity_id": "calendar.iven",
        "summary": "Bad",
        "start_date_time": "2027-11-08 09:00:00",
        "end_date_time": "2027-11-08 10:00:00",
    }
    with pytest.raises(ServiceError, match="not allowed to read /etc/passwd"):
        hass.call(
            "ha_caldav.create_event", {**bad, "attachments": [{"path": "/etc/passwd"}]}
        )
    with pytest.raises(ServiceError, match="Mars/Base is not a time zone"):
        hass.call("ha_caldav.create_event", {**bad, "time_zone": "Mars/Base"})
    assert _search(hass, "calendar.iven", text="Bad") == []
    assert hass.problems("/etc/passwd", "Mars/Base") == []


def test_a_time_zone_without_summer_time_from_another_app_moves_no_other_event(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    hass.set_time_zone("Europe/Berlin")
    radicale.make_calendar("iven", "Iven")
    _put(radicale, "iven", "a-winter.ics", BERLIN_WITHOUT_SUMMER + WINTER)
    _put(radicale, "iven", "b-summer.ics", SUMMER)
    _put(radicale, "iven", "c-weekly.ics", WEEKLY)
    hass.add_entry()

    assert hass.state("calendar.iven")["state"] == "off"
    events = _panel(
        hass, "calendar.iven", "2027-06-01T00:00:00Z", "2027-12-31T00:00:00Z"
    )
    assert [(event["summary"], event["start"]["dateTime"]) for event in events] == [
        ("Dentist", "2027-07-06T09:00:00+02:00"),
        ("Standup", "2027-07-07T09:00:00+02:00"),
        ("Standup", "2027-07-14T09:00:00+02:00"),
        ("Standup", "2027-07-21T09:00:00+02:00"),
        ("Winter", "2027-12-01T09:00:00+01:00"),
    ]
    assert hass.problems() == []


def _lines(radicale: Radicale, slug: str, name: str) -> list[str]:
    """The lines of an item as the server holds it, folds joined."""
    body = radicale.client().request(f"{radicale.url}{USERNAME}/{slug}/{name}").raw
    return re.sub(r"\r?\n[ \t]", "", body).splitlines()


def test_escaped_texts_keep_their_language_and_copies_when_something_else_changes(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("iven", "Iven")
    _put(radicale, "iven", "escaped.ics", ESCAPED_EVENT)
    _put(radicale, "iven", "escaped-todo.ics", ESCAPED_TODO)
    hass.add_entry()
    [event] = _panel(
        hass, "calendar.iven", "2027-07-06T00:00:00Z", "2027-07-07T00:00:00Z"
    )
    texts = (event["summary"], event["description"], event["location"])
    assert texts == (r"Backup to \\nas\new", r"Copy to C:\New", r"Room \nas")

    _editor(
        hass,
        "update",
        entity_id="calendar.iven",
        uid=event["uid"],
        event={
            "summary": event["summary"],
            "dtstart": "2027-07-06T08:00:00+00:00",
            "dtend": "2027-07-06T09:00:00+00:00",
            "description": event["description"],
            "location": event["location"],
        },
    )
    hass.call(
        "todo.update_item",
        {"entity_id": "todo.iven", "item": "Milk", "status": "completed"},
    )

    stored = _lines(radicale, "iven", "escaped.ics")
    assert "DTSTART:20270706T080000Z" in stored
    for line in ESCAPED_EVENT.splitlines()[5:10]:
        assert line in stored
    stored = _lines(radicale, "iven", "escaped-todo.ics")
    assert "STATUS:COMPLETED" in stored
    for line in ESCAPED_TODO.splitlines()[3:6]:
        assert line in stored
    [event] = _panel(
        hass, "calendar.iven", "2027-07-06T00:00:00Z", "2027-07-07T00:00:00Z"
    )
    assert (event["summary"], event["description"], event["location"]) == texts
    assert hass.problems() == []


CANCELED_TWICE = (
    "BEGIN:VEVENT\r\nUID:canceled\r\nDTSTAMP:20260901T000000Z\r\n"
    "DTSTART:20270301T090000Z\r\nDTEND:20270301T100000Z\r\n"
    "RRULE:FREQ=WEEKLY;COUNT=5\r\nEXDATE:20270301T090000Z,20270308T090000Z\r\n"
    "SUMMARY:Standup\r\nEND:VEVENT\r\n"
)
CALLED_OFF = (
    "BEGIN:VEVENT\r\nUID:called-off\r\nDTSTAMP:20260901T000000Z\r\n"
    "DTSTART:20270302T130000Z\r\nDTEND:20270302T140000Z\r\n"
    "RRULE:FREQ=WEEKLY;COUNT=3\r\nSUMMARY:Review\r\nEND:VEVENT\r\n"
) + "".join(
    "BEGIN:VEVENT\r\nUID:called-off\r\nDTSTAMP:20260901T000000Z\r\n"
    f"RECURRENCE-ID:202703{day}T130000Z\r\nDTSTART:202703{day}T130000Z\r\n"
    f"DTEND:202703{day}T140000Z\r\nSTATUS:CANCELLED\r\nSUMMARY:Review\r\n"
    "END:VEVENT\r\n"
    for day in ("02", "09")
)
ADDED_DATES = (
    "BEGIN:VEVENT\r\nUID:added\r\nDTSTAMP:20260901T000000Z\r\n"
    "DTSTART:20270301T090000Z\r\nDTEND:20270301T091500Z\r\n"
    "RRULE:FREQ=WEEKLY;COUNT=3\r\nRDATE:20270303T090000Z\r\n"
    "SUMMARY:Standup\r\nEND:VEVENT\r\n"
)
RANGED = (
    "BEGIN:VEVENT\r\nUID:ranged\r\nDTSTAMP:20260901T000000Z\r\n"
    "DTSTART:20270302T130000Z\r\nDTEND:20270302T140000Z\r\n"
    "RRULE:FREQ=WEEKLY;COUNT=3\r\nSUMMARY:Review\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:ranged\r\nDTSTAMP:20260901T000000Z\r\n"
    "RECURRENCE-ID;RANGE=THISANDFUTURE:20270309T130000Z\r\n"
    "DTSTART:20270309T150000Z\r\nDTEND:20270309T160000Z\r\n"
    "SUMMARY:Review later\r\nEND:VEVENT\r\n"
)


def test_a_series_changed_from_a_canceled_date_with_none_before_stays_one_event(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("iven", "Iven")
    _put(radicale, "iven", "canceled.ics", CANCELED_TWICE)
    _put(radicale, "iven", "called-off.ics", CALLED_OFF)
    hass.add_entry()

    def shown() -> list[tuple]:
        return _shown(
            hass, "calendar.iven", "2027-02-01T00:00:00Z", "2027-05-01T00:00:00Z"
        )

    def at(day: int, hour: int = 9) -> datetime:
        return datetime(2027, 3, day, hour, tzinfo=UTC)

    def uids() -> list[str]:
        return sorted(
            str(item.icalendar_component["UID"])
            for item in radicale.calendar("iven").get_events()
        )

    review = ("Review", at(16, 13))
    assert shown() == [
        ("Standup", at(15)),
        review,
        ("Standup", at(22)),
        ("Standup", at(29)),
    ]

    hass.call(
        "ha_caldav.update_event",
        {
            "entity_id": "calendar.iven",
            "uid": "canceled",
            "recurrence_id": "2027-03-08T09:00:00+00:00",
            "recurrence_range": "THISANDFUTURE",
            "summary": "Renamed",
        },
    )
    expected = [("Renamed", at(15)), review, ("Renamed", at(22)), ("Renamed", at(29))]
    assert _settled(shown, expected) == expected
    assert uids() == ["called-off", "canceled"]

    _editor(
        hass,
        "update",
        entity_id="calendar.iven",
        uid="canceled",
        recurrence_id="2027-03-08 09:00:00+00:00",
        recurrence_range="THISANDFUTURE",
        event={
            "summary": "Renamed",
            "dtstart": "2027-03-08T10:00:00+00:00",
            "dtend": "2027-03-08T11:00:00+00:00",
            "rrule": "FREQ=WEEKLY;COUNT=5;BYDAY=MO",
        },
    )
    expected = [
        ("Renamed", at(15, 10)),
        review,
        ("Renamed", at(22, 10)),
        ("Renamed", at(29, 10)),
    ]
    assert _settled(shown, expected) == expected
    assert uids() == ["called-off", "canceled"]

    hass.call(
        "ha_caldav.delete_event",
        {
            "entity_id": "calendar.iven",
            "uid": "called-off",
            "recurrence_id": "2027-03-09T13:00:00+00:00",
            "recurrence_range": "THISANDFUTURE",
        },
    )
    expected = expected[:1] + expected[2:]
    assert _settled(shown, expected) == expected
    assert uids() == ["canceled"]
    assert hass.problems() == []


def test_a_series_created_on_other_days_than_its_start_begins_on_the_first(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("work", "Work", ("VEVENT",))
    hass.add_entry()
    _editor(
        hass,
        "create",
        entity_id="calendar.work",
        event={
            "summary": "Dialog",
            "dtstart": "2027-03-01T09:00:00+00:00",
            "dtend": "2027-03-01T10:00:00+00:00",
            "rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=WE",
        },
    )
    _create(
        hass,
        "Action",
        "2027-03-01T11:00:00Z",
        "2027-03-01T12:00:00Z",
        rrule="FREQ=MONTHLY;COUNT=2;BYMONTHDAY=15",
    )

    def shown() -> list[tuple]:
        return _shown(
            hass, "calendar.work", "2027-02-01T00:00:00Z", "2027-05-01T00:00:00Z"
        )

    expected = sorted(
        [
            *(("Dialog", datetime(2027, 3, day, 9, tzinfo=UTC)) for day in (3, 10, 17)),
            *(
                ("Action", datetime(2027, month, 15, 11, tzinfo=UTC))
                for month in (3, 4)
            ),
        ],
        key=lambda item: item[1],
    )
    assert _settled(shown, expected) == expected


def test_the_editor_renames_or_deletes_a_series_another_app_added_to_but_not_more(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("work", "Work", ("VEVENT",))
    _put(radicale, "work", "added.ics", ADDED_DATES)
    _put(radicale, "work", "ranged.ics", RANGED)
    hass.add_entry()
    refused = ("dates another app added", "applies to all later dates")

    def panel() -> list[dict]:
        return _panel(
            hass, "calendar.work", "2027-02-01T00:00:00Z", "2027-05-01T00:00:00Z"
        )

    def shown() -> list[tuple]:
        return [(event["summary"], _moment(event["start"])) for event in panel()]

    def at(day: int, hour: int = 9) -> datetime:
        return datetime(2027, 3, day, hour, tzinfo=UTC)

    expected = [
        ("Standup", at(1)),
        ("Review", at(2, 13)),
        ("Standup", at(3)),
        ("Standup", at(8)),
        ("Review later", at(9, 15)),
        ("Standup", at(15)),
        ("Review later", at(16, 15)),
    ]
    assert _settled(shown, expected) == expected

    with pytest.raises(ServiceError, match=refused[0]):
        _editor(
            hass,
            "update",
            entity_id="calendar.work",
            uid="added",
            recurrence_id="2027-03-08 09:00:00+00:00",
            recurrence_range="THISANDFUTURE",
            event={
                "summary": "Standup",
                "dtstart": "2027-03-08T10:00:00+00:00",
                "dtend": "2027-03-08T10:15:00+00:00",
                "rrule": "FREQ=WEEKLY;COUNT=2",
            },
        )
    last = panel()[-1]
    with pytest.raises(ServiceError, match=refused[1]):
        _editor(
            hass,
            "delete",
            entity_id="calendar.work",
            uid=last["uid"],
            recurrence_id=last["recurrence_id"],
        )
    assert shown() == expected

    for first in (panel()[0], panel()[1]):
        _editor(
            hass,
            "update",
            entity_id="calendar.work",
            uid=first["uid"],
            recurrence_id=first["recurrence_id"],
            recurrence_range="THISANDFUTURE",
            event={
                "summary": "Renamed",
                "dtstart": first["start"]["dateTime"],
                "dtend": first["end"]["dateTime"],
                "rrule": first["rrule"],
            },
        )
    expected = [
        ("Renamed", at(1)),
        ("Renamed", at(2, 13)),
        ("Renamed", at(3)),
        ("Renamed", at(8)),
        ("Review later", at(9, 15)),
        ("Renamed", at(15)),
        ("Review later", at(16, 15)),
    ]
    assert _settled(shown, expected) == expected
    assert "RDATE" in _stored(radicale, "work", "added")
    ranged = radicale.calendar("work").get_object_by_uid("ranged").data
    assert "RANGE=THISANDFUTURE" in ranged

    first = panel()[0]
    _editor(
        hass,
        "delete",
        entity_id="calendar.work",
        uid=first["uid"],
        recurrence_id=first["recurrence_id"],
        recurrence_range="THISANDFUTURE",
    )
    expected = [
        ("Renamed", at(2, 13)),
        ("Review later", at(9, 15)),
        ("Review later", at(16, 15)),
    ]
    assert _settled(shown, expected) == expected
    assert [
        line for line in hass.problems() if not any(text in line for text in refused)
    ] == []
