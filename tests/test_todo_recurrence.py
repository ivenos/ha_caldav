from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

from conftest import written_through
from homeassistant.util import dt as dt_util
from icalendar import Calendar as ICalendar
import pytest
from test_subtasks import TodoList, _task, _under

from custom_components.ha_caldav.api import _occurrences, update_todo
from custom_components.ha_caldav.coordinator import master_of, shown_occurrence, to_todo
from custom_components.ha_caldav.errors import Refused
from custom_components.ha_caldav.extras import date_values, rule_from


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


def test_a_due_date_cannot_be_moved_in_front_of_the_start() -> None:
    """RFC 5545 puts DUE after DTSTART, and Home Assistant shows no start for a
    to-do."""

    from custom_components.ha_caldav.errors import Refused

    calendar = FakeTodoCalendar(
        _vtodo("DTSTART:20260710T090000Z\r\nDUE:20260711T090000Z")
    )

    with pytest.raises(Refused, match="due_before_start"):
        update_todo(
            calendar,
            "t1",
            {
                "summary": "Water plants",
                "due": datetime(2026, 7, 5, 9, 0, tzinfo=UTC),
            },
        )

    assert not calendar.todo.saved


DOUBLED = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\n"
    "BEGIN:VTODO\r\nUID:t1\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Water plants\r\n"
    "{}"
    "END:VTODO\r\nEND:VCALENDAR\r\n"
)


def test_a_todo_written_with_two_rules_can_still_be_completed() -> None:
    """RFC 2445 let some properties repeat, and icalendar hands a repeated one back
    as a list."""
    calendar = FakeTodoCalendar(
        DOUBLED.format(
            "DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY\r\nRRULE:FREQ=DAILY\r\n"
        )
    )

    update_todo(calendar, "t1", {"summary": "Water plants", "status": "COMPLETED"})

    vtodo = calendar.todo.stored()
    assert str(vtodo["STATUS"]) == "NEEDS-ACTION"
    assert vtodo["DUE"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    assert not isinstance(vtodo["RRULE"], list)


def test_a_todo_written_with_two_starts_can_still_be_dated() -> None:
    calendar = FakeTodoCalendar(
        DOUBLED.format(
            "DTSTART:20260706T090000Z\r\nDTSTART:20260707T090000Z\r\n"
            "DUE:20260710T090000Z\r\n"
        )
    )

    update_todo(
        calendar,
        "t1",
        {"summary": "Water plants", "due": datetime(2026, 7, 11, 9, 0, tzinfo=UTC)},
    )

    vtodo = calendar.todo.stored()
    assert vtodo["DTSTART"].dt == datetime(2026, 7, 6, 9, 0, tzinfo=UTC)
    assert vtodo["DUE"].dt == datetime(2026, 7, 11, 9, 0, tzinfo=UTC)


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


def test_completing_a_recurring_todo_takes_an_added_date_first() -> None:
    calendar = FakeTodoCalendar(
        _vtodo("DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY\r\nRDATE:20260708T090000Z")
    )

    update_todo(calendar, "t1", COMPLETE)

    assert calendar.todo.stored()["DUE"].dt == datetime(2026, 7, 8, 9, 0, tzinfo=UTC)


def _completed(calendar: FakeTodoCalendar, times: int) -> list:
    """Tick the item off as often as asked and return each due it moved to."""
    dues = []
    for _ in range(times):
        update_todo(calendar, "t1", {"status": "COMPLETED"}, as_shown=False)
        stored = calendar.todo.stored()
        dues.append(stored["DUE"].dt if str(stored["STATUS"]) != "COMPLETED" else None)
        calendar.todo = FakeTodo(calendar.todo.data)
    return dues


def test_an_added_date_does_not_move_the_weekday_of_the_rule() -> None:
    calendar = FakeTodoCalendar(
        _vtodo("DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY\r\nRDATE:20260708T090000Z")
    )

    assert _completed(calendar, 3) == [
        datetime(2026, 7, 8, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 13, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 20, 9, 0, tzinfo=UTC),
    ]


def test_an_added_date_does_not_stay_behind_once_it_is_done() -> None:
    calendar = FakeTodoCalendar(
        _vtodo("DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY\r\nRDATE:20260708T090000Z")
    )

    _completed(calendar, 2)

    assert "RDATE" not in calendar.todo.stored()


def test_a_counted_series_with_an_added_date_ends_after_the_same_occurrences() -> None:
    calendar = FakeTodoCalendar(
        _vtodo(
            "DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY;COUNT=3\r\n"
            "RDATE:20260708T090000Z"
        )
    )

    assert _completed(calendar, 4) == [
        datetime(2026, 7, 8, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 13, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 20, 9, 0, tzinfo=UTC),
        None,
    ]


def test_an_added_time_of_day_does_not_move_the_time_of_the_rule() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeTodoCalendar(
        _vtodo(
            "DTSTART;TZID=Europe/Berlin:20260706T090000\r\n"
            "DUE;TZID=Europe/Berlin:20260706T100000\r\nRRULE:FREQ=MONTHLY\r\n"
            "RDATE;TZID=Europe/Berlin:20260710T140000"
        )
    )

    assert _completed(calendar, 2) == [
        datetime(2026, 7, 10, 15, 0, tzinfo=berlin),
        datetime(2026, 8, 6, 10, 0, tzinfo=berlin),
    ]


def test_an_added_date_in_utc_keeps_the_wall_clock_of_a_zoned_start_across_dst() -> (
    None
):
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeTodoCalendar(
        _vtodo(
            "DTSTART;TZID=Europe/Berlin:20261020T090000\r\n"
            "RRULE:FREQ=WEEKLY;COUNT=3\r\nRDATE:20261026T080000Z"
        )
    )

    update_todo(calendar, "t1", {"status": "COMPLETED"}, as_shown=False)

    assert calendar.todo.stored()["DTSTART"].dt == datetime(
        2026, 10, 26, 9, 0, tzinfo=berlin
    )


def test_an_added_date_in_a_week_of_an_interval_keeps_the_rule_on_its_weeks() -> None:
    calendar = FakeTodoCalendar(
        _vtodo(
            "DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY;INTERVAL=2\r\n"
            "RDATE:20260708T090000Z"
        )
    )

    assert _completed(calendar, 2) == [
        datetime(2026, 7, 8, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 20, 9, 0, tzinfo=UTC),
    ]


def test_an_added_date_in_a_week_an_interval_skips_leaves_the_rule_where_it_was() -> (
    None
):
    calendar = FakeTodoCalendar(
        _vtodo(
            "DUE:20260706T090000Z\r\nRRULE:FREQ=WEEKLY;INTERVAL=2\r\n"
            "RDATE:20260715T090000Z"
        )
    )

    assert _completed(calendar, 3) == [
        datetime(2026, 7, 20, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 20, 9, 0, tzinfo=UTC),
        datetime(2026, 8, 3, 9, 0, tzinfo=UTC),
    ]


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


def test_an_exrule_is_skipped_when_rolling() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeTodoCalendar(
        _vtodo(
            "DTSTART;TZID=Europe/Berlin:20261110T090000\r\n"
            "DUE;TZID=Europe/Berlin:20261110T100000\r\n"
            "RRULE:FREQ=WEEKLY\r\n"
            "EXRULE:FREQ=MONTHLY;BYMONTHDAY=17"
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
    "rdate_before_start": (
        "DTSTART;TZID=Europe/Berlin:20261110T090000",
        "DUE;TZID=Europe/Berlin:20261110T100000",
        "RDATE;TZID=Europe/Berlin:20261103T090000",
    ),
    "rdate_on_an_excluded_day": (
        "DTSTART;TZID=Europe/Berlin:20261110T090000",
        "DUE;TZID=Europe/Berlin:20261110T100000",
        "RDATE;TZID=Europe/Berlin:20261112T090000",
        "EXDATE;VALUE=DATE:20261112",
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


def test_a_utc_added_date_after_an_excluded_start_shows_at_its_own_time() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261110T090000",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
            "EXDATE;TZID=Europe/Berlin:20261110T090000",
            "RDATE:20261111T120000Z",
        )
    )
    shown = _shown_due(todos)

    update_todo(todos, "t", {"summary": "Water"}, as_shown=False)

    assert shown == _shown_due(todos) == datetime(2026, 11, 11, 13, 0, tzinfo=UTC)


_ADDED_BETWEEN = {
    "day": (
        ("DUE;VALUE=DATE:20261110", "RDATE;VALUE=DATE:20261111"),
        [date(2026, 11, day) for day in (10, 11, 12, 14)],
    ),
    "day_after_an_excluded_start": (
        (
            "DUE;VALUE=DATE:20261110",
            "EXDATE;VALUE=DATE:20261110",
            "RDATE;VALUE=DATE:20261111",
        ),
        [date(2026, 11, day) for day in (11, 12, 14)],
    ),
    "time": (
        (
            "DTSTART;TZID=Europe/Berlin:20261110T090000",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RDATE;TZID=Europe/Berlin:20261111T090000",
        ),
        [
            datetime(2026, 11, day, 10, 0, tzinfo=ZoneInfo("Europe/Berlin"))
            for day in (10, 11, 12, 14)
        ],
    ),
    "utc_time_after_an_excluded_start": (
        (
            "DTSTART;TZID=Europe/Berlin:20261110T090000",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "EXDATE:20261110T080000Z",
            "RDATE:20261111T120000Z",
        ),
        [
            datetime(2026, 11, 11, 13, 0, tzinfo=UTC),
            *(
                datetime(2026, 11, day, 10, 0, tzinfo=ZoneInfo("Europe/Berlin"))
                for day in (12, 14)
            ),
        ],
    ),
}


@pytest.mark.parametrize(("lines", "days"), _ADDED_BETWEEN.values(), ids=_ADDED_BETWEEN)
def test_a_date_added_between_the_days_of_an_interval_is_ticked_off_in_turn(
    lines: tuple[str, ...], days: list[Any]
) -> None:
    todos = TodoList(_task("t", "RRULE:FREQ=DAILY;INTERVAL=2", *lines))
    shown = [_shown_due(todos)]

    for _ in range(len(days) - 1):
        update_todo(
            todos, "t", {"summary": "t", "status": "COMPLETED", "due": shown[-1]}
        )
        shown.append(_shown_due(todos))

    assert shown == days


def _on_an_added_date(*lines: str) -> TodoList:
    return TodoList(_task("t", "RRULE:FREQ=DAILY;INTERVAL=2", *lines))


def test_renaming_a_series_shown_on_an_earlier_added_date_keeps_its_days() -> None:
    todos = _on_an_added_date("DUE;VALUE=DATE:20261112", "RDATE;VALUE=DATE:20261111")

    update_todo(todos, "t", {"summary": "Water", "due": date(2026, 11, 11)})
    shown = [_shown_due(todos)]
    for _ in range(2):
        update_todo(
            todos, "t", {"summary": "t", "status": "COMPLETED", "due": shown[-1]}
        )
        shown.append(_shown_due(todos))

    assert shown == [date(2026, 11, day) for day in (11, 12, 14)]


def test_a_new_due_time_on_an_earlier_added_date_keeps_the_days_of_the_series() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = _on_an_added_date(
        "DTSTART;TZID=Europe/Berlin:20261112T090000",
        "DUE;TZID=Europe/Berlin:20261112T100000",
        "RDATE;TZID=Europe/Berlin:20261111T090000",
    )

    update_todo(
        todos,
        "t",
        {"due": datetime(2026, 11, 11, 11, 0, tzinfo=berlin)},
        as_shown=False,
    )

    vtodo = todos.held()["t"]
    assert (vtodo["DTSTART"].dt, vtodo["DUE"].dt) == (
        datetime(2026, 11, 12, 9, 0, tzinfo=berlin),
        datetime(2026, 11, 12, 11, 0, tzinfo=berlin),
    )
    assert [value.dt for value in vtodo["RDATE"].dts] == [
        datetime(2026, 11, 11, 9, 0, tzinfo=berlin)
    ]
    assert _shown_due(todos) == datetime(2026, 11, 11, 11, 0, tzinfo=berlin)


def test_a_new_time_on_an_earlier_added_date_moves_it_and_keeps_the_weekday() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
            "RDATE;TZID=Europe/Berlin:20261108T100000",
        )
    )

    update_todo(
        todos, "t", {"due": datetime(2026, 11, 8, 11, tzinfo=berlin)}, as_shown=False
    )
    shown = []
    for _ in range(3):
        shown.append(_shown_due(todos))
        update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)

    assert shown == [datetime(2026, 11, day, 11, tzinfo=berlin) for day in (8, 10, 17)]


def _due_while_ticked(todos: TodoList) -> list[Any]:
    shown = []
    for _ in range(3):
        shown.append(_shown_due(todos))
        update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)
    return shown


@pytest.mark.usefixtures("berlin")
@pytest.mark.parametrize(
    ("lines", "due", "shown"),
    [
        (
            (
                "DUE;VALUE=DATE:20261110",
                "RDATE;VALUE=DATE:20261108",
                "EXDATE;VALUE=DATE:20261117",
            ),
            datetime(2026, 11, 8, 11, tzinfo=ZoneInfo("Europe/Berlin")),
            [
                datetime(2026, 11, day, 11, tzinfo=ZoneInfo("Europe/Berlin"))
                for day in (8, 10, 24)
            ],
        ),
        (
            (
                "DUE;TZID=Europe/Berlin:20261110T100000",
                "RDATE;TZID=Europe/Berlin:20261108T100000",
                "EXDATE;TZID=Europe/Berlin:20261117T100000",
            ),
            date(2026, 11, 8),
            [date(2026, 11, day) for day in (8, 10, 24)],
        ),
    ],
)
def test_an_added_date_made_all_day_or_timed_keeps_the_series_days(
    lines: tuple[str, ...], due: date, shown: list[date]
) -> None:
    todos = TodoList(_task("t", "RRULE:FREQ=WEEKLY", *lines))

    update_todo(todos, "t", {"due": due}, as_shown=False)

    assert _due_while_ticked(todos) == shown


@pytest.mark.usefixtures("berlin")
@pytest.mark.parametrize(
    "added", ["RDATE;VALUE=DATE:20261108", "RDATE;TZID=Europe/Berlin:20261108T090000"]
)
def test_a_due_time_before_the_start_on_an_added_date_names_that_start(
    added: str,
) -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261110T090000",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
            added,
        )
    )

    with pytest.raises(Refused, match="due_before_start") as refused:
        update_todo(
            todos,
            "t",
            {"due": datetime(2026, 11, 8, 8, 30, tzinfo=ZoneInfo("Europe/Berlin"))},
            as_shown=False,
        )

    assert refused.value.placeholders == {"start": "2026-11-08 09:00"}


@pytest.mark.usefixtures("berlin")
def test_a_new_time_on_an_added_whole_day_keeps_the_series_days() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
            "RDATE;VALUE=DATE:20261108",
        )
    )

    update_todo(
        todos, "t", {"due": datetime(2026, 11, 8, 11, tzinfo=berlin)}, as_shown=False
    )

    assert _due_while_ticked(todos) == [
        datetime(2026, 11, day, 11, tzinfo=berlin) for day in (8, 10, 17)
    ]


@pytest.mark.parametrize("ha_zone", ["US/Pacific"], indirect=True)
@pytest.mark.usefixtures("ha_zone")
def test_a_new_time_on_the_day_home_assistant_shows_keeps_the_series_days() -> None:
    pacific = ZoneInfo("US/Pacific")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T003000",
            "RRULE:FREQ=WEEKLY",
            "RDATE;TZID=Europe/Berlin:20261108T003000",
        )
    )

    update_todo(
        todos, "t", {"due": datetime(2026, 11, 7, 14, tzinfo=pacific)}, as_shown=False
    )

    assert _due_while_ticked(todos) == [
        datetime(2026, 11, day, 14, tzinfo=pacific) for day in (7, 9, 16)
    ]


@pytest.mark.parametrize("ha_zone", ["US/Pacific"], indirect=True)
@pytest.mark.usefixtures("ha_zone")
def test_another_day_home_assistant_shows_moves_the_series_there() -> None:
    pacific = ZoneInfo("US/Pacific")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T003000",
            "RRULE:FREQ=WEEKLY",
            "RDATE;TZID=Europe/Berlin:20261108T003000",
        )
    )

    update_todo(
        todos, "t", {"due": datetime(2026, 11, 8, 1, tzinfo=pacific)}, as_shown=False
    )

    assert _due_while_ticked(todos) == [
        datetime(2026, 11, day, 1, tzinfo=pacific) for day in (8, 15, 22)
    ]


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


def test_a_period_added_before_the_start_is_shown_and_ticked_off_first() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
            "RDATE;VALUE=PERIOD:20261108T090000Z/20261108T100000Z",
        )
    )

    assert _due_while_ticked(todos) == [
        datetime(2026, 11, 8, 9, tzinfo=UTC),
        datetime(2026, 11, 10, 10, tzinfo=berlin),
        datetime(2026, 11, 17, 10, tzinfo=berlin),
    ]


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
def test_a_start_added_to_a_series_with_a_floating_due() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(_task("t", "DUE:20261110T100000", "RRULE:FREQ=WEEKLY"))

    update_todo(
        todos, "t", {"start": datetime(2026, 11, 10, 9, tzinfo=berlin)}, as_shown=False
    )

    assert todos.held()["t"]["DTSTART"].dt == datetime(2026, 11, 10, 9, tzinfo=berlin)


@pytest.mark.usefixtures("berlin")
def test_a_new_due_on_an_added_whole_day_beside_a_start_is_shown() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261110T090000",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
            "RDATE;VALUE=DATE:20261108",
        )
    )

    update_todo(
        todos, "t", {"summary": "t", "due": datetime(2026, 11, 8, 11, tzinfo=berlin)}
    )

    assert _due_while_ticked(todos) == [
        datetime(2026, 11, day, 11, tzinfo=berlin) for day in (8, 10, 17)
    ]


@pytest.mark.parametrize("ha_zone", ["US/Pacific"], indirect=True)
@pytest.mark.usefixtures("ha_zone")
def test_a_new_time_on_an_added_whole_day_keeps_the_days_home_assistant_shows() -> None:
    pacific = ZoneInfo("US/Pacific")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
            "RDATE;VALUE=DATE:20261108",
        )
    )
    assert _shown_due(todos) == datetime(2026, 11, 7, 15, tzinfo=pacific)

    update_todo(
        todos, "t", {"summary": "t", "due": datetime(2026, 11, 7, 16, tzinfo=pacific)}
    )

    assert [
        due.astimezone(pacific).weekday() for due in _due_while_ticked(todos)[1:]
    ] == [1, 1]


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
def test_clearing_the_start_keeps_the_due_of_an_added_date() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261110T090000",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
            "RDATE;TZID=Europe/Berlin:20261112T090000",
            "EXDATE;TZID=Europe/Berlin:20261117T090000",
        )
    )

    update_todo(todos, "t", {"start": None}, as_shown=False)

    assert _due_while_ticked(todos) == [
        datetime(2026, 11, 10, 10, tzinfo=berlin),
        datetime(2026, 11, 12, 10, tzinfo=berlin),
        datetime(2026, 11, 24, 10, tzinfo=berlin),
    ]


@pytest.mark.usefixtures("berlin")
def test_a_start_added_keeps_the_due_of_an_added_date() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
            "RDATE;TZID=Europe/Berlin:20261112T100000",
        )
    )

    update_todo(
        todos, "t", {"start": datetime(2026, 11, 10, 9, tzinfo=berlin)}, as_shown=False
    )

    assert _due_while_ticked(todos) == [
        datetime(2026, 11, 10, 10, tzinfo=berlin),
        datetime(2026, 11, 12, 10, tzinfo=berlin),
        datetime(2026, 11, 17, 10, tzinfo=berlin),
    ]


@pytest.mark.usefixtures("berlin")
def test_clearing_the_start_of_an_all_day_series_keeps_the_due_of_an_added_date() -> (
    None
):
    todos = TodoList(
        _task(
            "t",
            "DTSTART;VALUE=DATE:20261110",
            "DUE;VALUE=DATE:20261111",
            "RRULE:FREQ=WEEKLY",
            "RDATE;VALUE=DATE:20261113",
        )
    )

    update_todo(todos, "t", {"start": None}, as_shown=False)

    assert _due_while_ticked(todos) == [
        date(2026, 11, 11),
        date(2026, 11, 14),
        date(2026, 11, 18),
    ]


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


NEW_YORK_ADDED = (
    "DUE;TZID=America/New_York:20261027T050000",
    "RRULE:FREQ=WEEKLY",
    "RDATE;TZID=America/New_York:20261023T050000",
)

NEW_YORK_EXCLUDED = (
    "DUE;TZID=America/New_York:20261020T050000",
    "RRULE:FREQ=WEEKLY",
    "EXDATE;TZID=America/New_York:20261020T050000",
)


@pytest.mark.usefixtures("berlin")
@pytest.mark.parametrize(
    ("lines", "day"), [(NEW_YORK_ADDED, 23), (NEW_YORK_EXCLUDED, 27)]
)
def test_a_new_york_series_is_shown_at_its_time_in_summer_time(
    lines: tuple[str, ...], day: int
) -> None:
    todos = TodoList(_task("t", *lines))

    assert _shown_due(todos) == datetime(
        2026, 10, day, 5, tzinfo=ZoneInfo("America/New_York")
    )


@pytest.mark.usefixtures("berlin")
@pytest.mark.parametrize("lines", [NEW_YORK_ADDED, NEW_YORK_EXCLUDED])
def test_a_new_title_keeps_the_time_of_a_new_york_series(
    lines: tuple[str, ...],
) -> None:
    todos = TodoList(_task("t", *lines))

    update_todo(todos, "t", {"summary": "new", "due": _shown_due(todos)})

    held = todos.held()["t"]
    assert held["DUE"].dt.hour == 5
    assert all(value.hour == 5 for value in date_values(held, "RDATE"))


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


def test_clearing_the_due_of_a_series_on_an_added_date_keeps_its_days() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261110T090000",
            "DUE;TZID=Europe/Berlin:20261110T100000",
            "RRULE:FREQ=WEEKLY",
            "RDATE;TZID=Europe/Berlin:20261108T090000",
        )
    )

    update_todo(todos, "t", {"due": None}, as_shown=False)
    starts = []
    for _ in range(3):
        item = todos.search(todo=True)[0]
        starts.append(shown_occurrence(item, master_of(item, "vtodo")).dtstart.value)
        update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)

    assert starts == [datetime(2026, 11, day, 9, tzinfo=berlin) for day in (8, 10, 17)]


def test_ticking_off_an_earlier_added_date_changed_elsewhere_drops_both() -> None:
    todos = _on_an_added_date("DUE;VALUE=DATE:20261112", "RDATE;VALUE=DATE:20261111")
    url, (body, etag) = next(iter(todos.client.stored.items()))
    todos.client.stored[url] = (
        body.replace(
            "END:VCALENDAR\r\n",
            "BEGIN:VTODO\r\nUID:t\r\nDTSTAMP:20260101T000000Z\r\n"
            "RECURRENCE-ID;VALUE=DATE:20261111\r\nDUE;VALUE=DATE:20261111\r\n"
            "SUMMARY:Moved\r\nEND:VTODO\r\nEND:VCALENDAR\r\n",
        ),
        etag,
    )
    item = todos.search(todo=True)[0]
    shown = to_todo(shown_occurrence(item, master_of(item, "vtodo"))).summary

    update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)

    document = str(todos.search(todo=True)[0].data)
    assert shown == "Moved"
    assert ("RDATE" in document, "RECURRENCE-ID" in document) == (False, False)
    assert _shown_due(todos) == date(2026, 11, 12)


def test_a_tick_off_drops_an_added_date_the_series_excluded() -> None:
    todos = TodoList(
        _task(
            "t",
            "DUE;VALUE=DATE:20261110",
            "RRULE:FREQ=DAILY",
            "EXRULE:FREQ=WEEKLY;BYDAY=WE",
            "RDATE;VALUE=DATE:20261111",
        )
    )

    update_todo(todos, "t", {"status": "COMPLETED"}, as_shown=False)

    assert "RDATE" not in todos.held()["t"]
    assert _shown_due(todos) == date(2026, 11, 12)


def _ticked_in_turn(todos: TodoList, count: int) -> list[Any]:
    shown = [_shown_due(todos)]
    for _ in range(count - 1):
        update_todo(
            todos, "t", {"summary": "t", "status": "COMPLETED", "due": shown[-1]}
        )
        shown.append(_shown_due(todos))
    return shown


@pytest.mark.parametrize(
    "ha_zone", ["America/New_York", "Europe/Berlin"], indirect=True
)
def test_an_all_day_added_date_before_a_zoned_start_is_ticked_off_in_any_zone(
    ha_zone,
) -> None:
    berlin = ZoneInfo("Europe/Berlin")
    todos = _on_an_added_date(
        "DUE;TZID=Europe/Berlin:20261112T090000", "RDATE;VALUE=DATE:20261111"
    )

    assert _ticked_in_turn(todos, 3) == [
        datetime(2026, 11, 11, 0, 0, tzinfo=berlin),
        datetime(2026, 11, 12, 9, 0, tzinfo=berlin),
        datetime(2026, 11, 14, 9, 0, tzinfo=berlin),
    ]


@pytest.mark.parametrize(
    "ha_zone", ["Europe/Berlin", "America/New_York"], indirect=True
)
def test_an_all_day_added_date_still_ahead_outlasts_a_roll_in_any_zone(
    ha_zone,
) -> None:
    new_york = ZoneInfo("America/New_York")
    todos = _on_an_added_date(
        "DUE;TZID=America/New_York:20261110T220000", "RDATE;VALUE=DATE:20261113"
    )

    assert _ticked_in_turn(todos, 4) == [
        datetime(2026, 11, 10, 22, 0, tzinfo=new_york),
        datetime(2026, 11, 12, 22, 0, tzinfo=new_york),
        datetime(2026, 11, 13, 0, 0, tzinfo=new_york),
        datetime(2026, 11, 14, 22, 0, tzinfo=new_york),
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


def test_an_exrule_with_a_count_excludes_only_its_own_days() -> None:
    todos = TodoList(
        _task(
            "t",
            "DUE;VALUE=DATE:20261111",
            "RRULE:FREQ=DAILY",
            "EXRULE:FREQ=DAILY;COUNT=2",
        )
    )
    shown = _shown_due(todos)

    update_todo(todos, "t", {"summary": "t", "status": "COMPLETED", "due": shown})

    assert (shown, _shown_due(todos)) == (date(2026, 11, 13), date(2026, 11, 14))


_DAY = "DUE;VALUE=DATE:20261110"
_TIMED = (
    "DTSTART;TZID=Europe/Berlin:20261110T090000",
    "DUE;TZID=Europe/Berlin:20261110T100000",
)
_EXRULE_MOVED = {
    "daily_2": (
        _DAY,
        "RRULE:FREQ=WEEKLY;BYDAY=TU,TH,SA",
        "EXRULE:FREQ=DAILY;INTERVAL=2",
    ),
    "daily_3": (_DAY, "RRULE:FREQ=DAILY", "EXRULE:FREQ=DAILY;INTERVAL=3"),
    "daily_4": (*_TIMED, "RRULE:FREQ=DAILY", "EXRULE:FREQ=DAILY;INTERVAL=4"),
    "weekly_2": (_DAY, "RRULE:FREQ=DAILY;INTERVAL=3", "EXRULE:FREQ=WEEKLY;INTERVAL=2"),
    "weekly_3": (*_TIMED, "RRULE:FREQ=WEEKLY", "EXRULE:FREQ=WEEKLY;INTERVAL=3"),
    "weekly_4": (_DAY, "RRULE:FREQ=WEEKLY", "EXRULE:FREQ=WEEKLY;INTERVAL=4"),
    "monthly_2": (
        _DAY,
        "RRULE:FREQ=MONTHLY;BYMONTHDAY=3,10,17,24",
        "EXRULE:FREQ=MONTHLY;INTERVAL=2;BYMONTHDAY=10,17",
    ),
    "monthly_3": (_DAY, "RRULE:FREQ=MONTHLY", "EXRULE:FREQ=MONTHLY;INTERVAL=3"),
    "monthly_4": (*_TIMED, "RRULE:FREQ=MONTHLY", "EXRULE:FREQ=MONTHLY;INTERVAL=4"),
    "yearly_2_past_new_year": (
        "DUE;VALUE=DATE:20261231",
        "RRULE:FREQ=DAILY",
        "EXRULE:FREQ=YEARLY;INTERVAL=2",
    ),
    "daily_4_under_a_short_count": (
        _DAY,
        "RRULE:FREQ=MONTHLY;INTERVAL=3;COUNT=7",
        "EXRULE:FREQ=DAILY;INTERVAL=4",
    ),
}


@pytest.mark.parametrize("lines", _EXRULE_MOVED.values(), ids=_EXRULE_MOVED)
def test_ticking_off_a_series_whose_exrule_would_take_other_days_writes_nothing(
    lines: tuple[str, ...],
) -> None:
    todos = TodoList(_task("t", *lines))
    due = _shown_due(todos)

    with pytest.raises(Refused, match="exclusion_rule_not_kept"):
        update_todo(todos, "t", {"summary": "t", "status": "COMPLETED", "due": due})

    assert todos.client.puts == []
    assert _shown_due(todos) == due


def test_renaming_a_series_whose_exrule_would_take_other_days_writes_nothing() -> None:
    todos = TodoList(_task("t", *_EXRULE_MOVED["daily_3"]))

    with pytest.raises(Refused, match="exclusion_rule_not_kept"):
        update_todo(todos, "t", {"summary": "Water plants"}, as_shown=False)

    assert todos.client.puts == []


def test_renaming_a_series_with_a_whole_day_exclusion_end_keeps_its_next_day() -> None:
    todos = TodoList(
        _task(
            "t",
            *_TIMED,
            "RRULE:FREQ=DAILY",
            "EXRULE:FREQ=DAILY;UNTIL=20261111",
        )
    )
    shown = _shown_due(todos)

    update_todo(todos, "t", {"summary": "Water plants"}, as_shown=False)

    assert shown == datetime(2026, 11, 12, 10, tzinfo=ZoneInfo("Europe/Berlin"))
    assert _shown_due(todos) == shown


def test_completing_a_parent_refuses_when_a_subtask_exrule_would_move() -> None:
    todos = TodoList(
        _task("p"), _under("s", "p", *_EXRULE_MOVED["daily_3"]), _under("o", "p")
    )

    with pytest.raises(Refused, match="exclusion_rule_not_kept"):
        update_todo(todos, "p", {"summary": "p", "status": "COMPLETED"})

    assert todos.client.puts == []


_EXRULE_EMPTIED = {
    "daily": (_DAY, "RRULE:FREQ=DAILY", "EXRULE:FREQ=DAILY"),
    "hourly": (_TIMED[0], "RRULE:FREQ=HOURLY", "EXRULE:FREQ=HOURLY"),
    "minutely": (_TIMED[0], "RRULE:FREQ=MINUTELY", "EXRULE:FREQ=MINUTELY"),
    "secondly": (_TIMED[0], "RRULE:FREQ=SECONDLY", "EXRULE:FREQ=SECONDLY"),
}


@pytest.mark.timeout(10)
@pytest.mark.parametrize("lines", _EXRULE_EMPTIED.values(), ids=_EXRULE_EMPTIED)
def test_renaming_a_series_whose_exrule_excludes_every_occurrence_finishes(
    lines: tuple[str, ...],
) -> None:
    todos = TodoList(_task("t", *lines))

    update_todo(todos, "t", {"summary": "Water plants"}, as_shown=False)

    assert len(todos.client.puts) == 1


@pytest.mark.timeout(10)
@pytest.mark.parametrize("lines", _EXRULE_EMPTIED.values(), ids=_EXRULE_EMPTIED)
def test_ticking_off_a_series_whose_exrule_excludes_every_occurrence_ends_it(
    lines: tuple[str, ...],
) -> None:
    todos = TodoList(_task("t", *lines))

    update_todo(todos, "t", {"summary": "t", "status": "COMPLETED"}, as_shown=False)

    assert "STATUS:COMPLETED" in str(todos.search(todo=True)[0].data)


@pytest.mark.timeout(10)
@pytest.mark.parametrize("lines", _EXRULE_EMPTIED.values(), ids=_EXRULE_EMPTIED)
def test_a_series_whose_exrule_excludes_every_occurrence_shows_its_start(
    lines: tuple[str, ...],
) -> None:
    item = TodoList(_task("t", *lines)).search(todo=True)[0]
    master = master_of(item, "vtodo")

    assert shown_occurrence(item, master) is master


def test_ticking_off_a_minutely_series_past_a_start_its_exrule_excludes() -> None:
    todos = TodoList(
        _task("t", _TIMED[0], "RRULE:FREQ=MINUTELY", "EXRULE:FREQ=DAILY;INTERVAL=2")
    )

    update_todo(todos, "t", {"summary": "t", "status": "COMPLETED"}, as_shown=False)

    assert len(todos.client.puts) == 1


def test_renaming_a_series_with_an_end_whose_exrule_keeps_its_days() -> None:
    todos = TodoList(
        _task(
            "t",
            "DTSTART;TZID=Europe/Berlin:20261110T090000",
            "RRULE:FREQ=DAILY;UNTIL=20261226T090000Z",
            "EXRULE:FREQ=HOURLY;INTERVAL=4;COUNT=4",
        )
    )

    update_todo(todos, "t", {"summary": "Water plants"}, as_shown=False)

    assert len(todos.client.puts) == 1


def test_the_next_slot_after_excluded_ones_shows_before_a_later_added_date() -> None:
    todos = TodoList(
        _task(
            "t",
            _DAY,
            "RRULE:FREQ=DAILY",
            "EXRULE:FREQ=DAILY;COUNT=60",
            "RDATE;VALUE=DATE:20280101",
        )
    )

    assert _shown_due(todos) == date(2027, 1, 9)


def test_renaming_a_series_with_an_exrule_period_past_the_last_date() -> None:
    todos = TodoList(
        _task("t", _DAY, "RRULE:FREQ=DAILY", "EXRULE:FREQ=YEARLY;INTERVAL=5000")
    )

    update_todo(todos, "t", {"summary": "Water plants"}, as_shown=False)

    assert len(todos.client.puts) == 1


def test_renaming_an_exrule_series_on_an_added_date_after_its_excluded_start() -> None:
    todos = _on_an_added_date(
        _DAY, "EXRULE:FREQ=YEARLY;INTERVAL=5000", "RDATE;VALUE=DATE:20261111"
    )

    update_todo(todos, "t", {"summary": "Water plants"}, as_shown=False)

    assert str(todos.held()["t"]["SUMMARY"]) == "Water plants"
    assert _shown_due(todos) == date(2026, 11, 11)


_EXRULE_KEPT = {
    "daily": (
        (_DAY, "RRULE:FREQ=DAILY", "EXRULE:FREQ=DAILY;INTERVAL=2"),
        [date(2026, 11, day) for day in (11, 13, 15, 17, 19)],
    ),
    "weekly": (
        (*_TIMED, "RRULE:FREQ=WEEKLY", "EXRULE:FREQ=WEEKLY;INTERVAL=2"),
        [
            datetime(year, month, day, 10, 0, tzinfo=ZoneInfo("Europe/Berlin"))
            for year, month, day in (
                (2026, 11, 17),
                (2026, 12, 1),
                (2026, 12, 15),
                (2026, 12, 29),
                (2027, 1, 12),
            )
        ],
    ),
    "monthly": (
        (_DAY, "RRULE:FREQ=MONTHLY", "EXRULE:FREQ=MONTHLY;INTERVAL=2"),
        [date(2026, 12, 10), *(date(2027, month, 10) for month in (2, 4, 6, 8))],
    ),
    "period_past_the_last_date": (
        (_DAY, "RRULE:FREQ=DAILY", "EXRULE:FREQ=YEARLY;INTERVAL=5000"),
        [date(2026, 11, day) for day in (11, 12, 13, 14, 15)],
    ),
}


@pytest.mark.parametrize(("lines", "days"), _EXRULE_KEPT.values(), ids=_EXRULE_KEPT)
def test_ticking_off_a_series_whose_exrule_keeps_its_days_goes_on_as_before(
    lines: tuple[str, ...], days: list[Any]
) -> None:
    todos = TodoList(_task("t", *lines))
    shown = [_shown_due(todos)]

    for _ in range(len(days) - 1):
        update_todo(
            todos, "t", {"summary": "t", "status": "COMPLETED", "due": shown[-1]}
        )
        shown.append(_shown_due(todos))

    assert shown == days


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
