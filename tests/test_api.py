from datetime import UTC, date, datetime, timedelta
from unittest.mock import ANY, Mock, patch
from uuid import UUID
from zoneinfo import ZoneInfo

import caldav
from caldav.calendarobjectresource import Event as CaldavEvent
from caldav.davclient import requests
from caldav.elements import dav, ical
from caldav.lib.error import (
    AuthorizationError,
    DAVError,
    NotFoundError,
    PutError,
    ReportError,
)
from caldav.lib.url import URL
from conftest import RecordingClient, dav_calendar, written_through
from icalendar import Calendar as ICalCalendar
import pytest
from test_subtasks import TodoList
from test_todo_recurrence import FakeTodoCalendar
import vobject

from custom_components.ha_caldav.api import (
    _SORT_GAP,
    attendee_free_busy,
    create_calendar,
    create_event,
    create_todo,
    delete_calendar,
    delete_todos,
    export_ics,
    free_busy,
    import_ics,
    move_event,
    move_todo,
    reorder_todos,
    set_calendar_color,
    update_todo,
)
from custom_components.ha_caldav.capability import Capability
from custom_components.ha_caldav.const import EVENT_ATTRIBUTES, SORT_ORDER_PROPERTY
from custom_components.ha_caldav.errors import Refused
from custom_components.ha_caldav.extras import apply_extras
from custom_components.ha_caldav.recurrence import (
    delete_event,
    respond_to_invitation,
    update_event,
)

EVENT = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
    "BEGIN:VEVENT\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART;TZID=Europe/Berlin:20260706T090000\r\n"
    "DTEND;TZID=Europe/Berlin:20260706T100000\r\nSUMMARY:Standup\r\n"
    "RELATED-TO:parent-uid\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
)


def _missing_calendar() -> Mock:
    calendar = dav_calendar()
    calendar.event_by_uid.side_effect = NotFoundError("nope")
    calendar.todo_by_uid.side_effect = NotFoundError("nope")
    calendar.journal_by_uid.side_effect = NotFoundError("nope")
    calendar.search.return_value = []
    return calendar


def _written(calendar: Mock) -> list[str]:
    return calendar.client.bodies


def _component(body: str, name: str = "VEVENT"):
    return next(iter(ICalCalendar.from_ical(body).walk(name)))


def test_create_event_sends_one_complete_document() -> None:
    calendar = dav_calendar()

    create_event(
        calendar,
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "alarms": [15],
            "url": "https://meet.example.com/x",
        },
    )

    assert len(_written(calendar)) == 1
    assert calendar.add_event.call_count == 0
    body = _written(calendar)[-1]
    assert "TRIGGER:-PT15M" in body
    assert "https://meet.example.com/x" in body


def test_create_todo_marked_done_carries_the_completion_properties() -> None:
    calendar = dav_calendar()

    create_todo(calendar, {"summary": "Already done", "status": "COMPLETED"})

    body = _written(calendar)[-1]
    component = _component(body, "VTODO")
    assert str(component["STATUS"]) == "COMPLETED"
    assert int(component["PERCENT-COMPLETE"]) == 100
    assert "COMPLETED" in component


def test_import_refuses_a_document_that_would_overwrite() -> None:
    calendar = dav_calendar()

    with pytest.raises(Refused, match="uid_clash"):
        import_ics(calendar, EVENT)

    assert calendar.client.puts == []


def test_import_refuses_a_kind_the_calendar_does_not_hold_before_writing() -> None:
    calendar = _missing_calendar()
    todo = EVENT.replace("VEVENT", "VTODO").replace("DTEND", "DUE")

    with pytest.raises(Refused, match="no_todos"):
        import_ics(calendar, todo, frozenset({"VEVENT"}))

    assert calendar.client.puts == []


def test_import_of_an_empty_text_says_the_document_is_empty() -> None:
    with pytest.raises(Refused, match="document_empty"):
        import_ics(_missing_calendar(), "  \n")


def test_import_keeps_relations_and_carries_one_timezone() -> None:
    calendar = _missing_calendar()

    assert import_ics(calendar, EVENT) == ["uid-1"]

    body = _written(calendar)[0]
    # caldav's Calendar.save_object follows RELATED-TO and rewrites what it names.
    assert "RELATED-TO:parent-uid" in body
    assert body.count("BEGIN:VTIMEZONE") == 1
    assert "TZID=Europe/Berlin" in body


def test_import_generates_a_timezone_the_document_left_out() -> None:
    calendar = _missing_calendar()
    without_zone = EVENT.replace("RELATED-TO:parent-uid\r\n", "")

    import_ics(calendar, without_zone)

    # RFC 5545 requires the referenced TZID to be defined in the same object.
    assert "BEGIN:VTIMEZONE" in _written(calendar)[0]


def test_import_groups_a_series_into_one_resource() -> None:
    calendar = _missing_calendar()
    series = EVENT.replace(
        "END:VEVENT\r\nEND:VCALENDAR",
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "RECURRENCE-ID;TZID=Europe/Berlin:20260713T090000\r\n"
        "DTSTART;TZID=Europe/Berlin:20260713T110000\r\n"
        "DTEND;TZID=Europe/Berlin:20260713T120000\r\nSUMMARY:Moved\r\n"
        "END:VEVENT\r\nEND:VCALENDAR",
    )

    import_ics(calendar, series)

    # RFC 4791 allows one uid per calendar object resource.
    assert len(_written(calendar)) == 1
    assert _written(calendar)[0].count("BEGIN:VEVENT") == 2


def test_import_stores_a_todo_as_a_todo() -> None:
    calendar = _missing_calendar()
    document = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
        "BEGIN:VTODO\r\nUID:t-1\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Task\r\n"
        "END:VTODO\r\nEND:VCALENDAR\r\n"
    )

    import_ics(calendar, document)

    body = _written(calendar)[0]
    assert "BEGIN:VTODO" in body
    assert "BEGIN:VEVENT" not in body


ORPHAN_OVERRIDE = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
    "BEGIN:VEVENT\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
    "RECURRENCE-ID:20260713T090000Z\r\nDTSTART:20260713T110000Z\r\n"
    "DTEND:20260713T120000Z\r\nSUMMARY:Moved\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
)


def test_import_stores_an_object_whose_first_component_is_an_exception() -> None:
    """caldav reads its recurrence handling off the first non-timezone component,
    and on a RECURRENCE-ID there looks up a uid the target does not hold yet."""
    calendar = _missing_calendar()

    assert import_ics(calendar, ORPHAN_OVERRIDE) == ["uid-1"]
    assert "RECURRENCE-ID" in _written(calendar)[0]


def test_move_carries_an_object_whose_first_component_is_an_exception() -> None:
    event = written_through(Mock(data=ORPHAN_OVERRIDE))
    source, target = Mock(), dav_calendar()
    source.event_by_uid.return_value = event
    target.event_by_uid.side_effect = NotFoundError("uid-1 not found on server")
    target.todo_by_uid.side_effect = NotFoundError("uid-1 not found on server")
    target.journal_by_uid.side_effect = NotFoundError("uid-1 not found on server")
    target.search.return_value = []

    move_event(source, target, "uid-1", keep_original=False)

    assert "RECURRENCE-ID" in _written(target)[0]
    event.delete.assert_called_once()


@pytest.mark.parametrize(
    ("document", "key"),
    [
        (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nEND:VCALENDAR\r\n",
            "document_empty",
        ),
        (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\n"
            "DTSTAMP:20260101T000000Z\r\nSUMMARY:x\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n",
            "document_no_uid",
        ),
    ],
)
def test_import_refuses_a_document_it_cannot_address(document, key) -> None:
    with pytest.raises(Refused, match=key):
        import_ics(_missing_calendar(), document)


def test_export_of_one_object_returns_it_verbatim() -> None:
    """caldav normalizes the line endings it read, which RFC 5545 3.1 has as CRLF."""
    calendar = dav_calendar()
    calendar.event_by_uid.return_value = CaldavEvent(calendar.client, data=EVENT)

    exported = export_ics(calendar, "uid-1")

    assert exported == EVENT
    assert exported.count("\n") == exported.count("\r\n")


def test_export_of_one_object_finds_a_todo_too() -> None:
    body = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VTODO\r\nUID:t-1\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Task\r\n"
        "END:VTODO\r\nEND:VCALENDAR\r\n"
    )
    calendar = Mock()
    calendar.event_by_uid.side_effect = NotFoundError("not an event")
    calendar.todo_by_uid.return_value = Mock(
        icalendar_instance=ICalCalendar.from_ical(body)
    )

    assert export_ics(calendar, "t-1") == body


def test_export_of_one_object_keeps_the_map_location_of_apple_calendar() -> None:
    place = "X-APPLE-STRUCTURED-LOCATION;VALUE=URI:geo:37.334859,-122.009040\r\n"
    body = EVENT.replace("RELATED-TO:parent-uid\r\n", place)
    event = CaldavEvent(Mock(), data=body)
    # caldav's uid lookup has parsed it by then.
    assert event.icalendar_instance is not None
    calendar = Mock()
    calendar.event_by_uid.return_value = event

    assert export_ics(calendar, "uid-1") == body


def _export_item(uid: str) -> Mock:
    return Mock(
        url=f"https://dav.test/cal/{uid}.ics",
        icalendar_instance=ICalCalendar.from_ical(EVENT.replace("uid-1", uid)),
    )


def test_export_of_the_calendar_carries_each_timezone_once() -> None:
    items = [_export_item("a"), _export_item("b")]
    calendar = Mock()
    calendar.search.side_effect = lambda **kwargs: items if kwargs.get("event") else []

    document = export_ics(calendar, None)

    assert document.count("BEGIN:VEVENT") == 2
    # RFC 5545 allows one definition per TZID in a VCALENDAR.
    assert document.count("BEGIN:VTIMEZONE") == 1


def _move_pair() -> tuple[Mock, Mock, Mock]:
    event = written_through(Mock(data=EVENT))
    source, target = Mock(), dav_calendar()
    source.event_by_uid.return_value = event
    target.event_by_uid.side_effect = NotFoundError("uid-1 not found on server")
    target.todo_by_uid.side_effect = NotFoundError("uid-1 not found on server")
    target.journal_by_uid.side_effect = NotFoundError("uid-1 not found on server")
    target.search.return_value = []
    return event, source, target


def test_move_writes_to_the_target_and_removes_the_source() -> None:
    event, source, target = _move_pair()

    move_event(source, target, "uid-1", keep_original=False)

    assert "RELATED-TO:parent-uid" in _written(target)[0]
    event.delete.assert_called_once()


def test_move_can_keep_the_original() -> None:
    event, source, target = _move_pair()

    move_event(source, target, "uid-1", keep_original=True)

    assert len(_written(target)) == 1
    event.delete.assert_not_called()


def test_moving_onto_the_calendar_the_event_is_already_on_is_refused() -> None:
    """caldav names the resource after the uid."""
    event = written_through(Mock(data=EVENT))
    calendar = dav_calendar()
    calendar.event_by_uid.return_value = event

    with pytest.raises(Refused, match="uid_clash"):
        move_event(calendar, calendar, "uid-1", keep_original=False)

    assert calendar.client.puts == []
    event.delete.assert_not_called()


def test_moving_onto_a_calendar_that_holds_the_uid_is_refused() -> None:
    event = written_through(Mock(data=EVENT))
    source, target = Mock(), dav_calendar()
    source.event_by_uid.return_value = event
    target.event_by_uid.return_value = Mock()

    with pytest.raises(Refused, match="uid_clash"):
        move_event(source, target, "uid-1", keep_original=False)

    assert _written(target) == []
    event.delete.assert_not_called()


class _Resource:
    """A resource whose text follows the document written onto it, as caldav's does."""

    def __init__(self, ics: str) -> None:
        self.data = ics
        self._instance = ICalCalendar.from_ical(ics)
        self.save = Mock()
        self.delete = Mock()
        self.load = Mock()
        written_through(self)

    @property
    def icalendar_instance(self) -> ICalCalendar:
        return self._instance

    @icalendar_instance.setter
    def icalendar_instance(self, value: ICalCalendar) -> None:
        self._instance = value
        self.data = value.to_ical().decode("utf-8")

    @property
    def icalendar_component(self):
        return next(
            (sub for sub in self._instance.subcomponents if sub.name != "VTIMEZONE"),
            None,
        )


def _invitation(attendee: str) -> _Resource:
    body = EVENT.replace("SUMMARY:Standup", f"SUMMARY:Standup\r\nATTENDEE:{attendee}")
    return _Resource(body)


@pytest.mark.parametrize(
    "attendee",
    ["mailto:iven@example.com", "MailTo:iven@example.com", "iven@example.com"],
)
def test_responding_matches_the_address_however_it_is_spelled(attendee) -> None:
    calendar = Mock()
    event = _invitation(attendee)
    calendar.event_by_uid.return_value = event

    respond_to_invitation(calendar, "uid-1", "ACCEPTED", ["mailto:iven@example.com"])

    assert "PARTSTAT=ACCEPTED" in event.data


def test_responding_to_an_event_we_are_not_on_is_refused() -> None:
    calendar = Mock()
    calendar.event_by_uid.return_value = _invitation("mailto:someone@example.com")

    with pytest.raises(Refused, match="not_an_attendee"):
        respond_to_invitation(calendar, "uid-1", "ACCEPTED", ["iven@example.com"])


INVITED_SERIES = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
    "BEGIN:VEVENT\r\nUID:inv-1\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART:20260706T090000Z\r\nDTEND:20260706T100000Z\r\nRRULE:FREQ=WEEKLY\r\n"
    "SUMMARY:Review\r\nORGANIZER:mailto:boss@example.com\r\n"
    "ATTENDEE:mailto:iven@example.com\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:inv-1\r\nDTSTAMP:20260101T000000Z\r\n"
    "RECURRENCE-ID:20260713T090000Z\r\nDTSTART:20260713T110000Z\r\n"
    "DTEND:20260713T120000Z\r\nSUMMARY:Review moved\r\n"
    "ORGANIZER:mailto:boss@example.com\r\nATTENDEE:mailto:iven@example.com\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)


def test_responding_to_a_series_answers_its_exceptions_too() -> None:
    event = _Resource(INVITED_SERIES)
    calendar = Mock()
    calendar.event_by_uid.return_value = event

    respond_to_invitation(calendar, "inv-1", "ACCEPTED", ["mailto:iven@example.com"])

    assert [
        str(component["ATTENDEE"].params["PARTSTAT"])
        for component in event.icalendar_instance.walk("VEVENT")
    ] == ["ACCEPTED", "ACCEPTED"]


def test_setting_a_color_proppatches_the_collection() -> None:
    calendar = Mock()

    set_calendar_color(calendar, "#00679e")

    props = calendar.set_properties.call_args.args[0]
    assert isinstance(props[0], ical.CalendarColor)
    assert props[0].value == "#00679e"


def test_creating_a_calendar_passes_the_component_set() -> None:
    client = Mock()

    create_calendar(client, "Holidays", ["VEVENT"])

    make = client.principal.return_value.make_calendar
    assert make.call_args.kwargs["name"] == "Holidays"
    assert make.call_args.kwargs["supported_calendar_component_set"] == ["VEVENT"]


@pytest.mark.parametrize("kinds", [["VJOURNAL"], ["VEVENT", "VJOURNAL"]])
@pytest.mark.parametrize("offered", [True, False])
def test_a_calendar_that_would_hold_no_journal_entries_is_not_kept(
    kinds: list[str], offered: bool
) -> None:
    client = Mock()
    made = client.principal.return_value.make_calendar.return_value
    made.url = "https://dav.test/cal/new/"
    held = frozenset({"VEVENT", "VTODO", *(["VJOURNAL"] if offered else [])})

    with patch(
        "custom_components.ha_caldav.api.fetch_capabilities",
        return_value={"/cal/new": Capability(held, writable=True)},
    ):
        if offered:
            assert create_calendar(client, "Diary", kinds) is made
        else:
            with pytest.raises(Refused, match="journals_not_offered"):
                create_calendar(client, "Diary", kinds)

    assert made.delete.called is not offered


def test_a_calendar_nobody_could_check_is_kept() -> None:
    client = Mock()
    made = client.principal.return_value.make_calendar.return_value
    made.url = "https://dav.test/cal/new/"

    with patch(
        "custom_components.ha_caldav.api.fetch_capabilities",
        side_effect=requests.Timeout("slow"),
    ):
        assert create_calendar(client, "Diary", ["VJOURNAL"]) is made

    made.delete.assert_not_called()


@pytest.mark.parametrize("listed", [True, False])
def test_a_new_calendar_the_server_lists_or_keeps_reports_what_it_lacks(
    listed: bool,
) -> None:
    client = Mock()
    made = client.principal.return_value.make_calendar.return_value
    made.url = "https://dav.test/cal/new/"
    made.delete.side_effect = DAVError("405 Method Not Allowed")
    events = Capability(frozenset({"VEVENT"}), writable=True)

    with patch(
        "custom_components.ha_caldav.api.fetch_capabilities",
        return_value={"/cal/new" if listed else "/cal/other": events},
    ):
        if listed:
            with pytest.raises(Refused, match="journals_not_offered"):
                create_calendar(client, "Diary", ["VJOURNAL"])
        else:
            assert create_calendar(client, "Diary", ["VJOURNAL"]) is made


def test_creating_a_calendar_without_a_component_set_lets_the_server_decide() -> None:
    client = Mock()

    create_calendar(client, "Holidays", [])

    assert (
        client.principal.return_value.make_calendar.call_args.kwargs[
            "supported_calendar_component_set"
        ]
        is None
    )


def test_deleting_a_calendar_removes_the_collection() -> None:
    calendar = Mock()

    delete_calendar(calendar)

    calendar.delete.assert_called_once()


def _todo(body: str) -> Mock:
    instance = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        f"BEGIN:VTODO\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n{body}\r\n"
        "END:VTODO\r\nEND:VCALENDAR\r\n"
    )
    todo = Mock()
    # A caldav resource carries both, the component a subcomponent of the instance.
    todo.icalendar_instance = instance
    todo.icalendar_component = next(iter(instance.walk("VTODO")))
    return written_through(todo)


def test_a_stale_todo_edit_is_refused() -> None:
    calendar = Mock()
    todo = _todo("SUMMARY:Buy milk")
    todo.props = {"{DAV:}getetag": '"newer"'}
    calendar.todo_by_uid.return_value = todo

    with pytest.raises(Refused, match="etag_conflict"):
        update_todo(calendar, "uid-1", {"summary": "Buy milk"}, expected_etag='"older"')

    todo.save.assert_not_called()


def test_a_todo_edit_records_the_change() -> None:
    calendar = Mock()
    todo = _todo("SUMMARY:Buy milk\r\nSEQUENCE:2")
    calendar.todo_by_uid.return_value = todo

    update_todo(calendar, "uid-1", {"summary": "Buy oat milk"})

    component = todo.icalendar_component
    assert int(component["SEQUENCE"]) == 3
    assert "LAST-MODIFIED" in component


def _ordered_todo(uid: str, body: str) -> Mock:
    todo = _todo(body)
    todo.icalendar_component["UID"] = uid
    return todo


def test_reorder_compares_positions_numerically() -> None:
    calendar = Mock()
    todos = {
        "a": _ordered_todo("a", "SUMMARY:a\r\nX-APPLE-SORT-ORDER:00"),
        "b": _ordered_todo("b", "SUMMARY:b\r\nX-APPLE-SORT-ORDER:9"),
    }
    calendar.search.return_value = list(todos.values())

    reorder_todos(calendar, ["a", "b"], "b")

    todos["a"].save.assert_not_called()
    todos["b"].save.assert_not_called()


def test_reorder_writes_only_the_item_that_moved() -> None:
    calendar = Mock()
    todos = {
        letter: _ordered_todo(letter, f"SUMMARY:{letter}\r\nX-APPLE-SORT-ORDER:{n}")
        for n, letter in enumerate("abcde")
    }
    calendar.search.return_value = list(todos.values())

    reorder_todos(calendar, ["e", "a", "b", "c", "d"], "e")

    for letter in "abcd":
        todos[letter].save.assert_not_called()
    todos["e"].save.assert_called_once()
    assert _order(todos) == ["e", "a", "b", "c", "d"]


def test_reorder_numbers_a_list_that_was_never_ordered() -> None:
    calendar = Mock()
    todos = {letter: _ordered_todo(letter, f"SUMMARY:{letter}") for letter in "abc"}
    calendar.search.return_value = list(todos.values())

    reorder_todos(calendar, ["c", "a", "b"], "c")

    assert _order(todos) == ["c", "a", "b"]
    positions = [
        int(str(todo.icalendar_component["X-APPLE-SORT-ORDER"]))
        for todo in todos.values()
    ]
    assert min(abs(a - b) for a in positions for b in positions if a != b) >= _SORT_GAP


def test_reorder_renumbers_when_the_neighbors_leave_no_room() -> None:
    calendar = Mock()
    todos = {
        letter: _ordered_todo(letter, f"SUMMARY:{letter}\r\nX-APPLE-SORT-ORDER:{n}")
        for n, letter in enumerate("abc")
    }
    calendar.search.return_value = list(todos.values())

    reorder_todos(calendar, ["a", "c", "b"], "c")

    assert _order(todos) == ["a", "c", "b"]


@pytest.mark.parametrize("target", [2, 5, 9])
def test_reorder_ends_up_in_the_requested_order(target: int) -> None:
    letters = list("abcdefghij")
    calendar = Mock()
    todos = {
        letter: _ordered_todo(letter, f"SUMMARY:{letter}\r\nX-APPLE-SORT-ORDER:{n}")
        for n, letter in enumerate(letters)
    }
    calendar.search.return_value = list(todos.values())
    wanted = letters[:]
    wanted.insert(target, wanted.pop(0))

    reorder_todos(calendar, wanted, "a")

    assert _order(todos) == wanted


def _order(todos: dict[str, Mock]) -> list[str]:
    return sorted(
        todos,
        key=lambda uid: float(
            str(todos[uid].icalendar_component["X-APPLE-SORT-ORDER"])
        ),
    )


@pytest.mark.parametrize("written", ["nonsense", "", "3.5.1"])
def test_reorder_survives_a_sort_order_the_server_wrote_by_hand(written: str) -> None:
    calendar = Mock()
    todo = _ordered_todo("a", f"SUMMARY:a\r\nX-APPLE-SORT-ORDER:{written}")
    calendar.search.return_value = [todo]

    reorder_todos(calendar, ["a"], "a")

    assert str(todo.icalendar_component["X-APPLE-SORT-ORDER"]) == "0"


def test_reorder_reads_the_collection_once_for_the_whole_ordering() -> None:
    # Home Assistant sends the entire ordering for a single drag.
    calendar = Mock()
    calendar.search.return_value = [
        _ordered_todo(str(n), f"SUMMARY:{n}\r\nX-APPLE-SORT-ORDER:{99 - n}")
        for n in range(20)
    ]

    reorder_todos(calendar, [str(n) for n in range(20)], "0")

    assert calendar.search.call_count == 1
    assert calendar.todo_by_uid.call_count == 0


def test_reorder_skips_an_item_that_is_no_longer_there() -> None:
    calendar = Mock()
    todos = {
        "a": _ordered_todo("a", "SUMMARY:a\r\nX-APPLE-SORT-ORDER:5"),
        "b": _ordered_todo("b", "SUMMARY:b\r\nX-APPLE-SORT-ORDER:6"),
    }
    calendar.search.return_value = list(todos.values())

    reorder_todos(calendar, ["gone", "b", "a"], "b")

    assert _order(todos) == ["b", "a"]


def test_a_missing_item_is_reported_as_user_error_not_a_crash() -> None:
    from homeassistant.exceptions import ServiceValidationError

    from custom_components.ha_caldav.errors import as_reported

    reported = as_reported(NotFoundError("gone"), "update")

    assert isinstance(reported, ServiceValidationError)
    assert reported.translation_key == "not_found"


def test_a_library_valueerror_keeps_its_own_wording() -> None:
    from homeassistant.exceptions import ServiceValidationError

    from custom_components.ha_caldav.errors import as_reported

    reported = as_reported(ValueError("Already on this calendar: a"), "import_ics")

    assert isinstance(reported, ServiceValidationError)
    assert reported.translation_placeholders["reason"].startswith("Already on")


def test_a_server_error_names_only_the_action() -> None:
    from caldav.lib.error import DAVError

    from custom_components.ha_caldav.errors import as_reported

    reported = as_reported(
        DAVError("500 at 'https://cloud.example.com/dav/iven/'"), "create"
    )

    assert reported.translation_key == "server_error"
    assert "cloud.example.com" not in str(reported.translation_placeholders)


@pytest.mark.parametrize(
    ("failure", "key"),
    [
        (requests.exceptions.ConnectionError, "no_answer"),
        (requests.exceptions.ReadTimeout, "no_answer"),
        (requests.exceptions.SSLError, "server_error"),
        (requests.exceptions.RequestException, "server_error"),
    ],
)
def test_a_server_out_of_reach_is_told_apart_from_an_error(
    failure: type[Exception], key: str
) -> None:
    from custom_components.ha_caldav.errors import as_reported

    reported = as_reported(failure("https://dav.test/cal/"), "update")

    assert reported.translation_key == key
    assert reported.translation_placeholders == {"action": "update"}


def test_a_rejected_login_is_not_reported_as_a_missing_right() -> None:
    from custom_components.ha_caldav.errors import as_reported

    rejected = AuthorizationError(url="https://dav.test/cal/", reason="Unauthorized")

    assert as_reported(rejected, "update").translation_key == "server_error"


def test_a_change_the_server_does_not_allow_is_reported_as_that() -> None:
    from custom_components.ha_caldav.errors import as_reported

    forbidden = AuthorizationError(url="https://dav.test/cal/", reason="Forbidden")
    reported = as_reported(forbidden, "delete_calendar")

    assert reported.translation_key == "forbidden"
    assert reported.translation_placeholders == {"action": "delete_calendar"}


def test_a_todo_update_writes_the_due_date_and_the_description() -> None:
    instance = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VTODO\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Task\r\n"
        "END:VTODO\r\nEND:VCALENDAR\r\n"
    )
    todo = Mock()
    todo.icalendar_instance = instance
    todo.icalendar_component = next(iter(instance.walk("VTODO")))
    written_through(todo)
    calendar = Mock()
    calendar.todo_by_uid.return_value = todo

    update_todo(
        calendar,
        "uid-1",
        {"summary": "Task", "due": date(2026, 7, 10), "description": "Two liters"},
    )

    vtodo = next(iter(todo.icalendar_instance.walk("VTODO")))
    assert vtodo["DUE"].dt == date(2026, 7, 10)
    assert str(vtodo["DESCRIPTION"]) == "Two liters"


def test_the_invitation_reply_clears_rsvp() -> None:
    calendar = Mock()
    event = _invitation("mailto:iven@example.com")
    calendar.event_by_uid.return_value = event

    respond_to_invitation(calendar, "uid-1", "ACCEPTED", ["mailto:iven@example.com"])

    # RFC 6638: a server relaying the reply looks at RSVP, and an answered
    # attendee that still asks for one gets asked again.
    assert "RSVP=FALSE" in event.data


def test_a_refusal_of_ours_reaches_the_user_by_its_own_key() -> None:
    from custom_components.ha_caldav.errors import Refused, as_reported

    reported = as_reported(Refused("etag_conflict"), "update")

    assert reported.translation_key == "etag_conflict"


def test_a_library_error_that_is_also_a_valueerror_keeps_the_url_out() -> None:
    # caldav binds requests to niquests where that is importable, so only its own
    # alias names the exceptions it raises.
    from caldav.davclient import requests

    from custom_components.ha_caldav.errors import as_reported

    # Several of these exceptions are RequestException and ValueError at once,
    # and their message names the collection, hence the account.
    reported = as_reported(
        requests.exceptions.InvalidURL(
            "https://cloud.example.com/dav/calendars/iven/therapy/ is bad"
        ),
        "update",
    )

    assert reported.translation_key == "server_error"
    assert "iven" not in str(reported.translation_placeholders)


INVITE_WITH_SEQUENCE = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\nMETHOD:REQUEST\r\n"
    "BEGIN:VEVENT\r\nUID:inv-1\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART:20260706T090000Z\r\nDTEND:20260706T100000Z\r\nSEQUENCE:3\r\n"
    "SUMMARY:Review\r\nORGANIZER:mailto:boss@example.com\r\n"
    "ATTENDEE;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:iven@example.com\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)


def test_a_reply_keeps_the_sequence_the_organizer_issued() -> None:
    """RFC 5546: only the organizer moves SEQUENCE. caldav 2.1.0 accepts
    increase_seqno and bumps regardless."""
    import caldav

    client = RecordingClient()
    client.stored["https://dav.test/cal/inv-1.ics"] = (INVITE_WITH_SEQUENCE, '"e1"')
    parent = caldav.Calendar(client=client, url="https://dav.test/cal/")
    event = caldav.Event(
        client=client,
        data=INVITE_WITH_SEQUENCE,
        url="https://dav.test/cal/inv-1.ics",
        parent=parent,
    )
    event.id = "inv-1"
    calendar = Mock()
    calendar.event_by_uid.return_value = event

    respond_to_invitation(calendar, "inv-1", "ACCEPTED", ["iven@example.com"])

    assert client.put_headers[-1]["If-Match"] == '"e1"'
    assert "SEQUENCE:3" in client.bodies[-1]
    assert "PARTSTAT=ACCEPTED" in client.bodies[-1]


def test_a_created_event_defines_the_timezone_it_references() -> None:
    """RFC 5545 requires the TZID to be defined in the same object."""
    calendar = dav_calendar()
    zone = ZoneInfo("Europe/Berlin")

    create_event(
        calendar,
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=zone),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=zone),
        },
    )

    document = ICalCalendar.from_ical(_written(calendar)[-1])
    assert "TZID=Europe/Berlin" in document.to_ical().decode("utf-8")
    assert [str(item["TZID"]) for item in document.walk("VTIMEZONE")] == [
        "Europe/Berlin"
    ]


def test_a_created_todo_says_when_it_was_created() -> None:
    calendar = _missing_calendar()

    create_todo(calendar, {"summary": "Milk"})

    assert "CREATED" in _component(_written(calendar)[0], "VTODO")


def test_a_created_todo_defines_the_timezone_it_references() -> None:
    calendar = dav_calendar()
    zone = ZoneInfo("Europe/Berlin")

    create_todo(
        calendar,
        {"summary": "Pay rent", "due": datetime(2026, 7, 6, 9, 0, tzinfo=zone)},
    )

    document = ICalCalendar.from_ical(_written(calendar)[-1])
    assert [str(item["TZID"]) for item in document.walk("VTIMEZONE")] == [
        "Europe/Berlin"
    ]


@pytest.mark.parametrize(
    ("data", "first"),
    [
        (
            {
                "due": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
                "rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=WE",
            },
            {"DUE": datetime(2026, 7, 8, 9, 0, tzinfo=UTC)},
        ),
        (
            {"due": date(2026, 7, 6), "rrule": "FREQ=MONTHLY;COUNT=3;BYMONTHDAY=15"},
            {"DUE": date(2026, 7, 15)},
        ),
        (
            {
                "start": datetime(2026, 7, 6, 9, 0, tzinfo=ZoneInfo("Europe/Berlin")),
                "due": datetime(2026, 7, 6, 17, 0, tzinfo=ZoneInfo("Europe/Berlin")),
                "rrule": "FREQ=YEARLY;BYMONTH=11",
            },
            {
                "DTSTART": datetime(
                    2026, 11, 6, 9, 0, tzinfo=ZoneInfo("Europe/Berlin")
                ),
                "DUE": datetime(2026, 11, 6, 17, 0, tzinfo=ZoneInfo("Europe/Berlin")),
            },
        ),
    ],
    ids=["weekly_due", "monthly_all_day", "yearly_start_across_dst"],
)
def test_a_new_repeating_todo_is_dated_on_the_first_date_its_rule_gives(
    data: dict, first: dict
) -> None:
    calendar = dav_calendar()

    create_todo(calendar, {"summary": "Bins", **data})

    vtodo = _component(_written(calendar)[-1], "VTODO")
    assert {key: vtodo[key].dt for key in first} == first


def test_import_refuses_a_uid_the_server_holds_as_the_other_kind() -> None:
    """RFC 4791 gives one uid one resource."""
    calendar = _missing_calendar()
    calendar.todo_by_uid.side_effect = None
    calendar.todo_by_uid.return_value = Mock()

    with pytest.raises(Refused, match="uid_clash"):
        import_ics(calendar, EVENT)

    assert calendar.client.puts == []


def _numbered_events(count: int) -> str:
    events = "".join(
        f"BEGIN:VEVENT\r\nUID:u{n}\r\nDTSTAMP:20260101T000000Z\r\n"
        f"DTSTART:20260706T090000Z\r\nSUMMARY:{n}\r\nEND:VEVENT\r\n"
        for n in range(count)
    )
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        f"{events}END:VCALENDAR\r\n"
    )


@pytest.mark.parametrize("gone", [True, False])
def test_a_failed_import_stops_cleaning_up_once_the_server_is_gone(
    gone: bool, caplog: pytest.LogCaptureFixture
) -> None:
    calendar = _missing_calendar()
    client = calendar.client
    client.fail_from = 3
    request, asked = client.request, []

    def tracked(url, method="GET", *args, **kwargs):
        if method == "DELETE":
            asked.append(url)
            if gone:
                raise requests.ConnectTimeout("no answer")
        return request(url, method, *args, **kwargs)

    client.request = tracked

    with pytest.raises(Refused if gone else PutError) as raised:
        import_ics(calendar, _numbered_events(5))

    assert len(asked) == (1 if gone else 3)
    assert ("3 items may be left" in caplog.text) is gone
    if gone:
        assert raised.value.key == "import_incomplete"
        assert raised.value.placeholders == {"count": "3"}


def test_an_import_counts_what_was_refused_before_the_server_went_away() -> None:
    calendar = _missing_calendar()
    client = calendar.client
    client.fail_from = 3
    request, deletes = client.request, []

    def tracked(url, method="GET", *args, **kwargs):
        if method == "DELETE":
            deletes.append(url)
            if len(deletes) == 2:
                raise requests.ConnectTimeout("no answer")
            client.delete_status = 423
        return request(url, method, *args, **kwargs)

    client.request = tracked

    with pytest.raises(Refused) as raised:
        import_ics(calendar, _numbered_events(5))

    assert raised.value.placeholders == {"count": "3"}


def test_a_large_import_sees_a_clash_of_either_kind() -> None:
    calendar = _missing_calendar()
    calendar.event_by_uid.side_effect = ReportError("no uid filter")
    stored = Mock()
    stored.icalendar_component = {"UID": "u3"}
    calendar.search.return_value = [stored]

    with pytest.raises(Refused, match="uid_clash"):
        import_ics(calendar, _numbered_events(12))

    # A good few servers answer a query without a component filter with nothing.
    assert [call.kwargs for call in calendar.search.call_args_list] == [
        {"event": True, "props": ANY},
        {"todo": True, "include_completed": True, "props": ANY},
        {"journal": True, "props": ANY},
    ]


def test_a_created_event_writes_no_property_named_after_an_attribute() -> None:
    calendar = dav_calendar()

    create_event(
        calendar,
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "attendees": [{"email": "a@example.com"}],
            "categories": ["work"],
            "alarms": [15],
        },
    )

    written = _written(calendar)[-1]
    # Not every extra is an iCalendar property, and caldav's create_ical writes
    # whatever it is handed verbatim, with a Python repr for a value.
    real = {
        "URL",
        "STATUS",
        "TRANSP",
        "CLASS",
        "PRIORITY",
        "CATEGORIES",
        "ATTENDEE",
        "ORGANIZER",
        "VALARM",
    }
    for attribute in EVENT_ATTRIBUTES:
        if attribute.upper() not in real:
            assert attribute.upper() not in written.upper()
    assert "{" not in written
    assert "ATTENDEE" in written


def test_renaming_a_recurring_todo_does_not_roll_it_forward() -> None:
    calendar = Mock()
    todo = _todo(
        "SUMMARY:Water plants\r\nDTSTART:20260706T090000Z\r\n"
        "DUE:20260706T100000Z\r\nRRULE:FREQ=WEEKLY;COUNT=4\r\nSTATUS:NEEDS-ACTION"
    )

    with patch("custom_components.ha_caldav.api.object_by_uid", return_value=todo):
        update_todo(calendar, "uid-1", {"summary": "Water the plants"})

    component = todo.icalendar_component
    assert component["DTSTART"].dt == datetime(2026, 7, 6, 9, 0, tzinfo=UTC)
    assert str(component["RRULE"].to_ical().decode()) == "FREQ=WEEKLY;COUNT=4"
    assert str(component["STATUS"]) == "NEEDS-ACTION"


def test_a_due_given_a_time_beside_a_whole_day_start_gives_the_start_one_too() -> None:
    calendar = Mock()
    todo = _todo("SUMMARY:x\r\nDTSTART;VALUE=DATE:20260706\r\nDUE;VALUE=DATE:20260707")

    with patch("custom_components.ha_caldav.api.object_by_uid", return_value=todo):
        update_todo(
            calendar,
            "uid-1",
            {"summary": "x", "due": datetime(2026, 7, 7, 9, 0, tzinfo=UTC)},
        )

    component = todo.icalendar_component
    assert component["DTSTART"].dt == datetime(2026, 7, 6, 0, 0, tzinfo=UTC)
    assert component["DUE"].dt == datetime(2026, 7, 7, 9, 0, tzinfo=UTC)


def test_a_floating_start_is_compared_with_a_zoned_due_in_local_time() -> None:
    from homeassistant.util import dt as dt_util

    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo("Europe/Berlin"))
    try:
        calendar = Mock()
        todo = _todo("SUMMARY:x\r\nDTSTART:20260706T100000")
        component = todo.icalendar_component

        with patch("custom_components.ha_caldav.api.object_by_uid", return_value=todo):
            update_todo(
                calendar,
                "uid-1",
                {"summary": "x", "due": datetime(2026, 7, 6, 8, 0, tzinfo=UTC)},
            )
    finally:
        dt_util.set_default_time_zone(previous)

    assert "DUE" in component


def test_a_todo_edit_refreshes_the_dtstamp() -> None:
    """RFC 5545 3.8.7.2: without a METHOD, DTSTAMP is when the object was revised."""
    todo = _todo("SUMMARY:Buy milk")
    calendar = Mock()
    calendar.todo_by_uid.return_value = todo

    update_todo(calendar, "uid-1", {"summary": "Buy oat milk"})

    assert todo.icalendar_component["DTSTAMP"].dt > datetime(2026, 1, 2, tzinfo=UTC)


def test_a_bulk_delete_checks_every_etag_before_deleting_anything() -> None:
    from custom_components.ha_caldav.api import delete_todos

    items = {}
    for uid, tag in (("a", '"a1"'), ("b", '"b1"'), ("c", '"c1"')):
        item = Mock()
        item.props = {"{DAV:}getetag": tag}
        item.icalendar_component = {"UID": uid}
        items[uid] = item
    calendar = Mock()
    calendar.search.return_value = list(items.values())

    with pytest.raises(Refused, match="etag_conflict"):
        delete_todos(
            calendar,
            ["a", "b", "c"],
            {"a": '"a1"', "b": '"moved"', "c": '"c1"'},
        )

    for item in items.values():
        item.delete.assert_not_called()


def test_a_zone_named_only_by_an_alarm_is_still_collected() -> None:
    from custom_components.ha_caldav.api import _tzids

    document = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VEVENT\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260706T090000Z\r\nSUMMARY:A\r\n"
        "BEGIN:VALARM\r\nACTION:DISPLAY\r\nDESCRIPTION:R\r\n"
        "TRIGGER;VALUE=DATE-TIME;TZID=Europe/Berlin:20260706T080000\r\n"
        "END:VALARM\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )

    assert "Europe/Berlin" in _tzids(next(iter(document.walk("VEVENT"))))


def test_renaming_an_in_process_todo_leaves_its_progress_alone() -> None:
    """Home Assistant has two states for CalDAV's four and echoes the folded one
    back on any edit."""
    todo = _todo("SUMMARY:Paint\r\nSTATUS:IN-PROCESS\r\nPERCENT-COMPLETE:60")
    calendar = Mock()
    calendar.todo_by_uid.return_value = todo

    update_todo(
        calendar, "uid-1", {"summary": "Paint hallway", "status": "NEEDS-ACTION"}
    )

    component = todo.icalendar_component
    assert str(component["STATUS"]) == "IN-PROCESS"
    assert int(component["PERCENT-COMPLETE"]) == 60


def test_ticking_a_canceled_todo_does_not_call_it_done() -> None:
    todo = _todo("SUMMARY:Dropped\r\nSTATUS:CANCELLED")
    calendar = Mock()
    calendar.todo_by_uid.return_value = todo

    update_todo(calendar, "uid-1", {"summary": "Dropped", "status": "COMPLETED"})

    assert str(todo.icalendar_component["STATUS"]) == "CANCELLED"


def test_completing_an_outstanding_todo_still_records_it() -> None:
    todo = _todo("SUMMARY:Paint\r\nSTATUS:NEEDS-ACTION")
    calendar = Mock()
    calendar.search.return_value = []
    calendar.todo_by_uid.return_value = todo

    update_todo(calendar, "uid-1", {"summary": "Paint", "status": "COMPLETED"})

    component = todo.icalendar_component
    assert str(component["STATUS"]) == "COMPLETED"
    assert int(component["PERCENT-COMPLETE"]) == 100
    assert "COMPLETED" in component


def test_a_failed_import_takes_back_what_it_already_wrote() -> None:
    calendar = _missing_calendar()
    calendar.client.fail_from = 1
    document = "".join(
        f"BEGIN:VEVENT\r\nUID:u{n}\r\nDTSTAMP:20260101T000000Z\r\n"
        f"DTSTART:20260706T090000Z\r\nSUMMARY:{n}\r\nEND:VEVENT\r\n"
        for n in range(2)
    )

    with pytest.raises(PutError):
        import_ics(
            calendar,
            f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n{document}"
            "END:VCALENDAR\r\n",
        )

    assert calendar.client.deletes == [f"{calendar.url}u0.ics"]
    assert [url for url, _ in calendar.client.puts] == [
        f"{calendar.url}u0.ics",
        f"{calendar.url}u1.ics",
    ]


def test_an_import_says_so_when_it_cannot_take_back_what_it_wrote() -> None:
    calendar = _missing_calendar()
    calendar.client.fail_from = 2
    calendar.client.delete_status = 423
    document = "".join(
        f"BEGIN:VEVENT\r\nUID:u{n}\r\nDTSTAMP:20260101T000000Z\r\n"
        f"DTSTART:20260706T090000Z\r\nSUMMARY:{n}\r\nEND:VEVENT\r\n"
        for n in range(3)
    )

    with pytest.raises(Refused, match="import_incomplete") as raised:
        import_ics(
            calendar,
            f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n{document}"
            "END:VCALENDAR\r\n",
        )

    assert raised.value.placeholders == {"count": "2"}
    assert calendar.client.deletes == [f"{calendar.url}u0.ics", f"{calendar.url}u1.ics"]


@pytest.mark.parametrize(
    ("order", "moved", "saves"),
    [(["c", "a", "b"], "c", [0, 0, 1]), (["a", "c", "b"], "c", [1, 1, 1])],
)
def test_a_todo_reorder_renumbers_only_between_items_sharing_a_position(
    order: list[str], moved: str, saves: list[int]
) -> None:
    items = [
        _ordered_todo("a", f"SUMMARY:A\r\n{SORT_ORDER_PROPERTY}:5"),
        _ordered_todo("b", f"SUMMARY:B\r\n{SORT_ORDER_PROPERTY}:5"),
        _ordered_todo("c", f"SUMMARY:C\r\n{SORT_ORDER_PROPERTY}:9"),
    ]
    calendar = Mock()
    calendar.search.return_value = items

    reorder_todos(calendar, order, moved)

    assert [item.save.call_count for item in items] == saves


def test_a_scan_reads_the_uid_of_an_object_icalendar_refuses() -> None:
    """icalendar raises on an object with PRIORITY:high, which vobject on the read
    path parses."""
    from custom_components.ha_caldav.api import _scan

    broken = Mock()
    type(broken).icalendar_component = property(
        lambda _self: (_ for _ in ()).throw(ValueError("Expected int, got: high"))
    )
    broken.data = (
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:sore-thumb\r\n"
        "PRIORITY:high\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    calendar = Mock()
    calendar.search.return_value = [broken]

    assert [uid for _, uid in _scan(calendar, todo=False)] == ["sore-thumb"]


def test_ticking_a_todo_does_not_write_into_the_event_beside_it() -> None:
    """caldav's icalendar_component is the first subcomponent that is not a
    timezone, and a resource may hold a VEVENT ahead of the VTODO."""
    instance = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VEVENT\r\nUID:u\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260706T090000Z\r\nSUMMARY:Board meeting\r\nEND:VEVENT\r\n"
        "BEGIN:VTODO\r\nUID:u\r\nDTSTAMP:20260101T000000Z\r\n"
        "SUMMARY:Prepare slides\r\nSTATUS:NEEDS-ACTION\r\nEND:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    todo = Mock()
    todo.icalendar_instance = instance
    todo.icalendar_component = next(iter(instance.walk("VEVENT")))
    written_through(todo)
    calendar = Mock()
    calendar.search.return_value = []
    calendar.todo_by_uid.return_value = todo

    update_todo(calendar, "u", {"summary": "Prepare slides", "status": "COMPLETED"})

    vevent = next(iter(instance.walk("VEVENT")))
    vtodo = next(iter(instance.walk("VTODO")))
    assert str(vevent["SUMMARY"]) == "Board meeting"
    assert "COMPLETED" not in vevent
    assert str(vtodo["STATUS"]) == "COMPLETED"


def test_a_recurring_todo_with_a_zero_interval_can_still_be_completed() -> None:
    """RFC 5545 wants a positive INTERVAL, but icalendar takes a zero, and dateutil
    then re-yields the start forever."""
    instance = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VTODO\r\nUID:t\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260101T100000Z\r\nSUMMARY:Water plants\r\n"
        "RRULE:FREQ=DAILY;INTERVAL=0\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )
    todo = Mock()
    todo.icalendar_instance = instance
    todo.icalendar_component = next(iter(instance.walk("VTODO")))
    written_through(todo)
    calendar = Mock()
    calendar.search.return_value = []
    calendar.todo_by_uid.return_value = todo

    update_todo(calendar, "t", {"summary": "Water plants", "status": "COMPLETED"})

    assert str(next(iter(instance.walk("VTODO")))["STATUS"]) == "COMPLETED"


def test_the_export_leaves_out_an_object_it_cannot_parse() -> None:
    broken = Mock(url="https://dav.test/cal/broken.ics")
    type(broken).icalendar_instance = property(
        lambda _self: (_ for _ in ()).throw(ValueError("Expected int, got: high"))
    )
    calendar = Mock()
    calendar.search.side_effect = lambda **kwargs: (
        [broken, _export_item("good")] if kwargs.get("event") else []
    )

    document = export_ics(calendar, None)

    assert document.count("BEGIN:VEVENT") == 1
    assert "good" in document


def test_the_export_holds_the_completed_todos() -> None:
    done = _export_item("done")
    calendar = Mock()
    calendar.search.side_effect = lambda **kwargs: (
        [done] if kwargs.get("todo") and kwargs.get("include_completed") else []
    )

    assert "done" in export_ics(calendar, None)


def test_a_folded_uid_is_read_whole() -> None:
    """RFC 5545 3.1 breaks a line past 75 octets and continues it with a space, and
    the uid Outlook and Exchange write is 112 characters."""
    from custom_components.ha_caldav.api import _raw_uid

    uid = "040000008200E00074C5B7101A82E00800000000B0C1D2E3F4A5DB01" + "AF1E2D3C" * 7
    item = Mock(
        data=(
            "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\n"
            f"UID:{uid[:60]}\r\n {uid[60:]}\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )
    )

    assert _raw_uid(item) == uid


def test_a_todo_edit_moves_only_its_own_sequence() -> None:
    """The event sharing its resource is written back as it was read."""
    instance = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VEVENT\r\nUID:u\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260706T090000Z\r\nSUMMARY:Board meeting\r\nSEQUENCE:4\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\nUID:u\r\nDTSTAMP:20260101T000000Z\r\n"
        "SUMMARY:Prepare slides\r\nSTATUS:NEEDS-ACTION\r\nSEQUENCE:7\r\nEND:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    todo = Mock()
    todo.icalendar_instance = instance
    todo.icalendar_component = next(iter(instance.walk("VEVENT")))
    written_through(todo)
    calendar = Mock()
    calendar.search.return_value = []
    calendar.todo_by_uid.return_value = todo

    update_todo(calendar, "u", {"summary": "Prepare slides", "status": "COMPLETED"})

    assert int(next(iter(instance.walk("VEVENT")))["SEQUENCE"]) == 4
    assert int(next(iter(instance.walk("VTODO")))["SEQUENCE"]) == 8


def test_a_rewrite_keeps_the_properties_the_server_put_on_the_document() -> None:
    """X-CALENDARSERVER-ACCESS is how Apple marks an event confidential, and it
    sits at the VCALENDAR level."""
    from custom_components.ha_caldav.api import zoned_document

    document = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Apple//EN\r\n"
        "CALSCALE:GREGORIAN\r\nX-CALENDARSERVER-ACCESS:CONFIDENTIAL\r\n"
        "METHOD:REQUEST\r\n"
        "BEGIN:VEVENT\r\nUID:a\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260706T090000Z\r\nSUMMARY:S\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )

    rebuilt = zoned_document(document)

    assert str(rebuilt["X-CALENDARSERVER-ACCESS"]) == "CONFIDENTIAL"
    assert str(rebuilt["CALSCALE"]) == "GREGORIAN"
    # RFC 4791 4.1: no METHOD on a calendar object resource.
    assert rebuilt.get("METHOD") is None


def test_a_generated_timezone_survives_being_read_back() -> None:
    """icalendar writes one RDATE per observance carrying every transition, and
    vobject keeps only the first value of such a line."""
    from icalendar import Event as ICalEvent
    import vobject

    from custom_components.ha_caldav.api import _document

    berlin = ZoneInfo("Europe/Berlin")
    vevent = ICalEvent()
    vevent.add("uid", "tz-1")
    vevent.add("dtstamp", datetime(2026, 1, 1, tzinfo=UTC))
    vevent.add("dtstart", datetime(2026, 6, 15, 9, 0, tzinfo=berlin))
    vevent.add("summary", "Summer")

    body = _document([vevent], {}, None).to_ical().decode("utf-8")

    zone = vobject.readOne(body).vtimezone.gettzinfo()
    read = datetime(2026, 6, 15, 9, 0, tzinfo=zone)
    assert read.astimezone(UTC) == datetime(2026, 6, 15, 7, 0, tzinfo=UTC)


def test_a_generated_timezone_carries_summer_time_past_2038() -> None:
    calendar = dav_calendar()
    berlin = ZoneInfo("Europe/Berlin")

    create_event(
        calendar,
        {
            "summary": "Far ahead",
            "dtstart": datetime(2040, 7, 5, 9, 0, tzinfo=berlin),
            "dtend": datetime(2040, 7, 5, 10, 0, tzinfo=berlin),
        },
    )

    zone = vobject.readOne(_written(calendar)[-1]).vtimezone.gettzinfo()
    assert datetime(2040, 7, 5, 9, 0, tzinfo=zone).utcoffset() == timedelta(hours=2)


def test_moving_a_resource_that_holds_no_event_is_refused() -> None:
    body = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VTODO\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "SUMMARY:Task\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )
    event = written_through(Mock(data=body))
    source, target = Mock(), dav_calendar()
    source.event_by_uid.return_value = event

    with pytest.raises(Refused, match="no_event_in_object"):
        move_event(source, target, "uid-1", keep_original=False)

    assert _written(target) == []
    event.delete.assert_not_called()


@pytest.mark.parametrize(
    ("stored", "expected", "sent"),
    [
        ('W/"abc"', '"abc"', '"abc"'),
        ('"abc"', 'W/"abc"', '"abc"'),
        ('W/"abc"', 'W/"abc"', None),
    ],
)
def test_the_weak_marker_does_not_make_an_etag_a_conflict(
    stored, expected, sent
) -> None:
    """RFC 7232 2.3.2 wants weak comparison here, and a proxy may add or drop the
    W/ between two reads; If-Match compares strongly."""
    from caldav.elements import dav

    from custom_components.ha_caldav.api import held_etag

    resource = Mock()
    resource.props = {dav.GetEtag.tag: stored}

    assert held_etag(resource, expected) == sent


def test_a_rule_naming_a_day_no_month_has_is_refused() -> None:
    """A rule yielding nothing has dateutil walk to the year 9999, minute by minute
    for a sub-daily frequency."""
    instance = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VTODO\r\nUID:t\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260101T100000Z\r\nSUMMARY:Water plants\r\n"
        "RRULE:FREQ=MINUTELY;BYMONTHDAY=32\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )
    todo = Mock()
    todo.icalendar_instance = instance
    todo.icalendar_component = next(iter(instance.walk("VTODO")))
    written_through(todo)
    calendar = Mock()
    calendar.search.return_value = []
    calendar.todo_by_uid.return_value = todo

    update_todo(calendar, "t", {"summary": "Water plants", "status": "COMPLETED"})

    assert str(next(iter(instance.walk("VTODO")))["STATUS"]) == "COMPLETED"


EVENT_BESIDE_TODO = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
    "BEGIN:VEVENT\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART:20260706T090000Z\r\nDURATION:PT1H\r\nSUMMARY:Meeting\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VTODO\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
    "SUMMARY:Task\r\nDUE;VALUE=DATE:20260701\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
)


def test_a_due_date_lands_on_the_todo_and_not_on_the_event_beside_it() -> None:
    """caldav's set_due writes onto the first component that is not a timezone."""
    instance = ICalCalendar.from_ical(EVENT_BESIDE_TODO)
    todo = Mock()
    todo.icalendar_instance = instance
    todo.icalendar_component = next(iter(instance.walk("VEVENT")))
    written_through(todo)
    calendar = Mock()
    calendar.todo_by_uid.return_value = todo

    update_todo(calendar, "uid-1", {"summary": "Task", "due": date(2026, 7, 10)})

    vevent = next(iter(todo.icalendar_instance.walk("VEVENT")))
    vtodo = next(iter(todo.icalendar_instance.walk("VTODO")))
    assert vtodo["DUE"].dt == date(2026, 7, 10)
    assert "DUE" not in vevent
    assert str(vevent["DURATION"].to_ical().decode()) == "PT1H"


def test_a_zoned_due_date_carries_its_timezone_definition() -> None:
    """RFC 5545 wants the definition beside the reference: strict servers refuse
    a TZID without one, lenient ones store a time others read as floating."""
    instance = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VTODO\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Task\r\n"
        "END:VTODO\r\nEND:VCALENDAR\r\n"
    )
    todo = _Resource(instance.to_ical().decode("utf-8"))
    calendar = Mock()
    calendar.todo_by_uid.return_value = todo

    update_todo(
        calendar,
        "uid-1",
        {
            "summary": "Task",
            "due": datetime(2026, 7, 10, 17, 0, tzinfo=ZoneInfo("Europe/Berlin")),
        },
    )

    assert "TZID=Europe/Berlin" in todo.data
    assert "BEGIN:VTIMEZONE" in todo.data


def test_a_uid_written_twice_is_still_found_by_the_clash_check() -> None:
    """RFC 2445 let a client repeat UID, and the list icalendar hands back for that
    stringifies to its own repr."""
    stored = CaldavEvent(
        client=None,
        url="https://dav.test/cal/legacy-1.ics",
        data=(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
            "BEGIN:VEVENT\r\nUID:legacy-1\r\nUID:legacy-1\r\n"
            "DTSTAMP:20260101T000000Z\r\nDTSTART:20260706T090000Z\r\n"
            "SUMMARY:Stored\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        ),
    )
    calendar = dav_calendar()
    calendar.event_by_uid.side_effect = ReportError("no uid filter here")
    calendar.search.return_value = [stored]

    with pytest.raises(Refused) as refusal:
        import_ics(
            calendar,
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
            "BEGIN:VEVENT\r\nUID:legacy-1\r\nDTSTAMP:20260101T000000Z\r\n"
            "DTSTART:20260801T090000Z\r\nSUMMARY:Incoming\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n",
        )

    assert refusal.value.key == "uid_clash"
    assert _written(calendar) == []


def test_importing_a_rule_nothing_can_expand_writes_nothing() -> None:
    calendar = _missing_calendar()

    with pytest.raises(Refused) as refusal:
        import_ics(
            calendar,
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
            "BEGIN:VEVENT\r\nUID:boom-1\r\nDTSTAMP:20260101T000000Z\r\n"
            "DTSTART:20260706T090000Z\r\nRRULE:FREQ=DAILY;INTERVAL=0\r\n"
            "SUMMARY:Boom\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n",
        )

    assert refusal.value.key == "invalid_rrule"
    assert _written(calendar) == []


def test_creating_an_event_with_a_rule_nothing_can_expand_is_refused() -> None:
    calendar = _missing_calendar()

    with pytest.raises(Refused) as refusal:
        create_event(
            calendar,
            {
                "summary": "Boom",
                "dtstart": datetime(2026, 7, 6, 9, tzinfo=UTC),
                "dtend": datetime(2026, 7, 6, 10, tzinfo=UTC),
                "rrule": "FREQ=DAILY;INTERVAL=0",
            },
        )

    assert refusal.value.key == "invalid_rrule"
    assert _written(calendar) == []


UNREADABLE_FREQUENCY = "FREQ=SOMETIMES"


def test_creating_an_event_with_a_rule_that_cannot_be_read_is_refused() -> None:
    calendar = _missing_calendar()

    with pytest.raises(Refused) as refusal:
        create_event(
            calendar,
            {
                "summary": "Boom",
                "dtstart": datetime(2026, 7, 6, 9, tzinfo=UTC),
                "dtend": datetime(2026, 7, 6, 10, tzinfo=UTC),
                "rrule": UNREADABLE_FREQUENCY,
            },
        )

    assert refusal.value.key == "invalid_rrule"
    assert _written(calendar) == []


def test_editing_an_event_with_a_rule_that_cannot_be_read_is_refused() -> None:
    calendar = dav_calendar()
    event = CaldavEvent(calendar.client, data=EVENT, url=f"{calendar.url}uid-1.ics")
    calendar.client.stored[str(event.url)] = (EVENT, '"e1"')
    calendar.event_by_uid.return_value = event

    with pytest.raises(Refused) as refusal:
        update_event(calendar, "uid-1", {"rrule": UNREADABLE_FREQUENCY})

    assert refusal.value.key == "invalid_rrule"
    assert _written(calendar) == []


def test_a_todo_with_a_rule_that_cannot_be_read_is_refused() -> None:
    calendar = dav_calendar()

    with pytest.raises(Refused) as refusal:
        create_todo(
            calendar,
            {
                "summary": "Water plants",
                "due": date(2026, 7, 6),
                "rrule": UNREADABLE_FREQUENCY,
            },
        )

    assert refusal.value.key == "invalid_rrule"
    assert _written(calendar) == []


def test_a_move_keeps_the_original_when_the_copy_will_not_land() -> None:
    source, target = dav_calendar(), _missing_calendar()
    target.client.fail_from = 0
    stored = CaldavEvent(source.client, data=EVENT, url=f"{source.url}uid-1.ics")
    source.client.stored[str(stored.url)] = (EVENT, '"e1"')
    source.event_by_uid.return_value = stored

    with pytest.raises(PutError):
        move_event(source, target, "uid-1", keep_original=False)

    assert source.client.deletes == []


def _stored_move(data: str = EVENT) -> tuple[Mock, Mock, CaldavEvent]:
    source, target = dav_calendar(), _missing_calendar()
    stored = CaldavEvent(source.client, data=data, url=f"{source.url}uid-1.ics")
    source.client.stored[str(stored.url)] = (data, '"e1"')
    source.event_by_uid.return_value = stored
    return source, target, stored


def test_a_move_asks_the_server_to_tell_no_one() -> None:
    source, target, _ = _stored_move()

    move_event(source, target, "uid-1", keep_original=False)

    assert target.client.put_headers[0]["Schedule-Reply"] == "F"
    assert source.client.delete_headers[0]["Schedule-Reply"] == "F"


def _move_within_one_account(data: str = EVENT) -> tuple[Mock, Mock]:
    source, target, _ = _stored_move(data)
    target.client = source.client
    target.url = URL("https://dav.test/work/")
    return source, target


def test_a_move_within_one_account_is_a_single_move() -> None:
    source, target = _move_within_one_account()

    move_event(source, target, "uid-1", keep_original=False)

    assert source.client.moves == [(f"{source.url}uid-1.ics", f"{target.url}uid-1.ics")]
    assert source.client.puts == source.client.deletes == []


def test_a_move_leaves_another_event_under_the_same_name_alone() -> None:
    source, target = _move_within_one_account()
    client = source.client
    other = EVENT.replace("uid-1", "other")
    client.stored["https://dav.test/work/uid-1.ics"] = (other, '"e2"')

    with pytest.raises(Refused, match="uid_clash"):
        move_event(source, target, "uid-1", keep_original=False)

    assert client.stored["https://dav.test/work/uid-1.ics"] == (other, '"e2"')
    assert client.stored[f"{source.url}uid-1.ics"] == (EVENT, '"e1"')


@pytest.mark.parametrize("one_account", [True, False])
def test_an_event_changed_since_it_was_read_stays_where_it_is(
    one_account: bool,
) -> None:
    source, target, stored = _stored_move()
    if one_account:
        source, target = _move_within_one_account()
        stored = source.event_by_uid.return_value
    stored.props[dav.GetEtag.tag] = '"e0"'

    with pytest.raises(Refused, match="etag_conflict"):
        move_event(source, target, "uid-1", keep_original=False)

    assert source.client.stored[f"{source.url}uid-1.ics"] == (EVENT, '"e1"')
    assert list(target.client.stored) in ([], [f"{source.url}uid-1.ics"])


def test_a_move_the_server_refuses_is_made_as_a_copy() -> None:
    source, target = _move_within_one_account()
    source.client.move_status = 502

    move_event(source, target, "uid-1", keep_original=False)

    assert len(source.client.puts) == len(source.client.deletes) == 1


def test_a_copy_within_one_account_keeps_the_original() -> None:
    source, target = _move_within_one_account()

    move_event(source, target, "uid-1", keep_original=True)

    assert source.client.moves == source.client.deletes == []
    assert len(source.client.puts) == 1


def test_a_copy_tells_no_one() -> None:
    source, target, _ = _stored_move()

    move_event(source, target, "uid-1", keep_original=True)

    assert target.client.put_headers[0]["Schedule-Reply"] == "F"
    assert source.client.deletes == []


INVITATION = EVENT.replace(
    "SUMMARY:Standup\r\n",
    "SUMMARY:Standup\r\nORGANIZER:mailto:boss@example.com\r\n"
    "ATTENDEE:mailto:iven@example.com\r\n",
)


@pytest.mark.parametrize("keep_original", [True, False], ids=["copy", "move"])
def test_an_invitation_from_someone_else_does_not_leave_its_account(
    keep_original: bool,
) -> None:
    source, target, _ = _stored_move(INVITATION)

    with pytest.raises(Refused, match="invitation_copied"):
        move_event(source, target, "uid-1", keep_original, ["mailto:iven@example.com"])

    assert target.client.puts == []
    assert source.client.deletes == []


def test_an_invitation_from_someone_else_is_moved_within_its_account() -> None:
    source, target = _move_within_one_account(INVITATION)

    with pytest.raises(Refused, match="invitation_copied"):
        move_event(source, target, "uid-1", True, ["mailto:iven@example.com"])
    move_event(source, target, "uid-1", False, ["mailto:iven@example.com"])

    assert len(source.client.moves) == 1
    assert source.client.puts == []


def test_an_invitation_is_not_copied_though_its_exception_names_no_organizer() -> None:
    series = INVITED_SERIES.replace("inv-1", "uid-1").replace(
        "SUMMARY:Review moved\r\nORGANIZER:mailto:boss@example.com\r\n",
        "SUMMARY:Review moved\r\n",
    )
    source, target, _ = _stored_move(series)

    with pytest.raises(Refused, match="invitation_copied"):
        move_event(source, target, "uid-1", True, ["mailto:iven@example.com"])

    assert target.client.puts == []


EXCEPTION_WITH_ATTENDEES = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
    "BEGIN:VEVENT\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART:20260706T090000Z\r\nDTEND:20260706T100000Z\r\nRRULE:FREQ=WEEKLY\r\n"
    "SUMMARY:Review\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
    "RECURRENCE-ID:20260713T090000Z\r\nDTSTART:20260713T110000Z\r\n"
    "DTEND:20260713T120000Z\r\nSUMMARY:Review with Bob\r\n"
    "ORGANIZER:mailto:iven@example.com\r\nATTENDEE:mailto:bob@example.com\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)


def test_a_series_whose_exception_alone_has_attendees_is_not_copied() -> None:
    source, target = _move_within_one_account(EXCEPTION_WITH_ATTENDEES)

    with pytest.raises(Refused, match="attendees_copied"):
        move_event(source, target, "uid-1", True, ["mailto:iven@example.com"])

    assert source.client.puts == source.client.moves == []


ORGANIZED = EVENT.replace(
    "SUMMARY:Standup\r\n",
    "SUMMARY:Standup\r\nORGANIZER:mailto:iven@example.com\r\n"
    "ATTENDEE:mailto:bob@example.com\r\n",
)


def test_an_event_with_attendees_is_not_copied_under_the_same_uid() -> None:
    source, target = _move_within_one_account(ORGANIZED)

    with pytest.raises(Refused, match="attendees_copied"):
        move_event(source, target, "uid-1", True, ["mailto:iven@example.com"])
    assert source.client.puts == source.client.moves == []

    move_event(source, target, "uid-1", False, ["mailto:iven@example.com"])
    assert len(source.client.moves) == 1


def test_an_organized_event_with_attendees_is_not_moved_to_another_account() -> None:
    source, target, _ = _stored_move(ORGANIZED)

    with pytest.raises(Refused, match="attendees_copied"):
        move_event(source, target, "uid-1", False, ["mailto:iven@example.com"])

    assert target.client.puts == []
    assert source.client.deletes == source.client.moves == []


def test_an_event_sogo_does_not_move_is_not_canceled_for_its_attendees() -> None:
    source, target = _move_within_one_account(ORGANIZED)
    client = source.client
    client.move_status = 502
    event = source.event_by_uid.return_value
    event.url = URL("https://dav.test/SOGo/dav/iven/Calendar/personal/uid-1.ics")
    client.stored[str(event.url)] = (ORGANIZED, '"e1"')

    with pytest.raises(Refused, match="attendees_not_moved"):
        move_event(source, target, "uid-1", False, ["mailto:iven@example.com"])

    assert client.puts == client.deletes == []


def test_an_event_without_attendees_sogo_does_not_move_is_copied_and_deleted() -> None:
    source, target = _move_within_one_account(EVENT)
    client = source.client
    client.move_status = 502
    event = source.event_by_uid.return_value
    event.url = URL("https://dav.test/SOGo/dav/iven/Calendar/personal/uid-1.ics")
    client.stored[str(event.url)] = (EVENT, '"e1"')

    move_event(source, target, "uid-1", False)

    assert len(client.puts) == len(client.deletes) == 1


def test_an_edit_meant_for_a_todo_refuses_a_resource_holding_none() -> None:
    calendar = Mock()
    calendar.todo_by_uid.return_value = Mock(
        icalendar_instance=ICalCalendar.from_ical(EVENT)
    )

    with pytest.raises(Refused, match="no_todo_in_object"):
        update_todo(calendar, "uid-1", {"summary": "Ticked"})


def test_a_drag_over_a_position_no_float_can_hold_still_lands() -> None:
    """A value past what a float holds parses as inf, and int(inf) raises
    OverflowError, which is not a ValueError."""
    todos = {
        "a": _ordered_todo("a", f"SUMMARY:a\r\n{SORT_ORDER_PROPERTY}:0"),
        "b": _ordered_todo("b", f"SUMMARY:b\r\n{SORT_ORDER_PROPERTY}:1024"),
        "c": _ordered_todo("c", f"SUMMARY:c\r\n{SORT_ORDER_PROPERTY}:{'9' * 400}"),
    }
    calendar = Mock()
    calendar.search.return_value = list(todos.values())

    reorder_todos(calendar, ["b", "a", "c"], "b")

    places = {
        uid: int(todo.icalendar_instance.walk("VTODO")[0][SORT_ORDER_PROPERTY])
        for uid, todo in todos.items()
    }
    assert places["b"] < places["a"] < places["c"]


def test_an_object_no_read_can_reach_is_skipped_by_a_scan_without_failing() -> None:
    unreadable = Mock(url="https://dav.test/cal/broken.ics")
    type(unreadable).icalendar_component = property(
        lambda self: (_ for _ in ()).throw(ValueError("not iCalendar"))
    )
    type(unreadable).data = property(
        lambda self: (_ for _ in ()).throw(OSError("gone from under us"))
    )
    calendar = Mock()
    calendar.event_by_uid.side_effect = ReportError("no uid filter")
    calendar.search.return_value = [unreadable]

    with pytest.raises(NotFoundError):
        export_ics(calendar, "uid-1")


# Text a caldav rewrite rule matches; RFC 5545 escapes none of it.
_TRAP = "Deal COMPLETED:20260101 - archive the file"


def test_an_import_puts_the_text_it_was_given_and_not_a_rewrite_of_it() -> None:
    """caldav puts every string assigned to a resource through vcal.fix, whose
    COMPLETED rule is not anchored to the start of a line."""
    calendar = _missing_calendar()

    import_ics(
        calendar,
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\n"
        "UID:u1\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20260706T090000Z\r\n"
        f"SUMMARY:Contract review\r\nDESCRIPTION:{_TRAP}\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n",
    )

    body = _written(calendar)[0]
    assert str(_component(body)["DESCRIPTION"]) == _TRAP


def test_a_move_carries_the_text_of_the_event_across_unaltered() -> None:
    source, target = _missing_calendar(), _missing_calendar()
    source.event_by_uid.side_effect = None
    source.event_by_uid.return_value = Mock(
        data=EVENT.replace("SUMMARY:Standup", f"SUMMARY:Standup\r\nDESCRIPTION:{_TRAP}")
    )

    move_event(source, target, "uid-1", keep_original=True)

    assert str(_component(_written(target)[0])["DESCRIPTION"]) == _TRAP


def test_deleting_the_last_component_removes_the_resource_itself() -> None:
    calendar = Mock()
    resource = _Resource(EVENT)
    calendar.event_by_uid.return_value = resource

    delete_event(calendar, "uid-1")

    resource.delete.assert_called_once()
    resource.save.assert_not_called()


def test_clearing_a_selection_says_which_item_was_gone() -> None:
    calendar = Mock()
    calendar.search.return_value = []

    with pytest.raises(NotFoundError, match="todo-1"):
        delete_todos(calendar, ["todo-1", "todo-2"], {})


def test_a_recurring_todo_with_no_date_at_all_is_simply_closed() -> None:
    """RFC 5545 leaves both DTSTART and DUE optional, and a rule has nothing to
    step from without one."""
    calendar = FakeTodoCalendar(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VTODO\r\n"
        "UID:t1\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Water plants\r\n"
        "RRULE:FREQ=WEEKLY\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )

    update_todo(calendar, "t1", {"summary": "Water plants", "status": "COMPLETED"})

    assert str(calendar.todo.stored()["STATUS"]) == "COMPLETED"


def _created_uid(body: str, kind: str = "VEVENT") -> UUID:
    return UUID(str(_component(body, kind)["UID"]))


def test_a_new_event_and_todo_carry_a_random_uid() -> None:
    calendar = dav_calendar()

    create_event(
        calendar,
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
        },
    )
    create_todo(calendar, {"summary": "Task"})

    event, todo = _written(calendar)
    assert _created_uid(event).version == 4
    assert _created_uid(todo, "VTODO").version == 4


def test_a_new_calendar_gets_a_random_collection_name() -> None:
    client = Mock()

    create_calendar(client, "Holidays", None)

    cal_id = client.principal.return_value.make_calendar.call_args.kwargs["cal_id"]
    assert UUID(cal_id).version == 4


@pytest.mark.parametrize(
    ("start", "end", "rule", "first"),
    [
        (
            datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "FREQ=WEEKLY;COUNT=3;BYDAY=WE",
            datetime(2026, 7, 8, 9, 0, tzinfo=UTC),
        ),
        (
            date(2026, 7, 6),
            date(2026, 7, 7),
            "FREQ=MONTHLY;COUNT=3;BYMONTHDAY=15",
            date(2026, 7, 15),
        ),
        (
            datetime(2026, 7, 6, 9, 0, tzinfo=ZoneInfo("Europe/Berlin")),
            datetime(2026, 7, 6, 10, 0, tzinfo=ZoneInfo("Europe/Berlin")),
            "FREQ=YEARLY;BYMONTH=11",
            datetime(2026, 11, 6, 9, 0, tzinfo=ZoneInfo("Europe/Berlin")),
        ),
    ],
    ids=["weekly", "monthly_all_day", "yearly_across_dst"],
)
def test_a_new_series_starts_on_the_first_date_its_rule_gives(
    start: datetime | date, end: datetime | date, rule: str, first: datetime | date
) -> None:
    calendar = dav_calendar()

    create_event(
        calendar,
        {"summary": "Standup", "dtstart": start, "dtend": end, "rrule": rule},
    )

    vevent = _component(_written(calendar)[-1])
    assert vevent["DTSTART"].dt == first
    assert vevent["DTEND"].dt - vevent["DTSTART"].dt == end - start


def test_a_new_series_gets_its_end_in_utc() -> None:
    calendar = dav_calendar()
    berlin = ZoneInfo("Europe/Berlin")

    create_event(
        calendar,
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 12, 1, 10, 0, tzinfo=berlin),
            "dtend": datetime(2026, 12, 1, 11, 0, tzinfo=berlin),
            "rrule": "FREQ=WEEKLY;UNTIL=20261229T090000",
        },
    )

    body = _written(calendar)[-1]
    assert "UNTIL=20261229T090000Z" in body


def test_the_clash_check_asks_for_each_kind_rather_than_for_any() -> None:
    calendar = _missing_calendar()

    import_ics(calendar, EVENT)

    calendar.object_by_uid.assert_not_called()
    calendar.event_by_uid.assert_called_once_with("uid-1")
    calendar.todo_by_uid.assert_called_once_with("uid-1")
    calendar.journal_by_uid.assert_called_once_with("uid-1")


@pytest.mark.parametrize(
    "error",
    [requests.Timeout("slow"), AuthorizationError(reason="Unauthorized")],
    ids=["timeout", "unauthorized"],
)
def test_a_lookup_that_got_no_answer_is_not_answered_with_a_scan(error) -> None:
    calendar = _missing_calendar()
    calendar.event_by_uid.side_effect = error

    with pytest.raises(type(error)):
        import_ics(calendar, EVENT)

    calendar.search.assert_not_called()
    assert _written(calendar) == []


def test_an_import_with_two_series_under_one_uid_is_refused() -> None:
    series = (
        "BEGIN:VEVENT\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260706T090000Z\r\nEND:VEVENT\r\n"
    )
    doubled = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        f"{series}{series}END:VCALENDAR\r\n"
    )

    with pytest.raises(Refused, match="duplicate_uid"):
        import_ics(_missing_calendar(), doubled)


def test_setting_alarms_keeps_only_the_ones_with_an_action_it_cannot_write() -> None:
    component = _component(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\n"
        "UID:e-1\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20260706T090000Z\r\n"
        "BEGIN:VALARM\r\nACTION:EMAIL\r\nTRIGGER:-P1D\r\nSUMMARY:x\r\n"
        "DESCRIPTION:Mail me\r\nATTENDEE:mailto:me@example.com\r\nEND:VALARM\r\n"
        "BEGIN:VALARM\r\nACTION:X-SNOOZE\r\nTRIGGER:-PT5M\r\nEND:VALARM\r\n"
        "BEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT5M\r\nDESCRIPTION:x\r\n"
        "END:VALARM\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )

    apply_extras(component, {"alarms": [10]})

    actions = sorted(str(alarm["ACTION"]) for alarm in component.walk("VALARM"))
    assert actions == ["DISPLAY", "X-SNOOZE"]


def test_a_move_whose_delete_fails_takes_its_copy_back() -> None:
    event, source, target = _move_pair()
    event.delete.side_effect = requests.Timeout("slow")

    with pytest.raises(requests.Timeout):
        move_event(source, target, "uid-1", keep_original=False)

    assert target.client.deletes == [f"{target.url}uid-1.ics"]
    assert target.client.delete_headers[0]["Schedule-Reply"] == "F"


def test_a_move_whose_delete_landed_before_the_timeout_keeps_its_copy() -> None:
    event, source, target = _move_pair()
    event.delete.side_effect = requests.Timeout("slow")
    source.event_by_uid.side_effect = [event, NotFoundError("uid-1 is gone")]
    source.search.return_value = []

    with pytest.raises(requests.Timeout):
        move_event(source, target, "uid-1", keep_original=False)

    assert target.client.deletes == []


def _answers_lost(client: RecordingClient) -> None:
    put = client.put

    def landed(url, body, headers=None):
        put(url, body, headers)
        raise requests.Timeout("stored, but the answer never came")

    client.put = landed


def _looked_up_in_store(calendar: Mock) -> None:
    def lookup(uid: str) -> CaldavEvent:
        url = f"{calendar.url}{uid}.ics"
        if url not in calendar.client.stored:
            raise NotFoundError(uid)
        body = calendar.client.stored[url][0]
        return CaldavEvent(calendar.client, data=body, url=url)

    calendar.event_by_uid.side_effect = lookup


def test_a_move_whose_copy_landed_unanswered_takes_the_copy_back() -> None:
    source, target, _ = _stored_move()
    _answers_lost(target.client)
    _looked_up_in_store(target)

    with pytest.raises(requests.Timeout):
        move_event(source, target, "uid-1", keep_original=False)

    assert target.client.stored == {}
    assert target.client.delete_headers[0]["Schedule-Reply"] == "F"
    assert list(source.client.stored) == [f"{source.url}uid-1.ics"]


def test_a_todo_move_whose_copy_landed_unanswered_takes_the_copy_back() -> None:
    source, target = TodoList(TODO_BODY), TodoList(name="other")
    _answers_lost(target.client)

    with pytest.raises(requests.Timeout):
        move_todo(source, target, "uid-1", keep_original=False)

    assert target.held() == {}
    assert set(source.held()) == {"uid-1"}


def test_an_import_whose_write_landed_unanswered_takes_it_back() -> None:
    calendar = _missing_calendar()
    _answers_lost(calendar.client)
    _looked_up_in_store(calendar)

    with pytest.raises(requests.Timeout):
        import_ics(calendar, EVENT)

    assert calendar.client.stored == {}


UNREADABLE_RULE = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\n"
    "UID:uid-1\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20260706T090000Z\r\n"
    "RRULE:FREQ=WEEKLY;UNTIL=2026-12-31\r\nSUMMARY:Standup\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)


def test_an_import_refuses_a_line_it_cannot_read() -> None:
    calendar = _missing_calendar()

    with pytest.raises(Refused, match="unreadable_lines") as raised:
        import_ics(calendar, UNREADABLE_RULE)

    assert raised.value.placeholders == {"lines": "RRULE"}
    assert _written(calendar) == []


def test_an_import_refuses_a_text_continued_on_a_line_of_its_own() -> None:
    ics = UNREADABLE_RULE.replace(
        "RRULE:FREQ=WEEKLY;UNTIL=2026-12-31", "DESCRIPTION:Bring:\r\nyour shoes"
    )

    with pytest.raises(Refused, match="unreadable_lines") as raised:
        import_ics(_missing_calendar(), ics)

    assert "your shoes" in raised.value.placeholders["lines"]


def test_an_import_of_text_that_is_not_icalendar_names_the_line() -> None:
    with pytest.raises(Refused, match="unreadable_lines") as raised:
        import_ics(_missing_calendar(), "hello")

    assert raised.value.placeholders == {"lines": "hello"}


def test_an_import_refuses_an_event_and_a_todo_under_one_uid() -> None:
    calendar = _missing_calendar()
    document = EVENT.replace(
        "END:VCALENDAR",
        "BEGIN:VTODO\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "SUMMARY:Slides\r\nEND:VTODO\r\nEND:VCALENDAR",
    )

    with pytest.raises(Refused, match="duplicate_uid"):
        import_ics(calendar, document)

    assert _written(calendar) == []


def test_the_export_names_the_lines_it_could_not_carry(caplog) -> None:
    item = Mock(url="https://dav.test/cal/uid-1.ics")
    item.icalendar_instance = ICalCalendar.from_ical(UNREADABLE_RULE)
    calendar = Mock()
    calendar.search.side_effect = [[item], [], []]

    export_ics(calendar, None)

    assert "RRULE" in caplog.text


def test_swapping_two_neighbors_writes_the_one_that_moved_up() -> None:
    calendar = Mock()
    todos = {
        letter: _ordered_todo(
            letter, f"SUMMARY:{letter}\r\nX-APPLE-SORT-ORDER:{n * _SORT_GAP}"
        )
        for n, letter in enumerate("abcd")
    }
    calendar.search.return_value = list(todos.values())

    reorder_todos(calendar, ["a", "c", "b", "d"], "c")

    assert [letter for letter, todo in todos.items() if todo.save.called] == ["c"]
    assert _order(todos) == ["a", "c", "b", "d"]


@pytest.mark.parametrize("frequency", ["SECONDLY", "MINUTELY"])
def test_a_new_event_denser_than_hourly_is_refused(frequency: str) -> None:
    calendar = dav_calendar()

    with pytest.raises(Refused, match="rrule_too_dense"):
        create_event(
            calendar,
            {
                "summary": "Tick",
                "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
                "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
                "rrule": f"FREQ={frequency}",
            },
        )

    assert _written(calendar) == []


def test_an_all_day_series_takes_its_end_as_a_date() -> None:
    calendar = dav_calendar()

    create_event(
        calendar,
        {
            "summary": "Trip",
            "dtstart": date(2026, 7, 6),
            "dtend": date(2026, 7, 7),
            "rrule": "FREQ=DAILY;UNTIL=20260710T000000Z",
        },
    )

    body = _written(calendar)[-1]
    assert _component(body)["RRULE"]["UNTIL"] == [date(2026, 7, 10)]


def test_an_import_keeps_the_sequence_the_document_carries() -> None:
    """caldav 2.1.0 raises SEQUENCE on every save, a new object's too."""
    calendar = _missing_calendar()

    import_ics(calendar, EVENT.replace("SUMMARY:", "SEQUENCE:4\r\nSUMMARY:"))

    assert int(_component(_written(calendar)[0])["SEQUENCE"]) == 4


def test_renaming_a_todo_without_a_status_keeps_its_progress() -> None:
    calendar = Mock()
    todo = _todo("SUMMARY:Tax return\r\nPERCENT-COMPLETE:60")
    calendar.todo_by_uid.return_value = todo

    update_todo(
        calendar, "uid-1", {"summary": "Tax return 2026", "status": "NEEDS-ACTION"}
    )

    assert int(todo.icalendar_component["PERCENT-COMPLETE"]) == 60
    assert "STATUS" not in todo.icalendar_component


def test_completing_a_series_listed_behind_its_exception_rolls_the_series() -> None:
    instance = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VTODO\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "RECURRENCE-ID;VALUE=DATE:20260706\r\nDUE;VALUE=DATE:20260706\r\n"
        "STATUS:COMPLETED\r\nSUMMARY:Water plants\r\nEND:VTODO\r\n"
        "BEGIN:VTODO\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "DUE;VALUE=DATE:20260713\r\nRRULE:FREQ=WEEKLY\r\nSUMMARY:Water plants\r\n"
        "END:VTODO\r\nEND:VCALENDAR\r\n"
    )
    override, series = instance.walk("VTODO")
    todo = written_through(
        Mock(icalendar_instance=instance, icalendar_component=override)
    )
    calendar = Mock()
    calendar.search.return_value = []
    calendar.todo_by_uid.return_value = todo

    update_todo(calendar, "uid-1", {"summary": "Water plants", "status": "COMPLETED"})

    assert series["DUE"].dt == date(2026, 7, 20)
    assert override["DUE"].dt == date(2026, 7, 6)


def _todos_only(todos: dict[str, Mock]) -> Mock:
    calendar = Mock()
    calendar.search.side_effect = lambda **kind: (
        list(todos.values()) if kind.get("todo") else []
    )
    return calendar


def test_clearing_many_completed_items_finds_them_among_the_todos() -> None:
    """Core's "clear completed" hands over every completed uid at once."""
    todos = {f"t{n}": _ordered_todo(f"t{n}", "SUMMARY:x") for n in range(9)}
    calendar = _todos_only(todos)

    delete_todos(calendar, list(todos), {})

    assert all(todo.delete.called for todo in todos.values())
    calendar.todo_by_uid.assert_not_called()


def test_a_reorder_reads_the_todos_and_not_the_events() -> None:
    todos = {
        "a": _ordered_todo("a", f"SUMMARY:a\r\n{SORT_ORDER_PROPERTY}:0"),
        "b": _ordered_todo("b", f"SUMMARY:b\r\n{SORT_ORDER_PROPERTY}:1024"),
    }

    reorder_todos(_todos_only(todos), ["b", "a"], "b")

    assert str(todos["b"].icalendar_component[SORT_ORDER_PROPERTY]) == "-1024"
    todos["a"].save.assert_not_called()


def test_an_item_dropped_below_one_numbered_ahead_of_now_comes_after_it() -> None:
    todos = {
        "a": _ordered_todo("a", f"SUMMARY:a\r\n{SORT_ORDER_PROPERTY}:0"),
        "b": _ordered_todo("b", f"SUMMARY:b\r\n{SORT_ORDER_PROPERTY}:9999999999"),
    }

    reorder_todos(_todos_only(todos), ["b", "a"], "a")

    assert str(todos["a"].icalendar_component[SORT_ORDER_PROPERTY]) == "10000000000"


def _stored_todo(client: RecordingClient, etag: str, read: str | None = None):
    """A to-do the server holds at one etag, found by a read that saw another."""
    url = "https://dav.test/cal/uid-1.ics"
    client.stored[url] = (TODO_BODY, etag)
    todo = caldav.Todo(client=client, data=TODO_BODY, url=url)
    if read is not None:
        todo.props[dav.GetEtag.tag] = read
    return todo


TODO_BODY = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VTODO\r\n"
    "UID:uid-1\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Milk\r\nEND:VTODO\r\n"
    "END:VCALENDAR\r\n"
)


def test_a_write_the_server_moved_past_since_the_read_is_refused() -> None:
    """Between the read that found the item and the write, another client saved it."""
    client = RecordingClient()
    calendar = Mock()
    calendar.todo_by_uid.return_value = _stored_todo(client, '"2"', read='"1"')

    with pytest.raises(Refused, match="etag_conflict"):
        update_todo(calendar, "uid-1", {"summary": "Oat milk"})

    assert client.put_headers[-1]["If-Match"] == '"1"'
    assert client.stored["https://dav.test/cal/uid-1.ics"][0] == TODO_BODY


def test_a_write_without_an_etag_from_its_read_takes_one_from_a_get() -> None:
    client = RecordingClient()
    calendar = Mock()
    calendar.todo_by_uid.return_value = _stored_todo(client, '"7"')

    update_todo(calendar, "uid-1", {"summary": "Oat milk"})

    assert client.put_headers[-1]["If-Match"] == '"7"'
    assert "SUMMARY:Oat milk" in client.stored["https://dav.test/cal/uid-1.ics"][0]


@pytest.mark.parametrize("description", [r"Copy to C:\\New", r"Share \\\\nas\\notes"])
def test_ticking_off_a_todo_keeps_the_language_and_copy_of_its_description(
    description: str,
) -> None:
    from dataclasses import replace

    from homeassistant.components.todo import TodoItemStatus

    from custom_components.ha_caldav.coordinator import to_todo
    from custom_components.ha_caldav.todo import _item_data

    body = TODO_BODY.replace(
        "SUMMARY:Milk\r\n",
        f"SUMMARY:Milk\r\nDESCRIPTION;LANGUAGE=de:{description}\r\n"
        "X-ALT-DESC;FMTTYPE=text/html:<p>Copy</p>\r\n",
    )
    client = RecordingClient()
    url = "https://dav.test/cal/uid-1.ics"
    client.stored[url] = (body, '"1"')
    calendar = Mock()
    calendar.todo_by_uid.return_value = caldav.Todo(client=client, data=body, url=url)
    calendar.search.return_value = []
    shown = to_todo(vobject.readOne(body).vtodo)
    done = replace(shown, status=TodoItemStatus.COMPLETED)

    update_todo(calendar, "uid-1", _item_data(done))

    written = client.stored[url][0]
    vtodo = ICalCalendar.from_ical(written).walk("VTODO")[0]
    assert str(vtodo["STATUS"]) == "COMPLETED"
    assert vtodo["DESCRIPTION"].params["LANGUAGE"] == "de"
    assert "X-ALT-DESC" in vtodo
    assert vobject.readOne(written).vtodo.description.value == shown.description


def test_an_import_does_not_overwrite_an_object_its_uid_names_by_resource() -> None:
    """A resource called u1.ics may carry another uid, which a uid lookup misses."""
    calendar = _missing_calendar()
    calendar.client.stored[f"{calendar.url}u1.ics"] = (EVENT, '"1"')

    with pytest.raises(Refused, match="uid_clash"):
        import_ics(calendar, EVENT.replace("UID:uid-1", "UID:u1"))

    assert calendar.client.stored[f"{calendar.url}u1.ics"] == (EVENT, '"1"')


def test_deleting_an_object_the_url_missed_is_not_reported_as_done() -> None:
    """caldav takes a 404 on DELETE for success."""
    client = RecordingClient()
    calendar = Mock()
    todo = caldav.Todo(client=client, data=TODO_BODY, url="https://dav.test/cal/x.ics")
    todo.props[dav.GetEtag.tag] = '"1"'
    calendar.search.return_value = [todo]
    client.delete_status = 404

    with pytest.raises(NotFoundError):
        delete_todos(calendar, ["uid-1"], {})


SCHEDULE_RESPONSE = """<?xml version="1.0" encoding="utf-8"?>
<C:schedule-response xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
  <C:response>
    <C:recipient><D:href>mailto:Ann@example.com</D:href></C:recipient>
    <C:request-status>2.0;Success</C:request-status>
    <C:calendar-data>BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
METHOD:REPLY
BEGIN:VFREEBUSY
DTSTART:20260706T000000Z
DTEND:20260707T000000Z
FREEBUSY;FBTYPE=BUSY:20260706T090000Z/20260706T100000Z
END:VFREEBUSY
END:VCALENDAR
</C:calendar-data>
  </C:response>
  <C:response>
    <C:recipient><D:href>mailto:nobody@example.com</D:href></C:recipient>
    <C:request-status>3.7;Invalid calendar user</C:request-status>
  </C:response>
</C:schedule-response>
"""


OUTBOX = (
    b"<c:schedule-outbox-URL><d:href>/calendars/me/outbox/</d:href>"
    b"</c:schedule-outbox-URL>"
)


def _scheduling_client(
    answer: str = SCHEDULE_RESPONSE, status: int = 200, outbox: bytes = OUTBOX
) -> Mock:
    from lxml import etree

    client = Mock()
    principal = client.principal.return_value
    principal.url = URL("https://dav.test/principals/me/")
    principal.get_properties.return_value = Mock(
        tree=etree.XML(
            b'<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            b"<d:response><d:propstat><d:prop>" + outbox + b"</d:prop></d:propstat>"
            b"</d:response></d:multistatus>"
        )
    )
    client.post.return_value = Mock(
        status=status, tree=etree.XML(answer.encode()) if answer else None
    )
    return client


def test_free_busy_of_others_is_asked_of_the_outbox() -> None:
    client = _scheduling_client()

    busy = attendee_free_busy(
        client,
        datetime(2026, 7, 6, tzinfo=UTC),
        datetime(2026, 7, 7, tzinfo=UTC),
        ["ann@example.com", "nobody@example.com"],
        ["mailto:me@example.com", "/principals/me/"],
    )

    assert busy == {
        "ann@example.com": [
            {"start": "2026-07-06T09:00:00+00:00", "end": "2026-07-06T10:00:00+00:00"}
        ],
        "nobody@example.com": None,
    }
    url, body, headers = client.post.call_args.args
    assert url == "https://dav.test/calendars/me/outbox/"
    assert headers["Content-Type"].startswith("text/calendar")
    request = body.decode().replace("\r\n ", "")
    assert "METHOD:REQUEST" in request
    assert "ORGANIZER:mailto:me@example.com" in request
    assert "ATTENDEE:mailto:ann@example.com" in request
    assert "DTSTART:20260706T000000Z" in request


def test_somebody_the_server_left_out_of_its_answer_is_not_reported_free() -> None:
    client = _scheduling_client()

    busy = attendee_free_busy(
        client,
        datetime(2026, 7, 6, tzinfo=UTC),
        datetime(2026, 7, 7, tzinfo=UTC),
        ["carl@example.com"],
        ["mailto:me@example.com", "/principals/me/"],
    )

    assert busy == {"carl@example.com": None}


def test_a_refused_free_busy_request_is_an_error() -> None:
    client = _scheduling_client(answer="", status=403)

    with pytest.raises(PutError):
        attendee_free_busy(
            client,
            datetime(2026, 7, 6, tzinfo=UTC),
            datetime(2026, 7, 7, tzinfo=UTC),
            ["ann@example.com"],
            ["mailto:me@example.com", "/principals/me/"],
        )


@pytest.mark.parametrize("status", ["405 Method Not Allowed", "501 Request Failed"])
def test_a_server_without_a_free_busy_query_says_so(status: str) -> None:
    calendar = Mock()
    calendar.freebusy_request.side_effect = ReportError(status)

    with pytest.raises(Refused, match="no_busy_query"):
        free_busy(
            calendar, datetime(2026, 7, 6, tzinfo=UTC), datetime(2026, 7, 7, tzinfo=UTC)
        )


def test_a_failed_free_busy_query_stays_an_error() -> None:
    calendar = Mock()
    calendar.freebusy_request.side_effect = ReportError("500 Internal Server Error")

    with pytest.raises(ReportError):
        free_busy(
            calendar, datetime(2026, 7, 6, tzinfo=UTC), datetime(2026, 7, 7, tzinfo=UTC)
        )


def test_a_server_without_an_outbox_does_no_scheduling() -> None:
    client = _scheduling_client(outbox=b"<c:schedule-outbox-URL/>")

    with pytest.raises(Refused, match="no_scheduling"):
        attendee_free_busy(
            client,
            datetime(2026, 7, 6, tzinfo=UTC),
            datetime(2026, 7, 7, tzinfo=UTC),
            ["ann@example.com"],
            ["https://dav.test/principals/me/"],
        )

    client.post.assert_not_called()


def test_the_organizer_is_a_path_where_the_account_has_no_email_address() -> None:
    """sabre/dav refuses an organizer it does not list among the account's own."""
    client = _scheduling_client()

    attendee_free_busy(
        client,
        datetime(2026, 7, 6, tzinfo=UTC),
        datetime(2026, 7, 7, tzinfo=UTC),
        ["ann@example.com"],
        ["https://dav.test/principals/me/"],
    )

    request = client.post.call_args.args[1].decode().replace("\r\n ", "")
    assert "ORGANIZER:/principals/me/" in request


def test_an_import_invites_nobody_the_document_names() -> None:
    calendar = _missing_calendar()

    import_ics(calendar, EVENT)

    assert calendar.client.put_headers[0]["Schedule-Reply"] == "F"


def test_taking_back_a_failed_import_tells_nobody_either() -> None:
    calendar = _missing_calendar()
    calendar.client.fail_from = 1
    document = "".join(
        f"BEGIN:VEVENT\r\nUID:u{n}\r\nDTSTAMP:20260101T000000Z\r\n"
        f"DTSTART:20260706T090000Z\r\nSUMMARY:{n}\r\nEND:VEVENT\r\n"
        for n in range(2)
    )

    with pytest.raises(PutError):
        import_ics(
            calendar,
            f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n{document}"
            "END:VCALENDAR\r\n",
        )

    assert [
        headers["Schedule-Reply"] for headers in calendar.client.delete_headers
    ] == ["F"]


def test_an_alarm_alone_on_a_todo_is_no_new_version_and_announced_to_no_one() -> None:
    calendar = Mock()
    calendar.search.return_value = []
    todo = _todo("SUMMARY:Buy milk\r\nDUE:20260706T100000Z\r\nSEQUENCE:3")
    calendar.todo_by_uid.return_value = todo

    update_todo(
        calendar,
        "uid-1",
        {"alarms": [15]},
        as_shown=False,
        addresses=["mailto:me@example.com"],
    )

    vtodo = todo.icalendar_component
    assert int(vtodo["SEQUENCE"]) == 3
    assert vtodo["DTSTAMP"].dt > datetime(2026, 1, 1, tzinfo=UTC)
    assert "LAST-MODIFIED" in vtodo
    assert todo.save.call_args.kwargs["headers"]["Schedule-Reply"] == "F"


def test_a_dragged_todo_is_no_new_version_and_announced_to_no_one() -> None:
    calendar = Mock()
    todos = {
        letter: _ordered_todo(
            letter, f"SUMMARY:{letter}\r\nX-APPLE-SORT-ORDER:{n}\r\nSEQUENCE:2"
        )
        for n, letter in enumerate("abc")
    }
    calendar.search.return_value = list(todos.values())

    reorder_todos(calendar, ["c", "a", "b"], "c")

    moved = todos["c"]
    assert int(moved.icalendar_component["SEQUENCE"]) == 2
    assert moved.icalendar_component["DTSTAMP"].dt > datetime(2026, 1, 1, tzinfo=UTC)
    assert moved.save.call_args.kwargs["headers"]["Schedule-Reply"] == "F"


class _HoldingOnly(RecordingClient):
    """Answers a PUT of any other kind as sabre/dav does, with RFC 4791's 403."""

    def __init__(self, kind: str, precondition: bool = True) -> None:
        super().__init__()
        self.kind = kind
        self.precondition = precondition

    def put(self, url, body, headers=None):
        if f"BEGIN:{self.kind}" in body:
            return super().put(url, body, headers)
        refusal = AuthorizationError(url=str(url), reason="Forbidden")
        refusal.preconditions = ["{http://sabredav.org/ns}exception"]
        if self.precondition:
            refusal.preconditions.append(
                "{urn:ietf:params:xml:ns:caldav}supported-calendar-component"
            )
        raise refusal


@pytest.mark.parametrize(
    ("held", "imported", "key"),
    [
        ("VEVENT", "VTODO", "no_todos"),
        ("VTODO", "VEVENT", "no_events"),
        ("VEVENT", "VJOURNAL", "no_journals"),
    ],
)
def test_only_the_servers_kind_precondition_names_the_kind_not_held(
    held: str, imported: str, key: str
) -> None:
    calendar = _missing_calendar()
    calendar.name = "Home"
    parts = "".join(
        f"BEGIN:{kind}\r\nUID:u{n}\r\nDTSTAMP:20260101T000000Z\r\n"
        f"DTSTART:20260706T090000Z\r\nSUMMARY:{n}\r\nEND:{kind}\r\n"
        for n, kind in enumerate((held, imported))
    )
    document = (
        f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n{parts}END:VCALENDAR\r\n"
    )
    calendar.client = _HoldingOnly(held, precondition=False)
    with pytest.raises(AuthorizationError):
        import_ics(calendar, document)

    calendar.client = _HoldingOnly(held)
    with pytest.raises(Refused) as refusal:
        import_ics(calendar, document)

    assert refusal.value.key == key
    assert refusal.value.placeholders == {"name": "Home"}
    assert calendar.client.deletes == [f"{calendar.url}u0.ics"]


def test_a_server_that_gives_up_on_a_long_series_is_named_as_the_reason() -> None:
    from custom_components.ha_caldav.errors import as_reported

    refused = "500 Sabre\\VObject\\Recur\\MaxInstancesExceededException"

    for err in (ReportError(refused), PutError(refused)):
        reported = as_reported(err, "get_free_busy")
        assert reported.translation_key == "series_too_long"
