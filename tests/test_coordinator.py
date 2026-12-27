from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
import warnings
from zoneinfo import ZoneInfo

import caldav
from caldav.davclient import requests
from conftest import stored
from homeassistant.components.todo import TodoItemStatus
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from icalendar import Calendar as ICalCalendar, vRecur
import pytest
from pytest_homeassistant.common import MockConfigEntry
import vobject

from custom_components.ha_caldav.capability import Capability
from custom_components.ha_caldav.const import DOMAIN
from custom_components.ha_caldav.coordinator import (
    UNFILTERED,
    HaCaldavCoordinator,
    _next_slot,
    calendar_unique_id,
    components_of,
    get_attr_value,
    get_end_date,
    is_all_day,
    is_over,
    master_of,
    occurrences,
    shown_occurrence,
    sort_key,
    to_event,
    to_local,
    to_todo,
    todo_unique_id,
    within,
)
from custom_components.ha_caldav.errors import Refused
from custom_components.ha_caldav.extras import check_expandable


def vevent(body: str):
    ics = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//test//EN\n"
        f"BEGIN:VEVENT\nUID:test-1\nDTSTAMP:20260101T000000Z\n{body}\nEND:VEVENT\n"
        "END:VCALENDAR\n"
    )
    return vobject.readOne(ics).vevent


def test_get_attr_value_reads_and_tolerates_missing() -> None:
    v = vevent("DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\nSUMMARY:Standup")
    assert get_attr_value(v, "summary") == "Standup"
    assert get_attr_value(v, "location") is None


def test_get_end_date_from_dtend() -> None:
    v = vevent("DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\nSUMMARY:x")
    assert get_end_date(v) == datetime(2026, 7, 6, 10, 0, tzinfo=UTC)


def test_get_end_date_from_duration() -> None:
    v = vevent("DTSTART:20260706T090000Z\nDURATION:PT90M\nSUMMARY:x")
    assert get_end_date(v) == datetime(2026, 7, 6, 10, 30, tzinfo=UTC)


def test_a_timed_event_without_an_end_lasts_no_time() -> None:
    # RFC 5545 3.6.1: a DATE-TIME start with neither DTEND nor DURATION "ends
    # on the same calendar date and time of day".
    v = vevent("DTSTART:20260706T090000Z\nSUMMARY:x")
    assert get_end_date(v) == datetime(2026, 7, 6, 9, 0, tzinfo=UTC)


def test_an_all_day_event_without_an_end_lasts_the_day() -> None:
    v = vevent("DTSTART;VALUE=DATE:20260706\nSUMMARY:x")
    assert get_end_date(v) == date(2026, 7, 7)


def test_an_occurrence_in_the_spring_forward_gap_is_shown(berlin) -> None:
    """Both ends of an expanded occurrence carry the same zone object, and Python
    compares two such datetimes by wall clock."""
    v = vevent(
        "DTSTART;TZID=America/New_York:20260308T023000\n"
        "DTEND;TZID=America/New_York:20260308T031500\nSUMMARY:Backup"
    )
    start = v.dtstart.value.astimezone(UTC)
    assert to_event(v) is not None
    assert get_end_date(v).astimezone(UTC) - start == timedelta(minutes=45)


def test_an_event_whose_ends_disagree_about_a_zone_is_still_shown(berlin) -> None:
    """Comparing a floating start with a zoned end raises TypeError."""
    v = vevent(
        "DTSTART:20260710T100000\n"
        "DTEND;TZID=Europe/Berlin:20260710T113000\nSUMMARY:Gemischt"
    )
    event = to_event(v)

    assert event is not None
    assert event.end - event.start == timedelta(minutes=90)


def test_get_end_date_bumps_zero_length_all_day() -> None:
    v = vevent("DTSTART;VALUE=DATE:20260706\nDTEND;VALUE=DATE:20260706\nSUMMARY:x")
    assert get_end_date(v) == date(2026, 7, 7)


def test_is_all_day() -> None:
    timed = vevent("DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\nSUMMARY:x")
    allday = vevent("DTSTART;VALUE=DATE:20260706\nDTEND;VALUE=DATE:20260707\nSUMMARY:x")
    assert not is_all_day(timed)
    assert is_all_day(allday)


@pytest.fixture
def berlin():
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo("Europe/Berlin"))
    yield
    dt_util.set_default_time_zone(previous)


def test_to_local_leaves_dates_alone() -> None:
    assert to_local(date(2026, 7, 6)) == date(2026, 7, 6)


def test_to_local_moves_a_datetime_into_the_local_zone(berlin) -> None:
    converted = to_local(datetime(2026, 7, 6, 9, 0, tzinfo=UTC))

    assert converted.hour == 11
    assert converted.utcoffset() == timedelta(hours=2)


def test_to_event_hands_back_local_times(berlin) -> None:
    v = vevent("DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\nSUMMARY:x")

    event = to_event(v)

    assert (event.start.hour, event.end.hour) == (11, 12)


def test_to_todo_hands_back_a_local_due_time(berlin) -> None:
    item = to_todo(vtodo("SUMMARY:Buy milk\nDUE:20260710T090000Z"))

    assert item.due.hour == 11


def test_to_event_skips_an_event_core_would_refuse() -> None:
    v = vevent("DTSTART:20260706T100000Z\nDTEND:20260706T090000Z\nSUMMARY:Backwards")

    assert to_event(v) is None


def test_is_over_counts_an_event_that_just_ended(berlin) -> None:
    ended = dt_util.utcnow() - timedelta(seconds=1)
    v = vevent(
        f"DTSTART:{ended - timedelta(hours=1):%Y%m%dT%H%M%S}Z\n"
        f"DTEND:{ended:%Y%m%dT%H%M%S}Z\nSUMMARY:x"
    )

    assert is_over(v)


def test_is_over_timed_event() -> None:
    # utcnow: the default timezone varies with whichever test touched hass last.
    past = dt_util.utcnow() - timedelta(hours=2)
    future = dt_util.utcnow() + timedelta(hours=2)

    def window(start):
        end = start + timedelta(hours=1)
        return vevent(
            f"DTSTART:{start:%Y%m%dT%H%M%S}Z\nDTEND:{end:%Y%m%dT%H%M%S}Z\nSUMMARY:x"
        )

    over = window(past)
    upcoming = window(future)
    assert is_over(over)
    assert not is_over(upcoming)


@pytest.mark.parametrize(
    ("offset_days", "expected"),
    [(-5, True), (5, False)],
)
def test_is_over_all_day_event(offset_days: int, expected: bool) -> None:
    # Home Assistant core compares an all-day date against a datetime here and
    # would raise TypeError.
    day = dt_util.now().date() + timedelta(days=offset_days)
    v = vevent(
        f"DTSTART;VALUE=DATE:{day:%Y%m%d}\n"
        f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}\nSUMMARY:x"
    )
    assert is_over(v) is expected


def test_sort_key_orders_dates_and_datetimes_together() -> None:
    allday = vevent("DTSTART;VALUE=DATE:20260707\nDTEND;VALUE=DATE:20260708\nSUMMARY:x")
    earlier = vevent("DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\nSUMMARY:x")
    later = vevent("DTSTART:20260708T090000Z\nDTEND:20260708T100000Z\nSUMMARY:x")

    ordered = sorted([later, allday, earlier], key=sort_key)
    assert ordered == [earlier, allday, later]


def test_to_event_maps_the_core_fields() -> None:
    v = vevent(
        "DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\n"
        "SUMMARY:Standup\nLOCATION:Office\nDESCRIPTION:Daily sync"
    )

    event = to_event(v)

    assert event.summary == "Standup"
    assert event.location == "Office"
    assert event.description == "Daily sync"
    assert event.uid == "test-1"
    assert event.recurrence_id is None
    assert event.start == datetime(2026, 7, 6, 9, 0, tzinfo=UTC)


def test_to_event_without_summary() -> None:
    v = vevent("DTSTART:20260706T090000Z\nDTEND:20260706T100000Z")
    assert to_event(v).summary == ""


def test_to_event_all_day_keeps_dates() -> None:
    v = vevent("DTSTART;VALUE=DATE:20260706\nDTEND;VALUE=DATE:20260707\nSUMMARY:Plants")
    event = to_event(v)
    assert event.start == date(2026, 7, 6)
    assert event.end == date(2026, 7, 7)


def test_to_event_stringifies_recurrence_id() -> None:
    v = vevent(
        "DTSTART:20260713T090000Z\nDTEND:20260713T100000Z\n"
        "RECURRENCE-ID:20260713T090000Z\nSUMMARY:Standup"
    )
    # Home Assistant hands the string form back to update and delete.
    assert to_event(v).recurrence_id == "2026-07-13 09:00:00+00:00"


def vtodo(body: str):
    ics = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//test//EN\n"
        f"BEGIN:VTODO\nUID:todo-1\nDTSTAMP:20260101T000000Z\n{body}\nEND:VTODO\n"
        "END:VCALENDAR\n"
    )
    return vobject.readOne(ics).vtodo


def test_to_todo_maps_every_field() -> None:
    item = to_todo(
        vtodo("SUMMARY:Buy milk\nDESCRIPTION:Two liters\nDUE;VALUE=DATE:20260710")
    )
    assert item.uid == "todo-1"
    assert item.summary == "Buy milk"
    assert item.description == "Two liters"
    assert item.due == date(2026, 7, 10)
    assert item.status is TodoItemStatus.NEEDS_ACTION


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("NEEDS-ACTION", TodoItemStatus.NEEDS_ACTION),
        ("IN-PROCESS", TodoItemStatus.NEEDS_ACTION),
        ("COMPLETED", TodoItemStatus.COMPLETED),
        ("CANCELLED", TodoItemStatus.COMPLETED),
        ("completed", TodoItemStatus.COMPLETED),
    ],
)
def test_to_todo_folds_four_caldav_states_into_two(status, expected) -> None:
    assert to_todo(vtodo(f"SUMMARY:x\nSTATUS:{status}")).status is expected


def test_to_todo_defaults_unknown_status_to_needs_action() -> None:
    assert (
        to_todo(vtodo("SUMMARY:x\nSTATUS:BOGUS")).status is TodoItemStatus.NEEDS_ACTION
    )


def test_to_todo_without_due() -> None:
    assert to_todo(vtodo("SUMMARY:x")).due is None


def test_a_todo_without_a_summary_is_shown_untitled_as_nextcloud_tasks_does() -> None:
    assert to_todo(vtodo("STATUS:NEEDS-ACTION")).summary == ""


@pytest.mark.parametrize(
    "body",
    [
        "DTSTART:20260101T100000Z\nDTEND:99991231T235959Z",
        "DTSTART:20260101T100000Z\nDURATION:P999999999D",
    ],
)
def test_an_end_no_datetime_can_hold_is_skipped_not_raised(berlin, body: str) -> None:
    # Adding a zone offset to a date near the year 9999 overflows east of UTC,
    # and OverflowError is an ArithmeticError.
    v = vevent(f"{body}\nSUMMARY:Office open")
    with pytest.raises(OverflowError):
        dt_util.as_local(get_end_date(v))
    assert to_event(v) is None


def test_a_due_date_no_datetime_can_hold_is_skipped_not_raised(berlin) -> None:
    assert to_todo(vtodo("UID:t\nSUMMARY:Renew passport\nDUE:99991231T235959Z")) is None


def test_recurrence_id_round_trips_into_the_write_path() -> None:
    from custom_components.ha_caldav.recurrence import parse_recurrence_id

    timed = vevent(
        "DTSTART:20260713T090000Z\nDTEND:20260713T100000Z\n"
        "RECURRENCE-ID:20260713T090000Z\nSUMMARY:x"
    )
    allday = vevent(
        "DTSTART;VALUE=DATE:20260708\nDTEND;VALUE=DATE:20260709\n"
        "RECURRENCE-ID;VALUE=DATE:20260708\nSUMMARY:x"
    )
    assert parse_recurrence_id(to_event(timed).recurrence_id) == datetime(
        2026, 7, 13, 9, 0, tzinfo=UTC
    )
    assert parse_recurrence_id(to_event(allday).recurrence_id) == date(2026, 7, 8)


class _Item:
    def __init__(self, ics: str) -> None:
        self._ics = ics
        self.props: dict = {}

    @property
    def vobject_instance(self):
        return vobject.readOne(self._ics)


def _calendar_ics(*bodies: str) -> str:
    events = "".join(
        f"BEGIN:VEVENT\nUID:test-{n}\nDTSTAMP:20260101T000000Z\n{body}\nEND:VEVENT\n"
        for n, body in enumerate(bodies)
    )
    return f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//t//t//EN\n{events}END:VCALENDAR\n"


def test_components_of_reads_every_occurrence_of_an_expanded_object() -> None:
    # The poll asks caldav not to split, so one object carries them all.
    item = _Item(
        _calendar_ics(
            "DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\nSUMMARY:a",
            "DTSTART:20260713T090000Z\nDTEND:20260713T100000Z\nSUMMARY:b",
        )
    )
    assert [v.summary.value for v in components_of(item, "vevent")] == ["a", "b"]


def test_components_of_skips_an_object_that_cannot_be_parsed() -> None:
    assert components_of(_Item("<html>503 backend down</html>"), "vevent") == []


def test_the_series_of_a_todo_is_read_off_its_master() -> None:
    item = _Item(
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//t//EN\n"
        "BEGIN:VTODO\nUID:plants\nDTSTAMP:20260101T000000Z\n"
        "RECURRENCE-ID;VALUE=DATE:20260706\nSTATUS:COMPLETED\nSUMMARY:Water\n"
        "END:VTODO\n"
        "BEGIN:VTODO\nUID:plants\nDTSTAMP:20260101T000000Z\n"
        "DUE;VALUE=DATE:20260706\nRRULE:FREQ=WEEKLY\nSUMMARY:Water\n"
        "END:VTODO\nEND:VCALENDAR\n"
    )

    assert master_of(item, "vtodo").rrule.value == "FREQ=WEEKLY"
    assert master_of(item, "vevent") is None


def _series_from_an_excluded_start(*parts: str) -> _Item:
    series = (
        "BEGIN:VTODO\nUID:t\nDTSTAMP:20260101T000000Z\nDUE;VALUE=DATE:20261110\n"
        "RRULE:FREQ=DAILY\nEXDATE;VALUE=DATE:20261110\nSUMMARY:Pay rent\n"
        "DESCRIPTION:Bank details\nATTACH;ENCODING=BASE64;VALUE=BINARY:bGVhc2U=\n"
        "END:VTODO\n"
    )
    return _Item(
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//t//EN\n"
        + "".join(parts).replace("{series}", series)
        + "END:VCALENDAR\n"
    )


def test_the_next_slot_reads_only_the_lines_that_place_an_occurrence() -> None:
    item = _series_from_an_excluded_start("{series}")
    parsed: list[str] = []
    read = ICalCalendar.from_ical

    with patch("custom_components.ha_caldav.coordinator.ICalCalendar") as calendar:
        calendar.from_ical.side_effect = lambda text: parsed.append(text) or read(text)
        slot = _next_slot(item, master_of(item, "vtodo"), date(2026, 11, 10))

    assert slot == datetime(2026, 11, 11)
    assert "SUMMARY" not in parsed[0]
    assert "DESCRIPTION" not in parsed[0]
    assert "ATTACH" not in parsed[0]


def test_an_override_listed_ahead_of_its_series_keeps_the_next_slot() -> None:
    item = _series_from_an_excluded_start(
        "BEGIN:VTODO\nUID:t\nDTSTAMP:20260101T000000Z\n"
        "RECURRENCE-ID;VALUE=DATE:20261113\nDUE;VALUE=DATE:20261113\n"
        "SUMMARY:Moved\nEND:VTODO\n",
        "{series}",
    )

    slot = _next_slot(item, master_of(item, "vtodo"), date(2026, 11, 10))

    assert slot == datetime(2026, 11, 11)


def test_a_series_in_a_zone_of_its_own_keeps_it_through_the_expansion() -> None:
    """caldav's expansion drops the VTIMEZONE, and vobject reads a TZID it never
    registered as floating."""
    item = stored(
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//t//EN\n"
        "BEGIN:VTIMEZONE\nTZID:Office zone\n"
        "BEGIN:STANDARD\nDTSTART:19701025T030000\n"
        "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\n"
        "TZOFFSETFROM:+0200\nTZOFFSETTO:+0100\nEND:STANDARD\n"
        "BEGIN:DAYLIGHT\nDTSTART:19700329T020000\n"
        "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU\n"
        "TZOFFSETFROM:+0100\nTZOFFSETTO:+0200\nEND:DAYLIGHT\nEND:VTIMEZONE\n"
        "BEGIN:VEVENT\nUID:office\nDTSTAMP:20260101T000000Z\n"
        "DTSTART;TZID=Office zone:20260706T090000\n"
        "DTEND;TZID=Office zone:20260706T100000\n"
        "RRULE:FREQ=WEEKLY;COUNT=2\nSUMMARY:Standup\nEND:VEVENT\nEND:VCALENDAR\n"
    )

    found = occurrences(
        item, datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 8, 1, tzinfo=UTC)
    )

    assert [v.dtstart.value.astimezone(UTC).hour for v in found] == [7, 7]


def test_a_series_is_expanded_without_the_call_caldav_deprecated() -> None:
    item = stored(
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//test//EN\n"
        "BEGIN:VEVENT\nUID:series\nDTSTAMP:20260101T000000Z\n"
        "DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\n"
        "RRULE:FREQ=WEEKLY;COUNT=2\nSUMMARY:Standup\nEND:VEVENT\nEND:VCALENDAR\n"
    )

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        found = occurrences(
            item, datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 8, 1, tzinfo=UTC)
        )

    assert [v.dtstart.value.day for v in found] == [6, 13]


def test_the_unique_id_shapes_are_pinned() -> None:
    assert calendar_unique_id("entry", "https://dav/personal") == "entry-/personal"
    assert todo_unique_id("entry", "https://dav/personal") == "entry-/personal-todo"


@pytest.mark.parametrize(
    "url",
    [
        "http://dav.example.com/cal/personal/",
        "https://dav.example.com/cal/personal/",
        "https://dav.example.com:443/cal/personal",
        "https://DAV.example.com/cal/personal/",
    ],
)
def test_the_unique_id_survives_the_move_reconfigure_exists_to_make(url: str) -> None:
    assert calendar_unique_id("entry", url) == "entry-/cal/personal"


def test_an_event_ending_exactly_now_counts_as_over() -> None:
    from unittest.mock import patch

    now = dt_util.now().replace(microsecond=0)
    stamp = now.astimezone(UTC)
    body = f"DTSTART:{stamp:%Y%m%dT%H%M%S}Z\nDTEND:{stamp:%Y%m%dT%H%M%S}Z"
    with patch("custom_components.ha_caldav.coordinator.dt_util.now", return_value=now):
        assert is_over(vevent(body))


def test_an_all_day_event_whose_exclusive_end_is_today_counts_as_over() -> None:
    # DTEND is exclusive, so an all-day event ending today finished yesterday.
    today = dt_util.now().date()
    yesterday = today - timedelta(days=1)
    body = f"DTSTART;VALUE=DATE:{yesterday:%Y%m%d}\nDTEND;VALUE=DATE:{today:%Y%m%d}"

    assert is_over(vevent(body))


def test_the_rule_is_read_off_the_master_not_whichever_component_came_first() -> None:
    """RFC 5545 leaves the order open, and a detached instance carries no rule."""
    from custom_components.ha_caldav.coordinator import master_of

    class _Item:
        pass

    item = _Item()
    item.vobject_instance = vobject.readOne(
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//t//EN\n"
        "BEGIN:VEVENT\nUID:series-1\nRECURRENCE-ID:20260713T090000Z\n"
        "DTSTAMP:20260101T000000Z\nDTSTART:20260713T110000Z\nSUMMARY:Moved\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\nUID:series-1\nDTSTAMP:20260101T000000Z\n"
        "DTSTART:20260706T090000Z\nRRULE:FREQ=WEEKLY\nSUMMARY:Standup\n"
        "END:VEVENT\nEND:VCALENDAR\n"
    )

    assert master_of(item).rrule.value == "FREQ=WEEKLY"


@pytest.mark.parametrize(
    ("line", "status"),
    [
        ("STATUS:TENTATIVE\n", "tentative"),
        ("STATUS:confirmed\n", "confirmed"),
        ("STATUS:CANCELLED\n", None),
        ("", None),
    ],
)
def test_to_event_hands_core_the_status_it_has_a_value_for(
    line: str, status: str | None
) -> None:
    """Home Assistant grew the field after 2026.3."""
    v = vevent(f"DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\n{line}SUMMARY:x")

    event = to_event(v)

    if hasattr(event, "status"):
        assert event.status == status


def test_a_failed_sync_report_does_not_read_the_whole_collection() -> None:
    client = caldav.DAVClient(url="https://dav.example.com/")
    calendar = caldav.Calendar(client=client, url="https://dav.example.com/cal/")
    bodies: list[bytes] = []

    def send(self, request, **kwargs) -> requests.Response:
        bodies.append(request.body or b"")
        reply = requests.Response()
        reply.status_code = 504
        reply.reason = "Gateway Timeout"
        reply._content = b""
        reply.url = request.url
        reply.request = request
        return reply

    poller = SimpleNamespace(sync_collection=True, _sync_token="t1", calendar=calendar)
    with patch.object(requests.adapters.HTTPAdapter, "send", send):
        assert HaCaldavCoordinator._sync_changed(poller) == (True, None)

    assert bodies
    assert all(b"sync-collection" in body for body in bodies)


def test_a_sync_report_listing_changes_counts_as_changed_under_the_same_token() -> None:
    calendar = Mock()
    calendar.objects_by_sync_token.return_value = SimpleNamespace(
        sync_token="t1", objects=[Mock()]
    )
    poller = SimpleNamespace(sync_collection=True, _sync_token="t1", calendar=calendar)

    assert HaCaldavCoordinator._sync_changed(poller) == (True, "t1")


def _upcoming(summary: str) -> caldav.Event:
    start = dt_util.utcnow() + timedelta(hours=2)
    end = start + timedelta(hours=1)
    return stored(
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//test//EN\n"
        f"BEGIN:VEVENT\nUID:{summary}\nDTSTAMP:20260101T000000Z\n"
        f"DTSTART:{start:%Y%m%dT%H%M%S}Z\nDTEND:{end:%Y%m%dT%H%M%S}Z\n"
        f"SUMMARY:{summary}\nEND:VEVENT\nEND:VCALENDAR\n",
        f'"{summary}"',
    )


async def test_an_own_write_is_read_once_and_later_polls_stay_quiet(
    hass: HomeAssistant,
) -> None:
    calendar = Mock()
    calendar.name = "Personal"
    calendar.url = "https://cloud.example.com/remote.php/dav/personal"
    calendar.search.side_effect = lambda **kw: (
        [_upcoming("Before")] if kw.get("event") else []
    )
    calendar.objects_by_sync_token.return_value = SimpleNamespace(
        sync_token="1762890000", objects=[]
    )
    entry = MockConfigEntry(domain=DOMAIN, unique_id="x")
    entry.add_to_hass(hass)
    coordinator = HaCaldavCoordinator(
        hass,
        entry,
        calendar,
        Capability(frozenset({"VEVENT"}), writable=True),
        days=7,
        include_all_day=True,
        scan_interval=timedelta(minutes=15),
    )
    await coordinator.async_refresh()
    coordinator.forget_etags("etags", ())
    await coordinator.async_refresh()
    calendar.search.reset_mock()

    await coordinator.async_refresh()

    calendar.search.assert_not_called()


async def test_a_write_the_token_does_not_show_is_read_back(
    hass: HomeAssistant,
) -> None:
    """SOGo's token counts seconds."""
    coordinator = _polled(hass, minutes=15)
    await coordinator.async_refresh()
    calendar = coordinator.calendar
    calendar.search.side_effect = lambda **kw: (
        [_upcoming("Added")] if kw.get("event") else []
    )

    coordinator.forget_etags("etags", ())
    await coordinator.async_refresh()

    assert coordinator.data.next_event.summary == "Added"


async def test_a_token_ahead_of_a_restored_server_is_dropped_within_the_hour(
    hass: HomeAssistant, freezer
) -> None:
    """Baikal hands a token it has not reached yet back and lists no change."""
    coordinator = _polled(hass, minutes=15)
    calendar = coordinator.calendar
    calendar.objects_by_sync_token.side_effect = lambda token: SimpleNamespace(
        sync_token=token or "3", objects=[]
    )
    coordinator._sync_token = "13"
    await coordinator.async_refresh()

    freezer.tick(timedelta(hours=1))
    await coordinator.async_refresh()

    assert coordinator._sync_token == "3"


async def test_a_full_read_counts_for_an_hour_each_time(
    hass: HomeAssistant, freezer
) -> None:
    coordinator = _polled(hass, minutes=15)
    coordinator.calendar.objects_by_sync_token.side_effect = lambda token: (
        SimpleNamespace(sync_token="3", objects=[])
    )
    reads = []
    for minutes in (0, 60, 15):
        freezer.tick(timedelta(minutes=minutes))
        await coordinator.async_refresh()
        reads.append(coordinator.calendar.search.call_count)

    assert reads[0] < reads[1] == reads[2]


EVERY_HOUR = ",".join(map(str, range(24)))


@pytest.mark.parametrize(
    "rule",
    [
        "FREQ=HOURLY;BYMINUTE=" + ",".join(map(str, range(60))),
        f"FREQ=DAILY;BYHOUR={EVERY_HOUR};BYMINUTE=0,5",
        "FREQ=HOURLY;BYMINUTE=0,30",
        "FREQ=MINUTELY;INTERVAL=30",
        "FREQ=MINUTELY;INTERVAL=60;BYSECOND=0,30",
        "FREQ=SECONDLY;INTERVAL=1800",
        "FREQ=MINUTELY;BYHOUR=9",
        "FREQ=MINUTELY;BYMINUTE=0,30",
        "FREQ=SECONDLY;BYMINUTE=0;BYSECOND=0",
    ],
    ids=[
        "every_minute",
        "every_five_minutes",
        "every_half_hour",
        "minutely_every_half_hour",
        "minutely_twice_an_hour",
        "secondly_every_half_hour",
        "minutely_within_one_hour",
        "minutely_twice_each_hour",
        "secondly_filtered_to_hourly",
    ],
)
def test_a_rule_denser_than_hourly_in_disguise_is_refused(rule: str) -> None:
    with pytest.raises(Refused, match="rrule_too_dense"):
        check_expandable(vRecur.from_ical(rule), datetime(2026, 7, 6, 9, tzinfo=UTC))


@pytest.mark.parametrize(
    "rule",
    [
        "FREQ=HOURLY",
        "FREQ=HOURLY;INTERVAL=4",
        f"FREQ=DAILY;BYHOUR={EVERY_HOUR}",
        "FREQ=MINUTELY;INTERVAL=1440",
        "FREQ=MINUTELY;INTERVAL=60",
        "FREQ=SECONDLY;INTERVAL=86400",
        "FREQ=MINUTELY;BYMINUTE=0",
        "FREQ=MINUTELY;BYHOUR=9;BYMINUTE=0",
    ],
)
def test_a_rule_at_most_hourly_is_not_refused(rule: str) -> None:
    check_expandable(vRecur.from_ical(rule), datetime(2026, 7, 6, 9, tzinfo=UTC))


def test_a_rule_on_one_day_its_month_has_is_not_refused() -> None:
    check_expandable(
        vRecur.from_ical("FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=1,30"),
        datetime(2026, 7, 6, 9, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    ("rule", "first", "later"),
    [
        ("FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29", "20240229", "20280229"),
        ("FREQ=YEARLY;BYMONTH=2,3;BYMONTHDAY=30", "20260330", "20270330"),
    ],
    ids=["leap_day", "a_day_only_the_later_month_has"],
)
async def test_a_yearly_rule_on_a_day_only_some_of_its_months_have_is_shown(
    hass: HomeAssistant, rule: str, first: str, later: str
) -> None:
    lines = f"DTSTART:{first}T090000Z\nDTEND:{first}T100000Z\nRRULE:{rule}"
    coordinator = _serving(hass, [(_object("a", "Birthday", lines), '"1"')])
    start = datetime.strptime(later, "%Y%m%d").replace(tzinfo=UTC)

    assert await _viewed(coordinator, start, days=1) == ["Birthday"]


def _polled(hass: HomeAssistant, minutes: int) -> HaCaldavCoordinator:
    calendar = Mock()
    calendar.name = "Personal"
    calendar.url = "https://cloud.example.com/remote.php/dav/personal"
    calendar.objects_by_sync_token.return_value = SimpleNamespace(
        sync_token="1762890000", objects=[]
    )
    entry = MockConfigEntry(domain=DOMAIN, unique_id="x")
    entry.add_to_hass(hass)
    coordinator = HaCaldavCoordinator(
        hass,
        entry,
        calendar,
        Capability(frozenset({"VEVENT", "VTODO"}), writable=True),
        days=7,
        include_all_day=True,
        scan_interval=timedelta(minutes=minutes),
    )
    _answer(coordinator, up=True)
    return coordinator


def _answer(coordinator: HaCaldavCoordinator, up: bool) -> None:
    calendar = coordinator.calendar
    if up:
        calendar.search.side_effect = lambda **kw: (
            [_upcoming("Dentist")] if kw.get("event") else []
        )
        calendar.objects_by_sync_token.side_effect = None
    else:
        calendar.search.side_effect = requests.ConnectionError("down")
        calendar.objects_by_sync_token.side_effect = requests.ConnectionError("down")


async def test_a_calendar_back_from_an_outage_is_available_at_the_next_poll(
    hass: HomeAssistant, freezer
) -> None:
    coordinator = _polled(hass, minutes=1)
    await coordinator.async_refresh()
    _answer(coordinator, up=False)
    for _ in range(5):
        freezer.tick(timedelta(minutes=1))
        await coordinator.async_refresh()
    assert not coordinator.last_update_success

    _answer(coordinator, up=True)
    freezer.tick(timedelta(minutes=1))
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert not any(half.dead for half in coordinator.halves.values())


async def test_single_failures_between_good_polls_do_not_add_up(
    hass: HomeAssistant, freezer
) -> None:
    coordinator = _polled(hass, minutes=5)
    await coordinator.async_refresh()

    for up in [False, True] * 4:
        _answer(coordinator, up)
        freezer.tick(timedelta(minutes=5))
        await coordinator.async_refresh()

    assert not coordinator.halves["events"].dead


async def test_a_window_is_read_without_caldavs_own_expansion(
    hass: HomeAssistant,
) -> None:
    coordinator = _polled(hass, minutes=15)

    await coordinator.async_refresh()

    windowed = [
        call.kwargs
        for call in coordinator.calendar.search.call_args_list
        if "start" in call.kwargs
    ]
    assert windowed
    assert all(kwargs.items() >= UNFILTERED.items() for kwargs in windowed)


WEEK = datetime(2026, 7, 6, tzinfo=UTC)
WEDNESDAY = "DTSTART:20260708T090000Z\nDTEND:20260708T100000Z"


def _object(uid: str, summary: str, lines: str = WEDNESDAY) -> str:
    return (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//test//EN\n"
        f"BEGIN:VEVENT\nUID:{uid}\nDTSTAMP:20260101T000000Z\n{lines}\n"
        f"SUMMARY:{summary}\nEND:VEVENT\nEND:VCALENDAR\n"
    )


def _serving(
    hass: HomeAssistant, objects: list[tuple[str, str]], minutes: int = 15
) -> HaCaldavCoordinator:
    coordinator = _polled(hass, minutes=minutes)
    coordinator.calendar.search.side_effect = lambda **kw: (
        [stored(text, etag) for text, etag in objects] if kw.get("event") else []
    )
    return coordinator


async def _viewed(
    coordinator: HaCaldavCoordinator, start: datetime = WEEK, days: int = 7
) -> list[str]:
    events = await coordinator.async_get_events(start, start + timedelta(days=days))
    return [event.summary for event in events]


async def test_a_view_parses_an_object_that_came_back_unchanged_only_once(
    hass: HomeAssistant,
) -> None:
    coordinator = _serving(
        hass, [(_object("a", "Dentist"), '"1"'), (_object("b", "Lunch"), '"2"')]
    )

    with patch(
        "custom_components.ha_caldav.coordinator.occurrences", wraps=occurrences
    ) as parsed:
        first = await _viewed(coordinator)
        again = await _viewed(coordinator)

    assert first == again == ["Dentist", "Lunch"]
    assert parsed.call_count == 2


async def test_a_view_parses_only_the_object_that_changed(hass: HomeAssistant) -> None:
    objects = [(_object("a", "Dentist"), '"1"'), (_object("b", "Lunch"), '"2"')]
    coordinator = _serving(hass, objects)
    await _viewed(coordinator)
    objects[1] = (_object("b", "Dinner"), '"3"')

    with patch(
        "custom_components.ha_caldav.coordinator.occurrences", wraps=occurrences
    ) as parsed:
        shown = await _viewed(coordinator)

    assert shown == ["Dentist", "Dinner"]
    assert parsed.call_count == 1


async def test_a_poll_parses_only_the_object_that_changed(hass: HomeAssistant) -> None:
    start = dt_util.start_of_local_day() + timedelta(days=1, hours=9)
    lines = (
        f"DTSTART:{start:%Y%m%dT%H%M%S}\nDTEND:{start:%Y%m%dT%H%M%S}\n"
        "BEGIN:VALARM\nACTION:DISPLAY\nDESCRIPTION:x\nTRIGGER:-PT15M\nEND:VALARM"
    )
    objects = [
        (_object("a", "Dentist", lines), '"1"'),
        (_object("b", "Lunch", lines), '"2"'),
    ]
    coordinator = _serving(hass, objects)
    await coordinator.async_refresh()
    objects[1] = (_object("b", "Dinner", lines), '"3"')
    coordinator.calendar.objects_by_sync_token.return_value.sync_token = "changed"

    with patch(
        "custom_components.ha_caldav.coordinator.occurrences", wraps=occurrences
    ) as parsed:
        await coordinator.async_refresh()

    assert parsed.call_count == 1
    assert coordinator.etags == {"a": '"1"', "b": '"3"'}
    assert [each.data["summary"] for each in coordinator.reminders["events"]] == [
        "Dentist",
        "Dinner",
    ]


async def test_a_poll_parses_only_the_to_do_that_changed(hass: HomeAssistant) -> None:
    def item(uid: str, summary: str, etag: str) -> caldav.Event:
        return stored(
            "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//test//EN\nBEGIN:VTODO\n"
            f"UID:{uid}\nDTSTAMP:20260101T000000Z\nSUMMARY:{summary}\nEND:VTODO\n"
            "END:VCALENDAR\n",
            etag,
        )

    objects = [("a", "Milk", '"1"'), ("b", "Bread", '"2"')]
    coordinator = _polled(hass, minutes=15)
    coordinator.calendar.search.side_effect = lambda **kw: (
        [item(*each) for each in objects] if kw.get("todo") else []
    )
    await coordinator.async_refresh()
    objects[1] = ("b", "Butter", '"3"')
    coordinator.calendar.objects_by_sync_token.return_value.sync_token = "changed"

    with patch(
        "custom_components.ha_caldav.coordinator.shown_occurrence",
        wraps=shown_occurrence,
    ) as parsed:
        await coordinator.async_refresh()

    assert parsed.call_count == 1
    assert [each.summary for each in coordinator.data.todos] == ["Milk", "Butter"]
    assert len(coordinator._todos) == 2
    assert coordinator.todo_etags == {"a": '"1"', "b": '"3"'}


async def test_a_whole_day_to_do_reminds_by_the_new_zone_once_it_changes(
    hass: HomeAssistant,
) -> None:
    data = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//test//EN\nBEGIN:VTODO\n"
        "UID:a\nDTSTAMP:20260101T000000Z\nSUMMARY:Rent\nDUE;VALUE=DATE:20260710\n"
        "BEGIN:VALARM\nACTION:DISPLAY\nDESCRIPTION:x\nTRIGGER;RELATED=END:PT0S\n"
        "END:VALARM\nEND:VTODO\nEND:VCALENDAR\n"
    )
    coordinator = _polled(hass, minutes=15)
    coordinator.calendar.search.side_effect = lambda **kw: (
        [stored(data, '"1"')] if kw.get("todo") else []
    )
    moments = []
    for zone in ("Europe/Berlin", "Pacific/Auckland"):
        await hass.config.async_set_time_zone(zone)
        await coordinator.async_refresh()
        moments.append(coordinator.reminders["todos"][0].at)

    assert moments[0] - moments[1] == timedelta(hours=10)


async def test_an_object_put_back_under_the_etag_it_had_before_is_read_again(
    hass: HomeAssistant,
) -> None:
    objects = [(_object("a", "Dentist"), '"gcs00000000"')]
    coordinator = _serving(hass, objects)
    await _viewed(coordinator)
    objects[0] = (_object("a", "Hairdresser"), '"gcs00000000"')

    assert await _viewed(coordinator) == ["Hairdresser"]


async def test_a_series_is_expanded_anew_for_another_window(
    hass: HomeAssistant,
) -> None:
    daily = "DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\nRRULE:FREQ=DAILY"
    coordinator = _serving(hass, [(_object("a", "Standup", daily), '"1"')])

    first = await coordinator.async_get_events(WEEK, WEEK + timedelta(days=2))
    later = await coordinator.async_get_events(
        WEEK + timedelta(days=2), WEEK + timedelta(days=5)
    )

    assert [event.start.day for event in first] == [6, 7]
    assert [event.start.day for event in later] == [8, 9, 10]


async def test_an_all_day_event_is_placed_anew_once_the_zone_changes(
    hass: HomeAssistant,
) -> None:
    thursday = "DTSTART;VALUE=DATE:20260709\nDTEND;VALUE=DATE:20260710"
    coordinator = _serving(hass, [(_object("a", "Holiday", thursday), '"1"')])
    start = datetime(2026, 7, 8, 13, 0, tzinfo=UTC)
    await hass.config.async_set_time_zone("Europe/Berlin")
    in_berlin = await coordinator.async_get_events(start, start + timedelta(hours=6))

    await hass.config.async_set_time_zone("Pacific/Auckland")
    in_auckland = await coordinator.async_get_events(start, start + timedelta(hours=6))

    assert in_berlin == []
    assert [event.summary for event in in_auckland] == ["Holiday"]


async def test_an_unchanged_object_still_hands_its_etag_to_the_next_edit(
    hass: HomeAssistant,
) -> None:
    coordinator = _serving(hass, [(_object("a", "Dentist"), '"1"')])
    await _viewed(coordinator)
    coordinator.forget_etags("etags", ("a",))

    await _viewed(coordinator)

    assert coordinator.etags == {"a": '"1"'}


async def test_an_unchanged_object_still_clears_the_rule_another_view_recorded(
    hass: HomeAssistant,
) -> None:
    single = (_object("a", "Standup"), '"1"')
    objects = [single]
    coordinator = _serving(hass, objects)
    await _viewed(coordinator)
    objects[0] = (_object("a", "Standup", f"{WEDNESDAY}\nRRULE:FREQ=WEEKLY"), '"2"')
    await _viewed(coordinator, days=3)
    assert coordinator.rrules == {"a": "FREQ=WEEKLY"}
    objects[0] = single

    await _viewed(coordinator)

    assert coordinator.rrules == {}


async def test_the_poll_reads_the_alarms_of_an_object_a_view_has_parsed(
    hass: HomeAssistant,
) -> None:
    start = dt_util.start_of_local_day()
    tomorrow = start + timedelta(days=1, hours=9)
    alarmed = (
        f"DTSTART:{tomorrow:%Y%m%dT%H%M%S}Z\n"
        f"DTEND:{tomorrow + timedelta(hours=1):%Y%m%dT%H%M%S}Z\n"
        "BEGIN:VALARM\nACTION:DISPLAY\nDESCRIPTION:x\nTRIGGER:-PT15M\nEND:VALARM"
    )
    coordinator = _serving(hass, [(_object("a", "Dentist", alarmed), '"1"')])
    await _viewed(coordinator, start)

    await coordinator.async_refresh()

    assert [reminder.data["uid"] for reminder in coordinator.reminders["events"]] == [
        "a"
    ]


async def test_a_view_forgets_an_object_its_last_read_did_not_see(
    hass: HomeAssistant,
) -> None:
    objects = [(_object("a", "Dentist"), '"1"'), (_object("b", "Lunch"), '"2"')]
    coordinator = _serving(hass, objects)
    await _viewed(coordinator)
    del objects[1]

    await _viewed(coordinator)

    [kept] = coordinator._views.values()
    assert [event.summary for read in kept.values() for event in read.events] == [
        "Dentist"
    ]


async def test_the_poll_of_a_new_day_drops_the_window_of_the_day_before(
    hass: HomeAssistant, freezer
) -> None:
    coordinator = _serving(hass, [(_object("a", "Dentist"), '"1"')])
    await _viewed(coordinator)
    await coordinator.async_refresh()

    freezer.tick(timedelta(days=1))
    await coordinator.async_refresh()

    today = dt_util.start_of_local_day().isoformat()
    assert [view[0] for view in coordinator._views] == [WEEK.isoformat(), today]


async def test_a_window_that_keeps_moving_leaves_only_its_latest_views_behind(
    hass: HomeAssistant,
) -> None:
    from custom_components.ha_caldav.coordinator import _VIEWS

    coordinator = _serving(hass, [(_object("a", "Dentist"), '"1"')])

    for minutes in range(_VIEWS + 5):
        await _viewed(coordinator, WEEK + timedelta(minutes=minutes))
        await _viewed(coordinator)

    starts = [view[0] for view in coordinator._views]
    assert starts == [
        (WEEK + timedelta(minutes=minutes)).isoformat()
        for minutes in [*range(6, _VIEWS + 5), 0]
    ]


async def test_a_write_that_lands_between_two_reads_of_a_poll_is_read_back(
    hass: HomeAssistant,
) -> None:
    """The sync token of SOGo counts seconds, so it may show nothing of the write."""
    coordinator = _polled(hass, minutes=15)
    await coordinator.async_refresh()
    coordinator._fetched_at -= timedelta(hours=1)
    read = coordinator._fetch_todos

    def after_a_write():
        coordinator.forget_etags("etags", ())
        return read()

    with patch.object(coordinator, "_fetch_todos", after_a_write):
        await coordinator.async_refresh()
    coordinator.calendar.search.side_effect = lambda **kwargs: (
        [_upcoming("Added")] if kwargs.get("event") else []
    )
    await coordinator.async_refresh()

    assert coordinator.data.next_event.summary == "Added"


@pytest.mark.parametrize(
    ("dates", "shown"),
    [
        ("DTSTART:20260706T080000Z\nDTEND:20260706T100000Z", False),
        ("DTSTART:20260706T100000Z", True),
        ("DTSTART:20260706T120000Z\nDTEND:20260706T130000Z", False),
        ("DTSTART:20260706T120000Z", False),
    ],
    ids=["ends at its start", "at its start", "starts at its end", "at its end"],
)
def test_a_window_holds_its_start_but_not_its_end(dates: str, shown: bool) -> None:
    window = (
        datetime(2026, 7, 6, 10, tzinfo=UTC),
        datetime(2026, 7, 6, 12, tzinfo=UTC),
    )

    assert within(vevent(dates), *window) is shown
