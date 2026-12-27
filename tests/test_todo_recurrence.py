from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

from conftest import written_through
from homeassistant.util import dt as dt_util
from icalendar import Calendar as ICalendar
import pytest
from test_subtasks import TodoList, _task

from custom_components.ha_caldav.api import (
    _occurrences,
    create_todo,
    first_slot,
    update_todo,
)
from custom_components.ha_caldav.coordinator import master_of, shown_occurrence, to_todo
from custom_components.ha_caldav.errors import Refused
from custom_components.ha_caldav.extras import date_values, rule_from
from custom_components.ha_caldav.task import apply_fields, counts_from, parent_uid


def _vtodo(body: str) -> str:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\n"
        "BEGIN:VTODO\r\nUID:t1\r\nDTSTAMP:20260101T000000Z\r\n"
        f"SUMMARY:Water plants\r\n{body}\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )


class FakeTodo:
    def __init__(self, ics: str) -> None:
        self.data = ics
        self._cal = ICalendar.from_ical(ics)
        self.saved = False
        written_through(self)

    @property
    def icalendar_instance(self):
        return self._cal

    @icalendar_instance.setter
    def icalendar_instance(self, value) -> None:
        # caldav keeps the document handed to it and serializes it only on the way
        # out; a string is put through vcal.fix, which rewrites the object.
        self._cal = value
        self.data = value.to_ical().decode("utf-8")

    @property
    def icalendar_component(self):
        return next(c for c in self._cal.walk() if c.name == "VTODO")

    def set_due(self, due) -> None:
        vtodo = self.icalendar_component
        vtodo.pop("DUE", None)
        vtodo.pop("DURATION", None)
        vtodo.add("DUE", due)

    def load(self) -> None:
        return

    def save(self, **kwargs) -> None:
        self.saved = True

    def stored(self):
        """Return the to-do out of the document that would reach the server."""
        return next(
            item
            for item in ICalendar.from_ical(self.data).walk()
            if item.name == "VTODO"
        )


class FakeTodoCalendar:
    def __init__(self, ics: str) -> None:
        self.todo = FakeTodo(ics)

    def todo_by_uid(self, uid: str) -> FakeTodo:
        return self.todo

    def search(self, **kwargs) -> list[FakeTodo]:
        return [self.todo]


@pytest.fixture
def berlin():
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo("Europe/Berlin"))
    yield
    dt_util.set_default_time_zone(previous)


@pytest.fixture
def ha_zone(request):
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo(request.param))
    yield
    dt_util.set_default_time_zone(previous)


COMPLETE = {
    "summary": "Water plants",
    "status": "COMPLETED",
    "due": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
}


def test_completing_recurring_todo_rolls_due_forward() -> None:
    calendar = FakeTodoCalendar(_vtodo("DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY"))
    update_todo(calendar, "t1", COMPLETE)

    vtodo = calendar.todo.stored()
    assert str(vtodo["STATUS"]) == "NEEDS-ACTION"
    assert vtodo["DUE"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)


def test_a_recurring_todo_completed_by_percentage_rolls_on() -> None:
    calendar = FakeTodoCalendar(_vtodo("DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY"))

    update_todo(calendar, "t1", {"percent_complete": 100}, as_shown=False)

    vtodo = calendar.todo.stored()
    assert str(vtodo["STATUS"]) == "NEEDS-ACTION"
    assert vtodo["DUE"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)


def test_completing_recurring_todo_decrements_count() -> None:
    calendar = FakeTodoCalendar(
        _vtodo("DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY;COUNT=3")
    )
    update_todo(calendar, "t1", COMPLETE)

    vtodo = calendar.todo.stored()
    assert vtodo["DUE"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    assert vtodo["RRULE"]["COUNT"] == [2]


def test_completing_the_first_of_two_leaves_the_second_open() -> None:
    calendar = FakeTodoCalendar(
        _vtodo("DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY;COUNT=2")
    )
    update_todo(calendar, "t1", COMPLETE)

    vtodo = calendar.todo.stored()
    assert str(vtodo["STATUS"]) == "NEEDS-ACTION"
    assert vtodo["DUE"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    assert vtodo["RRULE"]["COUNT"] == [1]


def test_completing_last_recurring_todo_closes_it() -> None:
    calendar = FakeTodoCalendar(
        _vtodo("DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY;COUNT=1")
    )
    update_todo(calendar, "t1", COMPLETE)

    vtodo = calendar.todo.stored()
    assert str(vtodo["STATUS"]) == "COMPLETED"


def test_completing_recurring_all_day_todo_keeps_date_type() -> None:
    calendar = FakeTodoCalendar(_vtodo("DUE;VALUE=DATE:20260706\r\nRRULE:FREQ=DAILY"))
    update_todo(calendar, "t1", {"summary": "Water plants", "status": "COMPLETED"})

    due = calendar.todo.stored()["DUE"].dt
    assert due == date(2026, 7, 7)
    assert not isinstance(due, datetime)


def test_completing_recurring_todo_shifts_start_and_due_together() -> None:
    calendar = FakeTodoCalendar(
        _vtodo("DTSTART:20260706T090000Z\r\nDUE:20260706T100000Z\r\nRRULE:FREQ=WEEKLY")
    )
    update_todo(calendar, "t1", COMPLETE)

    vtodo = calendar.todo.stored()
    assert vtodo["DTSTART"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    assert vtodo["DUE"].dt == datetime(2026, 7, 13, 10, 0, tzinfo=UTC)


def test_completing_non_recurring_todo_marks_completed() -> None:
    calendar = FakeTodoCalendar(_vtodo("DUE:20260706T090000Z"))
    update_todo(calendar, "t1", COMPLETE)

    assert str(calendar.todo.stored()["STATUS"]) == "COMPLETED"


def test_completing_misaligned_count_one_closes_without_invalid_count() -> None:
    # 2026-07-07 is a Tuesday, so the anchor is not itself an occurrence.
    calendar = FakeTodoCalendar(
        _vtodo("DUE:20260707T090000Z\r\nRRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=1")
    )
    update_todo(
        calendar,
        "t1",
        {
            "summary": "Water plants",
            "status": "COMPLETED",
            "due": datetime(2026, 7, 7, 9, 0, tzinfo=UTC),
        },
    )

    vtodo = calendar.todo.stored()
    assert str(vtodo["STATUS"]) == "COMPLETED"
    assert b"COUNT=0" not in vtodo["RRULE"].to_ical()


def test_completing_with_a_mismatched_until_still_rolls_the_item() -> None:
    # Google writes a floating anchor with a UTC UNTIL, which dateutil refuses.
    calendar = FakeTodoCalendar(
        _vtodo("DUE:20260706T090000\r\nRRULE:FREQ=WEEKLY;UNTIL=20260720T090000Z")
    )
    update_todo(calendar, "t1", {"summary": "Water plants", "status": "COMPLETED"})

    vtodo = calendar.todo.stored()
    assert str(vtodo["STATUS"]) == "NEEDS-ACTION"
    assert vtodo["DUE"].dt.day == 13


def test_completing_recurring_todo_with_until_rolls_then_closes() -> None:
    calendar = FakeTodoCalendar(
        _vtodo("DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY;UNTIL=20260714T090000Z")
    )
    update_todo(calendar, "t1", COMPLETE)
    vtodo = calendar.todo.stored()
    assert str(vtodo["STATUS"]) == "NEEDS-ACTION"
    assert vtodo["DUE"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)

    update_todo(
        calendar,
        "t1",
        {
            "summary": "Water plants",
            "status": "COMPLETED",
            "due": datetime(2026, 7, 13, 9, 0, tzinfo=UTC),
        },
    )
    assert str(calendar.todo.stored()["STATUS"]) == "COMPLETED"


def test_completing_recurring_tzid_todo_preserves_wall_clock_across_dst() -> None:
    # Europe/Berlin leaves DST on 2026-10-25.
    calendar = FakeTodoCalendar(
        _vtodo("DUE;TZID=Europe/Berlin:20261024T090000\r\nRRULE:FREQ=WEEKLY")
    )
    update_todo(calendar, "t1", {"summary": "Water plants", "status": "COMPLETED"})

    due = calendar.todo.stored()["DUE"].dt
    assert due.hour == 9
    assert due.utcoffset().total_seconds() == 3600


def test_update_todo_clears_absent_due_and_description() -> None:
    calendar = FakeTodoCalendar(_vtodo("DUE:20260706T090000Z\r\nDESCRIPTION:notes"))
    update_todo(calendar, "t1", {"summary": "Water plants"})

    vtodo = calendar.todo.stored()
    assert "DUE" not in vtodo
    assert "DESCRIPTION" not in vtodo


def test_a_due_replaces_a_duration() -> None:
    calendar = FakeTodoCalendar(_vtodo("DTSTART:20260706T090000Z\r\nDURATION:PT1H"))

    update_todo(
        calendar,
        "t1",
        {"due": datetime(2026, 7, 6, 11, 0, tzinfo=UTC)},
        as_shown=False,
    )

    vtodo = calendar.todo.stored()
    assert "DURATION" not in vtodo
    assert vtodo["DUE"].dt == datetime(2026, 7, 6, 11, 0, tzinfo=UTC)


def test_completing_an_item_that_is_already_done_keeps_one_stamp() -> None:
    calendar = FakeTodoCalendar(
        _vtodo(
            "DUE:20260706T090000Z\r\nSTATUS:COMPLETED\r\n"
            "COMPLETED:20260706T100000Z\r\nPERCENT-COMPLETE:100"
        )
    )

    update_todo(calendar, "t1", {"summary": "Water plants", "status": "COMPLETED"})

    # icalendar's add turns a second write into a list.
    vtodo = calendar.todo.stored()
    assert str(vtodo["STATUS"]) == "COMPLETED"
    assert not isinstance(vtodo["COMPLETED"], list)
    assert vtodo["COMPLETED"].dt == datetime(2026, 7, 6, 10, 0, tzinfo=UTC)


def test_a_recurring_todo_with_both_anchors_rolls_by_the_start() -> None:
    # RFC 5545 anchors the rule on DTSTART.
    calendar = FakeTodoCalendar(
        _vtodo(
            "DTSTART;VALUE=DATE:20260706\r\nDUE;VALUE=DATE:20260707\r\n"
            "RRULE:FREQ=WEEKLY;BYDAY=MO"
        )
    )

    update_todo(calendar, "t1", COMPLETE)

    vtodo = calendar.todo.stored()
    assert vtodo["DTSTART"].dt == date(2026, 7, 13)
    assert vtodo["DUE"].dt == date(2026, 7, 14)


def test_a_due_date_moved_in_front_of_the_start_takes_it_along() -> None:
    """Home Assistant shows no start for a to-do."""
    calendar = FakeTodoCalendar(
        _vtodo("DTSTART:20260710T090000Z\r\nDUE:20260711T090000Z")
    )

    update_todo(
        calendar,
        "t1",
        {"summary": "Water plants", "due": datetime(2026, 7, 5, 9, 0, tzinfo=UTC)},
    )

    vtodo = calendar.todo.stored()
    assert vtodo["DTSTART"].dt == datetime(2026, 7, 4, 9, 0, tzinfo=UTC)
    assert vtodo["DUE"].dt == datetime(2026, 7, 5, 9, 0, tzinfo=UTC)


def test_renaming_a_recurring_todo_that_is_already_done_does_not_roll_it() -> None:
    # Core sends the status along with every edit.
    calendar = FakeTodoCalendar(
        _vtodo("DUE;VALUE=DATE:20260706\r\nRRULE:FREQ=WEEKLY\r\nSTATUS:COMPLETED")
    )

    update_todo(
        calendar,
        "t1",
        {"summary": "Renamed", "status": "COMPLETED", "due": date(2026, 7, 6)},
    )

    stored = calendar.todo.stored()
    assert stored["DUE"].dt == date(2026, 7, 6)
    assert str(stored["STATUS"]) == "COMPLETED"


def test_completing_a_recurring_todo_skips_an_excluded_date() -> None:
    calendar = FakeTodoCalendar(
        _vtodo("DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY\r\nEXDATE:20260713T090000Z")
    )

    update_todo(calendar, "t1", COMPLETE)

    assert calendar.todo.stored()["DUE"].dt == datetime(2026, 7, 20, 9, 0, tzinfo=UTC)


def test_completing_a_counted_todo_past_an_excluded_date_uses_up_both() -> None:
    calendar = FakeTodoCalendar(
        _vtodo(
            "DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY;COUNT=5\r\n"
            "EXDATE:20260713T090000Z"
        )
    )

    update_todo(calendar, "t1", COMPLETE)

    assert calendar.todo.stored()["RRULE"]["COUNT"] == [3]


def test_clearing_the_due_of_a_recurring_todo_without_a_start_is_refused() -> None:

    from custom_components.ha_caldav.errors import Refused

    calendar = FakeTodoCalendar(_vtodo("DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY"))

    with pytest.raises(Refused, match="rrule_needs_date"):
        update_todo(calendar, "t1", {"summary": "Water plants"})

    assert "DUE" in calendar.todo.stored()


def test_a_roll_clears_the_completion_and_marks_the_item_revised() -> None:
    calendar = FakeTodoCalendar(
        _vtodo(
            "DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY\r\nSEQUENCE:2\r\n"
            "PERCENT-COMPLETE:50"
        )
    )

    update_todo(calendar, "t1", COMPLETE)

    stored = calendar.todo.stored()
    assert "PERCENT-COMPLETE" not in stored
    assert "COMPLETED" not in stored
    assert stored["DTSTAMP"].dt > datetime(2026, 1, 1, tzinfo=UTC)


def test_a_utc_due_rolls_with_the_wall_clock_of_its_start() -> None:
    zone = ZoneInfo("Europe/Berlin")
    calendar = FakeTodoCalendar(
        _vtodo(
            "DTSTART;TZID=Europe/Berlin:20261019T090000\r\n"
            "DUE:20261019T080000Z\r\nRRULE:FREQ=WEEKLY"
        )
    )

    update_todo(calendar, "t1", {"summary": "Water plants", "status": "COMPLETED"})

    stored = calendar.todo.stored()
    # Berlin leaves summer time on 2026-10-25.
    assert stored["DTSTART"].dt == datetime(2026, 10, 26, 9, 0, tzinfo=zone)
    assert stored["DUE"].dt == datetime(2026, 10, 26, 9, 0, tzinfo=UTC)


def test_an_edit_keeps_a_due_time_in_the_zone_it_was_written_in() -> None:
    new_york = ZoneInfo("America/New_York")
    calendar = FakeTodoCalendar(_vtodo("DUE;TZID=America/New_York:20260706T100000"))

    update_todo(
        calendar,
        "t1",
        {
            "summary": "Renamed",
            "status": "NEEDS-ACTION",
            "due": datetime(2026, 7, 6, 16, 0, tzinfo=ZoneInfo("Europe/Berlin")),
        },
    )

    due = calendar.todo.stored()["DUE"].dt
    assert (due.replace(tzinfo=None), due.tzinfo) == (
        datetime(2026, 7, 6, 10),
        new_york,
    )


def test_an_edit_keeps_a_floating_due_time_floating() -> None:
    calendar = FakeTodoCalendar(_vtodo("DUE:20260706T090000"))

    update_todo(
        calendar,
        "t1",
        {
            "summary": "Renamed",
            "status": "NEEDS-ACTION",
            "due": dt_util.as_local(datetime(2026, 7, 6, 9, 0)),
        },
    )

    assert calendar.todo.stored()["DUE"].dt == datetime(2026, 7, 6, 9, 0)


def test_a_moved_due_time_is_written_in_the_zone_already_stored() -> None:
    new_york = ZoneInfo("America/New_York")
    calendar = FakeTodoCalendar(_vtodo("DUE;TZID=America/New_York:20260706T100000"))

    update_todo(
        calendar,
        "t1",
        {
            "summary": "Renamed",
            "status": "NEEDS-ACTION",
            "due": datetime(2026, 7, 6, 17, 0, tzinfo=ZoneInfo("Europe/Berlin")),
        },
    )

    due = calendar.todo.stored()["DUE"].dt
    assert (due.replace(tzinfo=None), due.tzinfo) == (
        datetime(2026, 7, 6, 11),
        new_york,
    )


def test_a_moved_floating_due_time_stays_floating() -> None:
    calendar = FakeTodoCalendar(_vtodo("DUE:20260706T090000"))

    update_todo(
        calendar,
        "t1",
        {
            "summary": "Renamed",
            "status": "NEEDS-ACTION",
            "due": dt_util.as_local(datetime(2026, 7, 6, 10, 0)),
        },
    )

    assert calendar.todo.stored()["DUE"].dt == datetime(2026, 7, 6, 10, 0)


def test_ticking_off_an_item_with_a_start_and_due_of_different_kinds_works() -> None:
    calendar = FakeTodoCalendar(
        _vtodo("DTSTART:20261118T100000Z\r\nDUE;VALUE=DATE:20261119")
    )

    # Core sends the whole item for a tick, its due unchanged.
    update_todo(
        calendar,
        "t1",
        {"summary": "Water plants", "status": "COMPLETED", "due": date(2026, 11, 19)},
    )

    assert str(calendar.todo.stored()["STATUS"]) == "COMPLETED"


def test_ticking_off_an_item_due_before_its_start_works() -> None:
    calendar = FakeTodoCalendar(
        _vtodo("DTSTART:20261120T100000Z\r\nDUE:20261119T100000Z")
    )

    update_todo(
        calendar,
        "t1",
        {
            "summary": "Water plants",
            "status": "COMPLETED",
            "due": datetime(2026, 11, 19, 10, 0, tzinfo=UTC),
        },
    )

    assert str(calendar.todo.stored()["STATUS"]) == "COMPLETED"


def test_editing_an_assigned_todo_without_an_organizer_invites_nobody() -> None:
    calendar = FakeTodoCalendar(_vtodo("ATTENDEE:mailto:ann@example.com"))

    update_todo(
        calendar,
        "t1",
        {"summary": "Water the plants", "priority": 1, "categories": ["home"]},
        own_address="mailto:me@example.com",
        as_shown=False,
    )

    assert "ORGANIZER" not in calendar.todo.stored()
    assert int(calendar.todo.stored()["PRIORITY"]) == 1


def test_ticking_off_a_todo_someone_else_organizes_keeps_its_sequence() -> None:
    calendar = FakeTodoCalendar(
        _vtodo(
            "ORGANIZER:mailto:boss@example.com\r\n"
            "ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:me@example.com\r\nSEQUENCE:2"
        )
    )

    update_todo(
        calendar,
        "t1",
        {"status": "COMPLETED"},
        own_address="mailto:me@example.com",
        as_shown=False,
        addresses=["mailto:me@example.com"],
    )

    assert int(calendar.todo.stored()["SEQUENCE"]) == 2


def _bins(*overrides: str, rule: str = "FREQ=WEEKLY", master: str = "") -> str:
    """Return a series due Monday 9:00 UTC with occurrences changed elsewhere."""
    parts = [
        f"SUMMARY:Bins\r\nDUE:20260706T090000Z\r\nRRULE:{rule}\r\n{master}",
        *overrides,
    ]
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        + "".join(
            f"BEGIN:VTODO\r\nUID:bins\r\nDTSTAMP:20260101T000000Z\r\n{part}"
            "END:VTODO\r\n"
            for part in parts
        )
        + "END:VCALENDAR\r\n"
    )


MOVED = (
    "RECURRENCE-ID:20260706T090000Z\r\nSUMMARY:Bins (Wednesday)\r\n"
    "DUE:20260708T090000Z\r\n"
)
LATER = "RECURRENCE-ID:20260720T090000Z\r\nSUMMARY:Bins (holiday)\r\n"


def _parts(todos: TodoList, uid: str = "bins") -> dict[str, object]:
    """Return the stored VTODOs of one object by the occurrence they stand for."""
    body = todos.client.stored[f"{todos.url}{uid}.ics"][0]
    return {
        str(part["RECURRENCE-ID"].dt) if "RECURRENCE-ID" in part else "master": part
        for part in ICalendar.from_ical(body).walk("VTODO")
    }


def test_renaming_an_occurrence_changed_elsewhere_renames_that_occurrence() -> None:
    todos = TodoList(_bins(MOVED))

    update_todo(
        todos,
        "bins",
        {
            "summary": "Bins and paper",
            "status": "NEEDS-ACTION",
            "due": datetime(2026, 7, 8, 9, 0, tzinfo=UTC),
        },
    )

    parts = _parts(todos)
    assert str(parts["2026-07-06 09:00:00+00:00"]["SUMMARY"]) == "Bins and paper"
    assert parts["2026-07-06 09:00:00+00:00"]["DUE"].dt == datetime(
        2026, 7, 8, 9, 0, tzinfo=UTC
    )
    assert str(parts["master"]["SUMMARY"]) == "Bins"
    assert parts["master"]["DUE"].dt == datetime(2026, 7, 6, 9, 0, tzinfo=UTC)


def test_the_rule_and_parent_of_an_occurrence_changed_elsewhere_go_to_the_series() -> (
    None
):
    todos = TodoList(_task("chores"), _bins(MOVED))

    update_todo(
        todos,
        "bins",
        {"summary": "Bins and paper", "rrule": "FREQ=DAILY", "parent_uid": "chores"},
        as_shown=False,
    )

    parts = _parts(todos)
    assert str(parts["master"]["SUMMARY"]) == "Bins"
    assert parts["master"]["RRULE"]["FREQ"] == ["DAILY"]
    assert str(parts["master"]["RELATED-TO"]) == "chores"
    assert "RRULE" not in parts["2026-07-06 09:00:00+00:00"]
    assert str(parts["2026-07-06 09:00:00+00:00"]["SUMMARY"]) == "Bins and paper"


def test_completing_an_occurrence_changed_elsewhere_drops_it_and_rolls_on() -> None:
    todos = TodoList(_bins(MOVED, LATER))

    update_todo(
        todos,
        "bins",
        {
            "summary": "Bins (Wednesday)",
            "status": "COMPLETED",
            "due": datetime(2026, 7, 8, 9, 0, tzinfo=UTC),
        },
    )

    parts = _parts(todos)
    assert set(parts) == {"master", "2026-07-20 09:00:00+00:00"}
    assert str(parts["master"]["SUMMARY"]) == "Bins"
    assert str(parts["master"]["STATUS"]) == "NEEDS-ACTION"
    assert parts["master"]["DUE"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)


def test_completing_the_last_occurrence_changed_elsewhere_closes_the_series() -> None:
    todos = TodoList(_bins(MOVED, rule="FREQ=WEEKLY;COUNT=1"))

    update_todo(todos, "bins", {"status": "COMPLETED"}, as_shown=False)

    parts = _parts(todos)
    assert str(parts["master"]["STATUS"]) == "COMPLETED"
    assert str(parts["2026-07-06 09:00:00+00:00"]["STATUS"]) == "COMPLETED"


def test_reopening_a_finished_series_whose_occurrence_was_moved_reopens_both() -> None:
    todos = TodoList(
        _bins(
            f"{MOVED}STATUS:COMPLETED\r\nPERCENT-COMPLETE:100\r\n",
            master="STATUS:COMPLETED\r\n",
        )
    )

    update_todo(
        todos,
        "bins",
        {
            "summary": "Bins (Wednesday)",
            "status": "NEEDS-ACTION",
            "due": datetime(2026, 7, 8, 9, 0, tzinfo=UTC),
        },
    )

    parts = _parts(todos)
    assert str(parts["2026-07-06 09:00:00+00:00"]["STATUS"]) == "NEEDS-ACTION"
    assert str(parts["master"].get("STATUS", "NEEDS-ACTION")) == "NEEDS-ACTION"
    assert parts["master"]["DUE"].dt == datetime(2026, 7, 6, 9, 0, tzinfo=UTC)


def test_a_subtask_whose_occurrence_was_changed_elsewhere_rolls_with_its_parent() -> (
    None
):
    todos = TodoList(_task("chores"), _bins(MOVED, master="RELATED-TO:chores\r\n"))

    update_todo(todos, "chores", {"summary": "chores", "status": "COMPLETED"})

    parts = _parts(todos)
    assert set(parts) == {"master"}
    assert parts["master"]["DUE"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)


def test_a_subtask_on_its_last_occurrence_changed_elsewhere_closes_with_parent() -> (
    None
):
    todos = TodoList(
        _task("chores"),
        _bins(MOVED, rule="FREQ=WEEKLY;COUNT=1", master="RELATED-TO:chores\r\n"),
    )

    update_todo(todos, "chores", {"summary": "chores", "status": "COMPLETED"})

    parts = _parts(todos)
    assert str(parts["master"]["STATUS"]) == "COMPLETED"
    assert str(parts["2026-07-06 09:00:00+00:00"]["STATUS"]) == "COMPLETED"


def test_ticking_off_an_occurrence_of_a_series_closed_elsewhere_keeps_it_closed() -> (
    None
):
    todos = TodoList(_bins(MOVED, master="STATUS:COMPLETED\r\n"))

    update_todo(todos, "bins", {"status": "COMPLETED"}, as_shown=False)

    parts = _parts(todos)
    assert str(parts["master"]["STATUS"]) == "COMPLETED"
    assert parts["master"]["DUE"].dt == datetime(2026, 7, 6, 9, 0, tzinfo=UTC)
    assert str(parts["2026-07-06 09:00:00+00:00"]["STATUS"]) == "COMPLETED"


def test_an_occurrence_completed_elsewhere_does_not_hold_up_the_series() -> None:
    todos = TodoList(_bins(f"{MOVED}STATUS:COMPLETED\r\n"), _task("paper"))

    update_todo(todos, "paper", {"parent_uid": "bins"}, as_shown=False)

    assert todos.statuses()["paper"] == "NEEDS-ACTION"


def _rolled(calendar: FakeTodoCalendar, due: date | datetime | None) -> Any:
    update_todo(
        calendar, "t1", {"summary": "Water plants", "status": "COMPLETED", "due": due}
    )
    return calendar.todo.stored()


def test_a_date_exdate_beside_a_timed_start_skips_that_day() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeTodoCalendar(
        _vtodo(
            "DTSTART;TZID=Europe/Berlin:20261110T090000\r\n"
            "DUE;TZID=Europe/Berlin:20261110T100000\r\n"
            "RRULE:FREQ=WEEKLY\r\n"
            "EXDATE;VALUE=DATE:20261117"
        )
    )

    vtodo = _rolled(calendar, datetime(2026, 11, 10, 10, 0, tzinfo=berlin))

    assert vtodo["DTSTART"].dt == datetime(2026, 11, 24, 9, 0, tzinfo=berlin)


def test_a_date_exdate_on_an_all_day_series_skips_that_day() -> None:
    calendar = FakeTodoCalendar(
        _vtodo(
            "DUE;VALUE=DATE:20261110\r\nRRULE:FREQ=WEEKLY\r\nEXDATE;VALUE=DATE:20261117"
        )
    )

    assert _rolled(calendar, date(2026, 11, 10))["DUE"].dt == date(2026, 11, 24)


def test_a_utc_exdate_beside_a_zoned_start_skips_that_occurrence() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeTodoCalendar(
        _vtodo(
            "DTSTART;TZID=Europe/Berlin:20261110T090000\r\n"
            "RRULE:FREQ=WEEKLY\r\n"
            "EXDATE:20261117T080000Z"
        )
    )

    vtodo = _rolled(calendar, None)

    assert vtodo["DTSTART"].dt == datetime(2026, 11, 24, 9, 0, tzinfo=berlin)


def test_an_all_day_series_given_a_time_keeps_its_until_in_step() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeTodoCalendar(
        _vtodo("DUE;VALUE=DATE:20261110\r\nRRULE:FREQ=WEEKLY;UNTIL=20261231")
    )

    update_todo(
        calendar,
        "t1",
        {"summary": "Water plants", "due": datetime(2026, 11, 10, 9, 0, tzinfo=berlin)},
    )

    assert isinstance(calendar.todo.stored()["RRULE"]["UNTIL"][0], datetime)


def test_a_timed_series_made_all_day_keeps_its_until_in_step() -> None:
    calendar = FakeTodoCalendar(
        _vtodo("DUE:20261110T080000Z\r\nRRULE:FREQ=WEEKLY;UNTIL=20261231T080000Z")
    )

    update_todo(calendar, "t1", {"summary": "Water plants", "due": date(2026, 11, 10)})

    assert not isinstance(calendar.todo.stored()["RRULE"]["UNTIL"][0], datetime)


def _excluded_start(*lines: str) -> FakeTodoCalendar:
    return FakeTodoCalendar(
        _vtodo(
            "DTSTART;TZID=Europe/Berlin:20261110T090000\r\n"
            "DUE;TZID=Europe/Berlin:20261110T100000\r\n"
            "RRULE:FREQ=WEEKLY;COUNT=4\r\n"
            "EXDATE;TZID=Europe/Berlin:20261110T090000" + "".join(lines)
        )
    )


def test_ticking_off_a_series_that_excludes_its_start_skips_what_the_list_showed() -> (
    None
):
    berlin = ZoneInfo("Europe/Berlin")
    calendar = _excluded_start()

    vtodo = _rolled(calendar, datetime(2026, 11, 17, 10, 0, tzinfo=berlin))

    assert vtodo["DTSTART"].dt == datetime(2026, 11, 24, 9, 0, tzinfo=berlin)
    assert vtodo["RRULE"]["COUNT"] == [2]


def test_an_edit_of_a_series_that_excludes_its_start_lands_where_the_list_showed() -> (
    None
):
    berlin = ZoneInfo("Europe/Berlin")
    calendar = _excluded_start()

    update_todo(
        calendar,
        "t1",
        {
            "summary": "Water the plants",
            "due": datetime(2026, 11, 17, 10, 0, tzinfo=berlin),
        },
    )

    vtodo = calendar.todo.stored()
    assert vtodo["DTSTART"].dt == datetime(2026, 11, 17, 9, 0, tzinfo=berlin)
    assert vtodo["DUE"].dt == datetime(2026, 11, 17, 10, 0, tzinfo=berlin)
    assert str(vtodo["SUMMARY"]) == "Water the plants"


def _shown_due(todos: TodoList) -> Any:
    item = todos.search(todo=True)[0]
    return to_todo(shown_occurrence(item, master_of(item, "vtodo"))).due


_OFF_THE_RULE = {
    "date_exdate_zoned": (
        "DTSTART;TZID=Europe/Berlin:20261110T090000",
        "DUE;TZID=Europe/Berlin:20261110T100000",
        "EXDATE;VALUE=DATE:20261110",
    ),
    "date_exdate_floating": (
        "DTSTART:20261110T090000",
        "DUE:20261110T100000",
        "EXDATE;VALUE=DATE:20261110",
    ),
    "utc_exdate_floating": (
        "DTSTART:20261110T090000",
        "DUE:20261110T100000",
        "EXDATE:20261110T170000Z",
    ),
}


@pytest.mark.parametrize("lines", _OFF_THE_RULE.values(), ids=_OFF_THE_RULE)
def test_ticking_off_what_the_list_shows_moves_on_by_one_occurrence(
    lines: tuple[str, ...],
) -> None:
    todos = TodoList(_task("t", "RRULE:FREQ=WEEKLY", *lines))
    shown = _shown_due(todos)

    update_todo(todos, "t", {"summary": "t", "status": "COMPLETED", "due": shown})

    assert _shown_due(todos) - shown == timedelta(days=7)


@pytest.mark.parametrize("lines", _OFF_THE_RULE.values(), ids=_OFF_THE_RULE)
def test_renaming_what_the_list_shows_keeps_it_where_it_is(
    lines: tuple[str, ...],
) -> None:
    todos = TodoList(_task("t", "RRULE:FREQ=WEEKLY", *lines))
    shown = _shown_due(todos)

    update_todo(todos, "t", {"summary": "renamed", "due": shown})

    assert _shown_due(todos) == shown


def test_a_timed_series_made_all_day_still_skips_its_excluded_day() -> None:
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T180000",
            "RRULE:FREQ=WEEKLY",
            "EXDATE;TZID=Europe/Berlin:20261117T180000",
        )
    )

    update_todo(todos, "t", {"summary": "t", "due": date(2026, 11, 10)})
    update_todo(
        todos, "t", {"summary": "t", "status": "COMPLETED", "due": date(2026, 11, 10)}
    )

    vtodo = todos.held()["t"]
    assert vtodo["DUE"].dt == date(2026, 11, 24)
    assert "EXDATE;VALUE=DATE:20261117" in vtodo.to_ical().decode()


def test_a_utc_excluded_day_keeps_its_local_day_when_made_all_day() -> None:
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261103T003000",
            "RRULE:FREQ=WEEKLY",
            "EXDATE:20261109T233000Z",
        )
    )

    update_todo(todos, "t", {"summary": "t", "due": date(2026, 11, 3)})

    assert "EXDATE;VALUE=DATE:20261110" in todos.held()["t"].to_ical().decode()


def test_a_utc_excluded_day_of_a_floating_series_keeps_its_local_day(berlin) -> None:
    todos = TodoList(
        _task(
            "t",
            "DUE:20261103T003000",
            "RRULE:FREQ=WEEKLY",
            "EXDATE:20261109T233000Z",
        )
    )

    update_todo(todos, "t", {"summary": "t", "due": date(2026, 11, 3)})

    assert "EXDATE;VALUE=DATE:20261110" in todos.held()["t"].to_ical().decode()


def _due_while_ticked(todos: TodoList) -> list[Any]:
    shown = []
    for _ in range(3):
        shown.append(_shown_due(todos))
        update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)
    return shown


@pytest.mark.usefixtures("berlin")
@pytest.mark.parametrize(
    ("due", "rule", "moved", "shown"),
    [
        (
            "20270620",
            "RRULE:FREQ=MONTHLY;UNTIL=20270720",
            date(2027, 7, 5),
            ["2027-07-05", "2027-08-05"],
        ),
        (
            "20270620",
            "RRULE:FREQ=MONTHLY;UNTIL=20270819",
            date(2027, 7, 5),
            ["2027-07-05", "2027-08-05"],
        ),
        (
            "20270420",
            "RRULE:FREQ=MONTHLY;COUNT=4\nEXDATE;VALUE=DATE:20270520",
            date(2027, 5, 5),
            ["2027-05-05", "2027-07-05", "2027-08-05"],
        ),
        (
            "20270210",
            "RRULE:FREQ=YEARLY;UNTIL=20280210",
            date(2027, 3, 12),
            ["2027-03-12", "2028-03-12"],
        ),
        (
            "20270131",
            "RRULE:FREQ=MONTHLY;UNTIL=20270331",
            date(2027, 2, 1),
            ["2027-02-01", "2027-03-01", "2027-04-01"],
        ),
        (
            "20270131",
            "RRULE:FREQ=MONTHLY;UNTIL=20270310",
            date(2027, 2, 1),
            ["2027-02-01", "2027-03-01"],
        ),
        (
            "20270120",
            "RRULE:FREQ=MONTHLY;UNTIL=20270219",
            date(2027, 2, 5),
            ["2027-02-05"],
        ),
        (
            "20270120",
            "RRULE:FREQ=MONTHLY;UNTIL=20270221",
            date(2027, 2, 5),
            ["2027-02-05", "2027-03-05"],
        ),
        (
            "20270207",
            "RRULE:FREQ=MONTHLY;UNTIL=20270407",
            date(2027, 3, 31),
            ["2027-03-31", "2027-05-31"],
        ),
        (
            "20270604",
            "RRULE:FREQ=MONTHLY;UNTIL=20271004\nEXDATE;VALUE=DATE:20270704",
            date(2027, 7, 31),
            ["2027-07-31", "2027-10-31"],
        ),
    ],
    ids=[
        "end",
        "end between dates",
        "deleted",
        "yearly",
        "31st",
        "end in a month without a 31st",
        "end the day before a date",
        "end the day after a date",
        "end after a month without a 31st",
        "deleted before a month without a 31st",
    ],
)
def test_a_monthly_or_yearly_series_moved_to_another_month_keeps_its_dates(
    due: str, rule: str, moved: date, shown: list[str]
) -> None:
    todos = TodoList(_task("t", f"DUE;VALUE=DATE:{due}", *rule.split("\n")))

    update_todo(todos, "t", {"due": moved})

    dates = [str(day) for day in _due_while_ticked(todos)]
    assert list(dict.fromkeys(dates)) == shown


@pytest.mark.usefixtures("berlin")
def test_a_deleted_date_with_a_time_follows_a_monthly_series_to_another_month() -> None:
    zone = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20270620T090000",
            "RRULE:FREQ=MONTHLY",
            "EXDATE;TZID=Europe/Berlin:20270720T090000",
        )
    )

    update_todo(todos, "t", {"due": datetime(2027, 7, 5, 10, tzinfo=zone)})

    assert todos.held()["t"]["EXDATE"].dts[0].dt == datetime(
        2027, 8, 5, 10, tzinfo=zone
    )


def test_a_new_time_keeps_the_last_occurrence_of_a_series_with_an_end() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY;UNTIL=20261117T090000Z",
        )
    )

    update_todo(
        todos, "t", {"due": datetime(2026, 11, 10, 11, tzinfo=berlin)}, as_shown=False
    )

    assert _due_while_ticked(todos)[:2] == [
        datetime(2026, 11, day, 11, tzinfo=berlin) for day in (10, 17)
    ]


def test_a_new_time_keeps_a_date_another_app_excluded() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
            "EXDATE;TZID=Europe/Berlin:20261117T100000",
        )
    )

    update_todo(
        todos, "t", {"due": datetime(2026, 11, 10, 11, tzinfo=berlin)}, as_shown=False
    )

    assert _due_while_ticked(todos) == [
        datetime(2026, 11, day, 11, tzinfo=berlin) for day in (10, 24)
    ] + [datetime(2026, 12, 1, 11, tzinfo=berlin)]


@pytest.mark.usefixtures("berlin")
def test_an_earlier_time_keeps_a_whole_day_excluded_beside_a_timed_series() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
            "EXDATE;VALUE=DATE:20261117",
        )
    )

    update_todo(
        todos, "t", {"due": datetime(2026, 11, 10, 9, tzinfo=berlin)}, as_shown=False
    )

    assert _due_while_ticked(todos) == [
        datetime(2026, 11, 10, 9, tzinfo=berlin),
        datetime(2026, 11, 24, 9, tzinfo=berlin),
        datetime(2026, 12, 1, 9, tzinfo=berlin),
    ]


@pytest.mark.usefixtures("berlin")
def test_an_earlier_time_keeps_the_last_day_of_a_whole_day_until() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY;UNTIL=20261117",
        )
    )

    update_todo(
        todos, "t", {"due": datetime(2026, 11, 10, 9, tzinfo=berlin)}, as_shown=False
    )

    assert _due_while_ticked(todos)[:2] == [
        datetime(2026, 11, 10, 9, tzinfo=berlin),
        datetime(2026, 11, 17, 9, tzinfo=berlin),
    ]


@pytest.mark.usefixtures("berlin")
def test_a_week_later_across_the_clock_change_keeps_the_excluded_date() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261013T100000",
            "RRULE:FREQ=WEEKLY",
            "EXDATE;TZID=Europe/Berlin:20261020T100000",
        )
    )

    update_todo(
        todos, "t", {"due": datetime(2026, 10, 20, 10, tzinfo=berlin)}, as_shown=False
    )

    assert _due_while_ticked(todos) == [
        datetime(2026, 10, 20, 10, tzinfo=berlin),
        datetime(2026, 11, 3, 10, tzinfo=berlin),
        datetime(2026, 11, 10, 10, tzinfo=berlin),
    ]


@pytest.mark.usefixtures("berlin")
def test_clearing_a_floating_start_beside_a_zoned_due_of_a_series() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART:20261110T090000",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
        )
    )

    update_todo(todos, "t", {"start": None}, as_shown=False)

    assert "DTSTART" not in todos.held()["t"]


@pytest.mark.usefixtures("berlin")
def test_a_start_added_to_a_series_with_a_floating_due_is_floating_too() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(_task("t", "DUE:20261110T100000", "RRULE:FREQ=WEEKLY"))

    update_todo(
        todos, "t", {"start": datetime(2026, 11, 10, 9, tzinfo=berlin)}, as_shown=False
    )

    assert todos.held()["t"]["DTSTART"].dt == datetime(2026, 11, 10, 9)


@pytest.mark.usefixtures("berlin")
def test_a_whole_day_series_made_timed_on_another_day_keeps_its_exclusion() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DUE;VALUE=DATE:20261110",
            "RRULE:FREQ=WEEKLY;UNTIL=20261124",
            "EXDATE;VALUE=DATE:20261117",
        )
    )

    update_todo(
        todos, "t", {"due": datetime(2026, 11, 11, 10, tzinfo=berlin)}, as_shown=False
    )

    assert _due_while_ticked(todos)[:2] == [
        datetime(2026, 11, 11, 10, tzinfo=berlin),
        datetime(2026, 11, 25, 10, tzinfo=berlin),
    ]


@pytest.mark.usefixtures("berlin")
def test_a_timed_series_made_whole_day_on_another_day_keeps_its_exclusion() -> None:
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY;UNTIL=20261124T090000Z",
            "EXDATE;TZID=Europe/Berlin:20261117T100000",
        )
    )

    update_todo(todos, "t", {"due": date(2026, 11, 11)}, as_shown=False)

    assert _due_while_ticked(todos)[:2] == [date(2026, 11, 11), date(2026, 11, 25)]


@pytest.mark.usefixtures("berlin")
def test_a_series_moved_to_another_day_takes_its_exceptions_along() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t", "DUE;TZID=Europe/Berlin:20261110T100000", "RRULE:FREQ=WEEKLY"
        ).replace(
            "END:VCALENDAR\r\n",
            "BEGIN:VTODO\r\nUID:t\r\nDTSTAMP:20260101T000000Z\r\n"
            "RECURRENCE-ID;TZID=Europe/Berlin:20261117T100000\r\n"
            "DUE;TZID=Europe/Berlin:20261117T120000\r\n"
            "SUMMARY:Special\r\nEND:VTODO\r\nEND:VCALENDAR\r\n",
        )
    )

    update_todo(
        todos, "t", {"due": datetime(2026, 11, 11, 10, tzinfo=berlin)}, as_shown=False
    )

    shown = []
    for _ in range(3):
        item = todos.search(todo=True)[0]
        occurrence = to_todo(shown_occurrence(item, master_of(item, "vtodo")))
        shown.append((occurrence.summary, occurrence.due))
        update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)
    assert shown == [
        ("t", datetime(2026, 11, 11, 10, tzinfo=berlin)),
        ("Special", datetime(2026, 11, 18, 12, tzinfo=berlin)),
        ("t", datetime(2026, 11, 25, 10, tzinfo=berlin)),
    ]


def _with_occurrence(lines: tuple[str, ...], *changed: str) -> str:
    """A series with one occurrence another app changed and renamed Special."""
    return _task("t", *lines).replace(
        "END:VCALENDAR\r\n",
        "BEGIN:VTODO\r\nUID:t\r\nDTSTAMP:20260101T000000Z\r\n"
        + "".join(f"{line}\r\n" for line in changed)
        + "SUMMARY:Special\r\nEND:VTODO\r\nEND:VCALENDAR\r\n",
    )


def _shown_while_ticked(todos: TodoList) -> list[tuple[str, Any]]:
    shown = []
    for _ in range(3):
        item = todos.search(todo=True)[0]
        occurrence = to_todo(shown_occurrence(item, master_of(item, "vtodo")))
        shown.append((occurrence.summary, occurrence.due))
        update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)
    return shown


@pytest.mark.usefixtures("berlin")
def test_a_whole_day_series_given_a_time_keeps_an_occurrence_changed_elsewhere() -> (
    None
):
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _with_occurrence(
            ("DUE;VALUE=DATE:20261110", "RRULE:FREQ=WEEKLY"),
            "RECURRENCE-ID;VALUE=DATE:20261117",
            "DUE;VALUE=DATE:20261118",
        )
    )

    update_todo(
        todos, "t", {"due": datetime(2026, 11, 11, 10, tzinfo=berlin)}, as_shown=False
    )

    assert _shown_while_ticked(todos) == [
        ("t", datetime(2026, 11, 11, 10, tzinfo=berlin)),
        ("Special", datetime(2026, 11, 19, 10, tzinfo=berlin)),
        ("t", datetime(2026, 11, 25, 10, tzinfo=berlin)),
    ]


@pytest.mark.usefixtures("berlin")
def test_a_timed_series_made_whole_day_keeps_an_occurrence_changed_elsewhere() -> None:
    todos = TodoList(
        _with_occurrence(
            ("DUE;TZID=Europe/Berlin:20261110T100000", "RRULE:FREQ=WEEKLY"),
            "RECURRENCE-ID:20261117T090000Z",
            "DUE;TZID=Europe/Berlin:20261117T120000",
        )
    )

    update_todo(todos, "t", {"due": date(2026, 11, 10)}, as_shown=False)

    assert _shown_while_ticked(todos) == [
        ("t", date(2026, 11, 10)),
        ("Special", date(2026, 11, 17)),
        ("t", date(2026, 11, 24)),
    ]


@pytest.mark.usefixtures("berlin")
def test_clearing_the_start_keeps_the_due_of_an_occurrence_changed_elsewhere() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _with_occurrence(
            (*_TIMED, "RRULE:FREQ=WEEKLY"),
            "RECURRENCE-ID;TZID=Europe/Berlin:20261117T090000",
            "DTSTART;TZID=Europe/Berlin:20261117T090000",
            "DUE;TZID=Europe/Berlin:20261117T120000",
        )
    )

    update_todo(todos, "t", {"start": None}, as_shown=False)

    assert _shown_while_ticked(todos) == [
        ("t", datetime(2026, 11, 10, 10, tzinfo=berlin)),
        ("Special", datetime(2026, 11, 17, 12, tzinfo=berlin)),
        ("t", datetime(2026, 11, 24, 10, tzinfo=berlin)),
    ]


NEW_YORK_DUE = (
    "DTSTART:20261110T090000",
    "DUE;TZID=America/New_York:20261110T050000",
    "RRULE:FREQ=WEEKLY",
)


@pytest.mark.usefixtures("berlin")
def test_clearing_a_floating_start_by_a_new_york_due_keeps_a_changed_occurrence() -> (
    None
):
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _with_occurrence(
            NEW_YORK_DUE,
            "RECURRENCE-ID:20261117T090000",
            "DUE;TZID=America/New_York:20261117T070000",
        )
    )

    update_todo(todos, "t", {"start": None}, as_shown=False)

    assert _shown_while_ticked(todos) == [
        ("t", datetime(2026, 11, 10, 11, tzinfo=berlin)),
        ("Special", datetime(2026, 11, 17, 13, tzinfo=berlin)),
        ("t", datetime(2026, 11, 24, 11, tzinfo=berlin)),
    ]


@pytest.mark.usefixtures("berlin")
def test_a_timed_series_made_whole_day_keeps_its_last_day_after_midnight() -> None:
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T003000",
            "RRULE:FREQ=WEEKLY;UNTIL=20261130T233000Z",
            "EXDATE;TZID=Europe/Berlin:20261117T003000",
        )
    )

    update_todo(todos, "t", {"due": date(2026, 11, 10)}, as_shown=False)

    assert _due_while_ticked(todos) == [
        date(2026, 11, 10),
        date(2026, 11, 24),
        date(2026, 12, 1),
    ]


@pytest.mark.parametrize("ha_zone", ["America/New_York"], indirect=True)
@pytest.mark.usefixtures("ha_zone")
def test_a_timed_series_made_whole_day_west_of_utc_gains_no_day() -> None:
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=America/New_York:20261110T200000",
            "RRULE:FREQ=DAILY;UNTIL=20261113T010000Z",
            "EXDATE;TZID=America/New_York:20261111T200000",
        )
    )

    update_todo(todos, "t", {"due": date(2026, 11, 10)}, as_shown=False)

    shown = []
    for _ in range(2):
        shown.append(_shown_due(todos))
        update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)
    assert shown == [date(2026, 11, 10), date(2026, 11, 12)]
    assert str(todos.held()["t"]["STATUS"]) == "COMPLETED"


@pytest.mark.usefixtures("berlin")
def test_clearing_a_utc_start_beside_a_floating_due_keeps_the_exclusion() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DTSTART:20261110T100000Z",
            "DUE:20261110T120000",
            "RRULE:FREQ=WEEKLY",
            "EXDATE:20261117T100000Z",
        )
    )

    update_todo(todos, "t", {"start": None}, as_shown=False)

    assert _due_while_ticked(todos) == [
        datetime(2026, 11, 10, 12, tzinfo=berlin),
        datetime(2026, 11, 24, 12, tzinfo=berlin),
        datetime(2026, 12, 1, 12, tzinfo=berlin),
    ]


@pytest.mark.parametrize("ha_zone", ["US/Pacific"], indirect=True)
@pytest.mark.usefixtures("ha_zone")
def test_clearing_a_zoned_start_beside_a_floating_due_keeps_the_exclusion() -> None:
    pacific = ZoneInfo("US/Pacific")
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261110T100000",
            "DUE:20261110T120000",
            "RRULE:FREQ=WEEKLY",
            "EXDATE;TZID=Europe/Berlin:20261117T100000",
        )
    )

    update_todo(todos, "t", {"start": None}, as_shown=False)

    assert _due_while_ticked(todos) == [
        datetime(2026, 11, 10, 12, tzinfo=pacific),
        datetime(2026, 11, 24, 12, tzinfo=pacific),
        datetime(2026, 12, 1, 12, tzinfo=pacific),
    ]


NEW_YORK_EXCLUDED = (
    "DUE;TZID=America/New_York:20261020T050000",
    "RRULE:FREQ=WEEKLY",
    "EXDATE;TZID=America/New_York:20261020T050000",
)


@pytest.mark.usefixtures("berlin")
def test_a_new_york_series_is_shown_at_its_time_in_summer_time() -> None:
    todos = TodoList(_task("t", *NEW_YORK_EXCLUDED))

    assert _shown_due(todos) == datetime(
        2026, 10, 27, 5, tzinfo=ZoneInfo("America/New_York")
    )


@pytest.mark.usefixtures("berlin")
def test_a_new_title_keeps_the_time_of_a_new_york_series() -> None:
    todos = TodoList(_task("t", *NEW_YORK_EXCLUDED))

    update_todo(todos, "t", {"summary": "new", "due": _shown_due(todos)})

    assert todos.held()["t"]["DUE"].dt.hour == 5


@pytest.mark.usefixtures("berlin")
@pytest.mark.parametrize(
    "data", [{}, {"start": datetime(2026, 11, 10, 9, tzinfo=ZoneInfo("Europe/Berlin"))}]
)
def test_a_whole_day_until_beside_a_timed_series_keeps_that_day(
    data: dict[str, Any],
) -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY;UNTIL=20261201",
            "EXDATE;TZID=Europe/Berlin:20261117T100000",
        )
    )

    if data:
        update_todo(todos, "t", data, as_shown=False)

    assert _due_while_ticked(todos) == [
        datetime(2026, 11, 10, 10, tzinfo=berlin),
        datetime(2026, 11, 24, 10, tzinfo=berlin),
        datetime(2026, 12, 1, 10, tzinfo=berlin),
    ]


def test_the_days_excluded_by_date_cost_one_walk_of_the_rule() -> None:
    start = datetime(2020, 1, 1, 9, 0, tzinfo=UTC)
    vtodo = ICalendar.from_ical(
        _task(
            "t",
            "DTSTART:20200101T090000Z",
            "RRULE:FREQ=DAILY",
            *(f"EXDATE;VALUE=DATE:2020{month:02}01" for month in range(2, 13)),
        )
    ).walk("VTODO")[0]
    rule = rule_from(vtodo["RRULE"], start)

    with patch.object(rule, "between", wraps=rule.between) as between:
        occurrences = _occurrences(vtodo, rule, start)

    assert between.call_count == 1
    assert datetime(2020, 2, 1, 9, 0, tzinfo=UTC) not in occurrences
    assert datetime(2020, 2, 2, 9, 0, tzinfo=UTC) in occurrences


def test_a_series_due_at_the_end_of_time_that_excludes_its_start_still_shows() -> None:
    item = TodoList(
        _task(
            "t",
            "DTSTART;VALUE=DATE:20261110",
            "DUE;VALUE=DATE:99991231",
            "RRULE:FREQ=WEEKLY",
            "EXDATE;VALUE=DATE:20261110",
        )
    ).search(todo=True)[0]
    master = master_of(item, "vtodo")

    assert shown_occurrence(item, master) is master


_TIMED = (
    "DTSTART;TZID=Europe/Berlin:20261110T090000",
    "DUE;TZID=Europe/Berlin:20261110T100000",
)
_SET_ELSEWHERE = {
    "added_date": ("RDATE;VALUE=DATE:20261113", "added_dates_not_kept"),
    "exclusion_rule": (
        "EXRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=WE",
        "exclusion_rule_not_kept",
    ),
}


def _set_elsewhere(uid: str, line: str) -> str:
    return _task(uid, "DUE;VALUE=DATE:20261110", "RRULE:FREQ=DAILY", line)


@pytest.mark.parametrize(("line", "key"), _SET_ELSEWHERE.values(), ids=_SET_ELSEWHERE)
def test_ticking_off_a_series_whose_dates_another_app_set_writes_nothing(
    line: str, key: str
) -> None:
    todos = TodoList(_set_elsewhere("t", line))

    with pytest.raises(Refused, match=key):
        update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)

    assert todos.client.puts == []


@pytest.mark.parametrize(
    "data",
    [
        {"due": date(2026, 11, 17)},
        {"start": date(2026, 11, 9)},
        {"due": datetime(2026, 11, 10, 9, tzinfo=UTC)},
        {"rrule": "FREQ=WEEKLY;BYDAY=WE"},
        {"rrule": "", "due": date(2026, 11, 17)},
    ],
    ids=["due", "start", "due_time", "rule_on_other_days", "no_rule_and_due"],
)
@pytest.mark.parametrize(("line", "key"), _SET_ELSEWHERE.values(), ids=_SET_ELSEWHERE)
def test_a_series_whose_dates_another_app_set_takes_a_new_title_but_no_new_date(
    line: str, key: str, data: dict[str, Any]
) -> None:
    todos = TodoList(_set_elsewhere("t", line))

    update_todo(todos, "t", {"summary": "Water", "description": "Soil"}, as_shown=False)
    with pytest.raises(Refused, match=key):
        update_todo(todos, "t", data, as_shown=False)

    held = todos.held()["t"]
    assert (str(held["SUMMARY"]), str(held["DESCRIPTION"])) == ("Water", "Soil")
    assert (held["DUE"].dt, "DTSTART" in held) == (date(2026, 11, 10), False)
    assert line in held.to_ical().decode()


@pytest.mark.parametrize(
    "data", [{"status": "COMPLETED"}, {"due": date(2026, 11, 17)}], ids=["tick", "due"]
)
def test_a_to_do_with_dates_another_app_added_and_no_rule_keeps_them(
    data: dict[str, Any],
) -> None:
    todos = TodoList(_task("t", "DUE;VALUE=DATE:20261110", "RDATE;VALUE=DATE:20261113"))

    with pytest.raises(Refused, match="added_dates_not_kept"):
        update_todo(todos, "t", data, as_shown=False)

    assert todos.client.puts == []


@pytest.mark.parametrize(
    "line", [line for line, _ in _SET_ELSEWHERE.values()], ids=_SET_ELSEWHERE
)
def test_a_series_set_elsewhere_with_its_start_excluded_takes_a_subtask(
    line: str,
) -> None:
    excluded = "EXDATE;VALUE=DATE:20261110"
    todos = TodoList(
        _task("p", "DUE;VALUE=DATE:20261110", "RRULE:FREQ=DAILY", excluded, line),
        _task("g"),
    )

    create_todo(todos, {"summary": "Bag", "parent_uid": "p"}, as_shown=False)
    update_todo(todos, "g", {"parent_uid": "p"}, as_shown=False)

    held = todos.held()
    assert parent_uid(held["g"]) == "p"
    assert held["p"]["DUE"].dt == date(2026, 11, 10)
    assert line in held["p"].to_ical().decode()


@pytest.mark.parametrize(
    "line", [line for line, _ in _SET_ELSEWHERE.values()], ids=_SET_ELSEWHERE
)
def test_a_series_set_elsewhere_with_its_start_excluded_is_renamed_where_it_shows(
    line: str,
) -> None:
    excluded = "EXDATE;VALUE=DATE:20261110"
    body = _task("t", "DUE;VALUE=DATE:20261110", "RRULE:FREQ=DAILY", excluded, line)
    todos = TodoList(
        body.replace(
            "END:VCALENDAR\r\n",
            "BEGIN:VTODO\r\nUID:t\r\nDTSTAMP:20260101T000000Z\r\n"
            "RECURRENCE-ID;VALUE=DATE:20261111\r\nDUE;VALUE=DATE:20261111\r\n"
            "SUMMARY:Changed elsewhere\r\nEND:VTODO\r\nEND:VCALENDAR\r\n",
        )
    )

    update_todo(todos, "t", {"summary": "Renamed"}, as_shown=False)

    item = todos.search(todo=True)[0]
    shown = to_todo(shown_occurrence(item, master_of(item, "vtodo")))
    assert shown.summary == "Renamed"
    assert line in todos.held()["t"].to_ical().decode()


@pytest.mark.parametrize(("line", "key"), _SET_ELSEWHERE.values(), ids=_SET_ELSEWHERE)
def test_closing_the_parent_of_a_series_whose_dates_another_app_set_writes_nothing(
    line: str, key: str
) -> None:
    todos = TodoList(_task("p"), _set_elsewhere("s", line))
    update_todo(todos, "s", {"parent_uid": "p"}, as_shown=False)
    written = len(todos.client.puts)

    with pytest.raises(Refused, match=key):
        update_todo(todos, "p", {"status": "COMPLETED"}, as_shown=False)

    assert parent_uid(todos.held()["s"]) == "p"
    assert len(todos.client.puts) == written


def test_a_series_starting_off_its_rule_shows_its_start_first() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261110T090000",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY;BYDAY=MO",
        )
    )

    assert _shown_due(todos) == datetime(
        2026, 11, 10, 10, 0, tzinfo=ZoneInfo("Europe/Berlin")
    )


def test_a_day_excluded_from_a_series_at_midnight_leaves_the_next_midnight() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261110T000000",
            "DUE;TZID=Europe/Berlin:20261110T010000",
            "RRULE:FREQ=DAILY",
            "EXDATE;VALUE=DATE:20261110",
        )
    )

    assert _shown_due(todos) == datetime(
        2026, 11, 11, 1, 0, tzinfo=ZoneInfo("Europe/Berlin")
    )


def test_a_change_to_the_next_occurrence_shows_when_the_start_is_excluded() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261110T090000",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
            "EXDATE;TZID=Europe/Berlin:20261110T090000",
        ).replace(
            "END:VCALENDAR\r\n",
            "BEGIN:VTODO\r\nUID:t\r\nDTSTAMP:20260101T000000Z\r\n"
            "RECURRENCE-ID;TZID=Europe/Berlin:20261117T090000\r\n"
            "DTSTART;TZID=Europe/Berlin:20261117T090000\r\n"
            "DUE;TZID=Europe/Berlin:20261117T120000\r\n"
            "SUMMARY:Moved\r\nEND:VTODO\r\nEND:VCALENDAR\r\n",
        )
    )
    item = todos.search(todo=True)[0]

    assert to_todo(shown_occurrence(item, master_of(item, "vtodo"))).summary == "Moved"


@pytest.mark.usefixtures("berlin")
def test_a_whole_day_series_whose_due_gets_a_time_gives_its_start_and_dates_one() -> (
    None
):
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _with_occurrence(
            (
                "DTSTART;VALUE=DATE:20261214",
                "DUE;VALUE=DATE:20261215",
                "RRULE:FREQ=WEEKLY;COUNT=8",
                "EXDATE;VALUE=DATE:20261221",
            ),
            "RECURRENCE-ID;VALUE=DATE:20261228",
            "DTSTART;VALUE=DATE:20261229",
            "DUE;VALUE=DATE:20261231",
        )
    )

    update_todo(
        todos, "t", {"due": datetime(2026, 12, 15, 10, tzinfo=berlin)}, as_shown=False
    )
    master = todos.held()["t"]
    changed = next(part for key, part in _parts(todos, "t").items() if key != "master")

    assert master["DTSTART"].dt == datetime(2026, 12, 14, tzinfo=berlin)
    assert date_values(master, "EXDATE") == [datetime(2026, 12, 21, tzinfo=berlin)]
    assert changed["RECURRENCE-ID"].dt == datetime(2026, 12, 28, tzinfo=berlin)
    assert changed["DTSTART"].dt == datetime(2026, 12, 29, tzinfo=berlin)
    assert changed["DUE"].dt == datetime(2026, 12, 31, 10, tzinfo=berlin)


_TUESDAY_AND_FRIDAY = [
    datetime(2027, 1, 12, 9, tzinfo=ZoneInfo("Europe/Berlin")),
    datetime(2027, 1, 15, 9, tzinfo=ZoneInfo("Europe/Berlin")),
    datetime(2027, 1, 19, 9, tzinfo=ZoneInfo("Europe/Berlin")),
]


@pytest.mark.usefixtures("berlin")
def test_a_start_added_the_evening_before_keeps_the_days_a_series_is_due_on() -> None:
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20270112T090000",
            "RRULE:FREQ=WEEKLY;BYDAY=TU,FR",
        )
    )

    update_todo(
        todos,
        "t",
        {"start": datetime(2027, 1, 11, 18, tzinfo=ZoneInfo("Europe/Berlin"))},
        as_shown=False,
    )

    assert _due_while_ticked(todos) == _TUESDAY_AND_FRIDAY


@pytest.mark.usefixtures("berlin")
def test_clearing_a_start_off_the_rule_keeps_the_days_a_series_is_due_on() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;VALUE=DATE:20270111",
            "DUE;VALUE=DATE:20270112",
            "RRULE:FREQ=WEEKLY;BYDAY=TU",
        )
    )

    update_todo(todos, "t", {"start": None}, as_shown=False)

    assert todos.held()["t"]["RRULE"].to_ical() == b"FREQ=WEEKLY;BYDAY=TU"
    assert todos.held()["t"]["DUE"].dt == date(2027, 1, 12)


def test_clearing_a_start_whose_days_a_series_repeats_on_is_refused() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20270111T180000",
            "DUE;TZID=Europe/Berlin:20270112T090000",
            "RRULE:FREQ=WEEKLY;BYDAY=MO,TH",
        )
    )

    with pytest.raises(Refused, match="due_days_not_kept"):
        update_todo(todos, "t", {"start": None}, as_shown=False)

    assert not todos.client.puts


@pytest.mark.usefixtures("berlin")
def test_a_start_added_a_day_before_a_fortnightly_series_keeps_its_weeks() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20270111T090000",
            "RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE",
        )
    )

    update_todo(
        todos, "t", {"start": datetime(2027, 1, 10, 18, tzinfo=berlin)}, as_shown=False
    )

    assert _due_while_ticked(todos) == [
        datetime(2027, 1, 11, 9, tzinfo=berlin),
        datetime(2027, 1, 13, 9, tzinfo=berlin),
        datetime(2027, 1, 25, 9, tzinfo=berlin),
    ]


@pytest.mark.usefixtures("berlin")
@pytest.mark.parametrize(
    ("lines", "start"),
    [
        (
            (
                "DTSTART;TZID=America/New_York:20270309T040000",
                "DUE;TZID=Europe/Berlin:20270309T110000",
            ),
            None,
        ),
        (
            ("DUE;TZID=America/New_York:20270309T050000",),
            datetime(2027, 3, 9, 10, tzinfo=ZoneInfo("Europe/Berlin")),
        ),
        (
            ("DTSTART:20270323T090000Z", "DUE;TZID=Europe/Berlin:20270323T110000"),
            None,
        ),
    ],
    ids=[
        "new_york_start_cleared",
        "berlin_start_added",
        "utc_start_cleared",
    ],
)
def test_adding_or_clearing_the_start_keeps_the_dues_of_a_series_in_another_zone(
    lines: tuple[str, ...], start: datetime | None
) -> None:
    text = _task("t", *lines, "RRULE:FREQ=WEEKLY")
    dues = _due_while_ticked(TodoList(text))
    todos = TodoList(text)

    update_todo(todos, "t", {"start": start}, as_shown=False)

    assert _due_while_ticked(todos) == dues


@pytest.mark.usefixtures("berlin")
@pytest.mark.parametrize(
    "due",
    ["DUE:20270321T010000Z", "DUE;TZID=America/New_York:20270320T210000"],
    ids=["utc", "new_york"],
)
def test_ticking_off_keeps_the_time_to_a_due_in_another_zone_across_dst(
    due: str,
) -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20270321T000000",
            due,
            "RRULE:FREQ=WEEKLY",
        )
    )

    assert _due_while_ticked(todos) == [
        datetime(2027, 3, 21, 1, tzinfo=UTC),
        datetime(2027, 3, 28, 1, tzinfo=UTC),
        datetime(2027, 4, 4, 0, tzinfo=UTC),
    ]


@pytest.mark.usefixtures("berlin")
def test_a_series_moved_on_elsewhere_shows_the_due_a_change_keeps_across_dst() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20270324T220000",
            "DUE:20270325T020000Z",
            "RRULE:FREQ=DAILY;INTERVAL=3",
            "EXDATE;TZID=Europe/Berlin:20270324T220000",
        )
    )
    shown = _shown_due(todos)

    update_todo(todos, "t", {"summary": "Renamed"}, as_shown=False)

    assert shown == _shown_due(todos) == datetime(2027, 3, 28, 2, tzinfo=UTC)


_RULE_NAMES_THE_DAY = {
    "first_of_the_month": ("DUE:20270201T090000Z", "RRULE:FREQ=MONTHLY;BYMONTHDAY=1"),
    "second_tuesday": ("DUE:20270209T090000Z", "RRULE:FREQ=MONTHLY;BYDAY=2TU"),
    "last_weekday": (
        "DUE:20270226T090000Z",
        "RRULE:FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1",
    ),
    "every_day_of_march": ("DUE:20270301T090000Z", "RRULE:FREQ=DAILY;BYMONTH=3"),
    "weekdays": ("DUE:20270212T090000Z", "RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"),
}
_RULE_TAKES_THE_DAY = {
    "thirtieth": ("DUE:20270130T090000Z", "RRULE:FREQ=MONTHLY"),
    "monthly_from_the_first": ("DUE:20270301T090000Z", "RRULE:FREQ=MONTHLY"),
}


@pytest.mark.parametrize("lines", _RULE_NAMES_THE_DAY.values(), ids=_RULE_NAMES_THE_DAY)
def test_a_start_added_a_day_earlier_keeps_the_due_days_the_rule_names(
    lines: tuple[str, ...],
) -> None:
    text = _task("t", *lines)
    dues = _due_while_ticked(TodoList(text))
    todos = TodoList(text)
    due = todos.held()["t"]["DUE"].dt

    update_todo(todos, "t", {"start": due - timedelta(hours=15)}, as_shown=False)

    assert _due_while_ticked(todos) == dues


@pytest.mark.parametrize("lines", _RULE_TAKES_THE_DAY.values(), ids=_RULE_TAKES_THE_DAY)
def test_a_start_added_a_day_earlier_that_would_move_the_due_days_is_refused(
    lines: tuple[str, ...],
) -> None:
    todos = TodoList(_task("t", *lines))
    due = todos.held()["t"]["DUE"].dt

    with pytest.raises(Refused, match="due_days_not_kept"):
        update_todo(todos, "t", {"start": due - timedelta(hours=24)}, as_shown=False)

    assert not todos.client.puts


@pytest.mark.parametrize(
    ("lines", "rule", "first"),
    [
        (
            ("DTSTART:20260706T080000Z", "DUE:20260706T090000Z", "RRULE:FREQ=WEEKLY"),
            "FREQ=WEEKLY;COUNT=3;BYDAY=WE",
            (
                datetime(2026, 7, 8, 8, 0, tzinfo=UTC),
                datetime(2026, 7, 8, 9, 0, tzinfo=UTC),
            ),
        ),
        (
            ("DUE;VALUE=DATE:20260706",),
            "FREQ=MONTHLY;BYMONTHDAY=15",
            (None, date(2026, 7, 15)),
        ),
    ],
    ids=["rule_changed", "rule_given"],
)
def test_a_rule_that_leaves_out_the_date_a_to_do_counts_from_moves_it_to_the_first(
    lines: tuple[str, ...], rule: str, first: tuple[Any, Any]
) -> None:
    todos = TodoList(_task("t", *lines))

    update_todo(todos, "t", {"rrule": rule}, as_shown=False)

    held = todos.held()["t"]
    assert (
        tuple(held[key].dt if key in held else None for key in ("DTSTART", "DUE"))
        == first
    )


@pytest.mark.parametrize(
    "data",
    [
        {"summary": "Renamed"},
        {"summary": "Renamed", "rrule": "FREQ=WEEKLY;BYDAY=WE;COUNT=5"},
    ],
    ids=["renamed", "same_rule_sent"],
)
def test_a_to_do_another_app_dated_off_its_rule_stays_put_while_its_rule_does(
    data: dict[str, Any],
) -> None:
    todos = TodoList(
        _task("t", "DUE:20260706T090000Z", "RRULE:FREQ=WEEKLY;BYDAY=WE;COUNT=3")
    )

    update_todo(todos, "t", data, as_shown=False)

    assert todos.held()["t"]["DUE"].dt == datetime(2026, 7, 6, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("data", "days"),
    [({"summary": "Renamed"}, 0), ({"status": "COMPLETED"}, 7)],
    ids=["renamed", "ticked_off"],
)
@pytest.mark.usefixtures("berlin")
def test_a_due_time_nextcloud_tasks_wrote_in_utc_beside_the_old_zone_stays(
    data: dict[str, Any], days: int
) -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261214T140000",
            "DUE;TZID=Europe/Berlin:20261215T080000Z",
            "RRULE:FREQ=WEEKLY",
        )
    )
    shown = _shown_due(todos)

    update_todo(todos, "t", data, as_shown=False)

    assert shown == datetime(2026, 12, 15, 8, tzinfo=UTC)
    assert _shown_due(todos) == shown + timedelta(days=days)


def _done_in_thunderbird(*days: int, rule: str = "FREQ=DAILY") -> TodoList:
    """A series Thunderbird leaves at its start as it completes its occurrences."""
    return TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261110T090000",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            f"RRULE:{rule}",
            "X-MOZ-GENERATION:1",
        ).replace(
            "END:VCALENDAR\r\n",
            "".join(
                "BEGIN:VTODO\r\nUID:t\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:t\r\n"
                f"RECURRENCE-ID;TZID=Europe/Berlin:202611{day}T090000\r\n"
                f"DTSTART;TZID=Europe/Berlin:202611{day}T090000\r\n"
                f"DUE;TZID=Europe/Berlin:202611{day}T100000\r\n"
                "STATUS:COMPLETED\r\nCOMPLETED:20261110T090000Z\r\n"
                "PERCENT-COMPLETE:100\r\nEND:VTODO\r\n"
                for day in days
            )
            + "END:VCALENDAR\r\n",
        )
    )


@pytest.mark.usefixtures("berlin")
def test_occurrences_completed_in_thunderbird_are_not_shown_again() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = _done_in_thunderbird(10, 11, 13)

    assert _due_while_ticked(todos) == [
        datetime(2026, 11, day, 10, tzinfo=berlin) for day in (12, 14, 15)
    ]


def test_ticking_off_keeps_an_occurrence_edited_in_thunderbird() -> None:
    """Its RECURRENCE-ID names the start, so the rule counts from there."""
    todos = TodoList(
        _task(
            "t",
            "DTSTART;VALUE=DATE:20261112",
            "DUE;VALUE=DATE:20261113",
            "RRULE:FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR",
        ).replace(
            "END:VCALENDAR\r\n",
            "BEGIN:VTODO\r\nUID:t\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:edited\r\n"
            "RECURRENCE-ID;VALUE=DATE:20261113\r\nDTSTART;VALUE=DATE:20261113\r\n"
            "DUE;VALUE=DATE:20261115\r\nEND:VTODO\r\nEND:VCALENDAR\r\n",
        )
    )

    update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)

    assert _shown_due(todos) == date(2026, 11, 15)


def test_a_series_with_an_occurrence_deleted_by_its_start_counts_from_there() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;VALUE=DATE:20261112",
            "DUE;VALUE=DATE:20261113",
            "RRULE:FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR",
            "EXDATE;VALUE=DATE:20261113",
        )
    )

    update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)

    assert _shown_due(todos) == date(2026, 11, 17)


@pytest.mark.usefixtures("berlin")
def test_a_series_completed_to_its_end_in_thunderbird_shows_as_completed() -> None:
    todos = _done_in_thunderbird(10, 11, rule="FREQ=DAILY;COUNT=2")
    item = todos.search(todo=True)[0]

    shown = to_todo(shown_occurrence(item, master_of(item, "vtodo")))
    update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)

    assert shown.status == "completed"
    assert todos.held()["t"]["DTSTART"].dt.day == 10


@pytest.mark.usefixtures("berlin")
@pytest.mark.parametrize(
    ("dates", "rule", "days"),
    [
        (("14", "15"), "FREQ=WEEKLY;BYDAY=TU", (0, 7, 14)),
        (("14", "15"), "FREQ=WEEKLY;BYDAY=TU,FR", (0, 3, 7)),
        (("14", "15"), "FREQ=MONTHLY;BYMONTHDAY=15", (0, 31, 62)),
        (("15", "16"), "FREQ=WEEKLY;BYDAY=MO", (0, 5, 12)),
        (("16", "17"), "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", (0, 1, 4)),
    ],
    ids=["weekly", "twice_a_week", "monthly", "postponed", "weekdays"],
)
def test_a_series_tasks_org_started_ahead_of_its_rule_counts_from_its_due(
    dates: tuple[str, str], rule: str, days: tuple[int, ...]
) -> None:
    """Nextcloud Tasks counts from the due date too."""
    start, due = dates
    todos = TodoList(
        _task(
            "t",
            f"DTSTART;VALUE=DATE:202612{start}",
            f"DUE;VALUE=DATE:202612{due}",
            f"RRULE:{rule}",
        )
    )

    shown = _due_while_ticked(todos)

    assert shown == [date(2026, 12, int(due)) + timedelta(days=day) for day in days]
    held = todos.held()["t"]
    assert held["DUE"].dt - held["DTSTART"].dt == timedelta(days=1)


def test_postponing_a_series_that_starts_ahead_of_its_due_and_back_keeps_its_end() -> (
    None
):
    """Off the rule, the due leaves the series to count from its start."""
    todos = TodoList(
        _task(
            "t",
            "DTSTART;VALUE=DATE:20261211",
            "DUE;VALUE=DATE:20261214",
            "RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;UNTIL=20261218",
        )
    )

    for due in (date(2026, 12, 19), date(2026, 12, 14)):
        update_todo(todos, "t", {"due": due}, as_shown=False)

        assert todos.held()["t"]["RRULE"]["UNTIL"] == [date(2026, 12, 18)]


def test_a_new_to_do_due_on_its_rule_keeps_its_due_beside_an_earlier_start() -> None:
    todos = TodoList()

    create_todo(
        todos,
        {
            "summary": "Bins",
            "start": date(2026, 12, 14),
            "due": date(2026, 12, 15),
            "rrule": "FREQ=WEEKLY;BYDAY=TU",
        },
        as_shown=False,
    )

    held = next(iter(todos.held().values()))
    assert (held["DTSTART"].dt, held["DUE"].dt) == (
        date(2026, 12, 14),
        date(2026, 12, 15),
    )


def _reminder(trigger: str, *lines: str) -> str:
    return "\r\n".join(
        ("BEGIN:VALARM", "ACTION:DISPLAY", trigger, "UID:C87C", *lines, "END:VALARM")
    )


@pytest.mark.usefixtures("berlin")
def test_ticking_off_moves_the_reminder_apple_set_for_the_occurrence_along() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261024T140000",
            "DUE;TZID=Europe/Berlin:20261024T140000",
            "RRULE:FREQ=DAILY",
            _reminder("TRIGGER;VALUE=DATE-TIME:20261024T120000Z"),
            _reminder(
                "TRIGGER;VALUE=DATE-TIME:19760401T005545Z", "X-APPLE-PROXIMITY:ARRIVE"
            ),
        )
    )

    update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)

    timed, placed = todos.held()["t"].walk("VALARM")
    # Berlin leaves summer time on 2026-10-25.
    assert timed["TRIGGER"].dt == datetime(2026, 10, 25, 13, 0, tzinfo=UTC)
    assert timed["TRIGGER"].params["VALUE"] == "DATE-TIME"
    assert placed["TRIGGER"].dt == datetime(1976, 4, 1, 0, 55, 45, tzinfo=UTC)


def _shown_due(todos: TodoList) -> date:
    item = todos.search(todo=True)[0]
    return to_todo(shown_occurrence(item, master_of(item, "vtodo"))).due


def _ticked_to_the_end(todos: TodoList, most: int = 99) -> list[str]:
    dues: list[str] = []
    while str(todos.held()["t"].get("STATUS")) != "COMPLETED" and len(dues) < most:
        dues.append(f"{_shown_due(todos):%d.%m.}")
        update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)
    return dues


@pytest.mark.parametrize(
    ("ha_zone", "due", "rule", "following"),
    [
        ("Europe/Berlin", "20261024T070000Z", "DAILY", "2026-10-25 09:00"),
        ("Europe/Berlin", "20260705T223000Z", "WEEKLY;BYDAY=MO", "2026-07-13 00:30"),
        ("America/New_York", "20260707T000000Z", "WEEKLY;BYDAY=MO", "2026-07-13 20:00"),
        (
            "America/New_York",
            "20260801T010000Z",
            "MONTHLY;BYMONTHDAY=31",
            "2026-08-31 21:00",
        ),
    ],
    indirect=["ha_zone"],
)
@pytest.mark.usefixtures("ha_zone")
def test_a_series_nextcloud_tasks_wrote_in_utc_repeats_by_local_time(
    due: str, rule: str, following: str
) -> None:
    todos = TodoList(_task("t", f"DUE:{due}", f"RRULE:FREQ={rule}"))

    update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)

    assert f"{_shown_due(todos):%Y-%m-%d %H:%M}" == following
    assert todos.held()["t"]["DUE"].dt.tzinfo is not None


@pytest.mark.parametrize("ha_zone", ["America/New_York"], indirect=True)
@pytest.mark.usefixtures("ha_zone")
def test_a_rule_added_to_a_due_written_in_utc_names_the_local_day() -> None:
    todos = TodoList(_task("t", "DUE:20260707T000000Z"))

    update_todo(todos, "t", {"rrule": "FREQ=WEEKLY;BYDAY=MO"}, as_shown=False)

    assert todos.held()["t"]["DUE"].dt == datetime(2026, 7, 7, tzinfo=UTC)


@pytest.mark.parametrize("ha_zone", ["America/New_York"], indirect=True)
@pytest.mark.usefixtures("ha_zone")
def test_an_earlier_time_for_a_due_written_in_utc_moves_the_end_by_that_time() -> None:
    new_york = ZoneInfo("America/New_York")
    todos = TodoList(
        _task(
            "t",
            "DUE:20260707T000000Z",
            "RRULE:FREQ=WEEKLY;BYDAY=MO;UNTIL=20260721T000000Z",
        )
    )

    due = datetime(2026, 7, 6, 19, 0, tzinfo=new_york)
    update_todo(todos, "t", {"due": due}, as_shown=False)

    assert todos.held()["t"]["RRULE"]["UNTIL"] == [
        datetime(2026, 7, 20, 23, 0, tzinfo=UTC)
    ]


@pytest.mark.parametrize(
    ("lines", "due", "dues"),
    [
        (
            ("DUE;VALUE=DATE:20261221", "RRULE:FREQ=WEEKLY;BYDAY=MO;UNTIL=20270104"),
            date(2026, 12, 20),
            ["20.12.", "21.12.", "28.12.", "04.01."],
        ),
        (
            ("DUE;VALUE=DATE:20261221", "RRULE:FREQ=WEEKLY;BYDAY=MO;UNTIL=20270104"),
            date(2026, 12, 28),
            ["28.12.", "04.01."],
        ),
        (
            (
                "DUE;TZID=Europe/Berlin:20261221T090000",
                "RRULE:FREQ=WEEKLY;BYDAY=MO;UNTIL=20270104T080000Z",
            ),
            datetime(2026, 12, 19, 10, tzinfo=ZoneInfo("Europe/Berlin")),
            ["19.12.", "21.12.", "28.12.", "04.01."],
        ),
        (
            (
                "DUE;VALUE=DATE:20261215",
                "RRULE:FREQ=MONTHLY;BYMONTHDAY=15;UNTIL=20270215",
            ),
            date(2026, 12, 11),
            ["11.12.", "15.12.", "15.01.", "15.02."],
        ),
    ],
)
@pytest.mark.usefixtures("berlin")
def test_a_rule_that_names_its_days_keeps_its_end_when_the_due_date_moves(
    lines: tuple[str, ...], due: date, dues: list[str]
) -> None:
    todos = TodoList(_task("t", *lines))

    update_todo(todos, "t", {"due": due}, as_shown=False)

    assert _ticked_to_the_end(todos) == dues


@pytest.mark.usefixtures("berlin")
def test_an_occurrence_deleted_on_a_named_day_stays_deleted_when_the_series_moves() -> (
    None
):
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261221T090000",
            "DUE;TZID=Europe/Berlin:20261221T100000",
            "RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=4",
            "EXDATE;TZID=Europe/Berlin:20261228T090000",
        )
    )

    moved = {
        "start": datetime(2026, 12, 22, 8, tzinfo=berlin),
        "due": datetime(2026, 12, 22, 9, tzinfo=berlin),
    }
    update_todo(todos, "t", moved, as_shown=False)

    assert _ticked_to_the_end(todos)[:2] == ["22.12.", "04.01."]


def _apple(trigger: str = "20261226T130000Z") -> TodoList:
    return TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261226T140000",
            "DUE;TZID=Europe/Berlin:20261226T140000",
            _reminder(f"TRIGGER;VALUE=DATE-TIME:{trigger}"),
        )
    )


@pytest.mark.parametrize("day", [25, 27])
@pytest.mark.usefixtures("berlin")
def test_a_new_due_date_takes_the_start_and_reminder_apple_set_for_it_along(
    day: int,
) -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = _apple()

    due = datetime(2026, 12, day, 15, tzinfo=berlin)
    update_todo(todos, "t", {"due": due}, as_shown=False)

    vtodo = todos.held()["t"]
    assert vtodo["DUE"].dt == vtodo["DTSTART"].dt == due
    trigger = vtodo.walk("VALARM")[0]["TRIGGER"]
    assert trigger.dt == datetime(2026, 12, day, 14, tzinfo=UTC)
    assert trigger.params["VALUE"] == "DATE-TIME"


@pytest.mark.usefixtures("berlin")
def test_a_whole_day_due_date_keeps_the_time_of_the_reminder_apple_set() -> None:
    todos = _apple()

    update_todo(todos, "t", {"due": date(2026, 12, 30)}, as_shown=False)

    vtodo = todos.held()["t"]
    assert vtodo["DUE"].dt == vtodo["DTSTART"].dt == date(2026, 12, 30)
    trigger = vtodo.walk("VALARM")[0]["TRIGGER"]
    assert trigger.dt == datetime(2026, 12, 30, 13, tzinfo=UTC)


@pytest.mark.usefixtures("berlin")
def test_a_reminder_past_midnight_keeps_its_local_time_on_a_whole_day() -> None:
    todos = TodoList(
        _task(
            "t",
            "DUE:20261226T233000Z",
            _reminder("TRIGGER;VALUE=DATE-TIME:20261226T233000Z"),
        )
    )

    update_todo(todos, "t", {"due": date(2026, 12, 30)}, as_shown=False)

    trigger = todos.held()["t"].walk("VALARM")[0]["TRIGGER"]
    assert trigger.dt == datetime(2026, 12, 29, 23, 30, tzinfo=UTC)


@pytest.mark.usefixtures("berlin")
def test_a_reminder_at_the_start_moves_with_the_start() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261226T090000",
            "DUE;TZID=Europe/Berlin:20261226T140000",
            _reminder("TRIGGER;VALUE=DATE-TIME:20261226T080000Z"),
        )
    )

    due = datetime(2026, 12, 25, 14, tzinfo=ZoneInfo("Europe/Berlin"))
    update_todo(todos, "t", {"due": due}, as_shown=False)

    vtodo = todos.held()["t"]
    assert vtodo["DTSTART"].dt == due.replace(hour=9)
    assert vtodo.walk("VALARM")[0]["TRIGGER"].dt == datetime(
        2026, 12, 25, 8, tzinfo=UTC
    )


def test_a_monthly_reminder_of_apple_moved_to_another_day_repeats_on_that_day() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20270328T203000",
            "DUE;TZID=Europe/Berlin:20270328T203000",
            "RRULE:FREQ=MONTHLY",
        )
    )
    due = datetime(2027, 4, 4, 20, 30, tzinfo=ZoneInfo("Europe/Berlin"))

    update_todo(todos, "t", {"due": due}, as_shown=False)
    update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)

    assert todos.held()["t"]["DUE"].dt == due.replace(month=5)


def test_a_series_moved_back_to_a_deleted_date_shows_the_date_given() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;VALUE=DATE:20270317",
            "DUE;VALUE=DATE:20270317",
            "RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
            "EXDATE;VALUE=DATE:20270316,20270318",
        )
    )

    update_todo(todos, "t", {"due": date(2027, 3, 16)}, as_shown=False)

    (item,) = todos.search(todo=True)
    shown = to_todo(shown_occurrence(item, master_of(item, "vtodo")))
    assert shown.due == date(2027, 3, 16)
    assert date_values(todos.held()["t"], "EXDATE") == [date(2027, 3, 18)]


@pytest.mark.parametrize("zone", ["", ";TZID=Europe/Berlin"])
def test_ticking_a_series_on_to_its_last_day_gives_its_end_a_time(
    zone: str,
) -> None:
    """Tasks.org writes a whole day as the end of a timed series, before which
    Radicale refuses a start with a time."""
    todos = TodoList(
        _task(
            "t",
            f"DTSTART{zone}:20271111T203000",
            f"DUE{zone}:20271111T203000",
            "RRULE:FREQ=DAILY;UNTIL=20271112",
        )
    )

    update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)

    held = todos.held()["t"]
    assert held["DTSTART"].dt.day == 12
    assert held["RRULE"]["UNTIL"][0] >= held["DTSTART"].dt


@pytest.mark.usefixtures("berlin")
def test_a_new_due_date_leaves_a_reminder_at_another_time() -> None:
    todos = _apple("20261224T080000Z")

    due = datetime(2026, 12, 27, 14, tzinfo=ZoneInfo("Europe/Berlin"))
    update_todo(todos, "t", {"due": due}, as_shown=False)

    trigger = todos.held()["t"].walk("VALARM")[0]["TRIGGER"]
    assert trigger.dt == datetime(2026, 12, 24, 8, tzinfo=UTC)


@pytest.mark.usefixtures("berlin")
def test_a_due_date_cleared_leaves_its_reminder_where_it_was() -> None:
    todos = _apple()

    update_todo(todos, "t", {"due": None}, as_shown=False)

    trigger = todos.held()["t"].walk("VALARM")[0]["TRIGGER"]
    assert trigger.dt == datetime(2026, 12, 26, 13, tzinfo=UTC)


def _just_past_midnight(*lines: str) -> Any:
    """Return a series of Nextcloud Tasks, on a Tuesday in Berlin, Monday in UTC."""
    text = _task("t", "DTSTART:20261130T233000Z", *lines)
    return next(iter(ICalendar.from_ical(text).walk("VTODO")))


@pytest.mark.usefixtures("berlin")
def test_a_utc_start_is_on_a_rule_that_names_its_local_day() -> None:
    vtodo = _just_past_midnight("DUE:20261203T090000Z", "RRULE:FREQ=WEEKLY;BYDAY=TU")

    assert counts_from(vtodo) == "DTSTART"


@pytest.mark.usefixtures("berlin")
def test_a_utc_series_that_excludes_its_start_is_on_the_next_local_day() -> None:
    vtodo = _just_past_midnight("RRULE:FREQ=WEEKLY;BYDAY=TU", "EXDATE:20261130T233000Z")

    assert first_slot(vtodo) == datetime(2026, 12, 7, 23, 30, tzinfo=UTC)


@pytest.mark.usefixtures("berlin")
def test_deleted_dates_keep_their_local_day_when_a_utc_series_gets_a_new_time() -> None:
    vtodo = _just_past_midnight(
        "DUE:20261130T233000Z", "RRULE:FREQ=WEEKLY;BYDAY=TU", "EXDATE:20261207T233000Z"
    )
    berlin = ZoneInfo("Europe/Berlin")

    apply_fields(vtodo, {"due": datetime(2026, 12, 1, 8, 0, tzinfo=berlin)})

    (deleted,) = date_values(vtodo, "EXDATE")
    assert deleted == datetime(2026, 12, 8, 8, 0, tzinfo=berlin)


@pytest.mark.usefixtures("berlin")
def test_a_reminder_of_apple_keeps_its_time_on_every_new_due_date() -> None:
    todos = _apple()
    reminders = []

    for due in (
        date(2026, 12, 28),
        date(2026, 12, 30),
        datetime(2026, 12, 31, 18, tzinfo=ZoneInfo("Europe/Berlin")),
    ):
        update_todo(todos, "t", {"due": due}, as_shown=False)
        reminders.append(todos.held()["t"].walk("VALARM")[0]["TRIGGER"].dt)

    assert reminders == [
        datetime(2026, 12, day, 13, tzinfo=UTC) for day in (28, 30, 31)
    ]


@pytest.mark.usefixtures("berlin")
def test_a_new_whole_day_due_date_leaves_a_reminder_on_another_day() -> None:
    todos = TodoList(
        _task(
            "t",
            "DUE;VALUE=DATE:20261226",
            _reminder("TRIGGER;VALUE=DATE-TIME:20261224T080000Z"),
        )
    )

    update_todo(todos, "t", {"due": date(2026, 12, 27)}, as_shown=False)

    trigger = todos.held()["t"].walk("VALARM")[0]["TRIGGER"]
    assert trigger.dt == datetime(2026, 12, 24, 8, tzinfo=UTC)


@pytest.mark.usefixtures("berlin")
def test_a_series_in_utc_past_a_deleted_date_shows_its_local_due_time() -> None:
    # Berlin leaves summer time on 2026-10-25.
    todos = TodoList(
        _task(
            "t",
            "DTSTART:20261021T103000Z",
            "DUE:20261025T113000Z",
            "RRULE:FREQ=MONTHLY",
            "EXDATE:20261021T103000Z",
        )
    )

    assert _shown_due(todos) == datetime(2026, 11, 25, 11, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("ha_zone", "start", "due"),
    [
        ("America/New_York", "20261112T010000Z", "20261114T010000Z"),
        ("Europe/Berlin", "20261110T230000Z", "20261113T170000Z"),
    ],
    indirect=["ha_zone"],
)
@pytest.mark.usefixtures("ha_zone")
def test_a_start_in_utc_keeps_its_local_day_when_the_due_loses_its_time(
    start: str, due: str
) -> None:
    todos = TodoList(_task("t", f"DTSTART:{start}", f"DUE:{due}"))

    update_todo(todos, "t", {"due": date(2026, 11, 13)}, as_shown=False)

    vtodo = todos.held()["t"]
    assert (vtodo["DTSTART"].dt, vtodo["DUE"].dt) == (
        date(2026, 11, 11),
        date(2026, 11, 13),
    )


@pytest.mark.usefixtures("berlin")
def test_a_start_in_utc_keeps_its_days_to_a_due_date_set_before_it() -> None:
    todos = TodoList(_task("t", "DTSTART:20261110T100000Z", "DUE:20261112T233000Z"))

    update_todo(todos, "t", {"due": date(2026, 11, 9)}, as_shown=False)

    assert todos.held()["t"]["DTSTART"].dt == date(2026, 11, 6)


def _with_statuses(status: str, *days: int) -> TodoList:
    changed = (
        line
        for day in days
        for line in (
            "END:VTODO",
            "BEGIN:VTODO",
            "UID:t",
            "DTSTAMP:20260101T000000Z",
            f"RECURRENCE-ID;VALUE=DATE:202611{day}",
            f"DTSTART;VALUE=DATE:202611{day}",
            "SUMMARY:Old",
            f"STATUS:{status}",
        )
    )
    return TodoList(
        _task(
            "t", "DTSTART;VALUE=DATE:20261110", "RRULE:FREQ=WEEKLY;BYDAY=TU", *changed
        )
    )


def test_a_series_moved_back_to_a_date_done_in_thunderbird_shows_it_open() -> None:
    todos = _with_statuses("COMPLETED", 10, 24)

    update_todo(
        todos, "t", {"due": date(2026, 11, 10), "summary": "New"}, as_shown=False
    )

    (item,) = todos.search(todo=True)
    shown = to_todo(shown_occurrence(item, master_of(item, "vtodo")))
    assert (shown.due, shown.summary) == (date(2026, 11, 10), "New")
    assert _ticked_to_the_end(todos, 3) == ["10.11.", "17.11.", "01.12."]


@pytest.mark.usefixtures("berlin")
def test_a_date_done_in_thunderbird_opens_with_the_time_it_is_given() -> None:
    todos = _with_statuses("COMPLETED", 10)
    due = datetime(2026, 11, 10, 9, tzinfo=ZoneInfo("Europe/Berlin"))

    update_todo(todos, "t", {"due": due}, as_shown=False)

    assert _shown_due(todos) == due


def test_a_changed_date_moved_onto_a_done_one_leaves_that_one_done() -> None:
    dates = {
        day: (f"DTSTART;VALUE=DATE:202611{day}", f"DUE;VALUE=DATE:202611{day}")
        for day in (10, 17)
    }
    changed = (
        line
        for day, status in ((10, "NEEDS-ACTION"), (17, "COMPLETED"))
        for line in (
            "END:VTODO",
            "BEGIN:VTODO",
            "UID:t",
            "DTSTAMP:20260101T000000Z",
            f"RECURRENCE-ID;VALUE=DATE:202611{day}",
            *dates[day],
            f"STATUS:{status}",
        )
    )
    todos = TodoList(_task("t", *dates[10], "RRULE:FREQ=WEEKLY;BYDAY=TU", *changed))

    update_todo(todos, "t", {"due": date(2026, 11, 17)}, as_shown=False)
    update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)

    assert _shown_due(todos) == date(2026, 11, 24)


def test_a_series_moved_to_a_date_begun_in_thunderbird_keeps_it_begun() -> None:
    todos = _with_statuses("IN-PROCESS", 24)

    update_todo(todos, "t", {"start": date(2026, 11, 24)}, as_shown=False)

    (item,) = todos.search(todo=True)
    assert "IN-PROCESS" in item.data


@pytest.mark.usefixtures("berlin")
def test_a_series_that_ends_with_a_day_keeps_its_last_day_at_a_later_time() -> None:
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T080000",
            "RRULE:FREQ=DAILY;UNTIL=20261112T225959Z",
        )
    )

    due = datetime(2026, 11, 10, 16, tzinfo=ZoneInfo("Europe/Berlin"))
    update_todo(todos, "t", {"due": due}, as_shown=False)
    update_todo(todos, "t", {"due": date(2026, 11, 10)}, as_shown=False)

    assert _ticked_to_the_end(todos) == ["10.11.", "11.11.", "12.11."]


@pytest.mark.usefixtures("berlin")
def test_a_series_that_ends_with_a_day_ends_with_another_when_it_moves() -> None:
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T080000",
            "RRULE:FREQ=DAILY;UNTIL=20261112T225959Z",
        )
    )

    due = datetime(2026, 11, 12, 7, tzinfo=ZoneInfo("Europe/Berlin"))
    update_todo(todos, "t", {"due": due}, as_shown=False)

    assert _ticked_to_the_end(todos) == ["12.11.", "13.11.", "14.11."]
