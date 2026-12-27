"""Tests against a real CalDAV server, skipped unless CALDAV_URL points at one."""

from datetime import UTC, date, datetime, timedelta
import os
from typing import NoReturn
from urllib.parse import urlparse

from caldav.lib.error import ReportError
import pytest
import pytest_socket

from custom_components.ha_caldav.api import (
    busy_periods,
    create_event,
    create_todo,
    delete_todos,
    move_todo,
    object_by_uid,
    update_todo,
)
from custom_components.ha_caldav.connection import (
    build_client,
    connection_kwargs,
    display_name,
)
from custom_components.ha_caldav.errors import Refused
from custom_components.ha_caldav.recurrence import delete_event, update_event

pytestmark = pytest.mark.live

URL = os.environ.get("CALDAV_URL")
USERNAME = os.environ.get("CALDAV_USERNAME", "admin")
PASSWORD = os.environ.get("CALDAV_PASSWORD", "")
EXPECTED = set(filter(None, os.environ.get("CALDAV_EXPECT", "").split(",")))

RANGE_START = datetime(2026, 7, 1, tzinfo=UTC)
RANGE_END = datetime(2026, 9, 1, tzinfo=UTC)
CALENDAR_NAME = "ha_caldav_live"


def missing(feature: str, reason: str) -> NoReturn:
    """Skip a test the server cannot run, and fail one it is known to run."""
    if feature in EXPECTED:
        pytest.fail(f"{reason}, but this server does {feature}")
    pytest.skip(reason)


def proves(*features: str) -> None:
    """Fail a test that worked with a feature the server is not expected to do."""
    if new := sorted(set(features) - EXPECTED):
        pytest.fail(
            f"this server now does {', '.join(new)}, so its expect list in "
            "tests/live-test.sh and the Compatibility table in the README need updating"
        )


def enable_sockets() -> None:
    """The Home Assistant harness blocks sockets before every test and allows only
    127.0.0.1; requests reusing a pooled connection hides that."""
    pytest_socket.enable_socket()
    host = urlparse(URL).hostname if URL else None
    pytest_socket.socket_allow_hosts(
        [h for h in (host, "127.0.0.1", "::1") if h], allow_unix_socket=True
    )


@pytest.fixture(scope="module", autouse=True)
def module_sockets():
    """Cover the setup of the module-scoped calendar fixture."""
    enable_sockets()
    return


@pytest.fixture(autouse=True)
def test_sockets(module_sockets):
    """Cover each test, which the harness starts with sockets blocked again."""
    enable_sockets()
    return


@pytest.fixture(scope="module")
def calendar(module_sockets):
    """Nextcloud rate-limits calendar creation ("Too many calendars created")."""
    if not URL:
        pytest.skip("CALDAV_URL is not set")
    client = build_client(URL, USERNAME, PASSWORD, connection_kwargs({}))
    principal = client.principal()
    for existing in principal.calendars():
        if display_name(existing) == CALENDAR_NAME:
            existing.delete()
    created = principal.make_calendar(name=CALENDAR_NAME)
    yield created
    # Teardown runs after the last test, so the block is back on by now.
    enable_sockets()
    created.delete()


@pytest.fixture(autouse=True)
def empty(test_sockets, calendar):
    for event in calendar.events():
        event.delete()
    for todo in calendar.todos(include_completed=True):
        todo.delete()
    return calendar


def todos(calendar) -> dict:
    from custom_components.ha_caldav.coordinator import to_todo

    found = {}
    for resource in calendar.search(todo=True, include_completed=True):
        if hasattr(resource.vobject_instance, "vtodo") and (
            item := to_todo(resource.vobject_instance.vtodo)
        ):
            found[item.summary] = item
    return found


def _expanded(calendar):
    """Yield every occurrence the way the coordinator reads a window."""
    from custom_components.ha_caldav.coordinator import occurrences

    for item in calendar.search(start=RANGE_START, end=RANGE_END, event=True):
        yield from occurrences(item, RANGE_START, RANGE_END)


def starts(calendar) -> list:
    found = []
    for vevent in _expanded(calendar):
        value = vevent.dtstart.value
        found.append(
            value
            if isinstance(value, date) and not isinstance(value, datetime)
            else value.astimezone(UTC)
        )
    return sorted(found)


def summaries(calendar) -> dict:
    found = {}
    for vevent in _expanded(calendar):
        value = vevent.dtstart.value
        key = (
            value
            if isinstance(value, date) and not isinstance(value, datetime)
            else value.astimezone(UTC)
        )
        found[key] = vevent.summary.value
    return found


def uid_of(calendar) -> str:
    return str(calendar.events()[0].icalendar_component["UID"])


def series(calendar, rrule: str = "FREQ=WEEKLY;COUNT=4") -> str:
    create_event(
        calendar,
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "rrule": rrule,
        },
    )
    return uid_of(calendar)


def scheduling_addresses(client) -> list[str]:
    from custom_components.ha_caldav.capability import (
        fetch_address_set,
        supports_scheduling,
    )

    addresses = fetch_address_set(client)
    if not addresses or not supports_scheduling(client):
        missing("scheduling", "server does not do CalDAV scheduling")
    return addresses


def test_create_update_delete_single_event(calendar) -> None:
    create_event(
        calendar,
        {
            "summary": "Dentist",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
        },
    )
    assert starts(calendar) == [datetime(2026, 7, 6, 9, 0, tzinfo=UTC)]

    uid = uid_of(calendar)
    update_event(
        calendar,
        uid,
        {
            "summary": "Dentist moved",
            "dtstart": datetime(2026, 7, 6, 14, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 15, 0, tzinfo=UTC),
        },
    )
    assert summaries(calendar) == {
        datetime(2026, 7, 6, 14, 0, tzinfo=UTC): "Dentist moved"
    }

    delete_event(calendar, uid)
    assert starts(calendar) == []


def test_delete_one_occurrence(calendar) -> None:
    uid = series(calendar)
    delete_event(calendar, uid, recurrence_id="2026-07-13 09:00:00+00:00")
    assert starts(calendar) == [
        datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 20, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 27, 9, 0, tzinfo=UTC),
    ]


def test_delete_this_and_future(calendar) -> None:
    uid = series(calendar)
    delete_event(
        calendar, uid, recurrence_id="2026-07-20 09:00:00+00:00", this_and_future=True
    )
    assert starts(calendar) == [
        datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 13, 9, 0, tzinfo=UTC),
    ]


def test_delete_this_and_future_from_the_start_removes_the_series(calendar) -> None:
    uid = series(calendar)
    delete_event(
        calendar, uid, recurrence_id="2026-07-06 09:00:00+00:00", this_and_future=True
    )
    assert starts(calendar) == []


def test_update_one_occurrence(calendar) -> None:
    uid = series(calendar, rrule="FREQ=WEEKLY;COUNT=3")
    update_event(
        calendar,
        uid,
        {
            "summary": "Standup moved",
            "dtstart": datetime(2026, 7, 13, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 12, 0, tzinfo=UTC),
        },
        recurrence_id="2026-07-13 09:00:00+00:00",
    )
    assert summaries(calendar) == {
        datetime(2026, 7, 6, 9, 0, tzinfo=UTC): "Standup",
        datetime(2026, 7, 13, 11, 0, tzinfo=UTC): "Standup moved",
        datetime(2026, 7, 20, 9, 0, tzinfo=UTC): "Standup",
    }


def test_update_this_and_future_splits_the_series(calendar) -> None:
    uid = series(calendar)
    update_event(
        calendar,
        uid,
        {
            "summary": "New rhythm",
            "dtstart": datetime(2026, 7, 20, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 20, 12, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=2",
        },
        recurrence_id="2026-07-20 09:00:00+00:00",
        this_and_future=True,
    )
    assert summaries(calendar) == {
        datetime(2026, 7, 6, 9, 0, tzinfo=UTC): "Standup",
        datetime(2026, 7, 13, 9, 0, tzinfo=UTC): "Standup",
        datetime(2026, 7, 20, 11, 0, tzinfo=UTC): "New rhythm",
        datetime(2026, 7, 27, 11, 0, tzinfo=UTC): "New rhythm",
    }
    # A second UID has to live in its own resource per RFC 4791.
    assert len(calendar.events()) == 2


def test_all_day_series_delete_one_occurrence(calendar) -> None:
    create_event(
        calendar,
        {
            "summary": "Water plants",
            "dtstart": date(2026, 7, 6),
            "dtend": date(2026, 7, 7),
            "rrule": "FREQ=DAILY;COUNT=5",
        },
    )
    delete_event(calendar, uid_of(calendar), recurrence_id="2026-07-08")
    assert starts(calendar) == [
        date(2026, 7, 6),
        date(2026, 7, 7),
        date(2026, 7, 9),
        date(2026, 7, 10),
    ]


def test_all_day_series_delete_this_and_future(calendar) -> None:
    create_event(
        calendar,
        {
            "summary": "Water plants",
            "dtstart": date(2026, 7, 6),
            "dtend": date(2026, 7, 7),
            "rrule": "FREQ=DAILY;COUNT=5",
        },
    )
    delete_event(
        calendar, uid_of(calendar), recurrence_id="2026-07-09", this_and_future=True
    )
    # UNTIL is inclusive: the 8th stays, the 9th goes.
    assert starts(calendar) == [date(2026, 7, 6), date(2026, 7, 7), date(2026, 7, 8)]


def test_recurrence_id_from_the_server_round_trips(calendar) -> None:
    from custom_components.ha_caldav.coordinator import to_event

    uid = series(calendar, rrule="FREQ=WEEKLY;COUNT=3")
    events = [to_event(vevent) for vevent in _expanded(calendar)]
    second = next(e for e in events if e.start.astimezone(UTC).day == 13)
    assert second.recurrence_id is not None

    delete_event(calendar, uid, recurrence_id=second.recurrence_id)
    assert starts(calendar) == [
        datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 20, 9, 0, tzinfo=UTC),
    ]


def test_create_update_delete_todo(calendar) -> None:
    from homeassistant.components.todo import TodoItemStatus

    create_todo(
        calendar,
        {"summary": "Buy milk", "status": "NEEDS-ACTION", "due": date(2026, 7, 10)},
    )
    stored = todos(calendar)
    assert set(stored) == {"Buy milk"}
    assert stored["Buy milk"].status is TodoItemStatus.NEEDS_ACTION
    assert stored["Buy milk"].due == date(2026, 7, 10)

    uid = stored["Buy milk"].uid
    update_todo(
        calendar,
        uid,
        {
            "summary": "Buy oat milk",
            "status": "COMPLETED",
            "due": date(2026, 7, 11),
            "description": "The barista one",
        },
    )
    stored = todos(calendar)
    assert set(stored) == {"Buy oat milk"}
    item = stored["Buy oat milk"]
    assert item.status is TodoItemStatus.COMPLETED
    assert item.due == date(2026, 7, 11)
    assert item.description == "The barista one"

    delete_todos(calendar, [uid], {})
    assert todos(calendar) == {}


def test_update_todo_clears_due_and_description(calendar) -> None:
    create_todo(
        calendar,
        {"summary": "Task", "due": date(2026, 7, 10), "description": "notes"},
    )
    uid = todos(calendar)["Task"].uid

    update_todo(calendar, uid, {"summary": "Task"})

    item = todos(calendar)["Task"]
    assert item.due is None
    assert item.description is None


def stored_todos(calendar) -> dict:
    from custom_components.ha_caldav.services import _found_todos

    return {
        todo["summary"]: todo for todo in _found_todos(calendar, None, "summary", None)
    }


def subtask(calendar, summary: str, parent: str, **fields) -> None:
    create_todo(
        calendar,
        {"summary": summary, "parent_uid": parent, **fields},
        as_shown=False,
    )


def test_a_subtask_reads_back_under_its_parent(calendar) -> None:
    create_todo(calendar, {"summary": "Groceries"})
    parent = todos(calendar)["Groceries"].uid

    subtask(calendar, "Milk", parent)

    stored = stored_todos(calendar)
    assert stored["Milk"]["parent_uid"] == parent
    assert "parent_uid" not in stored["Groceries"]


def test_a_todo_keeps_every_property_an_action_sets(calendar) -> None:
    create_todo(
        calendar,
        {
            "summary": "File taxes",
            "start": date(2026, 7, 6),
            "due": date(2026, 7, 31),
            "description": "Receipts are in the blue folder",
            "location": "Desk",
            "rrule": "FREQ=YEARLY",
            "percent_complete": 40,
            "priority": 1,
            "categories": ["money", "home"],
            "url": "https://example.com/taxes",
            "classification": "PRIVATE",
            "alarms": [{"minutes_before": 60}],
        },
        as_shown=False,
    )

    todo = stored_todos(calendar)["File taxes"]

    assert todo["status"] == "in_process"
    assert todo["start"] == "2026-07-06"
    assert todo["due"] == "2026-07-31"
    assert todo["description"] == "Receipts are in the blue folder"
    assert todo["location"] == "Desk"
    assert todo["rrule"] == "FREQ=YEARLY"
    assert todo["percent_complete"] == 40
    assert todo["priority"] == 1
    assert sorted(todo["categories"]) == ["home", "money"]
    assert todo["url"] == "https://example.com/taxes"
    assert todo["classification"] == "PRIVATE"
    assert todo["alarms"][0]["minutes_before"] == 60


def test_an_action_changes_only_the_fields_it_names(calendar) -> None:
    create_todo(
        calendar,
        {"summary": "Task", "due": date(2026, 7, 10), "description": "notes"},
    )
    uid = todos(calendar)["Task"].uid

    update_todo(calendar, uid, {"status": "IN-PROCESS"}, as_shown=False)

    todo = stored_todos(calendar)["Task"]
    assert todo["status"] == "in_process"
    assert todo["due"] == "2026-07-10"
    assert todo["description"] == "notes"


def test_completing_a_parent_completes_its_open_subtasks(calendar) -> None:
    create_todo(calendar, {"summary": "Groceries"})
    parent = todos(calendar)["Groceries"].uid
    subtask(calendar, "Milk", parent)
    subtask(calendar, "Eggs", parent, status="CANCELLED")
    subtask(calendar, "Oat milk", todos(calendar)["Milk"].uid)

    update_todo(calendar, parent, {"summary": "Groceries", "status": "COMPLETED"})

    stored = stored_todos(calendar)
    assert stored["Groceries"]["status"] == "completed"
    assert stored["Milk"]["status"] == "completed"
    assert stored["Oat milk"]["status"] == "completed"
    assert stored["Eggs"]["status"] == "cancelled"


def test_reopening_a_subtask_reopens_the_parents_above_it(calendar) -> None:
    create_todo(calendar, {"summary": "Groceries"})
    parent = todos(calendar)["Groceries"].uid
    subtask(calendar, "Milk", parent)
    child = todos(calendar)["Milk"].uid
    update_todo(calendar, parent, {"summary": "Groceries", "status": "COMPLETED"})

    update_todo(calendar, child, {"summary": "Milk", "status": "NEEDS-ACTION"})

    stored = stored_todos(calendar)
    assert stored["Milk"]["status"] == "needs_action"
    assert stored["Groceries"]["status"] == "needs_action"


def test_a_new_subtask_reopens_the_parent_it_is_put_under(calendar) -> None:
    create_todo(calendar, {"summary": "Groceries", "status": "COMPLETED"})
    parent = todos(calendar)["Groceries"].uid

    subtask(calendar, "Milk", parent)

    assert stored_todos(calendar)["Groceries"]["status"] == "needs_action"


def test_a_subtask_cannot_be_put_under_its_own_subtask(calendar) -> None:
    create_todo(calendar, {"summary": "Groceries"})
    parent = todos(calendar)["Groceries"].uid
    subtask(calendar, "Milk", parent)
    child = todos(calendar)["Milk"].uid

    with pytest.raises(Refused, match="parent_cycle"):
        update_todo(calendar, parent, {"parent_uid": child}, as_shown=False)
    with pytest.raises(Refused, match="parent_not_found"):
        update_todo(calendar, child, {"parent_uid": "nowhere"}, as_shown=False)

    update_todo(calendar, child, {"parent_uid": None}, as_shown=False)
    assert "parent_uid" not in stored_todos(calendar)["Milk"]


def test_deleting_a_parent_deletes_its_subtasks(calendar) -> None:
    create_todo(calendar, {"summary": "Groceries"})
    create_todo(calendar, {"summary": "Laundry"})
    parent = todos(calendar)["Groceries"].uid
    subtask(calendar, "Milk", parent)
    subtask(calendar, "Oat milk", todos(calendar)["Milk"].uid)

    delete_todos(calendar, [parent], {})

    assert set(todos(calendar)) == {"Laundry"}


def test_moving_a_todo_takes_its_subtasks_along(calendar) -> None:
    principal = calendar.client.principal()
    target_name = f"{CALENDAR_NAME}_target"
    for existing in principal.calendars():
        if display_name(existing) == target_name:
            existing.delete()
    target = principal.make_calendar(name=target_name)
    try:
        create_todo(calendar, {"summary": "Trip"})
        trip = todos(calendar)["Trip"].uid
        subtask(calendar, "Groceries", trip)
        moved = todos(calendar)["Groceries"].uid
        subtask(calendar, "Milk", moved)

        move_todo(calendar, target, moved, keep_original=False)

        assert set(todos(calendar)) == {"Trip"}
        there = stored_todos(target)
        assert set(there) == {"Groceries", "Milk"}
        assert "parent_uid" not in there["Groceries"]
        assert there["Milk"]["parent_uid"] == moved
    finally:
        enable_sockets()
        target.delete()


def test_a_todo_assigned_to_someone_is_accepted(calendar) -> None:
    create_todo(
        calendar,
        {
            "summary": "Review the draft",
            "due": datetime(2026, 7, 10, 15, 30, tzinfo=UTC),
            "organizer": "me@example.com",
            "attendees": [{"email": "ann@example.com", "name": "Ann"}],
            "alarms": [15],
        },
        as_shown=False,
    )

    todo = stored_todos(calendar)["Review the draft"]

    assert [attendee["email"] for attendee in todo["attendees"]] == ["ann@example.com"]
    assert todo["alarms"] == [
        {
            "minutes_before": 15,
            "related": "END",
            "action": "DISPLAY",
            "description": "Reminder",
        }
    ]


def test_todo_with_due_datetime(calendar) -> None:
    create_todo(
        calendar,
        {"summary": "Call back", "due": datetime(2026, 7, 10, 15, 30, tzinfo=UTC)},
    )
    due = todos(calendar)["Call back"].due
    assert isinstance(due, datetime)
    assert due.astimezone(UTC) == datetime(2026, 7, 10, 15, 30, tzinfo=UTC)


def etag_of(calendar, uid: str) -> str:
    from caldav.elements import dav

    for item in calendar.search(
        event=True,
        start=RANGE_START,
        end=RANGE_END,
        expand=False,
        props=[dav.GetEtag()],
    ):
        if str(item.vobject_instance.vevent.uid.value) == uid:
            return item.props[dav.GetEtag.tag]
    raise AssertionError(f"no etag for {uid}")


def test_update_refuses_stale_write(calendar) -> None:
    create_event(
        calendar,
        {
            "summary": "Meeting",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
        },
    )
    uid = uid_of(calendar)
    seen = etag_of(calendar, uid)

    other = calendar.event_by_uid(uid)
    other.data = other.data.replace("Meeting", "Changed on the server")
    other.save()
    assert etag_of(calendar, uid) != seen

    my_edit = {
        "summary": "My edit",
        "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
        "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
    }
    with pytest.raises(Refused, match="etag_conflict"):
        update_event(calendar, uid, my_edit, expected_etag=seen)
    assert "Changed on the server" in summaries(calendar).values()

    update_event(calendar, uid, my_edit, expected_etag=etag_of(calendar, uid))
    assert "My edit" in summaries(calendar).values()


def test_completing_recurring_todo_rolls_forward(calendar) -> None:
    from homeassistant.components.todo import TodoItemStatus

    calendar.save_todo(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\n"
        "BEGIN:VTODO\r\nUID:rt1\r\nDTSTAMP:20260101T000000Z\r\n"
        "DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY;COUNT=3\r\n"
        "SUMMARY:Water\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )
    update_todo(calendar, "rt1", {"summary": "Water", "status": "COMPLETED"})

    item = todos(calendar)["Water"]
    assert item.status == TodoItemStatus.NEEDS_ACTION
    assert item.due.astimezone(UTC) == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)


def test_a_series_that_excludes_its_start_is_shown_and_ticked_off_from_the_next(
    calendar,
) -> None:
    calendar.save_todo(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\n"
        "BEGIN:VTODO\r\nUID:rt-skipped\r\nDTSTAMP:20260101T000000Z\r\n"
        "DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY;COUNT=4\r\n"
        "EXDATE:20260706T090000Z\r\nSUMMARY:Paper\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )
    shown = stored_todos(calendar)["Paper"]["due"]

    update_todo(calendar, "rt-skipped", {"summary": "Paper", "status": "COMPLETED"})

    item = stored_todos(calendar)["Paper"]
    assert datetime.fromisoformat(shown).astimezone(UTC) == datetime(
        2026, 7, 13, 9, 0, tzinfo=UTC
    )
    assert item["status"] == "needs_action"
    assert datetime.fromisoformat(item["due"]).astimezone(UTC) == datetime(
        2026, 7, 20, 9, 0, tzinfo=UTC
    )


def test_an_occurrence_changed_elsewhere_is_shown_renamed_and_ticked_off(
    calendar,
) -> None:
    calendar.save_todo(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\n"
        "BEGIN:VTODO\r\nUID:rt-moved\r\nDTSTAMP:20260101T000000Z\r\n"
        "DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY;COUNT=3\r\nSUMMARY:Bins\r\n"
        "END:VTODO\r\n"
        "BEGIN:VTODO\r\nUID:rt-moved\r\nDTSTAMP:20260101T000000Z\r\n"
        "RECURRENCE-ID:20260706T090000Z\r\nDUE:20260708T090000Z\r\n"
        "SUMMARY:Bins (Wednesday)\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )
    wednesday = datetime(2026, 7, 8, 9, 0, tzinfo=UTC)
    shown = list(stored_todos(calendar))

    update_todo(
        calendar,
        "rt-moved",
        {"summary": "Bins and paper", "status": "NEEDS-ACTION", "due": wednesday},
    )
    renamed = stored_todos(calendar)["Bins and paper"]
    update_todo(
        calendar,
        "rt-moved",
        {"summary": "Bins and paper", "status": "COMPLETED", "due": wednesday},
    )
    rolled = stored_todos(calendar)
    stored = object_by_uid(calendar, "rt-moved", todo=True).icalendar_instance
    delete_todos(calendar, ["rt-moved"], {})

    assert shown == ["Bins (Wednesday)"]
    assert datetime.fromisoformat(renamed["due"]) == wednesday
    assert list(rolled) == ["Bins"]
    assert rolled["Bins"]["status"] == "needs_action"
    assert datetime.fromisoformat(rolled["Bins"]["due"]) == datetime(
        2026, 7, 13, 9, 0, tzinfo=UTC
    )
    parts = stored.walk("VTODO")
    assert [str(part["SUMMARY"]) for part in parts] == ["Bins"]
    assert parts[0]["RRULE"]["COUNT"] == [2]


def test_a_series_on_its_last_day_with_an_end_without_time_is_changed(
    calendar,
) -> None:
    evening = "20271112T193000Z"
    until = "RRULE:FREQ=WEEKLY;BYDAY=TU,FR;UNTIL=20271112"
    calendar.save_todo(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\n"
        "BEGIN:VTODO\r\nUID:rt-last\r\nDTSTAMP:20270101T000000Z\r\n"
        f"DUE:{evening}\r\n{until}\r\nSUMMARY:Bins\r\nEND:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )

    update_todo(calendar, "rt-last", {"summary": "Paper"}, as_shown=False)
    renamed = stored_todos(calendar)["Paper"]
    update_todo(calendar, "rt-last", {"status": "COMPLETED"}, as_shown=False)
    ticked = stored_todos(calendar)["Paper"]
    delete_todos(calendar, ["rt-last"], {})

    assert renamed["status"] == "needs_action"
    assert ticked["status"] == "completed"
    assert not stored_todos(calendar)


def test_an_event_on_its_last_day_with_an_end_without_time_is_changed(
    calendar,
) -> None:
    body = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\n"
        "BEGIN:VEVENT\r\nUID:rt-last-event\r\nDTSTAMP:20270101T000000Z\r\n"
        "DTSTART:20271112T193000Z\r\nDTEND:20271112T203000Z\r\n"
        "RRULE:FREQ=DAILY;UNTIL=20271112\r\nSUMMARY:Choir\r\nEND:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    answer = calendar.client.put(
        str(calendar.url.join("rt-last-event.ics")),
        body,
        {"Content-Type": "text/calendar; charset=utf-8"},
    )
    if answer.status not in (201, 204):
        pytest.skip("server refuses a start with a time beside an end without one")

    update_event(calendar, "rt-last-event", {"summary": "Concert"})
    stored = object_by_uid(calendar, "rt-last-event").icalendar_component

    assert str(stored["SUMMARY"]) == "Concert"
    delete_event(calendar, "rt-last-event")


def test_a_whole_day_series_given_a_time_keeps_an_occurrence_changed_elsewhere(
    calendar,
) -> None:
    calendar.save_todo(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\n"
        "BEGIN:VTODO\r\nUID:rt-retyped\r\nDTSTAMP:20260101T000000Z\r\n"
        "DUE;VALUE=DATE:20260706\r\nRRULE:FREQ=WEEKLY\r\nSUMMARY:Bins\r\n"
        "END:VTODO\r\n"
        "BEGIN:VTODO\r\nUID:rt-retyped\r\nDTSTAMP:20260101T000000Z\r\n"
        "RECURRENCE-ID;VALUE=DATE:20260713\r\nDUE;VALUE=DATE:20260713\r\n"
        "SUMMARY:Bins (holiday)\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )

    update_todo(
        calendar,
        "rt-retyped",
        {"due": datetime(2026, 7, 6, 9, 0, tzinfo=UTC)},
        as_shown=False,
    )
    update_todo(calendar, "rt-retyped", {"status": "COMPLETED"}, as_shown=False)

    shown = stored_todos(calendar)
    assert list(shown) == ["Bins (holiday)"]
    assert datetime.fromisoformat(shown["Bins (holiday)"]["due"]) == datetime(
        2026, 7, 13, 9, 0, tzinfo=UTC
    )


def test_a_start_added_the_evening_before_keeps_the_weekdays_a_series_is_due_on(
    calendar,
) -> None:
    calendar.save_todo(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\n"
        "BEGIN:VTODO\r\nUID:rt-weekdays\r\nDTSTAMP:20260101T000000Z\r\n"
        "DUE:20260707T090000Z\r\nRRULE:FREQ=WEEKLY;BYDAY=TU,FR\r\n"
        "SUMMARY:Bins\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )

    update_todo(
        calendar,
        "rt-weekdays",
        {"start": datetime(2026, 7, 6, 18, 0, tzinfo=UTC)},
        as_shown=False,
    )
    dues = []
    for _ in range(2):
        update_todo(calendar, "rt-weekdays", {"status": "COMPLETED"}, as_shown=False)
        dues.append(datetime.fromisoformat(stored_todos(calendar)["Bins"]["due"]))

    assert dues == [
        datetime(2026, 7, 10, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 14, 9, 0, tzinfo=UTC),
    ]


def test_a_due_time_beside_a_whole_day_start_gives_the_start_midnight(
    calendar,
) -> None:
    calendar.save_todo(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\n"
        "BEGIN:VTODO\r\nUID:rt-midnight\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20260706\r\nDUE;VALUE=DATE:20260707\r\n"
        "RRULE:FREQ=WEEKLY\r\nEXDATE;VALUE=DATE:20260713\r\n"
        "SUMMARY:Papers\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )

    update_todo(
        calendar,
        "rt-midnight",
        {"due": datetime(2026, 7, 7, 9, 0, tzinfo=UTC)},
        as_shown=False,
    )
    update_todo(calendar, "rt-midnight", {"status": "COMPLETED"}, as_shown=False)

    shown = stored_todos(calendar)["Papers"]
    assert datetime.fromisoformat(shown["start"]) == datetime(2026, 7, 20, tzinfo=UTC)
    assert datetime.fromisoformat(shown["due"]) == datetime(
        2026, 7, 21, 9, 0, tzinfo=UTC
    )


def test_a_new_to_do_repeating_on_days_its_due_is_not_on_is_due_on_the_first(
    calendar,
) -> None:
    create_todo(
        calendar,
        {
            "summary": "Bins",
            "due": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=WE",
        },
        as_shown=False,
    )

    shown = stored_todos(calendar)["Bins"]
    assert datetime.fromisoformat(shown["due"]) == datetime(
        2026, 7, 8, 9, 0, tzinfo=UTC
    )
    stored = object_by_uid(calendar, shown["uid"], todo=True).icalendar_component
    assert stored["DUE"].dt == datetime(2026, 7, 8, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("line", "key"),
    [
        ("RDATE;VALUE=DATE:20260709", "added_dates_not_kept"),
        ("EXRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=WE", "exclusion_rule_not_kept"),
    ],
    ids=["added_date", "exclusion_rule"],
)
def test_a_todo_whose_dates_another_app_set_takes_a_title_but_no_tick_or_new_due(
    calendar, line: str, key: str
) -> None:
    calendar.save_todo(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\n"
        "BEGIN:VTODO\r\nUID:rt-set\r\nDTSTAMP:20260101T000000Z\r\n"
        f"DUE;VALUE=DATE:20260706\r\nRRULE:FREQ=DAILY\r\n{line}\r\n"
        "SUMMARY:Plants\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )

    update_todo(calendar, "rt-set", {"summary": "Water"}, as_shown=False)
    for data in ({"status": "COMPLETED"}, {"due": date(2026, 7, 13)}):
        with pytest.raises(Refused, match=key):
            update_todo(calendar, "rt-set", data, as_shown=False)
    stored = object_by_uid(calendar, "rt-set", todo=True).icalendar_component
    delete_todos(calendar, ["rt-set"], {})

    assert (str(stored["SUMMARY"]), stored["DUE"].dt) == ("Water", date(2026, 7, 6))
    assert line.partition(":")[0].partition(";")[0] in stored


def test_a_todo_without_a_title_or_a_status_reads_back(calendar) -> None:
    from homeassistant.components.todo import TodoItemStatus

    calendar.save_todo(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\n"
        "BEGIN:VTODO\r\nUID:untitled\r\nDTSTAMP:20260101T000000Z\r\n"
        "STATUS:COMPLETED\r\nPRIORITY:1\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )
    update_todo(
        calendar, "untitled", {"status": None, "priority": None}, as_shown=False
    )
    component = object_by_uid(calendar, "untitled", todo=True).icalendar_component
    item = todos(calendar).get("")
    delete_todos(calendar, ["untitled"], {})

    assert not {"STATUS", "PRIORITY", "SUMMARY"} & set(component)
    assert item.uid == "untitled"
    assert item.status == TodoItemStatus.NEEDS_ACTION


def test_calendar_color_round_trips(calendar) -> None:
    from caldav.elements import ical

    from custom_components.ha_caldav.api import set_calendar_color
    from custom_components.ha_caldav.color import fetch_collections
    from custom_components.ha_caldav.connection import calendar_key

    client = calendar.client
    try:
        set_calendar_color(calendar, "#00679EFF")
        # The server hands back the alpha a client wrote.
        assert calendar.get_property(ical.CalendarColor()) == "#00679EFF"

        collections = fetch_collections(client)
    finally:
        calendar.set_properties([ical.CalendarColor("#FFFFFFFF")])

    assert collections[calendar_key(calendar.url)].color == "#00679e"
    # A depth-1 PROPFIND also reaches subscriptions and trashed calendars, which
    # calendars() leaves out.
    keys = [calendar_key(found.url) for found in client.principal().calendars()]
    assert len(keys) == len(set(keys))


def test_supported_components_come_back_from_the_server(calendar) -> None:
    from custom_components.ha_caldav.capability import fetch_capabilities
    from custom_components.ha_caldav.connection import calendar_key

    capabilities = fetch_capabilities(calendar.client)

    capability = capabilities[calendar_key(calendar.url)]
    assert capability.supports_events
    assert capability.writable


def test_the_sync_report_is_found_on_a_calendar(calendar) -> None:
    from caldav.elements import dav

    from custom_components.ha_caldav.capability import (
        fetch_sync_collection,
        home_properties,
        objects_and_props,
    )
    from custom_components.ha_caldav.connection import calendar_key

    key = calendar_key(calendar.url)
    listed = {
        href: props.get(dav.SupportedReportSet.tag)
        for home, response in home_properties(
            calendar.client, (), [dav.SupportedReportSet()]
        )
        for href, props in objects_and_props(response, home.url).items()
    }

    assert fetch_sync_collection(calendar.client)[key] is True
    assert any("sync-collection" in str(node.tag) for node in listed[key].iter())


def test_completing_a_todo_stamps_it_on_the_server(calendar) -> None:
    create_todo(calendar, {"summary": "Live done"})
    uid = next(iter(todos(calendar).values())).uid

    update_todo(calendar, uid, {"summary": "Live done", "status": "COMPLETED"})

    component = object_by_uid(calendar, uid, todo=True).icalendar_component
    assert str(component["STATUS"]) == "COMPLETED"
    assert "COMPLETED" in component
    assert int(component["PERCENT-COMPLETE"]) == 100
    assert todos(calendar)["Live done"].completed is not None


def test_reopening_a_todo_clears_the_stamp_on_the_server(calendar) -> None:
    create_todo(calendar, {"summary": "Live reopen"})
    uid = next(iter(todos(calendar).values())).uid
    update_todo(calendar, uid, {"summary": "Live reopen", "status": "COMPLETED"})

    update_todo(calendar, uid, {"summary": "Live reopen", "status": "NEEDS-ACTION"})

    component = object_by_uid(calendar, uid, todo=True).icalendar_component
    assert "COMPLETED" not in component
    assert "PERCENT-COMPLETE" not in component


def _listed(calendar) -> list[str]:
    from custom_components.ha_caldav.coordinator import sort_order

    found = calendar.search(todo=True, include_completed=True)
    vtodos = [resource.vobject_instance.vtodo for resource in found]
    return [str(vtodo.uid.value) for vtodo in sorted(vtodos, key=sort_order)]


def test_sort_order_survives_a_round_trip(calendar) -> None:
    from custom_components.ha_caldav.api import reorder_todos

    for summary in ("Live a", "Live b", "Live c"):
        create_todo(calendar, {"summary": summary})
    first, second, last = _listed(calendar)

    reorder_todos(calendar, [last, first, second], last)

    assert _listed(calendar) == [last, first, second]


def test_an_event_with_alarms_and_attendees_is_accepted(calendar) -> None:
    from custom_components.ha_caldav.extras import read_extras

    create_event(
        calendar,
        {
            "summary": "Live extras",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "url": "https://meet.example.com/live",
            "categories": ["work"],
            "priority": 2,
            "alarms": [15],
            "attendees": [{"email": "ann@example.com", "name": "Ann"}],
        },
    )

    found = calendar.search(start=RANGE_START, end=RANGE_END, event=True)
    extras = read_extras(found[0].vobject_instance.vevent)
    assert extras["url"] == "https://meet.example.com/live"
    assert extras["categories"] == ["work"]
    assert extras["priority"] == 2
    assert extras["alarms"][0]["minutes_before"] == 15
    assert extras["attendees"][0]["email"] == "ann@example.com"


def test_export_and_import_round_trip(calendar) -> None:
    from custom_components.ha_caldav.api import export_ics, import_ics

    create_event(
        calendar,
        {
            "summary": "Live export",
            "dtstart": datetime(2026, 7, 7, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 7, 10, 0, tzinfo=UTC),
        },
    )
    document = export_ics(calendar, None)
    # Nextcloud parks a deleted object in its trash and refuses its uid while it
    # sits there.
    restored = document.replace("UID:", "UID:restored-", 1)

    import_ics(calendar, restored)

    found = calendar.search(start=RANGE_START, end=RANGE_END, event=True)
    summaries = sorted(
        str(item.vobject_instance.vevent.summary.value) for item in found
    )
    assert summaries == ["Live export", "Live export"]
    assert any(
        str(item.vobject_instance.vevent.uid.value).startswith("restored-")
        for item in found
    )


def test_moving_an_event_between_calendars(calendar) -> None:
    from custom_components.ha_caldav.api import move_event

    principal = calendar.client.principal()
    target_name = f"{CALENDAR_NAME}_target"
    for existing in principal.calendars():
        if display_name(existing) == target_name:
            existing.delete()
    target = principal.make_calendar(name=target_name)
    try:
        create_event(
            calendar,
            {
                "summary": "Live move",
                "dtstart": datetime(2026, 7, 8, 9, 0, tzinfo=UTC),
                "dtend": datetime(2026, 7, 8, 10, 0, tzinfo=UTC),
            },
        )
        uid = str(calendar.events()[0].icalendar_component["UID"])

        move_event(calendar, target, uid, keep_original=False)

        assert calendar.events() == []
        moved = target.search(start=RANGE_START, end=RANGE_END, event=True)
        assert str(moved[0].vobject_instance.vevent.summary.value) == "Live move"
    finally:
        enable_sockets()
        target.delete()


def test_writing_a_calendar_name_back(calendar) -> None:
    from custom_components.ha_caldav.api import set_calendar_name
    from custom_components.ha_caldav.color import fetch_collections
    from custom_components.ha_caldav.connection import calendar_key

    key = calendar_key(calendar.url)
    assert fetch_collections(calendar.client)[key].name == CALENDAR_NAME
    try:
        set_calendar_name(calendar, "ha_caldav live renamed")

        assert fetch_collections(calendar.client)[key].name == "ha_caldav live renamed"
        listed = {
            calendar_key(found.url): display_name(found)
            for found in calendar.client.principal().calendars()
        }
        assert listed[key] == "ha_caldav live renamed"
    finally:
        enable_sockets()
        set_calendar_name(calendar, CALENDAR_NAME)


def test_responding_to_an_invitation_sets_our_partstat(calendar) -> None:
    from custom_components.ha_caldav.recurrence import respond_to_invitation

    addresses = scheduling_addresses(calendar.client)
    create_event(
        calendar,
        {
            "summary": "Live invite",
            "dtstart": datetime(2026, 7, 9, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 9, 10, 0, tzinfo=UTC),
            "attendees": [addresses[0]],
        },
    )
    uid = str(calendar.events()[0].icalendar_component["UID"])

    respond_to_invitation(calendar, uid, "ACCEPTED", addresses)

    component = calendar.event_by_uid(uid).icalendar_component
    attendees = component.get("ATTENDEE")
    attendee = attendees[0] if isinstance(attendees, list) else attendees
    assert attendee.params["PARTSTAT"] == "ACCEPTED"
    proves("scheduling")


def test_import_refuses_to_overwrite_what_is_already_there(calendar) -> None:
    from custom_components.ha_caldav.api import export_ics, import_ics

    create_event(
        calendar,
        {
            "summary": "Live clash",
            "dtstart": datetime(2026, 7, 10, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 10, 10, 0, tzinfo=UTC),
        },
    )
    document = export_ics(calendar, None)

    with pytest.raises(Refused, match="uid_clash"):
        import_ics(calendar, document)

    found = calendar.search(start=RANGE_START, end=RANGE_END, event=True)
    assert len(found) == 1


def test_a_todo_edit_checks_the_etag_the_list_read_off_its_report(calendar) -> None:
    from caldav.elements import dav

    from custom_components.ha_caldav.api import update_todo

    create_todo(calendar, {"summary": "Live etag"})
    uid = next(iter(todos(calendar).values())).uid
    etag = next(
        item.props[dav.GetEtag.tag]
        for item in calendar.search(
            todo=True, include_completed=True, props=[dav.GetEtag()]
        )
        if str(item.vobject_instance.vtodo.uid.value) == uid
    )

    update_todo(calendar, uid, {"summary": "Changed elsewhere"}, expected_etag=etag)

    with pytest.raises(Refused, match="etag_conflict"):
        update_todo(calendar, uid, {"summary": "Mine"}, expected_etag=etag)
    assert "Changed elsewhere" in todos(calendar)


def test_creating_an_event_with_extras_is_a_single_write(calendar) -> None:
    create_event(
        calendar,
        {
            "summary": "Live single",
            "dtstart": datetime(2026, 7, 11, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 11, 10, 0, tzinfo=UTC),
            "alarms": [10],
        },
    )

    found = calendar.search(start=RANGE_START, end=RANGE_END, event=True)
    assert len(found) == 1
    assert found[0].icalendar_component.get("SEQUENCE") in (None, 0)


def test_an_unfiltered_search_returns_both_kinds(calendar) -> None:
    from custom_components.ha_caldav.api import _scan

    create_event(
        calendar,
        {
            "summary": "Live both event",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
        },
    )
    create_todo(calendar, {"summary": "Live both todo"})

    summaries = {
        str(item.icalendar_component.get("SUMMARY"))
        for item, _uid in _scan(calendar, None)
    }

    assert {"Live both event", "Live both todo"} <= summaries


def _refuse_uid_searches(monkeypatch) -> None:
    from custom_components.ha_caldav import api

    def refuse(*_args):
        raise ReportError("412 Precondition Failed")

    monkeypatch.setattr(api, "_filtered", refuse)
    monkeypatch.setattr(api, "_scan", lambda *_: pytest.fail("read the collection"))


def test_an_event_is_changed_and_deleted_by_its_name_when_the_uid_search_is_refused(
    calendar, monkeypatch
) -> None:
    create_event(
        calendar,
        {
            "summary": "Meeting",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
        },
    )
    uid = uid_of(calendar)
    _refuse_uid_searches(monkeypatch)

    update_event(calendar, uid, {"summary": "Moved"})
    assert list(summaries(calendar).values()) == ["Moved"]

    delete_event(calendar, uid)
    assert summaries(calendar) == {}


def test_a_todo_is_renamed_by_its_name_when_the_uid_search_is_refused(
    calendar, monkeypatch
) -> None:
    create_todo(calendar, {"summary": "Buy milk"})
    uid = todos(calendar)["Buy milk"].uid
    _refuse_uid_searches(monkeypatch)

    update_todo(calendar, uid, {"summary": "Buy bread"})

    assert list(todos(calendar)) == ["Buy bread"]


def test_moving_one_item_twice_leaves_the_others_in_order(calendar) -> None:
    from custom_components.ha_caldav.api import reorder_todos

    for summary in ("Live one", "Live two", "Live three"):
        create_todo(calendar, {"summary": summary})
    first, second, last = _listed(calendar)

    reorder_todos(calendar, [last, first, second], last)
    reorder_todos(calendar, [first, last, second], last)

    assert _listed(calendar) == [first, last, second]


OTHER = os.environ.get("CALDAV_OTHER_USERNAME", "")


def _extras(calendar) -> dict:
    from custom_components.ha_caldav.extras import read_extras

    found = calendar.search(start=RANGE_START, end=RANGE_END, event=True)
    return read_extras(found[0].vobject_instance.vevent)


def test_an_event_keeps_its_attachments_and_every_kind_of_alarm(
    calendar, tmp_path
) -> None:
    file = tmp_path / "note.txt"
    file.write_bytes(b"hello world")

    create_event(
        calendar,
        {
            "summary": "Live rich",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "attachments": [
                {"url": "https://example.com/agenda.pdf", "name": "agenda.pdf"},
                {"path": str(file), "media_type": "text/plain"},
            ],
            "alarms": [
                {"at": datetime(2026, 7, 5, 18, 0, tzinfo=UTC)},
                {
                    "minutes_before": 60,
                    "action": "EMAIL",
                    "attendees": ["ann@example.com"],
                },
            ],
        },
    )

    extras = _extras(calendar)
    assert {"url": "https://example.com/agenda.pdf", "name": "agenda.pdf"} in extras[
        "attachments"
    ]
    assert {"size": 11, "name": "note.txt", "media_type": "text/plain"} in extras[
        "attachments"
    ]
    by_action = {alarm["action"]: alarm for alarm in extras["alarms"]}
    assert datetime.fromisoformat(by_action["DISPLAY"]["at"]) == datetime(
        2026, 7, 5, 18, 0, tzinfo=UTC
    )
    assert by_action["EMAIL"]["minutes_before"] == 60
    assert by_action["EMAIL"]["attendees"] == ["ann@example.com"]


def test_an_event_is_stored_in_the_zone_it_was_given(calendar) -> None:
    from zoneinfo import ZoneInfo

    start = datetime(2026, 7, 6, 9, 0, tzinfo=ZoneInfo("America/New_York"))

    create_event(
        calendar,
        {
            "summary": "Live zone",
            "dtstart": start,
            "dtend": start.replace(hour=10),
            "rrule": "FREQ=WEEKLY;COUNT=3",
        },
    )

    stored = calendar.events()[0].icalendar_component["DTSTART"]
    assert stored.params["TZID"] == "America/New_York"
    assert starts(calendar)[0] == datetime(2026, 7, 6, 13, 0, tzinfo=UTC)


def test_a_series_is_switched_to_all_day_with_its_canceled_date(calendar) -> None:
    uid = series(calendar)
    delete_event(calendar, uid, "2026-07-13 09:00:00+00:00")

    update_event(
        calendar, uid, {"dtstart": date(2026, 7, 6), "dtend": date(2026, 7, 7)}
    )

    assert starts(calendar) == [date(2026, 7, 6), date(2026, 7, 20), date(2026, 7, 27)]


def test_one_occurrence_of_a_timed_series_is_made_all_day(calendar) -> None:
    uid = series(calendar)

    update_event(
        calendar,
        uid,
        {"dtstart": date(2026, 7, 13), "dtend": date(2026, 7, 14)},
        recurrence_id="2026-07-13 09:00:00+00:00",
    )

    found = {
        str(vevent.dtstart.value)[:10]: vevent.dtstart.value
        for vevent in _expanded(calendar)
    }
    assert found["2026-07-13"] == date(2026, 7, 13)
    assert isinstance(found["2026-07-20"], datetime)
    assert len(found) == 4


RANGED = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:live-ranged
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY;COUNT=5
SUMMARY:Standup
END:VEVENT
BEGIN:VEVENT
UID:live-ranged
DTSTAMP:20260101T000000Z
RECURRENCE-ID;RANGE=THISANDFUTURE:20260713T090000Z
DTSTART:20260713T110000Z
DTEND:20260713T120000Z
SUMMARY:Standup later
END:VEVENT
END:VCALENDAR
"""


def test_a_write_under_a_ranged_exception_is_refused_and_changes_nothing(
    calendar,
) -> None:
    from custom_components.ha_caldav.api import import_ics
    from custom_components.ha_caldav.coordinator import to_event

    import_ics(calendar, RANGED)
    before = summaries(calendar)
    shown = {to_event(v).start: to_event(v) for v in _expanded(calendar)}
    third = shown[datetime(2026, 7, 20, 11, 0, tzinfo=UTC)]

    with pytest.raises(Refused, match="event_ranged_change_not_kept"):
        update_event(
            calendar,
            "live-ranged",
            {"summary": "Once"},
            recurrence_id=third.recurrence_id,
        )
    with pytest.raises(Refused, match="event_ranged_change_not_kept"):
        delete_event(calendar, "live-ranged", "2026-07-13 09:00:00+00:00")

    assert before[datetime(2026, 7, 20, 11, 0, tzinfo=UTC)] == "Standup later"
    assert summaries(calendar) == before


DATED = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:live-dated
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY;COUNT=4
RDATE:20260709T090000Z
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""


def test_a_split_at_a_date_added_by_hand_is_refused_and_changes_nothing(
    calendar,
) -> None:
    from custom_components.ha_caldav.api import import_ics

    import_ics(calendar, DATED)
    before = summaries(calendar)

    with pytest.raises(Refused, match="event_added_dates_not_kept"):
        update_event(
            calendar,
            "live-dated",
            {"summary": "Onwards"},
            recurrence_id="2026-07-09 09:00:00+00:00",
            this_and_future=True,
        )

    assert before[datetime(2026, 7, 9, 9, 0, tzinfo=UTC)] == "Standup"
    assert summaries(calendar) == before
    assert len(calendar.events()) == 1


FIRST_MOVED = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Mozilla.org/NONSGML Mozilla Calendar V1.1//EN
BEGIN:VEVENT
UID:live-first-moved
DTSTAMP:20260101T000000Z
DTSTART;TZID=Europe/Berlin:20260706T090000
DTEND;TZID=Europe/Berlin:20260706T100000
RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=4
SUMMARY:Standup
END:VEVENT
BEGIN:VEVENT
UID:live-first-moved
DTSTAMP:20260101T000000Z
RECURRENCE-ID;TZID=Europe/Berlin:20260706T090000
DTSTART;TZID=Europe/Berlin:20260707T090000
DTEND;TZID=Europe/Berlin:20260707T100000
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""


def test_a_new_time_from_a_first_occurrence_moved_to_another_day_keeps_the_weekday(
    calendar,
) -> None:
    from zoneinfo import ZoneInfo

    from custom_components.ha_caldav.api import import_ics

    import_ics(calendar, FIRST_MOVED)
    start = datetime(2026, 7, 7, 10, 0, tzinfo=ZoneInfo("Europe/Berlin"))

    update_event(
        calendar,
        "live-first-moved",
        {
            "summary": "Standup",
            "dtstart": start,
            "dtend": start.replace(hour=11),
            "description": None,
            "location": None,
            "rrule": "FREQ=WEEKLY;COUNT=4;BYDAY=TU",
        },
        recurrence_id="2026-07-06 09:00:00+02:00",
        this_and_future=True,
        from_editor=True,
    )

    assert starts(calendar) == [
        datetime(2026, 7, day, 8, 0, tzinfo=UTC) for day in (7, 13, 20, 27)
    ]
    assert len(calendar.events()) == 1


def test_another_day_picked_from_a_first_occurrence_moved_off_its_day_is_the_series_day(
    calendar,
) -> None:
    from zoneinfo import ZoneInfo

    from custom_components.ha_caldav.api import import_ics

    import_ics(calendar, FIRST_MOVED)
    start = datetime(2026, 7, 8, 10, 0, tzinfo=ZoneInfo("Europe/Berlin"))

    update_event(
        calendar,
        "live-first-moved",
        {
            "summary": "Standup",
            "dtstart": start,
            "dtend": start.replace(hour=11),
            "description": None,
            "location": None,
            "rrule": "FREQ=WEEKLY;COUNT=4;BYDAY=WE",
        },
        recurrence_id="2026-07-06 09:00:00+02:00",
        this_and_future=True,
        from_editor=True,
    )

    assert starts(calendar) == [
        datetime(2026, 7, day, 8, 0, tzinfo=UTC) for day in (8, 15, 22, 29)
    ]
    assert len(calendar.events()) == 1


def test_an_edit_from_the_first_occurrence_left_keeps_the_series_whole(
    calendar,
) -> None:
    uid = series(calendar)
    delete_event(calendar, uid, "2026-07-06 09:00:00+00:00")

    update_event(
        calendar,
        uid,
        {
            "summary": "Later",
            "dtstart": datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 11, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=4",
        },
        recurrence_id="2026-07-13 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert summaries(calendar) == {
        datetime(2026, 7, day, 10, 0, tzinfo=UTC): "Later" for day in (13, 20, 27)
    }
    assert [str(e.icalendar_component["UID"]) for e in calendar.events()] == [uid]

    delete_event(calendar, uid, "2026-07-13 10:00:00+00:00", this_and_future=True)

    assert calendar.events() == []


@pytest.mark.parametrize("edited", [False, True], ids=["create", "first_date"])
def test_a_rule_the_start_is_not_on_starts_the_series_on_its_first_date(
    calendar, edited: bool
) -> None:
    rule = "FREQ=WEEKLY;COUNT=3;BYDAY=WE"
    uid = series(calendar, "FREQ=WEEKLY;COUNT=3" if edited else rule)

    if edited:
        update_event(
            calendar,
            uid,
            {
                "summary": "Standup",
                "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
                "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
                "rrule": rule,
            },
            recurrence_id="2026-07-06 09:00:00+00:00",
            this_and_future=True,
            from_editor=True,
        )

    assert starts(calendar) == [
        datetime(2026, 7, day, 9, 0, tzinfo=UTC) for day in (8, 15, 22)
    ]
    stored = calendar.events()[0].icalendar_component
    assert stored["DTSTART"].dt == datetime(2026, 7, 8, 9, 0, tzinfo=UTC)


def test_a_new_time_from_the_editor_keeps_the_days_another_app_gave_a_series(
    calendar,
) -> None:
    from custom_components.ha_caldav.api import import_ics

    import_ics(
        calendar,
        DATED.replace(
            "RRULE:FREQ=WEEKLY;COUNT=4\nRDATE:20260709T090000Z\n",
            "RRULE:FREQ=WEEKLY;COUNT=3;BYDAY=WE\n",
        ),
    )

    update_event(
        calendar,
        "live-dated",
        {
            "summary": "Later",
            "dtstart": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=MO",
        },
        recurrence_id="2026-07-06 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert summaries(calendar) == {
        datetime(2026, 7, day, 10, 0, tzinfo=UTC): "Later" for day in (6, 8, 15, 22)
    }


TEXTS_WITH_COPIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Apple Inc.//macOS 15.0//EN
BEGIN:VEVENT
UID:live-texts
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
SUMMARY:Lunch
DESCRIPTION;LANGUAGE=de:Mittagessen
LOCATION;ALTREP="https://example.com/room":Main St 1
GEO:52.520008;13.404954
X-ALT-DESC;FMTTYPE=text/html:<p>Mittagessen</p>
END:VEVENT
END:VCALENDAR
"""


def test_a_rename_keeps_the_texts_and_a_new_location_drops_its_position(
    calendar,
) -> None:
    from custom_components.ha_caldav.api import import_ics

    import_ics(calendar, TEXTS_WITH_COPIES)
    held = calendar.events()[0].icalendar_component
    shown = {
        "summary": "Lunch later",
        "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
        "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
        "description": "Mittagessen",
        "location": "Main St 1",
    }

    update_event(calendar, "live-texts", shown, from_editor=True)
    renamed = calendar.events()[0].icalendar_component
    update_event(
        calendar, "live-texts", {**shown, "location": "Other St 9"}, from_editor=True
    )
    moved = calendar.events()[0].icalendar_component

    for key in ("DESCRIPTION", "LOCATION"):
        assert renamed[key].params == held[key].params
    assert "GEO" in renamed
    assert "GEO" not in moved
    assert "X-ALT-DESC" in moved


ESCAPED_TEXTS = [
    r"SUMMARY:Backup to \\\\nas\\new",
    r"DESCRIPTION;LANGUAGE=de:Copy to C:\\New",
    "X-ALT-DESC;FMTTYPE=text/html:<p>Copy</p>",
    r'LOCATION;ALTREP="https://example.com/room":Room \\nas',
    "GEO:52.520008;13.404954",
]


def _escaped(kind: str, uid: str, *lines: str) -> str:
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//live//EN",
            f"BEGIN:{kind}",
            f"UID:{uid}",
            "DTSTAMP:20260101T000000Z",
            *lines,
            f"END:{kind}",
            "END:VCALENDAR",
            "",
        ]
    )


def _text_lines(calendar, name: str) -> list[str]:
    """The text lines of an item as the server holds it, folds joined."""
    import re

    body = calendar.client.request(str(calendar.url.join(name))).raw
    lines = re.sub(r"\r?\n[ \t]", "", body).splitlines()
    names = {line.split(":")[0].split(";")[0] for line in ESCAPED_TEXTS}
    return sorted(line for line in lines if re.split("[;:]", line)[0] in names)


def test_an_edit_keeps_texts_with_escapes_and_what_they_carry(calendar) -> None:
    from dataclasses import replace

    from homeassistant.components.todo import TodoItemStatus

    from custom_components.ha_caldav.coordinator import to_event, to_todo
    from custom_components.ha_caldav.todo import _item_data

    event = _escaped(
        "VEVENT",
        "live-escaped",
        "DTSTART:20260706T090000Z",
        "DTEND:20260706T100000Z",
        *ESCAPED_TEXTS,
    )
    todo = _escaped("VTODO", "live-escaped-todo", *ESCAPED_TEXTS[:3])
    assert _put_raw(calendar, "live-escaped.ics", event) < 300
    assert _put_raw(calendar, "live-escaped-todo.ics", todo) < 300
    held = _text_lines(calendar, "live-escaped.ics")
    held_todo = _text_lines(calendar, "live-escaped-todo.ics")
    shown = to_event(object_by_uid(calendar, "live-escaped").vobject_instance.vevent)
    item = to_todo(
        object_by_uid(calendar, "live-escaped-todo", todo=True).vobject_instance.vtodo
    )

    update_event(
        calendar,
        "live-escaped",
        {
            "summary": shown.summary,
            "dtstart": datetime(2026, 7, 6, 8, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "description": shown.description,
            "location": shown.location,
        },
        from_editor=True,
    )
    update_todo(
        calendar,
        "live-escaped-todo",
        _item_data(replace(item, status=TodoItemStatus.COMPLETED)),
    )

    assert _text_lines(calendar, "live-escaped.ics") == held
    assert _text_lines(calendar, "live-escaped-todo.ics") == held_todo
    moved = object_by_uid(calendar, "live-escaped").icalendar_component
    assert moved["DTSTART"].dt == datetime(2026, 7, 6, 8, 0, tzinfo=UTC)
    assert todos(calendar)[item.summary].status == TodoItemStatus.COMPLETED


def test_one_occurrence_of_an_invitation_is_answered_alone(calendar) -> None:
    from custom_components.ha_caldav.recurrence import respond_to_invitation

    addresses = scheduling_addresses(calendar.client)
    create_event(
        calendar,
        {
            "summary": "Live invite series",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=3",
            "attendees": [addresses[0]],
        },
    )
    uid = uid_of(calendar)

    respond_to_invitation(
        calendar, uid, "DECLINED", addresses, "2026-07-13 09:00:00+00:00"
    )

    replies = {}
    for component in calendar.event_by_uid(uid).icalendar_instance.walk("VEVENT"):
        held = component["ATTENDEE"]
        line = held[0] if isinstance(held, list) else held
        replies["RECURRENCE-ID" in component] = str(line.params.get("PARTSTAT"))
    assert replies == {False: "NEEDS-ACTION", True: "DECLINED"}
    proves("scheduling")


def test_the_busy_times_of_a_calendar_come_back(calendar) -> None:
    start = datetime(2026, 7, 7, 9, 0, tzinfo=UTC)
    end = datetime(2026, 7, 7, 10, 0, tzinfo=UTC)
    create_event(calendar, {"summary": "Live own busy", "dtstart": start, "dtend": end})

    try:
        report = calendar.freebusy_request(RANGE_START, RANGE_END)
    except ReportError:
        missing("busy", "server does not answer a free-busy query")

    assert any(
        datetime.fromisoformat(period["start"]) <= start
        and datetime.fromisoformat(period["end"]) >= end
        for period in busy_periods(report.icalendar_instance)
    )
    proves("busy")


def test_the_busy_times_of_an_account_come_back_from_the_outbox(calendar) -> None:
    from custom_components.ha_caldav.api import attendee_free_busy
    from custom_components.ha_caldav.capability import fetch_address_set

    addresses = fetch_address_set(calendar.client)
    mail = next((a for a in addresses if a.lower().startswith("mailto:")), None)
    if mail is None:
        missing("email", "the account has no email address to ask the server about")
    create_event(
        calendar,
        {
            "summary": "Live busy",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
        },
    )

    busy = attendee_free_busy(
        calendar.client, RANGE_START, RANGE_END, [mail, "nobody@example.org"], addresses
    )

    if busy[mail] is None:
        missing("others_busy", "the server answers without naming the person by href")
    assert busy["nobody@example.org"] is None
    assert {
        "start": "2026-07-06T09:00:00+00:00",
        "end": "2026-07-06T10:00:00+00:00",
    } in [
        {
            key: datetime.fromisoformat(value).astimezone(UTC).isoformat()
            for key, value in period.items()
        }
        for period in busy[mail]
    ]
    proves("email")


def test_the_busy_times_of_another_account_come_back_from_the_outbox(calendar) -> None:
    from custom_components.ha_caldav.api import attendee_free_busy

    own, _mail, other, _theirs, them = _invitee(calendar)
    theirs = next(
        held
        for held in other.principal().calendars()
        if "VEVENT" in held.get_supported_components()
    )
    create_event(
        theirs,
        {
            "summary": "Live busy elsewhere",
            "dtstart": datetime(2026, 7, 7, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 7, 10, 0, tzinfo=UTC),
        },
    )
    [held] = [
        item
        for item in theirs.events()
        if "Live busy elsewhere" in str(item.icalendar_component.get("SUMMARY"))
    ]
    try:
        busy = attendee_free_busy(calendar.client, RANGE_START, RANGE_END, [them], own)
    finally:
        enable_sockets()
        held.delete()

    spans = [
        {
            key: datetime.fromisoformat(value).astimezone(UTC).isoformat()
            for key, value in period.items()
        }
        for period in busy[them] or []
    ]
    if not spans:
        missing("others_busy", "the server reports other accounts as free")
    assert {
        "start": "2026-07-07T09:00:00+00:00",
        "end": "2026-07-07T10:00:00+00:00",
    } in spans
    proves("scheduling", "email", "others_busy")


@pytest.fixture
def journal_calendar(calendar):
    principal = calendar.client.principal()
    name = f"{CALENDAR_NAME}_journal"
    for existing in principal.calendars():
        if display_name(existing) == name:
            existing.delete()
    created = principal.make_calendar(
        name=name, supported_calendar_component_set=["VJOURNAL"]
    )
    if "VJOURNAL" not in created.get_supported_components():
        created.delete()
        missing("journal", "server holds no journal entries")
    yield created
    enable_sockets()
    created.delete()


def test_a_journal_entry_is_created_changed_found_and_deleted(journal_calendar) -> None:
    from custom_components.ha_caldav.journal import (
        create_journal,
        delete_journal,
        read_journals,
        update_journal,
    )

    create_journal(
        journal_calendar,
        {"summary": "Live diary", "description": "Rain", "start": date(2026, 7, 6)},
    )
    create_journal(journal_calendar, {"summary": "Live note"})
    [dated, undated] = read_journals(journal_calendar, None, None)
    assert (dated["summary"], dated["start"]) == ("Live diary", "2026-07-06")
    assert "start" not in undated

    update_journal(journal_calendar, dated["uid"], {"description": "Sun"})
    [found] = read_journals(journal_calendar, RANGE_START, RANGE_END)
    assert found["description"] == "Sun"
    assert (
        read_journals(
            journal_calendar,
            datetime(2027, 1, 1, tzinfo=UTC),
            datetime(2027, 2, 1, tzinfo=UTC),
        )
        == []
    )

    delete_journal(journal_calendar, dated["uid"])
    assert [entry["uid"] for entry in read_journals(journal_calendar, None, None)] == [
        undated["uid"]
    ]
    proves("journal")


def _other_client():
    if not OTHER:
        pytest.skip("server has no second account")
    return build_client(URL, OTHER, PASSWORD, connection_kwargs({}))


def _delegate(client, delegate, group: str = "calendar-proxy-write") -> int:
    """Make delegate the one in a proxy group of the account of client, or nobody."""
    url = f"{str(client.principal().url).rstrip('/')}/{group}/"
    href = f"<d:href>{urlparse(str(delegate.url)).path}</d:href>" if delegate else ""
    body = (
        '<d:propertyupdate xmlns:d="DAV:"><d:set><d:prop><d:group-member-set>'
        f"{href}</d:group-member-set></d:prop></d:set></d:propertyupdate>"
    )
    headers = {"Content-Type": "application/xml; charset=utf-8"}
    return client.request(url, "PROPPATCH", body, headers).status


def test_a_calendar_is_shared_with_another_account_and_taken_back(calendar) -> None:
    from custom_components.ha_caldav.sharing import (
        read_shares,
        share_calendar,
        unshare_calendar,
    )

    other = _other_client()
    try:
        assert read_shares(calendar) == []
    except Refused:
        missing("sharing", "server shares calendars in no dialect known here")

    share_calendar(calendar, OTHER, write=True)

    [share] = read_shares(calendar)
    assert (share["user"], share["access"]) == (OTHER, "read_write")
    assert any(
        CALENDAR_NAME in display_name(shared)
        for shared in other.principal().calendars()
    )
    with pytest.raises(Refused, match="sharee_not_found"):
        share_calendar(calendar, "nobody-by-that-name", write=False)

    unshare_calendar(calendar, OTHER)

    assert read_shares(calendar) == []
    assert not any(
        CALENDAR_NAME in display_name(shared)
        for shared in other.principal().calendars()
    )
    proves("sharing")


def test_a_delegate_sees_the_calendars_of_the_account_it_acts_for(calendar) -> None:
    from custom_components.ha_caldav.capability import (
        account_calendars,
        fetch_capabilities,
    )
    from custom_components.ha_caldav.connection import calendar_key

    other = _other_client()
    try:
        granted = _delegate(calendar.client, other.principal())
    except Exception:  # noqa: BLE001
        missing("delegation", "server has no delegation")
    calendars, delegations = account_calendars(other)
    if granted != 207 or not delegations:
        missing("delegation", "server has no delegation")
    try:
        key = calendar_key(calendar.url)
        [delegated] = [
            item for item in calendars if CALENDAR_NAME in display_name(item)
        ]
        assert calendar_key(delegated.url) == key
        assert display_name(delegated).startswith(f"{CALENDAR_NAME} ({USERNAME}")
        assert fetch_capabilities(other, delegations)[key].writable is True
        create_event(
            delegated,
            {
                "summary": "Live delegated",
                "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
                "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            },
        )
        assert len(calendar.events()) == 1
    finally:
        _delegate(calendar.client, None)
    proves("delegation")


def test_the_server_tells_whom_the_account_acts_for(calendar) -> None:
    from custom_components.ha_caldav.capability import account_calendars

    assert account_calendars(calendar.client)[1] is not None


def test_an_own_calendar_shared_with_the_account_one_acts_for_is_listed_once(
    calendar,
) -> None:
    from custom_components.ha_caldav.capability import account_calendars
    from custom_components.ha_caldav.connection import calendar_key
    from custom_components.ha_caldav.sharing import share_calendar, unshare_calendar

    other = _other_client()
    theirs = other.principal()
    try:
        share_calendar(calendar, OTHER, write=True)
    except Refused:
        missing("sharing", "server shares calendars in no dialect known here")
    try:
        try:
            granted = _delegate(other, calendar.client.principal())
        except Exception:  # noqa: BLE001
            missing("delegation", "server has no delegation")
        calendars, delegations = account_calendars(calendar.client)
        if granted != 207 or not delegations:
            missing("delegation", "server has no delegation")
        home = calendar_key(theirs.calendar_home_set.url)
        assert not [
            display_name(item)
            for item in calendars
            if calendar_key(item.url).startswith(home + "/")
            and CALENDAR_NAME in display_name(item)
        ]
    finally:
        _delegate(other, None)
        unshare_calendar(calendar, OTHER)
    proves("sharing", "delegation")


def _shared_with_other(calendar, write: bool = True):
    from custom_components.ha_caldav.sharing import share_calendar

    other = _other_client()
    try:
        share_calendar(calendar, OTHER, write=write)
    except Refused:
        missing("sharing", "server shares calendars in no dialect known here")
    return other


def test_a_calendar_both_shared_and_delegated_is_listed_for_each_way_and_stored_once(
    calendar,
) -> None:
    from custom_components.ha_caldav.api import move_event
    from custom_components.ha_caldav.capability import account_calendars
    from custom_components.ha_caldav.sharing import unshare_calendar

    other = _shared_with_other(calendar)
    group = "calendar-proxy-write"
    try:
        try:
            granted = _delegate(calendar.client, other.principal(), group)
        except Exception:  # noqa: BLE001
            missing("delegation", "server has no delegation")
        calendars, delegations = account_calendars(other)
        if granted != 207 or not delegations:
            missing("delegation", "server has no delegation")
        share, delegated = (
            item for item in calendars if CALENDAR_NAME in display_name(item)
        )
        for index, way in enumerate((share, delegated)):
            create_event(
                way,
                {
                    "summary": f"Live {index}",
                    "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
                    "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
                },
            )
        assert len(calendar.events()) == 2
        uid = str(calendar.events()[0].icalendar_component["UID"])
        for source, target in ((share, delegated), (delegated, share)):
            with pytest.raises(Refused):
                move_event(source, target, uid, False)
        assert len(calendar.events()) == 2
    finally:
        _delegate(calendar.client, None, group)
        unshare_calendar(calendar, OTHER)
    proves("sharing", "delegation")


def test_only_the_owner_shares_a_calendar_shared_with_the_account(calendar) -> None:
    from custom_components.ha_caldav.sharing import (
        read_shares,
        share_calendar,
        unshare_calendar,
    )

    other = _shared_with_other(calendar)
    try:
        [instance] = [
            item
            for item in other.principal().calendars()
            if CALENDAR_NAME in display_name(item)
        ]
        assert isinstance(read_shares(instance), list)
        with pytest.raises(Refused, match="shared_calendar"):
            share_calendar(instance, USERNAME, write=False)
        with pytest.raises(Refused, match="shared_calendar"):
            unshare_calendar(instance, OTHER)
        [share] = read_shares(calendar)
        assert (share["user"], share["access"]) == (OTHER, "read_write")
    finally:
        unshare_calendar(calendar, OTHER)
    proves("sharing")


def test_sharing_again_by_email_with_the_same_access_is_no_error(calendar) -> None:
    from custom_components.ha_caldav.capability import fetch_address_set
    from custom_components.ha_caldav.sharing import (
        read_shares,
        share_calendar,
        unshare_calendar,
    )

    other = _shared_with_other(calendar)
    unshare_calendar(calendar, OTHER)
    with pytest.raises(Refused, match="sharee_not_found"):
        share_calendar(calendar, "nobody@example.com", write=False)
    emails = [
        address.removeprefix("mailto:")
        for address in fetch_address_set(other)
        if address.lower().startswith("mailto:")
    ]
    if not emails:
        missing("share_email", "second account has no email address")
    try:
        share_calendar(calendar, emails[0], write=False)
        share_calendar(calendar, emails[0], write=False)
        [share] = read_shares(calendar)
        assert share["access"] == "read"
    finally:
        unshare_calendar(calendar, emails[0])
    proves("sharing", "share_email")


def test_a_share_made_by_name_is_changed_and_taken_back_by_email(calendar) -> None:
    from custom_components.ha_caldav.capability import fetch_address_set
    from custom_components.ha_caldav.sharing import (
        read_shares,
        share_calendar,
        unshare_calendar,
    )

    other = _shared_with_other(calendar, write=False)
    try:
        emails = [
            address
            for address in fetch_address_set(other)
            if address.lower().startswith("mailto:")
        ]
        if not emails:
            missing("share_email", "second account has no email address")

        try:
            share_calendar(calendar, emails[0], write=True)
        except Refused:
            missing("share_alias", "the server keeps the names of an account apart")
        [share] = read_shares(calendar)
        assert share["access"] == "read_write"
        unshare_calendar(calendar, emails[0].removeprefix("mailto:"))

        assert read_shares(calendar) == []
    finally:
        if read_shares(calendar):
            unshare_calendar(calendar, OTHER)
    proves("sharing", "share_email", "share_alias")


def _invitee(calendar) -> tuple[list[str], str, object, list[str], str]:
    from custom_components.ha_caldav.capability import fetch_address_set

    own = scheduling_addresses(calendar.client)
    other = _other_client()
    theirs = fetch_address_set(other)
    mail = next((a for a in own if a.lower().startswith("mailto:")), None)
    them = next((a for a in theirs if a.lower().startswith("mailto:")), None)
    if mail is None or them is None:
        missing("email", "an account has no email address to invite")
    # SOGo creates the calendar of an account on its first visit, not on delivery.
    other.principal().calendars()
    return own, mail, other, theirs, them


def _unfolded(text: str) -> str:
    return text.replace("\r\n ", "").replace("\n ", "")


def _inbox(client, marker: str) -> int:
    items = client.principal().schedule_inbox().get_items()
    return sum(marker in _unfolded(str(item.data)) for item in items)


def _copy_of(client, uid: str):
    for held in client.principal().calendars():
        for item in held.search(event=True):
            if uid in _unfolded(str(item.data)):
                return held, item
    return None


def _answer_of(text: str, address: str) -> str:
    who = address.split(":", 1)[1].lower()
    line = next(
        line
        for line in _unfolded(text).splitlines()
        if line.startswith("ATTENDEE") and who in line.lower()
    )
    return line.split(":", 1)[0]


def _forget_copies(client, uid: str) -> None:
    deleted = set()
    while (found := _copy_of(client, uid)) is not None:
        assert str(found[1].url) not in deleted, f"{found[1].url} outlived its delete"
        deleted.add(str(found[1].url))
        found[1].delete()


def test_an_alarm_added_by_the_organizer_tells_the_attendees_nothing(
    calendar,
) -> None:
    own, mail, other, _theirs, them = _invitee(calendar)
    create_event(
        calendar,
        {
            "summary": "Live quiet alarm",
            "dtstart": datetime(2026, 7, 14, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 14, 10, 0, tzinfo=UTC),
            "attendees": [them],
        },
        mail,
    )
    uid = uid_of(calendar)
    try:
        if not (invited := _inbox(other, uid)):
            missing("inbox", "the server leaves no invitation in the inbox")
        update_event(calendar, uid, {"alarms": [15]}, own_address=mail, addresses=own)
        alarmed = _inbox(other, uid)
        stored = _unfolded(str(calendar.event_by_uid(uid).data))
        update_event(
            calendar,
            uid,
            {"summary": "Live loud rename"},
            own_address=mail,
            addresses=own,
        )
        renamed = _inbox(other, uid)
    finally:
        _forget_copies(other, uid)

    assert "BEGIN:VALARM" in stored
    assert "SEQUENCE:1" not in stored
    assert invited == alarmed < renamed
    proves("scheduling", "email", "inbox")


def test_moving_an_event_asks_the_attendees_to_answer_again(calendar) -> None:
    from custom_components.ha_caldav.recurrence import respond_to_invitation

    own, mail, other, theirs, them = _invitee(calendar)
    create_event(
        calendar,
        {
            "summary": "Live moved meeting",
            "dtstart": datetime(2026, 7, 15, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 15, 10, 0, tzinfo=UTC),
            "attendees": [them],
        },
        mail,
    )
    uid = uid_of(calendar)
    try:
        found = _copy_of(other, uid)
        if found is None:
            missing("delivery", "the server delivers no invitation to the attendee")
        respond_to_invitation(found[0], uid, "ACCEPTED", theirs)
        update_event(
            calendar, uid, {"summary": "Live renamed"}, own_address=mail, addresses=own
        )
        renamed = _answer_of(str(calendar.event_by_uid(uid).data), them)
        if "PARTSTAT=ACCEPTED" not in renamed:
            missing("replies", "the server asks again on every change by the organizer")
        update_event(
            calendar,
            uid,
            {
                "dtstart": datetime(2026, 7, 15, 14, 0, tzinfo=UTC),
                "dtend": datetime(2026, 7, 15, 15, 0, tzinfo=UTC),
            },
            own_address=mail,
            addresses=own,
        )
        moved = _answer_of(str(calendar.event_by_uid(uid).data), them)
    finally:
        _forget_copies(other, uid)

    assert "PARTSTAT=NEEDS-ACTION" in moved
    assert "RSVP=TRUE" in moved
    proves("scheduling", "email", "delivery", "replies")


def test_moving_an_organized_event_to_another_calendar_keeps_the_attendees_copy(
    calendar,
) -> None:
    from custom_components.ha_caldav.api import move_event

    own, mail, other, _theirs, them = _invitee(calendar)
    principal = calendar.client.principal()
    target_name = f"{CALENDAR_NAME}_target"
    for existing in principal.calendars():
        if display_name(existing) == target_name:
            existing.delete()
    target = principal.make_calendar(name=target_name)
    create_event(
        calendar,
        {
            "summary": "Live moved invitation",
            "dtstart": datetime(2026, 7, 16, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 16, 10, 0, tzinfo=UTC),
            "attendees": [them],
        },
        mail,
    )
    uid = uid_of(calendar)
    try:
        if _copy_of(other, uid) is None:
            missing("delivery", "the server delivers no invitation to the attendee")
        move_event(calendar, target, uid, keep_original=False)
        kept = _copy_of(other, uid)
    finally:
        _forget_copies(other, uid)
        enable_sockets()
        target.delete()

    assert kept is not None
    assert "STATUS:CANCELLED" not in _unfolded(str(kept[1].data))
    proves("scheduling", "email", "delivery")


def _raw(uid: str, summary: str = "Raw") -> str:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//live//EN\r\nBEGIN:VEVENT\r\n"
        f"UID:{uid}\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20260708T090000Z\r\n"
        f"DTEND:20260708T100000Z\r\nSUMMARY:{summary}\r\nEND:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


def _put_raw(calendar, name: str, body: str) -> int:
    from caldav.lib.error import AuthorizationError

    try:
        response = calendar.client.put(
            str(calendar.url.join(name)), body, {"Content-Type": "text/calendar"}
        )
    except AuthorizationError:
        return 403
    return response.status


def test_the_server_refuses_a_write_over_a_version_it_moved_past(calendar) -> None:
    from caldav.elements import dav

    from custom_components.ha_caldav.api import put_resource

    create_event(
        calendar,
        {
            "summary": "Meeting",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
        },
    )
    mine = object_by_uid(calendar, uid_of(calendar))
    mine.load()
    seen = mine.props[dav.GetEtag.tag]
    other = object_by_uid(calendar, uid_of(calendar))
    other.data = other.data.replace("Meeting", "Changed elsewhere")
    put_resource(other)

    mine.data = mine.data.replace("Meeting", "Mine")
    with pytest.raises(Refused, match="etag_conflict"):
        put_resource(mine, seen)
    assert "Changed elsewhere" in summaries(calendar).values()


def test_an_import_leaves_an_object_stored_under_its_resource_name_alone(
    calendar,
) -> None:
    """A uid lookup cannot see an object whose resource is named after another uid."""
    from custom_components.ha_caldav.api import import_ics

    if "/SOGo/" in (URL or ""):
        pytest.skip("SOGo ignores If-None-Match and overwrites")

    assert _put_raw(calendar, "taken.ics", _raw("someone-else")) in (200, 201, 204)

    with pytest.raises(Refused, match="uid_clash"):
        import_ics(calendar, _raw("taken", "Imported"))

    assert "Raw" in summaries(calendar).values()


ZONED_DAY = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//live//EN\r\n"
    "BEGIN:VEVENT\r\nUID:live-bins\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART;VALUE=DATE:20260708\r\nDTEND;VALUE=DATE:20260709\r\nSUMMARY:Bins\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:live-recycling\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART;VALUE=DATE:20260701\r\nDTEND;VALUE=DATE:20260702\r\n"
    "RRULE:FREQ=WEEKLY;COUNT=4\r\nSUMMARY:Recycling\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:live-floating\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART:20260708T090000\r\nDTEND:20260708T091000\r\nSUMMARY:Floating\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:live-zoned\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART;TZID=Europe/Berlin:20260708T090000\r\n"
    "DTEND;TZID=Europe/Berlin:20260708T091000\r\nSUMMARY:Zoned\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)

DAY = {"Bins", "Recycling"}


@pytest.mark.parametrize(
    ("zone", "windows"),
    [
        (
            "Asia/Tokyo",
            {
                (0, 0): DAY,
                (8, 45): DAY,
                (9, 0): DAY | {"Floating"},
                (16, 0): DAY | {"Zoned"},
                (23, 45): DAY,
            },
        ),
        (
            "America/Los_Angeles",
            {
                (0, 0): DAY | {"Zoned"},
                (8, 45): DAY,
                (9, 0): DAY | {"Floating"},
                (23, 45): DAY,
            },
        ),
    ],
)
async def test_a_trigger_window_in_any_zone_finds_what_starts_in_it(
    hass, calendar, zone: str, windows: dict
) -> None:
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from pytest_homeassistant.common import MockConfigEntry

    from custom_components.ha_caldav.api import import_ics
    from custom_components.ha_caldav.capability import Capability
    from custom_components.ha_caldav.const import DOMAIN
    from custom_components.ha_caldav.coordinator import HaCaldavCoordinator

    await hass.config.async_set_time_zone(zone)
    import_ics(calendar, ZONED_DAY)
    entry = MockConfigEntry(domain=DOMAIN, data={}, title="live")
    entry.add_to_hass(hass)
    coordinator = HaCaldavCoordinator(
        hass,
        entry,
        calendar,
        Capability(frozenset({"VEVENT"}), True),
        7,
        True,
        timedelta(minutes=15),
    )
    if "/SOGo/" in (URL or ""):
        # SOGo stores a floating time in the zone of its own user.
        windows = {at: expected - {"Floating"} for at, expected in windows.items()}

    found = {}
    for at, expected in windows.items():
        start = datetime(2026, 7, 8, *at, tzinfo=ZoneInfo(zone))
        events = await coordinator.async_get_events(
            start, start + timedelta(minutes=15)
        )
        found[at] = ({event.summary for event in events}, expected)

    assert all(got == expected for got, expected in found.values()), found


async def test_a_view_shows_what_another_client_did_since_the_last_one(
    hass, calendar
) -> None:
    from datetime import timedelta

    from pytest_homeassistant.common import MockConfigEntry

    from custom_components.ha_caldav.capability import Capability
    from custom_components.ha_caldav.const import DOMAIN
    from custom_components.ha_caldav.coordinator import HaCaldavCoordinator

    other = build_client(URL, USERNAME, PASSWORD, connection_kwargs({}))
    href = f"{str(calendar.url).rstrip('/')}/shared.ics"

    def put(summary: str, hour: int) -> None:
        body = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//ha_caldav//live//EN\r\n"
            "BEGIN:VEVENT\r\nUID:shared\r\nDTSTAMP:20260701T100000Z\r\n"
            f"DTSTART:20260706T{hour:02}0000Z\r\nDTEND:20260706T{hour + 1:02}0000Z\r\n"
            f"SUMMARY:{summary}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        answer = other.put(href, body, {"Content-Type": "text/calendar; charset=utf-8"})
        assert answer.status in (201, 204), answer.status

    entry = MockConfigEntry(domain=DOMAIN, data={}, title="live")
    entry.add_to_hass(hass)
    coordinator = HaCaldavCoordinator(
        hass,
        entry,
        calendar,
        Capability(frozenset({"VEVENT"}), True),
        7,
        True,
        timedelta(minutes=15),
    )

    async def shown() -> list[tuple[str, int]]:
        events = await coordinator.async_get_events(RANGE_START, RANGE_END)
        return [(event.summary, event.start.astimezone(UTC).hour) for event in events]

    put("Planned", 9)
    seen = [await shown(), await shown()]
    other.request(href, "DELETE")
    put("Put back", 11)
    seen.append(await shown())
    put("Renamed on the phone", 11)
    seen.append(await shown())
    other.request(href, "DELETE")
    seen.append(await shown())

    assert seen == [
        [("Planned", 9)],
        [("Planned", 9)],
        [("Put back", 11)],
        [("Renamed on the phone", 11)],
        [],
    ]


def test_the_last_date_of_a_series_is_found_where_it_was_moved_to(calendar) -> None:
    from custom_components.ha_caldav.coordinator import search_events

    uid = series(calendar)
    start = datetime(2026, 8, 6, 9, 0, tzinfo=UTC)
    end = datetime(2026, 8, 6, 10, 0, tzinfo=UTC)
    update_event(
        calendar,
        uid,
        {"dtstart": start, "dtend": end},
        recurrence_id="2026-07-27 09:00:00+00:00",
    )

    [found] = search_events(calendar, start, end)
    assert f"UID:{uid}" in found.data


def test_a_daily_series_of_many_years_leaves_the_others_readable(calendar) -> None:
    from custom_components.ha_caldav.coordinator import search_events

    for summary, year, rrule in (("Pills", 2010, "FREQ=DAILY"), ("Dentist", 2026, "")):
        create_event(
            calendar,
            {
                "summary": summary,
                "dtstart": datetime(year, 7, 6, 9, 0, tzinfo=UTC),
                "dtend": datetime(year, 7, 6, 10, 0, tzinfo=UTC),
                "rrule": rrule,
            },
        )

    found = search_events(calendar, RANGE_START, RANGE_END)

    assert any("SUMMARY:Dentist" in event.data for event in found)


@pytest.mark.parametrize("of_one_date", [False, True])
@pytest.mark.parametrize("field", ["summary", "description"])
def test_a_guest_of_single_dates_is_heard_after_the_organizer_changed_something(
    calendar, field: str, of_one_date: bool
) -> None:
    from custom_components.ha_caldav.recurrence import respond_to_invitation

    own, mail, other, theirs, them = _invitee(calendar)
    start = datetime(2027, 1, 5, 18, 0, tzinfo=UTC)
    create_event(
        calendar,
        {
            "summary": "Live club",
            "dtstart": start,
            "dtend": start + timedelta(hours=1),
            "rrule": "FREQ=WEEKLY;COUNT=6",
        },
        mail,
    )
    uid = uid_of(calendar)
    dates = [str(start + timedelta(weeks=weeks)) for weeks in (1, 3)]
    who = {"own_address": mail, "addresses": own}
    try:
        for date_ in dates:
            update_event(calendar, uid, {"attendees": [them]}, date_, **who)
        changed = dates[0] if of_one_date else None
        update_event(calendar, uid, {field: "Live choir"}, changed, **who)
        found = _copy_of(other, uid)
        if found is None:
            missing("delivery", "the server delivers no invitation to the attendee")
        for date_ in dates:
            respond_to_invitation(found[0], uid, "DECLINED", theirs, date_)
        answered = _unfolded(str(calendar.event_by_uid(uid).data))
    finally:
        if (left := _copy_of(other, uid)) is not None:
            delete_event(left[0], uid, addresses=theirs)

    parts = [part for part in answered.split("BEGIN:VEVENT") if "RECURRENCE-ID" in part]
    assert ["PARTSTAT=DECLINED" in _answer_of(part, them) for part in parts] == [
        True,
        True,
    ]
    proves("scheduling", "email", "delivery")


def test_a_calendar_whose_reminders_sogo_hides_is_told_apart(calendar) -> None:
    from custom_components.ha_caldav.capability import account_calendars
    from custom_components.ha_caldav.color import fetch_collections
    from custom_components.ha_caldav.connection import calendar_key

    if "/SOGo/" not in (URL or ""):
        pytest.skip("only SOGo hides reminders")
    create_event(
        calendar,
        {
            "summary": "Live reminded",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "alarms": [{"minutes_before": 10}],
        },
    )
    other, url, space = _other_client(), str(calendar.url), "urn:inverse:params:xml:ns:"

    def send(client, method: str, body: str) -> None:
        client.request(url, method, body, {"Content-Type": "application/xml"})

    def seen() -> tuple[bool, bool]:
        calendars, delegations = account_calendars(other)
        key = calendar_key(url)
        [shared] = [item for item in calendars if calendar_key(item.url) == key]
        [event] = shared.events()
        held = fetch_collections(other, delegations, sogo=True)[key]
        return held.silenced, "BEGIN:VALARM" in str(event.data)

    acl = f'<acl-query xmlns="{space}inverse-dav">'
    roles = f'{acl}<set-roles user="{OTHER}"><PublicModifier/></set-roles></acl-query>'
    send(calendar.client, "POST", roles)
    send(other, "POST", f'<subscribe xmlns="{space}inverse-dav"/>')
    try:
        subscribed = seen()
        send(
            other,
            "PROPPATCH",
            '<d:propertyupdate xmlns:d="DAV:"><d:set><d:prop>'
            f'<calendar-show-alarms xmlns="{space}inverse-dav">true'
            "</calendar-show-alarms></d:prop></d:set></d:propertyupdate>",
        )
        shown = seen()
    finally:
        send(other, "POST", f'<unsubscribe xmlns="{space}inverse-dav"/>')
        remove = f'{acl}<remove-user user="{OTHER}"/></acl-query>'
        send(calendar.client, "POST", remove)

    assert subscribed == (True, False)
    assert shown == (False, True)
