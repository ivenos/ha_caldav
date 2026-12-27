from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from caldav.davclient import requests
from caldav.elements import dav
from caldav.lib.error import AuthorizationError, DAVError, NotFoundError
from caldav.lib.url import URL
from conftest import propfind_answer, written_through
from dateutil.relativedelta import relativedelta
from homeassistant.util import dt as dt_util
from icalendar import Calendar as ICalendar, Event as ICalEvent, vRecur
import pytest
import recurring_ical_events
import vobject

from custom_components.ha_caldav.capability import CurrentUserPrivilegeSet
from custom_components.ha_caldav.coordinator import to_event
from custom_components.ha_caldav.errors import Refused
from custom_components.ha_caldav.recurrence import (
    delete_event,
    parse_recurrence_id,
    respond_to_invitation,
    update_event,
)

TIMED_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

ALL_DAY_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:allday-1
DTSTAMP:20260101T000000Z
DTSTART;VALUE=DATE:20260706
DTEND;VALUE=DATE:20260707
RRULE:FREQ=DAILY
SUMMARY:Water plants
END:VEVENT
END:VCALENDAR
"""

COUNTED_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:counted-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY;COUNT=10
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

DETAILED_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:detailed-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY
SUMMARY:Standup
DESCRIPTION:Daily sync
LOCATION:Room 1
END:VEVENT
END:VCALENDAR
"""

BYDAY_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:byday-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY;BYDAY=MO
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

ONCE_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:once-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY;COUNT=1
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

TZID_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:tz-1
DTSTAMP:20260101T000000Z
DTSTART;TZID=Europe/Berlin:20260706T090000
DTEND;TZID=Europe/Berlin:20260706T100000
RRULE:FREQ=WEEKLY
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

FLOATING_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:float-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000
DTEND:20260706T100000
RRULE:FREQ=WEEKLY
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

SERIES_WITH_OVERRIDE = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY
SUMMARY:Standup
END:VEVENT
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260713T090000Z
DTSTART:20260713T110000Z
DTEND:20260713T120000Z
SUMMARY:Standup moved
END:VEVENT
END:VCALENDAR
"""

SERIES_WITH_OVERRIDE_AND_EXDATE = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY
EXDATE:20260720T090000Z
SUMMARY:Standup
END:VEVENT
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260713T090000Z
DTSTART:20260713T110000Z
DTEND:20260713T120000Z
SUMMARY:Standup moved
END:VEVENT
END:VCALENDAR
"""

SINGLE_EVENT = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:single-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
SUMMARY:Dentist
END:VEVENT
END:VCALENDAR
"""

# SERIES_WITH_OVERRIDE with the override first; RFC 5545 promises no order.
SERIES_WITH_OVERRIDE_FIRST = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260713T090000Z
DTSTART:20260713T110000Z
DTEND:20260713T120000Z
SUMMARY:Standup moved
END:VEVENT
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

ORPHAN_OVERRIDES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260713T090000Z
DTSTART:20260713T110000Z
DTEND:20260713T120000Z
SUMMARY:Moved one
END:VEVENT
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260720T090000Z
DTSTART:20260720T110000Z
DTEND:20260720T120000Z
SUMMARY:Moved two
END:VEVENT
END:VCALENDAR
"""

DATED_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:dated-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY
EXDATE:20260713T090000Z
EXDATE:20260727T090000Z
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

ALL_DAY_DATED_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:allday-dated-1
DTSTAMP:20260101T000000Z
DTSTART;VALUE=DATE:20260706
DTEND;VALUE=DATE:20260707
RRULE:FREQ=WEEKLY
EXDATE;VALUE=DATE:20260713,20260727
SUMMARY:Bins
END:VEVENT
END:VCALENDAR
"""

FIRST_OCCURRENCE = "2026-07-06 09:00:00+00:00"
SECOND_OCCURRENCE = "2026-07-13 09:00:00+00:00"
THIRD_OCCURRENCE = "2026-07-20 09:00:00+00:00"


class FakeEvent:
    def __init__(
        self,
        ics: str,
        save_error: Exception | None = None,
        etag: str | None = None,
        server_ics: str | None = None,
    ) -> None:
        self.data = ics
        self.saved = False
        self.save_kwargs: dict | None = None
        self.deleted = False
        self.props: dict = {}
        self._save_error = save_error
        self._delete_error: Exception | None = None
        self._etag = etag
        self._instance = ICalendar.from_ical(ics)
        self._server_ics = ics if server_ics is None else server_ics
        written_through(self)

    @property
    def icalendar_instance(self) -> ICalendar:
        return self._instance

    @icalendar_instance.setter
    def icalendar_instance(self, value: ICalendar) -> None:
        # caldav keeps the document handed to it and serializes it only on the way
        # out; a string is put through vcal.fix, which rewrites the object.
        self._instance = value
        self.data = value.to_ical().decode("utf-8")

    def get_properties(self, *_args: object, **_kwargs: object) -> Mock:
        return propfind_answer({self.url: {CurrentUserPrivilegeSet.tag: None}})

    def load(self) -> None:
        # caldav replaces the document before it records the etag.
        self.data = self._server_ics
        self._instance = ICalendar.from_ical(self.data)
        if self._etag is not None:
            self.props = {dav.GetEtag.tag: self._etag}

    def save(self, **kwargs) -> None:
        self.saved = True
        self.save_kwargs = kwargs
        if self._save_error is not None:
            raise self._save_error

    def delete(self) -> None:
        if self._delete_error is not None:
            raise self._delete_error
        self.deleted = True

    def stored(self) -> ICalendar:
        return ICalendar.from_ical(self.data)


class FakeCalendar:
    def __init__(
        self,
        ics: str,
        save_error: Exception | None = None,
        refetch_ics: str | None = None,
        etag: str | None = None,
        refetch_error: Exception | None = None,
        server_ics: str | None = None,
        created_delete_error: Exception | None = None,
    ) -> None:
        self.event = FakeEvent(ics, save_error, etag, server_ics)
        self.created: list[FakeEvent] = []
        self.url = URL("https://dav.test/cal/")
        self.client = SimpleNamespace(
            put=self._put, request=self._request, url=URL("https://dav.test/")
        )
        self._refetch_ics = refetch_ics
        self._refetch_error = refetch_error
        self._created_delete_error = created_delete_error
        self._fetches = 0

    def event_by_uid(self, uid: str) -> FakeEvent:
        for created in self.created:
            if uid in _uids(created.stored()):
                return created
        if uid not in _uids(self.event.stored()):
            raise NotFoundError(uid)
        self._fetches += 1
        if self._fetches > 1:
            if self._refetch_error is not None:
                raise self._refetch_error
            if self._refetch_ics is not None:
                return FakeEvent(self._refetch_ics)
        return self.event

    def search(self, **kwargs) -> list[FakeEvent]:
        if self._refetch_error is not None:
            raise self._refetch_error
        return [self.event]

    def _put(self, url, body, headers=None):
        for created in self.created:
            if created.url == str(url):
                if "If-None-Match" in (headers or {}):
                    return SimpleNamespace(status=412)
                created.data = body
                return SimpleNamespace(status=204)
        created = FakeEvent(body)
        created.url = str(url)
        created.headers = headers or {}
        created._delete_error = self._created_delete_error
        self.created.append(created)
        return SimpleNamespace(status=201)

    def _request(self, url, method="GET", body="", headers=None):
        for created in self.created:
            if created.url == str(url):
                created.delete()
        return SimpleNamespace(status=204)


def _uids(ical: ICalendar) -> set[str]:
    found = set()
    for vevent in ical.walk("VEVENT"):
        uid = vevent.get("UID")
        found.update(str(value) for value in (uid if isinstance(uid, list) else [uid]))
    return found


def _master(ical: ICalendar):
    return next(c for c in ical.walk("VEVENT") if "RECURRENCE-ID" not in c)


def _overrides(ical: ICalendar) -> list:
    return [c for c in ical.walk("VEVENT") if "RECURRENCE-ID" in c]


def _exdates(component) -> list:
    exdate = component.get("EXDATE")
    if exdate is None:
        return []
    entries = exdate if isinstance(exdate, list) else [exdate]
    return [dt.dt for entry in entries for dt in entry.dts]


def _only_vevent(ics: str):
    return ICalendar.from_ical(ics).walk("VEVENT")[0]


def test_parse_recurrence_id_datetime() -> None:
    assert parse_recurrence_id(SECOND_OCCURRENCE) == datetime(
        2026, 7, 13, 9, 0, tzinfo=UTC
    )


def test_parse_recurrence_id_date() -> None:
    assert parse_recurrence_id("2026-07-08") == date(2026, 7, 8)


def test_parse_recurrence_id_rejects_garbage() -> None:
    with pytest.raises(Refused, match="bad_recurrence_id"):
        parse_recurrence_id("not a date")


def test_delete_single_event() -> None:
    calendar = FakeCalendar(SINGLE_EVENT)
    delete_event(calendar, "single-1")
    assert calendar.event.deleted
    assert not calendar.event.saved


SPRING_SERIES = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
    "BEGIN:VTIMEZONE\r\nTZID:Europe/Berlin\r\n"
    "BEGIN:STANDARD\r\nDTSTART:19701025T030000\r\n"
    "RRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=10\r\n"
    "TZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\nEND:STANDARD\r\n"
    "BEGIN:DAYLIGHT\r\nDTSTART:19700329T020000\r\n"
    "RRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=3\r\n"
    "TZOFFSETFROM:+0100\r\nTZOFFSETTO:+0200\r\nEND:DAYLIGHT\r\nEND:VTIMEZONE\r\n"
    "BEGIN:VEVENT\r\nUID:dst-1\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART;TZID=Europe/Berlin:20260322T090000\r\n"
    "DTEND;TZID=Europe/Berlin:20260322T100000\r\n"
    "RRULE:FREQ=WEEKLY\r\n"
    "SUMMARY:Standup\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
)


def test_an_override_past_a_dst_change_keeps_its_length() -> None:
    """Europe/Berlin changes over on 2026-03-29, so two weeks on the clock is two
    weeks and one hour in UTC."""
    calendar = FakeCalendar(SPRING_SERIES)

    update_event(
        calendar,
        "dst-1",
        {"summary": "Standup, longer"},
        recurrence_id="2026-04-05 09:00:00+02:00",
    )

    stored = calendar.event.stored()
    override = next(v for v in stored.walk("VEVENT") if "RECURRENCE-ID" in v)
    berlin = ZoneInfo("Europe/Berlin")
    assert override["DTSTART"].dt.astimezone(berlin).strftime("%H:%M") == "09:00"
    assert override["DTEND"].dt.astimezone(berlin).strftime("%H:%M") == "10:00"


def test_delete_single_occurrence_adds_exdate() -> None:
    calendar = FakeCalendar(TIMED_SERIES)
    delete_event(calendar, "timed-1", recurrence_id=SECOND_OCCURRENCE)

    assert not calendar.event.deleted
    assert calendar.event.saved
    master = _master(calendar.event.stored())
    assert _exdates(master) == [datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]
    assert master.get("RRULE") is not None


def test_delete_single_occurrence_drops_matching_override() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE)
    delete_event(calendar, "timed-1", recurrence_id=SECOND_OCCURRENCE)

    stored = calendar.event.stored()
    assert _overrides(stored) == []
    assert _exdates(_master(stored)) == [datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]


def test_delete_single_occurrence_with_override_stored_first() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE_FIRST)
    delete_event(calendar, "timed-1", recurrence_id=SECOND_OCCURRENCE)

    stored = calendar.event.stored()
    assert _overrides(stored) == []
    assert _exdates(_master(stored)) == [datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]


def test_delete_single_occurrence_empties_series_deletes_resource() -> None:
    calendar = FakeCalendar(ONCE_SERIES)
    delete_event(calendar, "once-1", recurrence_id=FIRST_OCCURRENCE)

    assert calendar.event.deleted


def test_delete_single_occurrence_on_orphan_object_drops_component() -> None:
    calendar = FakeCalendar(ORPHAN_OVERRIDES)
    delete_event(calendar, "timed-1", recurrence_id=THIRD_OCCURRENCE)

    assert not calendar.event.deleted
    overrides = _overrides(calendar.event.stored())
    assert len(overrides) == 1
    assert overrides[0]["RECURRENCE-ID"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)


def test_delete_last_orphan_override_removes_resource() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE_FIRST)
    ical = ICalendar.from_ical(SERIES_WITH_OVERRIDE_FIRST)
    for comp in list(ical.subcomponents):
        if comp.name == "VEVENT" and "RECURRENCE-ID" not in comp:
            ical.subcomponents.remove(comp)
    calendar = FakeCalendar(ical.to_ical().decode("utf-8"))
    delete_event(calendar, "timed-1", recurrence_id=SECOND_OCCURRENCE)

    assert calendar.event.deleted


def test_delete_unknown_occurrence_on_orphan_object_raises() -> None:
    calendar = FakeCalendar(ORPHAN_OVERRIDES)
    with pytest.raises(Refused, match="occurrence_not_found"):
        delete_event(calendar, "timed-1", recurrence_id="2026-08-01 09:00:00+00:00")


def test_a_write_goes_over_the_version_it_read() -> None:
    """caldav's own save sends no If-Match, which leaves the write racing another
    client's."""
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE_FIRST, etag='"v1"')

    delete_event(calendar, "timed-1", recurrence_id=SECOND_OCCURRENCE)

    assert calendar.event.save_kwargs["headers"]["If-Match"] == '"v1"'


def test_delete_this_and_future_caps_series() -> None:
    calendar = FakeCalendar(TIMED_SERIES)
    delete_event(
        calendar, "timed-1", recurrence_id=SECOND_OCCURRENCE, this_and_future=True
    )

    assert not calendar.event.deleted
    rrule = _master(calendar.event.stored())["RRULE"]
    assert rrule["UNTIL"] == [datetime(2026, 7, 6, 9, 0, tzinfo=UTC)]


def test_delete_this_and_future_removes_count() -> None:
    calendar = FakeCalendar(COUNTED_SERIES)
    delete_event(
        calendar, "counted-1", recurrence_id=SECOND_OCCURRENCE, this_and_future=True
    )

    rrule = _master(calendar.event.stored())["RRULE"]
    assert "COUNT" not in rrule
    assert "UNTIL" in rrule


def test_delete_this_and_future_at_series_start_deletes_everything() -> None:
    calendar = FakeCalendar(TIMED_SERIES)
    delete_event(
        calendar, "timed-1", recurrence_id=FIRST_OCCURRENCE, this_and_future=True
    )

    assert calendar.event.deleted


def test_delete_this_and_future_all_day_series() -> None:
    calendar = FakeCalendar(ALL_DAY_SERIES)
    delete_event(calendar, "allday-1", recurrence_id="2026-07-08", this_and_future=True)

    # UNTIL is inclusive.
    rrule = _master(calendar.event.stored())["RRULE"]
    assert rrule["UNTIL"] == [date(2026, 7, 7)]


def test_delete_single_occurrence_all_day_uses_date_exdate() -> None:
    calendar = FakeCalendar(ALL_DAY_SERIES)
    delete_event(calendar, "allday-1", recurrence_id="2026-07-08")

    exdates = _exdates(_master(calendar.event.stored()))
    assert exdates == [date(2026, 7, 8)]
    assert not isinstance(exdates[0], datetime)


def test_delete_single_occurrence_tzid_series_uses_utc_exdate() -> None:
    calendar = FakeCalendar(TZID_SERIES)
    # 09:00 Europe/Berlin in July is 07:00 UTC.
    delete_event(calendar, "tz-1", recurrence_id="2026-07-13 07:00:00+00:00")

    exdates = _exdates(_master(calendar.event.stored()))
    assert len(exdates) == 1
    assert exdates[0].tzinfo is not None
    assert exdates[0].astimezone(UTC) == datetime(2026, 7, 13, 7, 0, tzinfo=UTC)


def test_update_whole_series() -> None:
    calendar = FakeCalendar(TIMED_SERIES)
    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "dtstart": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
        },
    )

    master = _master(calendar.event.stored())
    assert master["SUMMARY"] == "Renamed"
    assert master["DTSTART"].dt == datetime(2026, 7, 6, 10, 0, tzinfo=UTC)
    assert int(master["SEQUENCE"]) == 1
    assert calendar.created == []


def test_update_whole_series_without_rrule_keeps_recurrence() -> None:
    calendar = FakeCalendar(TIMED_SERIES)
    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
        },
    )

    # The frontend never echoes the rule.
    assert _master(calendar.event.stored()).get("RRULE") is not None


def test_a_rule_change_keeps_the_exceptions_the_new_rule_still_produces() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE_AND_EXDATE)
    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "rrule": "FREQ=DAILY",
        },
    )

    stored = calendar.event.stored()
    master = _master(stored)
    assert master["RRULE"]["FREQ"] == ["DAILY"]
    [override] = _overrides(stored)
    assert override["SUMMARY"] == "Standup moved"
    assert _exdates(master) == [datetime(2026, 7, 20, 9, 0, tzinfo=UTC)]


def test_a_rule_change_drops_the_exceptions_the_new_rule_has_no_slot_for() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE_AND_EXDATE)
    update_event(
        calendar,
        "timed-1",
        {"rrule": "FREQ=WEEKLY;INTERVAL=2"},
    )

    stored = calendar.event.stored()
    assert _overrides(stored) == []
    assert _exdates(_master(stored)) == [datetime(2026, 7, 20, 9, 0, tzinfo=UTC)]


def test_extending_a_series_keeps_its_exceptions() -> None:
    calendar = FakeCalendar(
        SERIES_WITH_OVERRIDE_AND_EXDATE.replace(
            "RRULE:FREQ=WEEKLY", "RRULE:FREQ=WEEKLY;UNTIL=20260727T090000Z"
        )
    )
    update_event(
        calendar,
        "timed-1",
        {"rrule": "FREQ=WEEKLY;UNTIL=20261231T090000"},
        recurrence_id=FIRST_OCCURRENCE,
        this_and_future=True,
    )

    stored = calendar.event.stored()
    assert len(_overrides(stored)) == 1
    assert _exdates(_master(stored)) == [datetime(2026, 7, 20, 9, 0, tzinfo=UTC)]


def test_shortening_a_long_series_drops_the_exceptions_past_its_new_end() -> None:
    calendar = FakeCalendar(
        """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:long-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=DAILY;UNTIL=20301231T090000Z
EXDATE:20290707T090000Z
SUMMARY:Standup
END:VEVENT
BEGIN:VEVENT
UID:long-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20290706T090000Z
DTSTART:20290706T110000Z
DTEND:20290706T120000Z
SUMMARY:Standup moved
END:VEVENT
END:VCALENDAR
"""
    )
    update_event(calendar, "long-1", {"rrule": "FREQ=DAILY;UNTIL=20281231T090000Z"})

    stored = calendar.event.stored()
    assert _overrides(stored) == []
    assert _exdates(_master(stored)) == []


def test_update_whole_series_move_start_off_rule_rejected() -> None:
    calendar = FakeCalendar(BYDAY_SERIES)
    with pytest.raises(Refused, match="rrule_mismatch"):
        update_event(
            calendar,
            "byday-1",
            {
                "summary": "Standup",
                "dtstart": datetime(2026, 7, 7, 9, 0, tzinfo=UTC),
                "dtend": datetime(2026, 7, 7, 10, 0, tzinfo=UTC),
            },
        )


def test_update_whole_series_move_start_on_rule_allowed() -> None:
    calendar = FakeCalendar(BYDAY_SERIES)
    update_event(
        calendar,
        "byday-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 13, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
        },
    )

    assert _master(calendar.event.stored())["DTSTART"].dt == datetime(
        2026, 7, 13, 9, 0, tzinfo=UTC
    )


def test_update_single_occurrence_creates_override() -> None:
    calendar = FakeCalendar(TIMED_SERIES)
    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Moved",
            "dtstart": datetime(2026, 7, 13, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 12, 0, tzinfo=UTC),
        },
        recurrence_id=SECOND_OCCURRENCE,
    )

    stored = calendar.event.stored()
    overrides = _overrides(stored)
    assert len(overrides) == 1
    assert overrides[0]["SUMMARY"] == "Moved"
    assert overrides[0]["RECURRENCE-ID"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    # RFC 5545 requires DTSTAMP on every VEVENT; strict servers reject its absence.
    assert "DTSTAMP" in overrides[0]
    assert "RRULE" not in overrides[0]
    assert _master(stored)["SUMMARY"] == "Standup"
    assert calendar.created == []


def test_update_single_occurrence_at_series_start_allowed() -> None:
    calendar = FakeCalendar(TIMED_SERIES)
    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Moved",
            "dtstart": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 12, 0, tzinfo=UTC),
        },
        recurrence_id=FIRST_OCCURRENCE,
    )

    overrides = _overrides(calendar.event.stored())
    assert len(overrides) == 1
    assert overrides[0]["RECURRENCE-ID"].dt == datetime(2026, 7, 6, 9, 0, tzinfo=UTC)


def test_update_single_occurrence_off_rule_rejected() -> None:
    calendar = FakeCalendar(TIMED_SERIES)
    with pytest.raises(Refused, match="occurrence_not_found"):
        update_event(
            calendar,
            "timed-1",
            {
                "summary": "Moved",
                "dtstart": datetime(2026, 7, 9, 11, 0, tzinfo=UTC),
                "dtend": datetime(2026, 7, 9, 12, 0, tzinfo=UTC),
            },
            recurrence_id="2026-07-09 09:00:00+00:00",
        )


def test_update_single_occurrence_reuses_existing_override() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE)
    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Moved again",
            "dtstart": datetime(2026, 7, 13, 13, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 14, 0, tzinfo=UTC),
        },
        recurrence_id=SECOND_OCCURRENCE,
    )

    overrides = _overrides(calendar.event.stored())
    assert len(overrides) == 1
    assert overrides[0]["SUMMARY"] == "Moved again"


def test_update_this_and_future_splits_series() -> None:
    calendar = FakeCalendar(TIMED_SERIES)
    update_event(
        calendar,
        "timed-1",
        {
            "summary": "New rhythm",
            "dtstart": datetime(2026, 7, 13, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 12, 0, tzinfo=UTC),
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    rrule = _master(calendar.event.stored())["RRULE"]
    assert rrule["UNTIL"] == [datetime(2026, 7, 6, 9, 0, tzinfo=UTC)]
    assert len(calendar.created) == 1
    tail = _only_vevent(calendar.created[0].data)
    assert tail["SUMMARY"] == "New rhythm"
    assert tail["RRULE"]["FREQ"] == ["WEEKLY"]
    assert str(tail["UID"]) != "timed-1"


def test_update_this_and_future_split_reduces_count() -> None:
    calendar = FakeCalendar(COUNTED_SERIES)
    update_event(
        calendar,
        "counted-1",
        {
            "summary": "New rhythm",
            "dtstart": datetime(2026, 7, 13, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 12, 0, tzinfo=UTC),
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    tail = _only_vevent(calendar.created[0].data)
    assert tail["RRULE"]["COUNT"] == [9]


FULLY_DETAILED_SERIES = DETAILED_SERIES.replace(
    "LOCATION:Room 1\n",
    "LOCATION:Room 1\nCATEGORIES:Work\nBEGIN:VALARM\nACTION:DISPLAY\n"
    "TRIGGER:-PT10M\nDESCRIPTION:Soon\nEND:VALARM\n",
)


@pytest.mark.parametrize("this_and_future", [False, True])
def test_an_edit_of_part_of_a_series_keeps_what_it_did_not_name(
    this_and_future: bool,
) -> None:
    calendar = FakeCalendar(FULLY_DETAILED_SERIES)
    update_event(
        calendar,
        "detailed-1",
        {"summary": "Renamed"},
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=this_and_future,
    )

    written = (
        _master(calendar.created[0].stored())
        if this_and_future
        else _overrides(calendar.event.stored())[0]
    )
    assert written["SUMMARY"] == "Renamed"
    assert written["DESCRIPTION"] == "Daily sync"
    assert written["LOCATION"] == "Room 1"
    assert written["CATEGORIES"].cats == ["Work"]
    [alarm] = written.walk("VALARM")
    assert alarm["TRIGGER"].dt == timedelta(minutes=-10)


def test_update_this_and_future_at_series_start_updates_master() -> None:
    calendar = FakeCalendar(TIMED_SERIES)
    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
        },
        recurrence_id=FIRST_OCCURRENCE,
        this_and_future=True,
    )

    assert calendar.created == []
    assert _master(calendar.event.stored())["SUMMARY"] == "Renamed"


def test_split_rollback_discards_tail_when_head_stays_uncapped() -> None:
    from caldav.davclient import requests

    Timeout = requests.Timeout

    calendar = FakeCalendar(
        TIMED_SERIES, save_error=Timeout("boom"), refetch_ics=TIMED_SERIES
    )
    with pytest.raises(Timeout):
        update_event(
            calendar,
            "timed-1",
            {
                "summary": "New rhythm",
                "dtstart": datetime(2026, 7, 13, 11, 0, tzinfo=UTC),
                "dtend": datetime(2026, 7, 13, 12, 0, tzinfo=UTC),
            },
            recurrence_id=SECOND_OCCURRENCE,
            this_and_future=True,
        )

    assert calendar.created[0].deleted


def test_split_rollback_keeps_tail_when_head_capped() -> None:
    from caldav.davclient import requests

    Timeout = requests.Timeout

    capped = TIMED_SERIES.replace(
        "RRULE:FREQ=WEEKLY", "RRULE:FREQ=WEEKLY;UNTIL=20260713T085959Z"
    )
    calendar = FakeCalendar(
        TIMED_SERIES, save_error=Timeout("boom"), refetch_ics=capped
    )
    with pytest.raises(Timeout):
        update_event(
            calendar,
            "timed-1",
            {
                "summary": "New rhythm",
                "dtstart": datetime(2026, 7, 13, 11, 0, tzinfo=UTC),
                "dtend": datetime(2026, 7, 13, 12, 0, tzinfo=UTC),
            },
            recurrence_id=SECOND_OCCURRENCE,
            this_and_future=True,
        )

    assert not calendar.created[0].deleted


def test_split_rollback_handles_non_timeout_transport_error() -> None:
    from caldav.davclient import requests

    ChunkedEncodingError = requests.exceptions.ChunkedEncodingError

    calendar = FakeCalendar(
        TIMED_SERIES,
        save_error=ChunkedEncodingError("boom"),
        refetch_ics=TIMED_SERIES,
    )
    with pytest.raises(ChunkedEncodingError):
        update_event(
            calendar,
            "timed-1",
            {
                "summary": "New rhythm",
                "dtstart": datetime(2026, 7, 13, 11, 0, tzinfo=UTC),
                "dtend": datetime(2026, 7, 13, 12, 0, tzinfo=UTC),
            },
            recurrence_id=SECOND_OCCURRENCE,
            this_and_future=True,
        )

    assert calendar.created[0].deleted


EXCLUDED_RULE_WITH_OVERRIDE = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY;COUNT=3
EXDATE:20260713T090000Z
SUMMARY:Standup
END:VEVENT
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260713T090000Z
DTSTART:20260713T110000Z
DTEND:20260713T120000Z
SUMMARY:Moved meeting
END:VEVENT
END:VCALENDAR
"""


def test_delete_single_occurrence_keeps_surviving_override() -> None:
    calendar = FakeCalendar(EXCLUDED_RULE_WITH_OVERRIDE)
    delete_event(calendar, "timed-1", recurrence_id=FIRST_OCCURRENCE)
    delete_event(calendar, "timed-1", recurrence_id=THIRD_OCCURRENCE)

    assert not calendar.event.deleted
    overrides = _overrides(calendar.event.stored())
    assert [str(o["SUMMARY"]) for o in overrides] == ["Moved meeting"]


def test_update_single_occurrence_all_day_creates_date_override() -> None:
    calendar = FakeCalendar(ALL_DAY_SERIES)
    update_event(
        calendar,
        "allday-1",
        {
            "summary": "Rescheduled",
            "dtstart": date(2026, 7, 8),
            "dtend": date(2026, 7, 9),
        },
        recurrence_id="2026-07-08",
    )

    overrides = _overrides(calendar.event.stored())
    assert len(overrides) == 1
    recurrence_id = overrides[0]["RECURRENCE-ID"].dt
    assert recurrence_id == date(2026, 7, 8)
    assert not isinstance(recurrence_id, datetime)
    assert overrides[0]["SUMMARY"] == "Rescheduled"


def _renamed(dtstart_hour: int = 10) -> dict:
    return {
        "summary": "Renamed",
        "dtstart": datetime(2026, 7, 6, dtstart_hour, 0, tzinfo=UTC),
        "dtend": datetime(2026, 7, 6, dtstart_hour + 1, 0, tzinfo=UTC),
    }


def test_update_conflict_when_etag_changed() -> None:
    calendar = FakeCalendar(TIMED_SERIES, etag='"server-2"')
    with pytest.raises(Refused, match="etag_conflict"):
        update_event(calendar, "timed-1", _renamed(), expected_etag='"user-1"')
    assert not calendar.event.saved


def test_update_proceeds_when_etag_matches() -> None:
    calendar = FakeCalendar(TIMED_SERIES, etag='"same"')
    update_event(calendar, "timed-1", _renamed(), expected_etag='"same"')
    assert calendar.event.saved


def test_update_skips_check_without_expected_etag() -> None:
    calendar = FakeCalendar(TIMED_SERIES, etag='"server-2"')
    update_event(calendar, "timed-1", _renamed())
    assert calendar.event.saved


def test_delete_conflict_when_etag_changed() -> None:
    calendar = FakeCalendar(TIMED_SERIES, etag='"server-2"')
    with pytest.raises(Refused, match="etag_conflict"):
        delete_event(calendar, "timed-1", expected_etag='"user-1"')
    assert not calendar.event.deleted


def test_update_proceeds_when_server_returns_no_etag() -> None:
    calendar = FakeCalendar(TIMED_SERIES, etag=None)
    update_event(calendar, "timed-1", _renamed(), expected_etag='"stale"')
    assert calendar.event.saved


def test_split_keeps_each_excluded_date_on_its_own_side() -> None:
    calendar = FakeCalendar(DATED_SERIES)

    update_event(
        calendar,
        "dated-1",
        {"summary": "Onwards"},
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
    )

    head = _master(calendar.event.stored())
    tail = _only_vevent(calendar.created[0].data)
    assert _exdates(head) == [datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]
    assert _exdates(tail) == [datetime(2026, 7, 27, 9, 0, tzinfo=UTC)]


def test_delete_this_and_future_drops_the_excluded_dates_after_the_cut() -> None:
    calendar = FakeCalendar(DATED_SERIES)

    delete_event(
        calendar, "dated-1", recurrence_id=THIRD_OCCURRENCE, this_and_future=True
    )

    head = _master(calendar.event.stored())
    assert _exdates(head) == [datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]


def test_splitting_at_an_overridden_occurrence_does_not_leave_it_behind() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Onwards"},
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    head = ICalendar.from_ical(calendar.event.data)
    tail = _only_vevent(calendar.created[0].data)
    assert _overrides(head) == []
    assert tail["DTSTART"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)


def test_splitting_twice_does_not_clone_the_tail_again() -> None:
    calendar = FakeCalendar(TIMED_SERIES)
    for _ in range(2):
        update_event(
            calendar,
            "timed-1",
            {"summary": "Onwards"},
            recurrence_id=THIRD_OCCURRENCE,
            this_and_future=True,
        )

    assert len(calendar.created) == 1


def test_split_keeps_the_tail_when_the_head_cannot_be_re_read() -> None:
    from caldav.davclient import requests

    calendar = FakeCalendar(
        TIMED_SERIES,
        save_error=requests.Timeout("boom"),
        refetch_error=requests.ConnectionError("still down"),
    )
    with pytest.raises(requests.Timeout):
        update_event(
            calendar,
            "timed-1",
            {"summary": "New rhythm"},
            recurrence_id=SECOND_OCCURRENCE,
            this_and_future=True,
        )

    assert not calendar.created[0].deleted


def test_a_split_made_again_overwrites_the_tail_the_failed_one_left() -> None:
    from caldav.davclient import requests

    calendar = FakeCalendar(
        TIMED_SERIES,
        save_error=requests.Timeout("boom"),
        refetch_error=requests.ConnectionError("still down"),
    )
    with pytest.raises(requests.Timeout):
        update_event(
            calendar,
            "timed-1",
            {"summary": "New rhythm"},
            recurrence_id=SECOND_OCCURRENCE,
            this_and_future=True,
        )
    calendar.event = FakeEvent(TIMED_SERIES)
    calendar._refetch_error = None

    update_event(
        calendar,
        "timed-1",
        {"summary": "New rhythm"},
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    [tail] = calendar.created
    assert _only_vevent(tail.data)["SUMMARY"] == "New rhythm"
    assert "UNTIL" in _master(calendar.event.stored())["RRULE"]


def test_renaming_a_zoned_series_leaves_its_anchor_alone() -> None:
    calendar = FakeCalendar(TZID_SERIES)

    update_event(calendar, "tz-1", {"summary": "Renamed"})

    master = _master(calendar.event.stored())
    assert master["DTSTART"].params.get("TZID") == "Europe/Berlin"
    assert master["DTSTART"].dt.hour == 9


def test_renaming_a_floating_series_leaves_it_floating() -> None:
    calendar = FakeCalendar(FLOATING_SERIES)

    update_event(calendar, "float-1", {"summary": "Renamed"})

    master = _master(calendar.event.stored())
    assert master["DTSTART"].dt.tzinfo is None
    assert master["DTSTART"].dt == datetime(2026, 7, 6, 9, 0)


def test_the_same_instant_in_another_zone_does_not_re_anchor() -> None:
    calendar = FakeCalendar(TZID_SERIES)

    # 09:00 Europe/Berlin in July is 07:00 UTC.
    update_event(
        calendar,
        "tz-1",
        {"dtstart": datetime(2026, 7, 6, 7, 0, tzinfo=UTC)},
    )

    assert _master(calendar.event.stored())["DTSTART"].params.get("TZID") == (
        "Europe/Berlin"
    )


@pytest.mark.parametrize(
    ("series", "uid", "recurrence_id", "expected"),
    [
        (TIMED_SERIES, "timed-1", THIRD_OCCURRENCE, datetime(2026, 7, 20, 9, 0)),
        (
            FLOATING_SERIES,
            "float-1",
            "2026-07-20 09:00:00",
            datetime(2026, 7, 20, 9, 0),
        ),
        (TZID_SERIES, "tz-1", "2026-07-20 07:00:00+00:00", datetime(2026, 7, 20, 9, 0)),
    ],
)
def test_a_new_override_sits_on_its_own_occurrence(
    series, uid, recurrence_id, expected
) -> None:
    calendar = FakeCalendar(series)

    update_event(
        calendar, uid, {"summary": "Renamed once"}, recurrence_id=recurrence_id
    )

    override = _overrides(calendar.event.stored())[0]
    assert override["DTSTART"].dt.replace(tzinfo=None) == expected
    assert override["DTEND"].dt.replace(tzinfo=None) == expected.replace(hour=10)


def test_a_new_all_day_override_keeps_its_length() -> None:
    calendar = FakeCalendar(ALL_DAY_SERIES)

    update_event(
        calendar, "allday-1", {"summary": "Renamed once"}, recurrence_id="2026-07-20"
    )

    override = _overrides(calendar.event.stored())[0]
    assert override["DTSTART"].dt == date(2026, 7, 20)
    assert override["DTEND"].dt == date(2026, 7, 21)


def test_a_named_start_still_wins_over_the_occurrence() -> None:
    calendar = FakeCalendar(TIMED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Moved",
            "dtstart": datetime(2026, 7, 20, 14, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 20, 15, 30, tzinfo=UTC),
        },
        recurrence_id=THIRD_OCCURRENCE,
    )

    override = _overrides(calendar.event.stored())[0]
    assert override["DTSTART"].dt == datetime(2026, 7, 20, 14, 0, tzinfo=UTC)
    assert override["DTEND"].dt == datetime(2026, 7, 20, 15, 30, tzinfo=UTC)


def test_splitting_without_a_start_anchors_the_tail_on_the_occurrence() -> None:
    calendar = FakeCalendar(TIMED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Onwards"},
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
    )

    tail = _only_vevent(calendar.created[0].data)
    assert tail["DTSTART"].dt == datetime(2026, 7, 20, 9, 0, tzinfo=UTC)
    assert tail["DTEND"].dt == datetime(2026, 7, 20, 10, 0, tzinfo=UTC)


def test_an_rrule_is_never_written_onto_a_single_occurrence() -> None:
    calendar = FakeCalendar(TIMED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Renamed once", "rrule": "FREQ=DAILY"},
        recurrence_id=THIRD_OCCURRENCE,
    )

    assert "RRULE" not in _overrides(calendar.event.stored())[0]


def test_naming_one_side_of_a_timed_event_cannot_make_it_half_all_day() -> None:
    calendar = FakeCalendar(SINGLE_EVENT)

    with pytest.raises(Refused, match="mixed_time_types"):
        update_event(calendar, "single-1", {"dtstart": date(2026, 7, 8)})

    assert not calendar.event.saved


def test_an_end_before_its_start_is_refused() -> None:
    calendar = FakeCalendar(SINGLE_EVENT)

    with pytest.raises(Refused, match="end_before_start"):
        update_event(
            calendar, "single-1", {"dtend": datetime(2026, 7, 6, 8, 0, tzinfo=UTC)}
        )

    assert not calendar.event.saved


def test_an_absent_field_is_left_alone_and_an_explicit_none_clears_it() -> None:
    calendar = FakeCalendar(DETAILED_SERIES)

    update_event(calendar, "detailed-1", {"summary": "Renamed", "location": None})

    master = _master(calendar.event.stored())
    assert master["SUMMARY"] == "Renamed"
    assert "LOCATION" not in master
    assert master["DESCRIPTION"] == "Daily sync"


def test_a_timed_series_becomes_all_day_with_its_exceptions() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE_AND_EXDATE)

    update_event(
        calendar, "timed-1", {"dtstart": date(2026, 7, 6), "dtend": date(2026, 7, 7)}
    )

    stored = calendar.event.stored()
    master = _master(stored)
    assert master["DTSTART"].dt == date(2026, 7, 6)
    assert master["DTEND"].dt == date(2026, 7, 7)
    assert _exdates(master) == [date(2026, 7, 20)]
    assert "EXDATE;VALUE=DATE:20260720" in calendar.event.data
    [override] = _overrides(stored)
    assert override["RECURRENCE-ID"].dt == date(2026, 7, 13)
    assert override["DTSTART"].dt == date(2026, 7, 13)
    assert override["DTEND"].dt == date(2026, 7, 14)
    assert override["SUMMARY"] == "Standup moved"


def test_an_occurrence_moved_earlier_keeps_its_day_once_the_series_is_all_day() -> None:
    calendar = FakeCalendar(
        SERIES_WITH_OVERRIDE.replace("T110000Z", "T080000Z").replace(
            "T120000Z", "T090000Z"
        )
    )

    update_event(
        calendar,
        "timed-1",
        {"dtstart": date(2026, 7, 6), "dtend": date(2026, 7, 7)},
    )

    [moved] = _overrides(calendar.event.stored())
    assert moved["DTSTART"].dt == date(2026, 7, 13)
    assert moved["RECURRENCE-ID"].dt == date(2026, 7, 13)


def test_an_all_day_series_becomes_timed_with_its_excluded_days() -> None:
    calendar = FakeCalendar(ALL_DAY_DATED_SERIES)
    start = datetime(2026, 7, 6, 9, 0, tzinfo=BERLIN)

    update_event(
        calendar,
        "allday-dated-1",
        {"dtstart": start, "dtend": start + timedelta(hours=1)},
    )

    master = _master(calendar.event.stored())
    assert master["DTSTART"].dt == start
    assert str(master["DTSTART"].dt.tzinfo) == "Europe/Berlin"
    assert _exdates(master) == [
        datetime(2026, 7, 13, 9, 0, tzinfo=BERLIN),
        datetime(2026, 7, 27, 9, 0, tzinfo=BERLIN),
    ]
    assert "VALUE=DATE" not in calendar.event.data


def test_a_respelled_rule_keeps_the_exceptions_of_a_series_made_all_day() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE_AND_EXDATE)

    update_event(
        calendar,
        "timed-1",
        {
            "dtstart": date(2026, 7, 6),
            "dtend": date(2026, 7, 7),
            "rrule": "FREQ=WEEKLY;BYDAY=MO",
        },
    )

    stored = calendar.event.stored()
    assert _exdates(_master(stored)) == [date(2026, 7, 20)]
    assert [item["RECURRENCE-ID"].dt for item in _overrides(stored)] == [
        date(2026, 7, 13)
    ]


def test_the_end_of_a_rule_follows_a_series_made_all_day() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace("FREQ=WEEKLY", "FREQ=WEEKLY;UNTIL=20260727T090000Z")
    )

    update_event(
        calendar, "timed-1", {"dtstart": date(2026, 7, 6), "dtend": date(2026, 7, 7)}
    )

    rule = _master(calendar.event.stored())["RRULE"]
    assert rule["UNTIL"] == [date(2026, 7, 27)]


def test_the_end_of_a_rule_follows_a_series_made_timed() -> None:
    calendar = FakeCalendar(
        ALL_DAY_SERIES.replace("FREQ=DAILY", "FREQ=DAILY;UNTIL=20260710")
    )
    start = datetime(2026, 7, 6, 9, 0, tzinfo=BERLIN)

    update_event(
        calendar, "allday-1", {"dtstart": start, "dtend": start + timedelta(hours=1)}
    )

    rule = _master(calendar.event.stored())["RRULE"]
    assert rule["UNTIL"] == [datetime(2026, 7, 10, 7, 0, tzinfo=UTC)]


def test_one_occurrence_of_a_timed_series_can_be_made_all_day() -> None:
    """Its RECURRENCE-ID still names the slot the way the series is written."""
    calendar = FakeCalendar(TIMED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {"dtstart": date(2026, 7, 13), "dtend": date(2026, 7, 14)},
        recurrence_id=SECOND_OCCURRENCE,
    )

    stored = calendar.event.stored()
    [override] = _overrides(stored)
    assert override["RECURRENCE-ID"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    assert override["DTSTART"].dt == date(2026, 7, 13)
    assert override["DTEND"].dt == date(2026, 7, 14)
    assert _master(stored)["DTSTART"].dt == datetime(2026, 7, 6, 9, 0, tzinfo=UTC)


def test_a_series_can_be_made_all_day_from_one_occurrence_onwards() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "RRULE:FREQ=WEEKLY", "RRULE:FREQ=WEEKLY\nEXDATE:20260727T090000Z"
        )
    )

    update_event(
        calendar,
        "timed-1",
        {"dtstart": date(2026, 7, 20), "dtend": date(2026, 7, 21)},
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
    )

    head = _master(calendar.event.stored())
    assert head["DTSTART"].dt == datetime(2026, 7, 6, 9, 0, tzinfo=UTC)
    assert head["RRULE"]["UNTIL"] == [datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]
    tail = _only_vevent(calendar.created[0].data)
    assert tail["DTSTART"].dt == date(2026, 7, 20)
    assert tail["DTEND"].dt == date(2026, 7, 21)
    assert _exdates(tail) == [date(2026, 7, 27)]


def test_an_exception_at_the_split_follows_a_tail_made_all_day() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE)

    update_event(
        calendar,
        "timed-1",
        {"dtstart": date(2026, 7, 13), "dtend": date(2026, 7, 14)},
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    tail = ICalendar.from_ical(calendar.created[0].data)
    assert _master(tail)["DTSTART"].dt == date(2026, 7, 13)
    [override] = _overrides(tail)
    assert override["RECURRENCE-ID"].dt == date(2026, 7, 13)
    assert override["DTSTART"].dt == date(2026, 7, 13)
    assert override["DTEND"].dt == date(2026, 7, 14)


def test_a_series_moved_to_another_zone_keeps_its_wall_clock() -> None:
    """In the last week of October Berlin has left summer time and New York has
    not, so the occurrence excluded there is another instant in the new zone."""
    calendar = FakeCalendar(
        TZID_SERIES.replace(
            "RRULE:FREQ=WEEKLY",
            "RRULE:FREQ=WEEKLY\nEXDATE;TZID=Europe/Berlin:20261026T090000",
        )
    )

    update_event(calendar, "tz-1", {"time_zone": NEW_YORK})

    master = _master(calendar.event.stored())
    assert master["DTSTART"].dt == datetime(2026, 7, 6, 9, 0, tzinfo=BERLIN)
    assert str(master["DTSTART"].dt.tzinfo) == "America/New_York"
    assert master["DTEND"].dt == datetime(2026, 7, 6, 10, 0, tzinfo=BERLIN)
    [excluded] = _exdates(master)
    assert excluded.replace(tzinfo=None) == datetime(2026, 10, 26, 3, 0)
    assert str(excluded.tzinfo) == "America/New_York"


def test_a_start_given_beside_a_zone_is_written_in_that_zone() -> None:
    calendar = FakeCalendar(SINGLE_EVENT)
    start = datetime(2026, 7, 6, 9, 0, tzinfo=NEW_YORK)

    update_event(
        calendar,
        "single-1",
        {
            "dtstart": start,
            "dtend": start + timedelta(hours=1),
            "time_zone": NEW_YORK,
        },
    )

    assert "DTSTART;TZID=America/New_York:20260706T090000" in calendar.event.data
    assert "DTEND;TZID=America/New_York:20260706T100000" in calendar.event.data


def test_a_single_event_can_be_switched_to_all_day() -> None:
    calendar = FakeCalendar(SINGLE_EVENT)

    update_event(
        calendar, "single-1", {"dtstart": date(2026, 7, 6), "dtend": date(2026, 7, 7)}
    )

    assert _only_vevent(calendar.event.data)["DTSTART"].dt == date(2026, 7, 6)


def test_renaming_a_whole_series_keeps_its_overrides_and_exdates() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE_AND_EXDATE)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Daily sync",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY",
        },
    )

    stored = calendar.event.stored()
    master = _master(stored)
    assert master["SUMMARY"] == "Daily sync"
    assert [str(item["RECURRENCE-ID"].dt) for item in _overrides(stored)] == [
        "2026-07-13 09:00:00+00:00"
    ]
    assert _exdates(master) == [datetime(2026, 7, 20, 9, 0, tzinfo=UTC)]


BOUNDED_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY;UNTIL=20260803T090000Z
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""


def test_moving_a_split_later_carries_until_with_it() -> None:
    calendar = FakeCalendar(BOUNDED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 14, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 14, 10, 0, tzinfo=UTC),
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    tail = _only_vevent(calendar.created[0].data)
    assert tail["RRULE"]["UNTIL"] == [datetime(2026, 8, 4, 9, 0, tzinfo=UTC)]


def test_two_splits_of_one_series_do_not_collide_on_the_tail() -> None:
    def split(calendar, occurrence: str, start: datetime) -> str:
        update_event(
            calendar,
            "timed-1",
            {
                "summary": "Tail",
                "dtstart": start,
                "dtend": start + timedelta(hours=1),
            },
            recurrence_id=occurrence,
            this_and_future=True,
        )
        return str(_only_vevent(calendar.created[-1].data)["UID"])

    second = split(
        FakeCalendar(TIMED_SERIES),
        SECOND_OCCURRENCE,
        datetime(2026, 7, 13, 9, 0, tzinfo=UTC),
    )
    third = split(
        FakeCalendar(TIMED_SERIES),
        THIRD_OCCURRENCE,
        datetime(2026, 7, 20, 9, 0, tzinfo=UTC),
    )

    # RFC 4791 allows one UID per object.
    assert second != third
    assert second.startswith("timed-1-")


ALL_DAY_SERIES_UNTIL_IN_UTC = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:utc-until-1
DTSTAMP:20260101T000000Z
DTSTART;VALUE=DATE:20260706
DTEND;VALUE=DATE:20260707
RRULE:FREQ=WEEKLY;UNTIL=20260831T215959Z
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""


def test_deleting_from_an_all_day_series_bounded_in_utc() -> None:
    calendar = FakeCalendar(ALL_DAY_SERIES_UNTIL_IN_UTC)

    delete_event(calendar, "utc-until-1", "2026-07-13")

    assert _exdates(_master(calendar.event.stored())) == [date(2026, 7, 13)]


def test_updating_one_occurrence_of_a_series_bounded_in_utc() -> None:
    calendar = FakeCalendar(ALL_DAY_SERIES_UNTIL_IN_UTC)

    update_event(
        calendar, "utc-until-1", {"summary": "Moved"}, recurrence_id="2026-07-13"
    )

    overrides = _overrides(calendar.event.stored())
    assert str(overrides[0]["SUMMARY"]) == "Moved"


def test_splitting_a_series_bounded_in_utc() -> None:
    calendar = FakeCalendar(ALL_DAY_SERIES_UNTIL_IN_UTC)

    update_event(
        calendar,
        "utc-until-1",
        {"summary": "Later"},
        recurrence_id="2026-07-20",
        this_and_future=True,
    )

    assert calendar.created


EXCLUDED_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:excluded-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY
EXDATE:20260713T090000Z
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

DATED_MASTER = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:dated-2
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY
EXDATE:20260727T090000Z
SEQUENCE:8
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

ORPHAN_ONLY_OBJECT = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:orphan-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260713T090000Z
DTSTART:20260713T110000Z
DTEND:20260713T120000Z
SUMMARY:Moved once
END:VEVENT
BEGIN:VEVENT
UID:orphan-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260720T090000Z
DTSTART:20260720T110000Z
DTEND:20260720T120000Z
SUMMARY:Moved twice
END:VEVENT
END:VCALENDAR
"""


def test_an_excluded_occurrence_cannot_be_updated() -> None:
    # An override for an EXDATEd slot is hidden by that same EXDATE.
    calendar = FakeCalendar(EXCLUDED_SERIES)

    with pytest.raises(Refused, match="occurrence_not_found"):
        update_event(
            calendar,
            "excluded-1",
            {"summary": "Resurrected"},
            recurrence_id="2026-07-13 09:00:00+00:00",
        )


def test_a_new_override_does_not_inherit_the_dates_of_its_series() -> None:
    calendar = FakeCalendar(DATED_MASTER)

    update_event(
        calendar, "dated-2", {"summary": "Moved"}, recurrence_id=SECOND_OCCURRENCE
    )

    override = _overrides(calendar.event.stored())[0]
    assert "RRULE" not in override
    assert "EXDATE" not in override


def test_a_new_override_goes_on_from_the_sequence_of_its_series() -> None:
    """RFC 5546 2.1.4: an attendee holds the instance at the series' SEQUENCE and
    takes a lower one for stale."""
    calendar = FakeCalendar(DATED_MASTER.replace("SEQUENCE:8", "SEQUENCE:5"))

    update_event(
        calendar, "dated-2", {"summary": "Moved"}, recurrence_id=SECOND_OCCURRENCE
    )

    override = _overrides(calendar.event.stored())[0]
    assert int(override["SEQUENCE"]) == 6


def test_an_orphan_object_refuses_an_occurrence_it_does_not_hold() -> None:
    calendar = FakeCalendar(ORPHAN_ONLY_OBJECT)

    with pytest.raises(Refused, match="occurrence_not_found"):
        update_event(
            calendar,
            "orphan-1",
            {"summary": "Again"},
            recurrence_id="2026-07-13 11:00:00+00:00",
        )

    assert not calendar.event.saved


def test_this_and_future_on_an_orphan_object_is_refused() -> None:
    calendar = FakeCalendar(ORPHAN_ONLY_OBJECT)

    with pytest.raises(Refused, match="not_recurring"):
        update_event(
            calendar,
            "orphan-1",
            {"summary": "Later"},
            recurrence_id="2026-07-20 09:00:00+00:00",
            this_and_future=True,
        )


def test_editing_a_series_on_an_orphan_object_does_not_empty_it() -> None:
    lone = ICalendar.from_ical(ORPHAN_ONLY_OBJECT)
    for component in lone.walk("VEVENT")[1:]:
        lone.subcomponents.remove(component)
    calendar = FakeCalendar(lone.to_ical().decode("utf-8"))

    update_event(
        calendar,
        "orphan-1",
        {
            "summary": "Renamed",
            "dtstart": datetime(2026, 7, 13, 12, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 13, 0, tzinfo=UTC),
        },
    )

    remaining = calendar.event.stored().walk("VEVENT")
    assert len(remaining) == 1
    assert str(remaining[0]["SUMMARY"]) == "Renamed"


RELATED_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:related-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY
RELATED-TO:parent-uid
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

DURATION_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:duration-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DURATION:PT1H
RRULE:FREQ=WEEKLY
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""


DATE_PAST_THE_END = """BEGIN:VEVENT
UID:ends-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260810T090000Z
DTSTART:20260811T090000Z
DTEND:20260811T100000Z
SUMMARY:Standup
END:VEVENT
"""


def _with_a_date_past_the_end() -> FakeCalendar:
    end = "END:VCALENDAR"
    return FakeCalendar(
        ENDS_ON_CUT_SERIES.replace(end, f"{DATE_PAST_THE_END}{end}"),
    )


def test_a_cut_past_the_rules_own_end_leaves_until_alone() -> None:
    calendar = _with_a_date_past_the_end()

    delete_event(
        calendar,
        "ends-1",
        recurrence_id="2026-08-10 09:00:00+00:00",
        this_and_future=True,
    )

    (series,) = calendar.event.stored().walk("VEVENT")
    assert series["RRULE"]["UNTIL"][0] == datetime(2026, 7, 20, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize("day", ["2026-07-27", "2026-08-10"])
@pytest.mark.parametrize("end", ["UNTIL=20260720T090000Z", "COUNT=3"])
@pytest.mark.parametrize("delete", [False, True])
def test_a_date_past_the_end_of_a_series_is_refused(
    day: str, end: str, delete: bool
) -> None:
    ics = ENDS_ON_CUT_SERIES.replace("UNTIL=20260720T090000Z", end)
    calendar = FakeCalendar(ics)
    before = calendar.event.data

    with pytest.raises(Refused) as raised:
        if delete:
            delete_event(calendar, "ends-1", f"{day} 09:00:00+00:00", True)
        else:
            changes = {"summary": "Later"}
            update_event(calendar, "ends-1", changes, f"{day} 09:00:00+00:00", True)

    assert raised.value.key == "occurrence_not_found"
    assert (calendar.event.data, calendar.created) == (before, [])


def test_a_changed_date_past_the_end_of_the_rule_starts_no_series() -> None:
    calendar = _with_a_date_past_the_end()

    with pytest.raises(Refused, match="occurrence_not_found"):
        update_event(
            calendar,
            "ends-1",
            {"summary": "Later"},
            "2026-08-10 09:00:00+00:00",
            True,
        )

    assert not calendar.created


ENDS_ON_CUT_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:ends-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY;UNTIL=20260720T090000Z
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""


def test_a_cut_on_the_series_own_last_occurrence_still_removes_it() -> None:
    calendar = FakeCalendar(ENDS_ON_CUT_SERIES)

    delete_event(
        calendar, "ends-1", recurrence_id=THIRD_OCCURRENCE, this_and_future=True
    )

    rrule = _master(calendar.event.stored())["RRULE"]
    assert rrule["UNTIL"][0] < datetime(2026, 7, 20, 9, 0, tzinfo=UTC)


def test_an_all_day_series_gets_a_date_exdate_from_a_timed_recurrence_id() -> None:
    # RFC 5545 makes EXDATE share DTSTART's value type, and strict servers reject
    # the whole object otherwise.
    calendar = FakeCalendar(ALL_DAY_SERIES)

    delete_event(calendar, "allday-1", recurrence_id="2026-07-08 00:00:00+00:00")

    assert _exdates(_master(calendar.event.stored())) == [date(2026, 7, 8)]


def test_a_split_off_tail_keeps_its_relation_and_writes_nowhere_else() -> None:
    calendar = FakeCalendar(RELATED_SERIES)

    update_event(
        calendar,
        "related-1",
        {"summary": "Later"},
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
    )

    [tail] = calendar.created
    assert "RELATED-TO" in _master(tail.stored())


HOURLY_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:hourly-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T093000Z
RRULE:FREQ=HOURLY;INTERVAL=4
SUMMARY:Check in
END:VEVENT
END:VCALENDAR
"""


def test_two_splits_on_one_day_do_not_share_a_tail_uid() -> None:
    first = FakeCalendar(HOURLY_SERIES)
    update_event(
        first,
        "hourly-1",
        {"summary": "A"},
        recurrence_id="2026-07-06 13:00:00+00:00",
        this_and_future=True,
    )
    second = FakeCalendar(HOURLY_SERIES)
    update_event(
        second,
        "hourly-1",
        {"summary": "B"},
        recurrence_id="2026-07-06 17:00:00+00:00",
        this_and_future=True,
    )

    assert str(_master(first.created[0].stored())["UID"]) != str(
        _master(second.created[0].stored())["UID"]
    )


def test_a_split_of_a_series_repeating_within_a_day_ends_the_head_before_it() -> None:
    calendar = FakeCalendar(HOURLY_SERIES)

    update_event(
        calendar,
        "hourly-1",
        {"summary": "Later"},
        recurrence_id="2026-07-06 13:00:00+00:00",
        this_and_future=True,
    )

    [until] = _master(calendar.event.stored())["RRULE"]["UNTIL"]
    assert until < datetime(2026, 7, 6, 13, 0, tzinfo=UTC)


def test_writing_an_end_removes_a_duration_the_server_had() -> None:
    # RFC 5545 forbids DTEND and DURATION together.
    calendar = FakeCalendar(DURATION_SERIES)

    update_event(
        calendar,
        "duration-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
        },
    )

    stored = _master(calendar.event.stored())
    assert "DURATION" not in stored
    assert "DTEND" in stored


NIGHT_JOB_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:dst-1
DTSTAMP:20260101T000000Z
DTSTART;TZID=Europe/Berlin:20260301T023000
DTEND;TZID=Europe/Berlin:20260301T033000
RRULE:FREQ=WEEKLY
SUMMARY:Nightly job
END:VEVENT
END:VCALENDAR
"""


@pytest.mark.parametrize(
    ("moment", "recurrence_id"),
    [
        ("spring gap", "2026-03-29T03:30:00+02:00"),
        ("autumn fold", "2026-10-25T02:30:00+02:00"),
        ("plain week", "2026-03-22T02:30:00+01:00"),
    ],
)
def test_an_occurrence_on_a_dst_boundary_can_still_be_edited(
    moment: str, recurrence_id: str
) -> None:
    """PEP 495 makes a gap or fold compare unequal across zones, instants aside."""
    calendar = FakeCalendar(NIGHT_JOB_SERIES)

    update_event(calendar, "dst-1", {"summary": "Renamed"}, recurrence_id=recurrence_id)

    overrides = _overrides(calendar.event.stored())
    assert [str(item["SUMMARY"]) for item in overrides] == ["Renamed"], moment


@pytest.mark.parametrize("hour", [7, 11])
def test_a_start_named_on_its_own_takes_the_end_with_it(hour: int) -> None:
    calendar = FakeCalendar(TIMED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {"dtstart": datetime(2026, 7, 6, hour, 0, tzinfo=UTC)},
    )

    master = _master(calendar.event.stored())
    assert master["DTSTART"].dt == datetime(2026, 7, 6, hour, 0, tzinfo=UTC)
    assert master["DTEND"].dt == datetime(2026, 7, 6, hour + 1, 0, tzinfo=UTC)


def test_a_start_named_on_its_own_moves_one_occurrence_whole() -> None:
    calendar = FakeCalendar(TIMED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {"dtstart": datetime(2026, 7, 13, 11, 0, tzinfo=UTC)},
        recurrence_id=SECOND_OCCURRENCE,
    )

    override = _overrides(calendar.event.stored())[0]
    assert override["DTSTART"].dt == datetime(2026, 7, 13, 11, 0, tzinfo=UTC)
    assert override["DTEND"].dt == datetime(2026, 7, 13, 12, 0, tzinfo=UTC)


def test_a_rule_is_refused_on_an_object_that_holds_only_detached_instances() -> None:
    calendar = FakeCalendar(ORPHAN_OVERRIDES)

    with pytest.raises(Refused) as refusal:
        update_event(calendar, "timed-1", {"rrule": "FREQ=DAILY;COUNT=3"})

    assert refusal.value.key == "not_recurring"
    assert not calendar.event.saved


def test_editing_one_occurrence_leaves_the_series_version_alone() -> None:
    """RFC 5546: a SEQUENCE bump on the master announces a new whole series."""
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE)
    before = int(_master(calendar.event.stored()).get("SEQUENCE", 0))

    update_event(
        calendar, "timed-1", {"summary": "Renamed"}, recurrence_id=SECOND_OCCURRENCE
    )

    stored = calendar.event.stored()
    assert int(_master(stored).get("SEQUENCE", 0)) == before
    assert int(_overrides(stored)[0]["SEQUENCE"]) == 1


TODO_AHEAD_OF_EVENT = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VTODO
UID:mixed-1
DTSTAMP:20260101T000000Z
SUMMARY:File the contract
SEQUENCE:5
END:VTODO
BEGIN:VEVENT
UID:mixed-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
SUMMARY:Contract review
SEQUENCE:2
END:VEVENT
END:VCALENDAR
"""


def test_an_edit_moves_the_version_of_the_component_it_touched() -> None:
    """caldav bumps the SEQUENCE of the first component that is not a timezone, and
    a VTODO may sit ahead of the VEVENT under the same uid."""
    calendar = FakeCalendar(TODO_AHEAD_OF_EVENT)

    update_event(calendar, "mixed-1", {"summary": "Renamed"})

    stored = calendar.event.stored()
    vevent = next(item for item in stored.walk("VEVENT"))
    vtodo = next(item for item in stored.walk("VTODO"))
    assert int(vevent["SEQUENCE"]) == 3
    assert int(vtodo["SEQUENCE"]) == 5


TAIL_OVERRIDE_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:o-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY;COUNT=8
SUMMARY:Standup
END:VEVENT
BEGIN:VEVENT
UID:o-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260803T090000Z
DTSTART:20260803T140000Z
DTEND:20260803T150000Z
SUMMARY:Standup, moved
END:VEVENT
END:VCALENDAR
"""


def test_a_split_carries_an_exception_that_falls_in_the_tail() -> None:
    calendar = FakeCalendar(TAIL_OVERRIDE_SERIES)

    update_event(
        calendar,
        "o-1",
        {"summary": "Onwards"},
        recurrence_id="2026-07-20T09:00:00+00:00",
        this_and_future=True,
    )

    assert _overrides(ICalendar.from_ical(calendar.event.data)) == []
    tail = ICalendar.from_ical(calendar.created[0].data)
    moved = _overrides(tail)
    assert [str(item["SUMMARY"]) for item in moved] == ["Standup, moved"]
    assert str(moved[0]["UID"]) == str(_master(tail)["UID"])
    assert moved[0]["DTSTART"].dt == datetime(2026, 8, 3, 14, 0, tzinfo=UTC)


def test_a_moved_split_takes_its_carried_exception_along() -> None:
    calendar = FakeCalendar(TAIL_OVERRIDE_SERIES)

    update_event(
        calendar,
        "o-1",
        {
            "dtstart": datetime(2026, 7, 20, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 20, 12, 0, tzinfo=UTC),
        },
        recurrence_id="2026-07-20T09:00:00+00:00",
        this_and_future=True,
    )

    moved = _overrides(ICalendar.from_ical(calendar.created[0].data))[0]
    assert moved["RECURRENCE-ID"].dt == datetime(2026, 8, 3, 11, 0, tzinfo=UTC)
    assert moved["DTSTART"].dt == datetime(2026, 8, 3, 16, 0, tzinfo=UTC)


def test_a_split_that_replaces_the_rule_drops_the_exceptions() -> None:
    calendar = FakeCalendar(TAIL_OVERRIDE_SERIES)

    update_event(
        calendar,
        "o-1",
        {"rrule": "FREQ=DAILY;COUNT=4"},
        recurrence_id="2026-07-20T09:00:00+00:00",
        this_and_future=True,
    )

    assert _overrides(ICalendar.from_ical(calendar.created[0].data)) == []


@pytest.fixture
def berlin():
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo("Europe/Berlin"))
    yield
    dt_util.set_default_time_zone(previous)


def test_a_floating_series_is_written_in_the_local_wall_clock(berlin) -> None:
    """A value without a zone means local time, not UTC."""
    calendar = FakeCalendar(FLOATING_SERIES)

    update_event(
        calendar,
        "float-1",
        {
            "dtstart": datetime(2026, 7, 6, 15, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 16, 0, tzinfo=UTC),
        },
    )

    master = _master(calendar.event.stored())
    assert master["DTSTART"].dt == datetime(2026, 7, 6, 17, 0)
    assert master["DTSTART"].dt.tzinfo is None


def test_an_occurrence_of_a_floating_series_is_found_by_its_local_time(
    berlin,
) -> None:
    calendar = FakeCalendar(FLOATING_SERIES)

    delete_event(calendar, "float-1", recurrence_id="2026-07-13T09:00:00")

    assert _exdates(_master(calendar.event.stored())) == [datetime(2026, 7, 13, 9, 0)]


def test_an_all_day_override_keeps_the_date_value_type(berlin) -> None:
    """A RECURRENCE-ID that gains a time no longer names a slot of the series."""
    calendar = FakeCalendar(ALL_DAY_SERIES)

    update_event(
        calendar, "allday-1", {"summary": "Renamed"}, recurrence_id="2026-07-08"
    )

    override = _overrides(calendar.event.stored())[0]
    assert override["RECURRENCE-ID"].dt == date(2026, 7, 8)


def test_a_zero_length_event_is_allowed(berlin) -> None:
    """RFC 5545 permits DTEND == DTSTART; servers store them."""
    calendar = FakeCalendar(TIMED_SERIES)
    moment = datetime(2026, 7, 6, 9, 0, tzinfo=UTC)

    update_event(calendar, "timed-1", {"dtstart": moment, "dtend": moment})

    master = _master(calendar.event.stored())
    assert master["DTEND"].dt == master["DTSTART"].dt


def test_a_floating_occurrence_is_matched_against_a_zoned_recurrence_id(
    berlin,
) -> None:
    """The frontend sends an aware id; a floating series means local time."""
    calendar = FakeCalendar(FLOATING_SERIES)

    delete_event(calendar, "float-1", recurrence_id="2026-07-13T07:00:00+00:00")

    assert _exdates(_master(calendar.event.stored())) == [datetime(2026, 7, 13, 9, 0)]


ZONED_FLOATING_UNTIL = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:until-1
DTSTAMP:20260101T000000Z
DTSTART;TZID=Europe/Berlin:20260706T090000
DTEND;TZID=Europe/Berlin:20260706T100000
RRULE:FREQ=WEEKLY;UNTIL=20260720T080000
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""


def test_an_until_without_a_zone_is_read_in_utc(berlin) -> None:
    """RFC 5545 3.3.10 gives a zoned start a UTC UNTIL, and the expansion the
    panel is filled from reads one written without a zone that way."""
    calendar = FakeCalendar(ZONED_FLOATING_UNTIL)

    update_event(
        calendar,
        "until-1",
        {"summary": "Onwards"},
        recurrence_id="2026-07-20T09:00:00+02:00",
        this_and_future=True,
    )

    assert str(_master(calendar.created[0].stored())["SUMMARY"]) == "Onwards"


def test_an_occurrence_before_a_floating_until_stays_editable(berlin) -> None:
    calendar = FakeCalendar(ZONED_FLOATING_UNTIL)

    update_event(
        calendar,
        "until-1",
        {"summary": "Renamed"},
        recurrence_id="2026-07-20T09:00:00+02:00",
    )

    override = next(
        v for v in calendar.event.stored().walk("VEVENT") if "RECURRENCE-ID" in v
    )
    assert str(override["SUMMARY"]) == "Renamed"


def test_a_split_tail_puts_the_master_before_the_exceptions_it_carries() -> None:
    """caldav reads the first component that is not a timezone, and finding a
    RECURRENCE-ID there sends it looking up a uid the tail is only creating."""
    later_override_first = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260720T090000Z
DTSTART:20260720T110000Z
DTEND:20260720T120000Z
SUMMARY:Standup moved
END:VEVENT
BEGIN:VEVENT
UID:timed-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""
    calendar = FakeCalendar(later_override_first)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Renamed"},
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    tail = calendar.created[0].stored()
    events = [sub for sub in tail.subcomponents if sub.name == "VEVENT"]
    assert "RECURRENCE-ID" not in events[0]
    assert any("RECURRENCE-ID" in event for event in events[1:])


def test_editing_a_whole_object_of_detached_instances_is_refused() -> None:
    calendar = FakeCalendar(ORPHAN_OVERRIDES)

    with pytest.raises(Refused, match="not_recurring"):
        update_event(
            calendar,
            "timed-1",
            {"dtstart": datetime(2026, 7, 13, 12, 0, tzinfo=UTC)},
        )

    assert not calendar.event.saved


# RFC 5545 3.2.13: from the 13th on, every occurrence runs from 11 to 12 and is
# called "Standup moved".
RANGED_SERIES = SERIES_WITH_OVERRIDE_FIRST.replace(
    "RECURRENCE-ID:20260713T090000Z",
    "RECURRENCE-ID;RANGE=THISANDFUTURE:20260713T090000Z",
)

ADDED_DATE_SERIES = TIMED_SERIES.replace(
    "RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY\nRDATE:20260709T090000Z\n"
)

EARLY_ADDED_DATE_SERIES = TIMED_SERIES.replace(
    "RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY\nRDATE:20260703T090000Z\n"
)

RANGED_ON_FIRST = TIMED_SERIES.replace(
    "END:VCALENDAR",
    "BEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
    "RECURRENCE-ID;RANGE=THISANDFUTURE:20260706T090000Z\n"
    "DTSTART:20260706T110000Z\nDTEND:20260706T120000Z\n"
    "SUMMARY:Standup moved\nEND:VEVENT\nEND:VCALENDAR",
)

ONLY_ADDED_DATES_START_EXCLUDED = TIMED_SERIES.replace(
    "RRULE:FREQ=WEEKLY\n",
    "EXDATE:20260706T090000Z\nRDATE:20260709T090000Z,20260716T090000Z\n",
)

ONLY_ADDED_DATES_START_CANCELED = TIMED_SERIES.replace(
    "RRULE:FREQ=WEEKLY\n", "RDATE:20260709T090000Z,20260716T090000Z\n"
).replace(
    "END:VCALENDAR",
    "BEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
    "RECURRENCE-ID:20260706T090000Z\n"
    "DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\n"
    "STATUS:CANCELLED\nSUMMARY:Standup\nEND:VEVENT\nEND:VCALENDAR",
)


def _write_at(calendar: FakeCalendar, write: str, recurrence_id: str) -> None:
    match write:
        case "edit":
            update_event(
                calendar, "timed-1", {"summary": "Once"}, recurrence_id=recurrence_id
            )
        case "split":
            update_event(
                calendar,
                "timed-1",
                {"summary": "Later"},
                recurrence_id=recurrence_id,
                this_and_future=True,
            )
        case "delete":
            delete_event(calendar, "timed-1", recurrence_id)
        case "cut":
            delete_event(calendar, "timed-1", recurrence_id, this_and_future=True)


@pytest.mark.parametrize("write", ["edit", "split", "delete", "cut"])
@pytest.mark.parametrize(
    ("ics", "recurrence_id", "key"),
    [
        (EARLY_ADDED_DATE_SERIES, FIRST_OCCURRENCE, "event_added_dates_not_kept"),
        (ADDED_DATE_SERIES, "2026-07-09 09:00:00+00:00", "event_added_dates_not_kept"),
        (ADDED_DATE_SERIES, THIRD_OCCURRENCE, "event_added_dates_not_kept"),
        (
            TIMED_SERIES.replace("RRULE:FREQ=WEEKLY\n", "RDATE:20260709T090000Z\n"),
            "2026-07-09 09:00:00+00:00",
            "event_added_dates_not_kept",
        ),
        (RANGED_SERIES, SECOND_OCCURRENCE, "event_ranged_change_not_kept"),
        (RANGED_SERIES, THIRD_OCCURRENCE, "event_ranged_change_not_kept"),
        (RANGED_ON_FIRST, FIRST_OCCURRENCE, "event_ranged_change_not_kept"),
    ],
    ids=[
        "first_after_an_added_date",
        "added_date",
        "added_dates_later",
        "only_added_dates",
        "ranged_on",
        "ranged_under",
        "ranged_on_the_first_date",
    ],
)
def test_a_write_on_an_occurrence_of_data_another_app_added_is_refused(
    ics: str, recurrence_id: str, key: str, write: str
) -> None:
    calendar = FakeCalendar(ics)

    with pytest.raises(Refused) as caught:
        _write_at(calendar, write, recurrence_id)

    assert caught.value.key == key
    assert not calendar.event.saved
    assert not calendar.event.deleted
    assert calendar.created == []


@pytest.mark.parametrize(
    "data",
    [
        {
            "dtstart": datetime(2026, 7, 7, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 7, 10, 0, tzinfo=UTC),
        },
        {
            "dtstart": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
        },
        {"rrule": "FREQ=WEEKLY;COUNT=4"},
        {"rrule": ""},
    ],
    ids=["another_day", "another_time", "another_rule", "no_rule"],
)
@pytest.mark.parametrize(
    ("ics", "key"),
    [
        (ADDED_DATE_SERIES, "event_added_dates_not_kept"),
        (RANGED_SERIES, "event_ranged_change_not_kept"),
    ],
    ids=["added_dates", "ranged"],
)
def test_moving_or_changing_a_series_another_app_added_to_is_refused(
    ics: str, key: str, data: dict
) -> None:
    calendar = FakeCalendar(ics)

    with pytest.raises(Refused) as caught:
        update_event(calendar, "timed-1", data)

    assert caught.value.key == key
    assert not calendar.event.saved


_FIRST_SHOWN = pytest.mark.parametrize(
    ("ics", "recurrence_id"),
    [
        (ADDED_DATE_SERIES, FIRST_OCCURRENCE),
        (EARLY_ADDED_DATE_SERIES, "2026-07-03 09:00:00+00:00"),
        (RANGED_SERIES, FIRST_OCCURRENCE),
        (ONLY_ADDED_DATES_START_EXCLUDED, "2026-07-09 09:00:00+00:00"),
        (ONLY_ADDED_DATES_START_CANCELED, "2026-07-09 09:00:00+00:00"),
    ],
    ids=[
        "added_date_later",
        "added_date_first",
        "ranged",
        "only_added_dates_start_excluded",
        "only_added_dates_start_canceled",
    ],
)


def _date_lines(text: str) -> list[str]:
    return sorted(
        line
        for line in text.splitlines()
        if line.startswith(
            ("DTSTART", "DTEND", "RRULE", "RDATE", "EXDATE", "RECURRENCE-ID")
        )
    )


@_FIRST_SHOWN
def test_the_dialog_renames_a_series_another_app_added_to_from_its_first_date(
    ics: str, recurrence_id: str
) -> None:
    calendar = FakeCalendar(ics)

    _write_at(calendar, "split", recurrence_id)

    assert _master(calendar.event.stored())["SUMMARY"] == "Later"
    assert _date_lines(calendar.event.data) == _date_lines(ics)
    assert calendar.created == []


def test_the_dialog_renames_a_series_of_only_added_dates_from_the_first_one_shown() -> (
    None
):
    ics = TIMED_SERIES.replace(
        "RRULE:FREQ=WEEKLY\n", "RDATE:20260702T090000Z,20260710T090000Z\n"
    )
    calendar = FakeCalendar(ics)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Later",
            "dtstart": datetime(2026, 7, 2, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 2, 10, 0, tzinfo=UTC),
        },
        recurrence_id="2026-07-02 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _master(calendar.event.stored())["SUMMARY"] == "Later"
    assert _date_lines(calendar.event.data) == _date_lines(ics)


@_FIRST_SHOWN
def test_the_dialog_deletes_a_series_another_app_added_to_from_its_first_date(
    ics: str, recurrence_id: str
) -> None:
    calendar = FakeCalendar(ics)

    _write_at(calendar, "cut", recurrence_id)

    assert calendar.event.deleted


@pytest.mark.parametrize(
    "recurrence_id",
    [FIRST_OCCURRENCE, THIRD_OCCURRENCE],
    ids=["before_the_range", "under_the_range"],
)
def test_answering_for_an_occurrence_of_a_ranged_series_is_refused(
    recurrence_id: str,
) -> None:
    calendar = FakeCalendar(
        RANGED_SERIES.replace(
            "SUMMARY:Standup",
            "ORGANIZER:mailto:boss@example.com\n"
            "ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:me@example.com\nSUMMARY:Standup",
        )
    )

    with pytest.raises(Refused) as caught:
        respond_to_invitation(
            calendar, "timed-1", "ACCEPTED", ME, recurrence_id=recurrence_id
        )

    assert caught.value.key == "event_ranged_change_not_kept"
    assert not calendar.event.saved


def test_answering_for_a_date_another_app_added_is_refused() -> None:
    calendar = FakeCalendar(
        ADDED_DATE_SERIES.replace(
            "SUMMARY:Standup",
            "ORGANIZER:mailto:boss@example.com\n"
            "ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:me@example.com\nSUMMARY:Standup",
        )
    )

    with pytest.raises(Refused) as caught:
        respond_to_invitation(
            calendar,
            "timed-1",
            "ACCEPTED",
            ME,
            recurrence_id="2026-07-09 09:00:00+00:00",
        )

    assert caught.value.key == "event_added_dates_not_kept"
    assert not calendar.event.saved


def test_moving_a_whole_series_carries_its_canceled_dates() -> None:
    series = TIMED_SERIES.replace(
        "RRULE:FREQ=WEEKLY", "RRULE:FREQ=WEEKLY\nEXDATE:20260720T090000Z"
    )
    calendar = FakeCalendar(series)

    update_event(
        calendar,
        "timed-1",
        {
            "dtstart": datetime(2026, 7, 6, 9, 30, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 30, tzinfo=UTC),
        },
    )

    master = _master(calendar.event.stored())
    assert master["EXDATE"].dts[0].dt == datetime(2026, 7, 20, 9, 30, tzinfo=UTC)


def test_splitting_at_a_moved_occurrence_leaves_the_rest_of_the_series_put() -> None:
    """The frontend names the start the occurrence actually has."""
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE_FIRST)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "dtstart": datetime(2026, 7, 13, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 12, 0, tzinfo=UTC),
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    tail = calendar.created[0].stored()
    master = _master(tail)
    assert master["DTSTART"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    assert str(master["SUMMARY"]) == "Renamed"

    override = next(c for c in tail.walk("VEVENT") if "RECURRENCE-ID" in c)
    assert override["RECURRENCE-ID"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    assert override["DTSTART"].dt == datetime(2026, 7, 13, 11, 0, tzinfo=UTC)


def test_moving_a_moved_occurrence_onwards_shifts_by_what_the_user_changed() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE_FIRST)

    update_event(
        calendar,
        "timed-1",
        {
            "dtstart": datetime(2026, 7, 13, 12, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 13, 0, tzinfo=UTC),
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    tail = calendar.created[0].stored()
    assert _master(tail)["DTSTART"].dt == datetime(2026, 7, 13, 10, 0, tzinfo=UTC)

    override = next(c for c in tail.walk("VEVENT") if "RECURRENCE-ID" in c)
    assert override["RECURRENCE-ID"].dt == datetime(2026, 7, 13, 10, 0, tzinfo=UTC)
    assert override["DTSTART"].dt == datetime(2026, 7, 13, 12, 0, tzinfo=UTC)


def test_an_all_day_occurrence_named_as_an_instant_finds_its_own_override() -> None:
    with_override = ALL_DAY_SERIES.replace(
        "END:VCALENDAR",
        "BEGIN:VEVENT\nUID:allday-1\nDTSTAMP:20260101T000000Z\n"
        "RECURRENCE-ID;VALUE=DATE:20260708\n"
        "DTSTART;VALUE=DATE:20260708\nDTEND;VALUE=DATE:20260709\n"
        "SUMMARY:Moved one\nEND:VEVENT\nEND:VCALENDAR",
    )
    calendar = FakeCalendar(with_override)

    update_event(
        calendar,
        "allday-1",
        {"summary": "Renamed"},
        recurrence_id="2026-07-08 00:00:00+00:00",
    )

    stored = calendar.event.stored()
    overrides = [c for c in stored.walk("VEVENT") if "RECURRENCE-ID" in c]
    assert len(overrides) == 1
    assert str(overrides[0]["SUMMARY"]) == "Renamed"


def test_an_all_day_occurrence_named_as_an_instant_respects_an_exdate() -> None:
    excluded = ALL_DAY_SERIES.replace(
        "RRULE:FREQ=DAILY", "RRULE:FREQ=DAILY\nEXDATE;VALUE=DATE:20260710"
    )
    calendar = FakeCalendar(excluded)

    with pytest.raises(Refused, match="occurrence_not_found"):
        update_event(
            calendar,
            "allday-1",
            {"summary": "Renamed"},
            recurrence_id="2026-07-10 00:00:00+00:00",
        )


def test_a_split_off_series_asks_its_attendees_again() -> None:
    """RFC 5546: an organizer's REQUEST for a new event carries NEEDS-ACTION."""
    invited = TIMED_SERIES.replace(
        "SUMMARY:Standup",
        "ATTENDEE;PARTSTAT=ACCEPTED:mailto:iven@example.com\nSUMMARY:Standup",
    )
    calendar = FakeCalendar(invited)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Renamed"},
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    tail = _master(calendar.created[0].stored())
    attendee = tail["ATTENDEE"]
    attendee = attendee[0] if isinstance(attendee, list) else attendee
    assert str(attendee.params["PARTSTAT"]) == "NEEDS-ACTION"

    head = _master(calendar.event.stored())
    kept = head["ATTENDEE"]
    kept = kept[0] if isinstance(kept, list) else kept
    assert str(kept.params["PARTSTAT"]) == "ACCEPTED"


def test_a_whole_series_nudge_carries_its_exceptions_along() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 6, 9, 30, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 30, tzinfo=UTC),
        },
    )

    stored = calendar.event.stored()
    override = next(v for v in stored.walk("VEVENT") if "RECURRENCE-ID" in v)
    assert override["RECURRENCE-ID"].dt == datetime(2026, 7, 13, 9, 30, tzinfo=UTC)
    assert override["DTSTART"].dt == datetime(2026, 7, 13, 11, 30, tzinfo=UTC)


ALL_DAY_SERIES_UNTIL_AT_UTC_MIDNIGHT = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:midnight-1
DTSTAMP:20260101T000000Z
DTSTART;VALUE=DATE:20260706
DTEND;VALUE=DATE:20260707
RRULE:FREQ=DAILY;UNTIL=20260710T000000Z
SUMMARY:Water plants
END:VEVENT
END:VCALENDAR
"""


@pytest.fixture
def new_york():
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo("America/New_York"))
    yield
    dt_util.set_default_time_zone(previous)


def test_the_last_day_of_an_all_day_series_can_be_split_off(new_york) -> None:
    calendar = FakeCalendar(ALL_DAY_SERIES_UNTIL_AT_UTC_MIDNIGHT)

    update_event(
        calendar,
        "midnight-1",
        {"summary": "Renamed"},
        recurrence_id="2026-07-10",
        this_and_future=True,
    )

    assert calendar.created


def test_the_last_day_of_an_all_day_series_can_be_deleted(new_york) -> None:
    calendar = FakeCalendar(ALL_DAY_SERIES_UNTIL_AT_UTC_MIDNIGHT)

    delete_event(calendar, "midnight-1", "2026-07-10", this_and_future=True)

    master = _master(calendar.event.stored())
    assert str(master["RRULE"].to_ical().decode()) == "FREQ=DAILY;UNTIL=20260709"


@pytest.mark.parametrize(
    "ics",
    [
        RANGED_SERIES,
        ADDED_DATE_SERIES,
        TIMED_SERIES.replace(
            "RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY\nEXRULE:FREQ=MONTHLY\n"
        ),
    ],
    ids=["ranged", "added_dates", "exclusion_rule"],
)
def test_renaming_a_series_another_app_added_to_is_still_allowed(ics: str) -> None:
    calendar = FakeCalendar(ics)

    update_event(calendar, "timed-1", {"summary": "Renamed"})

    assert _master(calendar.event.stored())["SUMMARY"] == "Renamed"


def test_an_event_stored_without_a_start_is_refused_by_name() -> None:
    """RFC 5545 leaves DTSTART out once an object carries a METHOD."""
    startless = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nMETHOD:REQUEST\r\n"
        "BEGIN:VEVENT\r\nUID:no-start\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTEND:20260706T100000Z\r\nSUMMARY:Invitation\r\nEND:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    calendar = FakeCalendar(startless)

    with pytest.raises(Refused, match="no_start_in_object"):
        update_event(calendar, "no-start", {"summary": "Renamed"})


def test_turning_an_all_day_event_into_a_timed_one_carries_its_timezone() -> None:
    """RFC 5545 wants the definition alongside the reference: strict servers refuse
    a TZID without one, lenient ones store a time others read as floating."""
    single = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VEVENT\r\nUID:allday-single\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20260706\r\nDTEND;VALUE=DATE:20260707\r\n"
        "SUMMARY:Holiday\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    calendar = FakeCalendar(single)
    berlin = ZoneInfo("Europe/Berlin")

    update_event(
        calendar,
        "allday-single",
        {
            "summary": "Now timed",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=berlin),
            "dtend": datetime(2026, 7, 6, 17, 0, tzinfo=berlin),
        },
    )

    stored = calendar.event.stored()
    referenced = {
        str(component[key].params["TZID"])
        for component in stored.walk("VEVENT")
        for key in ("DTSTART", "DTEND")
        if key in component and "TZID" in component[key].params
    }
    defined = {str(zone["TZID"]) for zone in stored.walk("VTIMEZONE")}
    assert referenced
    assert referenced <= defined


def test_moving_a_series_onto_a_gap_keeps_its_exceptions_attached() -> None:
    """A wall time in a spring-forward gap comes back an hour later from a trip
    through UTC."""
    ny = ZoneInfo("America/New_York")
    series = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VEVENT\r\nUID:gap-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART;TZID=America/New_York:20260305T023000\r\n"
        "DTEND;TZID=America/New_York:20260305T024500\r\n"
        "RRULE:FREQ=DAILY\r\nSUMMARY:Backup\r\nEND:VEVENT\r\n"
        "BEGIN:VEVENT\r\nUID:gap-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "RECURRENCE-ID;TZID=America/New_York:20260310T023000\r\n"
        "DTSTART;TZID=America/New_York:20260310T043000\r\n"
        "DTEND;TZID=America/New_York:20260310T044500\r\n"
        "SUMMARY:Backup, later\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    calendar = FakeCalendar(series)

    # 2026-03-08 02:30 in New York does not exist: the clocks go forward.
    update_event(
        calendar,
        "gap-1",
        {
            "summary": "Backup",
            "dtstart": datetime(2026, 3, 8, 2, 30, tzinfo=ny),
            "dtend": datetime(2026, 3, 8, 2, 45, tzinfo=ny),
        },
    )

    stored = calendar.event.stored()
    master = _master(stored)
    override = next(v for v in stored.walk("VEVENT") if "RECURRENCE-ID" in v)
    from custom_components.ha_caldav.recurrence import _has_slot

    assert _has_slot(master, override["RECURRENCE-ID"].dt)


def test_a_series_nudge_keeps_its_excluded_dates_on_the_clock() -> None:
    ny = ZoneInfo("America/New_York")
    series = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VEVENT\r\nUID:gap-2\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART;TZID=America/New_York:20260305T023000\r\n"
        "DTEND;TZID=America/New_York:20260305T024500\r\n"
        "RRULE:FREQ=DAILY\r\n"
        "EXDATE;TZID=America/New_York:20260312T023000\r\n"
        "SUMMARY:Backup\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    calendar = FakeCalendar(series)

    update_event(
        calendar,
        "gap-2",
        {
            "summary": "Backup",
            "dtstart": datetime(2026, 3, 8, 2, 30, tzinfo=ny),
            "dtend": datetime(2026, 3, 8, 2, 45, tzinfo=ny),
        },
    )

    master = _master(calendar.event.stored())
    excluded = _exdates(master)[0]
    assert excluded.astimezone(ny).strftime("%Y-%m-%d %H:%M") == "2026-03-12 02:30"


def test_splitting_at_an_hour_the_zone_skips_does_not_retime_the_tail() -> None:
    """The frontend resolves an occurrence to an instant, which converted back into
    the series zone lands an hour past a slot in a DST gap."""
    series = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VEVENT\r\nUID:yearly-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART;TZID=Europe/Berlin:20260325T023000\r\n"
        "DTEND;TZID=Europe/Berlin:20260325T024500\r\n"
        "RRULE:FREQ=YEARLY\r\nSUMMARY:Yearly\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    calendar = FakeCalendar(series)

    # Berlin springs forward on 2040-03-25, so 02:30 does not exist that year.
    update_event(
        calendar,
        "yearly-1",
        {"summary": "Renamed"},
        recurrence_id="2040-03-25 02:30:00+01:00",
        this_and_future=True,
    )

    tail = _only_vevent(calendar.created[0].data)
    assert tail["DTSTART"].dt.strftime("%Y-%m-%d %H:%M") == "2040-03-25 02:30"


DENSE = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
    "BEGIN:VEVENT\r\nUID:dense-1\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART:20260101T000000Z\r\nDTEND:20260101T000030Z\r\n"
    "RRULE:FREQ=SECONDLY\r\nSUMMARY:Tick\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
)


@pytest.mark.parametrize(
    "call",
    [
        lambda cal: update_event(
            cal, "dense-1", {"summary": "x"}, recurrence_id="2027-01-01 00:00:00+00:00"
        ),
        lambda cal: update_event(
            cal,
            "dense-1",
            {"summary": "x"},
            recurrence_id="2027-01-01 00:00:00+00:00",
            this_and_future=True,
        ),
    ],
)
def test_a_rule_too_dense_to_walk_is_refused_rather_than_walked(call) -> None:
    """FREQ=SECONDLY is legal, and a slot a year out is thirty million steps away."""
    calendar = FakeCalendar(DENSE)

    with pytest.raises(Refused, match="rrule_too_dense"):
        call(calendar)

    assert not calendar.event.saved


@pytest.mark.parametrize(
    ("ics", "this_and_future"),
    [
        (DENSE.replace("0000Z\r\nDTEND", "0000\r\nDTEND"), False),
        (DENSE.replace("FREQ=SECONDLY", "FREQ=SECONDLY;COUNT=99999999"), True),
    ],
    ids=["floating", "counted"],
)
def test_a_dense_rule_is_refused_on_every_walk_it_needs(
    ics: str, this_and_future: bool
) -> None:
    calendar = FakeCalendar(ics)

    with pytest.raises(Refused, match="rrule_too_dense"):
        update_event(
            calendar,
            "dense-1",
            {"summary": "x"},
            recurrence_id="2027-01-01 00:00:00+00:00",
            this_and_future=this_and_future,
        )

    assert not calendar.event.saved


@pytest.mark.parametrize("this_and_future", [False, True])
def test_dates_can_be_deleted_from_a_dense_series(this_and_future: bool) -> None:
    calendar = FakeCalendar(DENSE)

    delete_event(
        calendar,
        "dense-1",
        recurrence_id="2027-01-01 00:00:00+00:00",
        this_and_future=this_and_future,
    )

    assert calendar.event.saved


def test_a_floating_series_takes_an_id_naming_an_hour_the_local_zone_skips(
    new_york,
) -> None:
    """The frontend echoes an aware id for a floating series, and as_local moves an
    hour the local zone skips forward."""
    floating = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VEVENT\r\nUID:float-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260305T023000\r\nDTEND:20260305T024500\r\n"
        "RRULE:FREQ=DAILY\r\nSUMMARY:Nightly\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    calendar = FakeCalendar(floating)

    # 2026-03-08 02:30 does not exist in New York.
    delete_event(calendar, "float-1", recurrence_id="2026-03-08 02:30:00-05:00")

    master = _master(calendar.event.stored())
    assert _exdates(master)[0].strftime("%Y-%m-%d %H:%M") == "2026-03-08 02:30"


@pytest.mark.parametrize(
    "zone", ["UTC", "America/New_York", "Asia/Kolkata", "Pacific/Kiritimati"]
)
def test_the_uid_of_a_split_all_day_series_does_not_move_with_the_zone(
    zone: str,
) -> None:
    calendar = FakeCalendar(ALL_DAY_SERIES)
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo(zone))
    try:
        update_event(
            calendar,
            "allday-1",
            {"summary": "Later"},
            recurrence_id="2026-07-09",
            this_and_future=True,
        )
    finally:
        dt_util.set_default_time_zone(previous)

    tail = _only_vevent(calendar.created[0].data)
    assert str(tail["UID"]).startswith("allday-1-20260709T000000-")


def test_a_split_tail_carries_the_uid_of_the_instant_it_starts_at() -> None:
    calendar = FakeCalendar(TIMED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Later"},
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    tail = _only_vevent(calendar.created[0].data)
    assert str(tail["UID"]).startswith("timed-1-20260713T090000Z-")


def test_a_tail_whose_rule_does_not_produce_its_own_start_is_refused() -> None:
    mondays = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VEVENT\r\nUID:m-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260706T090000Z\r\nDTEND:20260706T100000Z\r\n"
        "RRULE:FREQ=WEEKLY;BYDAY=MO\r\n"
        "SUMMARY:Standup\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    calendar = FakeCalendar(mondays)

    with pytest.raises(Refused, match="rrule_mismatch"):
        update_event(
            calendar,
            "m-1",
            {
                "summary": "Later",
                "dtstart": datetime(2026, 7, 15, 9, 0, tzinfo=UTC),
                "dtend": datetime(2026, 7, 15, 10, 0, tzinfo=UTC),
            },
            recurrence_id="2026-07-13 09:00:00+00:00",
            this_and_future=True,
        )


@pytest.mark.parametrize(
    "instant",
    [
        # The hour the clocks skip, and both halves of the hour they repeat.
        datetime(2026, 3, 8, 7, 30, tzinfo=UTC),
        datetime(2026, 11, 1, 5, 30, tzinfo=UTC),
        datetime(2026, 11, 1, 6, 30, tzinfo=UTC),
    ],
)
def test_stripping_the_zone_off_a_local_time_stays_an_exact_inverse(
    new_york, instant: datetime
) -> None:
    """PEP 495 puts fold on the value, not on the zone, so it survives the strip."""
    from custom_components.ha_caldav.extras import to_utc

    walled = dt_util.as_local(instant).replace(tzinfo=None)

    assert to_utc(walled) == instant


ALL_DAY_WITH_EXTRAS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:allday-2
DTSTAMP:20260101T000000Z
DTSTART;VALUE=DATE:20260706
DTEND;VALUE=DATE:20260707
RRULE:FREQ=WEEKLY
EXDATE;VALUE=DATE:20260720
SUMMARY:Water plants
END:VEVENT
BEGIN:VEVENT
UID:allday-2
DTSTAMP:20260101T000000Z
RECURRENCE-ID;VALUE=DATE:20260713
DTSTART;VALUE=DATE:20260713
DTEND;VALUE=DATE:20260714
SUMMARY:Water the big one
END:VEVENT
END:VCALENDAR
"""

TIMED_WITH_EXTRAS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:timed-2
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY
EXDATE:20260720T090000Z
SUMMARY:Standup
END:VEVENT
BEGIN:VEVENT
UID:timed-2
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260713T090000Z
DTSTART:20260713T110000Z
DTEND:20260713T120000Z
SUMMARY:Moved one
END:VEVENT
END:VCALENDAR
"""

ORPHANS_LATE_FIRST = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:orphan-2
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260727T090000Z
DTSTART:20260727T110000Z
DTEND:20260727T120000Z
SUMMARY:Third
END:VEVENT
BEGIN:VEVENT
UID:orphan-2
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260713T090000Z
DTSTART:20260713T110000Z
DTEND:20260713T120000Z
SUMMARY:First
END:VEVENT
END:VCALENDAR
"""


def test_moving_an_all_day_series_by_a_week_keeps_its_deleted_and_changed_dates(
    berlin,
) -> None:
    calendar = FakeCalendar(ALL_DAY_WITH_EXTRAS)

    update_event(
        calendar,
        "allday-2",
        {"dtstart": date(2026, 7, 13), "dtend": date(2026, 7, 14)},
    )

    stored = calendar.event.stored()
    master = _master(stored)
    override = next(v for v in stored.walk("VEVENT") if "RECURRENCE-ID" in v)
    assert master["DTSTART"].dt == date(2026, 7, 13)
    assert master["EXDATE"].dts[0].dt == date(2026, 7, 20)
    assert override["RECURRENCE-ID"].dt == date(2026, 7, 13)


def test_this_and_future_at_the_first_occurrence_keeps_what_the_series_carries(
    berlin,
) -> None:
    calendar = FakeCalendar(TIMED_WITH_EXTRAS)

    update_event(
        calendar,
        "timed-2",
        {"summary": "Renamed"},
        recurrence_id="2026-07-06 09:00:00+00:00",
        this_and_future=True,
    )

    stored = calendar.event.stored()
    master = _master(stored)
    assert str(master["SUMMARY"]) == "Renamed"
    assert master["EXDATE"].dts[0].dt == datetime(2026, 7, 20, 9, 0, tzinfo=UTC)
    assert [v for v in stored.walk("VEVENT") if "RECURRENCE-ID" in v]


def test_this_and_future_at_the_first_occurrence_moves_the_dates_with_it() -> None:
    calendar = FakeCalendar(TIMED_WITH_EXTRAS)

    update_event(
        calendar,
        "timed-2",
        {
            "dtstart": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
        },
        recurrence_id="2026-07-06 09:00:00+00:00",
        this_and_future=True,
    )

    master = _master(calendar.event.stored())
    assert master["EXDATE"].dts[0].dt == datetime(2026, 7, 20, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize("swapped", [False, True])
def test_deleting_from_an_occurrence_onwards_needs_a_series_head(swapped) -> None:
    lines = ORPHANS_LATE_FIRST.splitlines(keepends=True)
    body = (
        "".join(lines[:3] + lines[11:19] + lines[3:11] + lines[19:])
        if swapped
        else ORPHANS_LATE_FIRST
    )
    calendar = FakeCalendar(body)

    with pytest.raises(Refused) as refusal:
        delete_event(
            calendar,
            "orphan-2",
            recurrence_id="2026-07-20 09:00:00+00:00",
            this_and_future=True,
        )

    assert refusal.value.key == "not_recurring"
    assert not calendar.event.deleted


def test_a_saved_edit_carries_a_fresh_dtstamp() -> None:
    """RFC 5545 3.8.7.2: with no METHOD on the object, DTSTAMP is when the
    information was last revised."""
    calendar = FakeCalendar(TIMED_SERIES)

    update_event(calendar, "timed-1", {"summary": "Renamed"})

    master = _master(calendar.event.stored())
    assert master["DTSTAMP"].dt > datetime(2026, 1, 1, tzinfo=UTC)
    assert master["DTSTAMP"].dt == master["LAST-MODIFIED"].dt


@pytest.mark.parametrize(
    "rule",
    [
        "FREQ=DAILY;INTERVAL=0",
        "FREQ=DAILY;BYMONTHDAY=99",
        "FREQ=MONTHLY;BYMONTHDAY=30;BYMONTH=2",
    ],
)
def test_a_rule_nothing_can_expand_is_refused_before_it_is_stored(rule) -> None:
    calendar = FakeCalendar(TIMED_SERIES)

    with pytest.raises(Refused) as refusal:
        update_event(calendar, "timed-1", {"rrule": rule})

    assert refusal.value.key == "invalid_rrule"
    assert not calendar.event.saved


@pytest.mark.parametrize(
    ("half", "kept"),
    [("head", "20260713"), ("tail", "20260727")],
)
def test_a_split_keeps_the_parameters_of_the_dates_it_rebuilds(half, kept) -> None:
    """VALUE=DATE and TZID live in the parameters of a date line."""
    calendar = FakeCalendar(ALL_DAY_DATED_SERIES)

    update_event(
        calendar,
        "allday-dated-1",
        {"summary": "Bins moved"},
        recurrence_id="2026-07-20",
        this_and_future=True,
    )

    body = calendar.event.data if half == "head" else calendar.created[0].data
    assert f"EXDATE;VALUE=DATE:{kept}" in body
    assert "\r\nEXDATE:" not in body


def test_moving_a_dated_series_keeps_the_parameters_of_the_shifted_dates() -> None:
    calendar = FakeCalendar(ALL_DAY_DATED_SERIES)

    update_event(
        calendar,
        "allday-dated-1",
        {"dtstart": date(2026, 7, 7), "dtend": date(2026, 7, 8)},
    )

    assert "EXDATE;VALUE=DATE:20260714,20260728" in calendar.event.data


def test_moving_a_zoned_series_keeps_it_anchored_to_its_own_zone() -> None:
    calendar = FakeCalendar(TZID_SERIES)

    update_event(
        calendar,
        "tz-1",
        {
            "dtstart": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 12, 0, tzinfo=UTC),
        },
    )

    assert "DTSTART;TZID=Europe/Berlin:20260706T130000" in calendar.event.data


def test_an_empty_rule_removes_the_recurrence() -> None:
    """Expanding strips RRULE from what the frontend echoes back."""
    calendar = FakeCalendar(TIMED_SERIES)

    update_event(calendar, "timed-1", {"summary": "Once", "rrule": ""})

    assert "RRULE" not in _master(calendar.event.stored())


def test_a_repeated_occurrence_delete_adds_one_exdate() -> None:
    """Home Assistant retries a failed delete."""
    calendar = FakeCalendar(TIMED_SERIES)
    delete_event(calendar, "timed-1", recurrence_id=SECOND_OCCURRENCE)
    again = FakeCalendar(calendar.event.data)

    delete_event(again, "timed-1", recurrence_id=SECOND_OCCURRENCE)

    assert again.event.data.count("EXDATE") == 1


def test_the_conflict_check_reads_the_document_the_write_is_built_on() -> None:
    """caldav's load() replaces the document before it records the etag."""
    fresh = DETAILED_SERIES.replace("LOCATION:Room 1", "LOCATION:Room 5")
    calendar = FakeCalendar(DETAILED_SERIES, etag='"unchanged"', server_ics=fresh)

    update_event(
        calendar, "detailed-1", {"summary": "Renamed"}, expected_etag='"unchanged"'
    )

    assert "LOCATION:Room 5" in calendar.event.data


def test_a_split_that_cannot_take_its_tail_back_still_reports_the_real_failure(
    caplog,
) -> None:
    calendar = FakeCalendar(
        TIMED_SERIES,
        save_error=DAVError("head write refused"),
        refetch_ics=TIMED_SERIES,
        created_delete_error=DAVError("and the tail will not go either"),
    )

    with pytest.raises(DAVError, match="head write refused"):
        update_event(
            calendar,
            "timed-1",
            {"summary": "From here on"},
            recurrence_id=SECOND_OCCURRENCE,
            this_and_future=True,
        )

    assert "duplicate events" in caplog.text


def test_a_series_moved_with_its_rule_respelled_keeps_its_exceptions() -> None:
    # The frontend re-emits the rule of a moved series in its own spelling.
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE_AND_EXDATE)

    update_event(
        calendar,
        "timed-1",
        {**_renamed(10), "summary": "Standup", "rrule": "FREQ=WEEKLY;BYDAY=MO"},
        recurrence_id=FIRST_OCCURRENCE,
        this_and_future=True,
    )

    stored = calendar.event.stored()
    assert _exdates(_master(stored)) == [datetime(2026, 7, 20, 10, 0, tzinfo=UTC)]
    [override] = _overrides(stored)
    assert override["RECURRENCE-ID"].dt == datetime(2026, 7, 13, 10, 0, tzinfo=UTC)
    assert override["SUMMARY"] == "Standup moved"


def test_a_tail_with_the_rule_respelled_keeps_the_exceptions_past_the_cut() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE_AND_EXDATE)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 13, 12, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 13, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;BYDAY=MO",
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    tail = calendar.created[0].stored()
    assert _master(tail)["RRULE"].to_ical() == b"FREQ=WEEKLY;BYDAY=MO"
    assert _exdates(_master(tail)) == [datetime(2026, 7, 20, 10, 0, tzinfo=UTC)]
    assert len(_overrides(tail)) == 1


def test_a_tail_echoing_the_count_of_the_whole_series_takes_what_is_left() -> None:
    calendar = FakeCalendar(COUNTED_SERIES)

    update_event(
        calendar,
        "counted-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 20, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 20, 11, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=10;BYDAY=MO",
        },
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
    )

    assert _master(calendar.created[0].stored())["RRULE"]["COUNT"] == [8]


def test_an_empty_rule_from_an_occurrence_on_ends_the_series_there() -> None:
    calendar = FakeCalendar(TIMED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Last one", "rrule": ""},
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
    )

    assert "UNTIL" in _master(calendar.event.stored())["RRULE"]
    tail = _master(calendar.created[0].stored())
    assert "RRULE" not in tail
    assert tail["DTSTART"].dt == datetime(2026, 7, 20, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize("day", ["06", "20"])
def test_a_changed_date_the_series_ends_at_keeps_what_it_holds(day: str) -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "END:VEVENT\n",
            "END:VEVENT\nBEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
            f"RECURRENCE-ID:202607{day}T090000Z\nDTSTART:202607{day}T110000Z\n"
            f"DTEND:202607{day}T120000Z\nSUMMARY:Review\n"
            "ATTACH:https://example.com/agenda\nBEGIN:VALARM\nACTION:DISPLAY\n"
            "DESCRIPTION:Review\nTRIGGER:-PT10M\nEND:VALARM\nEND:VEVENT\n",
        )
    )

    update_event(
        calendar, "timed-1", {"rrule": ""}, f"2026-07-{day}T09:00:00+00:00", True
    )

    event = _master((calendar.created or [calendar.event])[0].stored())
    assert "RRULE" not in event
    assert event["DTSTART"].dt == datetime(2026, 7, int(day), 11, tzinfo=UTC)
    assert (str(event["SUMMARY"]), "ATTACH" in event) == ("Review", True)
    [alarm] = event.walk("VALARM")
    assert alarm["TRIGGER"].dt == timedelta(minutes=-10)


@pytest.mark.parametrize("day", ["06", "20"])
@pytest.mark.parametrize(
    ("series", "date", "guests"),
    [
        ("", "ATTENDEE;PARTSTAT=ACCEPTED:mailto:bob@example.com\n", ["bob"]),
        ("ATTENDEE:mailto:bob@example.com\n", "", []),
    ],
)
def test_a_changed_date_the_series_ends_at_keeps_its_own_guests(
    day: str, series: str, date: str, guests: list[str]
) -> None:
    def organized(lines: str) -> str:
        return lines and f"ORGANIZER:mailto:me@example.com\n{lines}"

    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "END:VEVENT\n",
            f"LOCATION:Hall\n{organized(series)}END:VEVENT\n"
            "BEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
            f"RECURRENCE-ID:202607{day}T090000Z\nDTSTART:202607{day}T090000Z\n"
            f"DTEND:202607{day}T100000Z\nSUMMARY:Review\n{organized(date)}"
            "END:VEVENT\n",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {"rrule": ""},
        f"2026-07-{day}T09:00:00+00:00",
        True,
        own_address="mailto:me@example.com",
        addresses=["mailto:me@example.com"],
    )

    event = _master((calendar.created or [calendar.event])[0].stored())
    listed = event.get("ATTENDEE", [])
    listed = listed if isinstance(listed, list) else [listed]
    assert [item.removeprefix("mailto:").split("@")[0] for item in listed] == guests
    assert ("ORGANIZER" in event) == bool(guests)
    assert "LOCATION" not in event


FIRST_MOVED_SERIES = TIMED_SERIES.replace(
    "END:VEVENT\n",
    "END:VEVENT\nBEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
    "RECURRENCE-ID:20260706T090000Z\nDTSTART:20260706T110000Z\n"
    "DTEND:20260706T120000Z\nSUMMARY:Standup moved\nEND:VEVENT\n",
)


def test_an_edit_from_a_moved_first_occurrence_leaves_the_series_on_its_slots() -> None:
    calendar = FakeCalendar(FIRST_MOVED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "dtstart": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 12, 0, tzinfo=UTC),
        },
        recurrence_id=FIRST_OCCURRENCE,
        this_and_future=True,
    )

    stored = calendar.event.stored()
    assert _master(stored)["DTSTART"].dt == datetime(2026, 7, 6, 9, 0, tzinfo=UTC)
    assert _master(stored)["SUMMARY"] == "Renamed"
    [moved] = _overrides(stored)
    assert moved["DTSTART"].dt == datetime(2026, 7, 6, 11, 0, tzinfo=UTC)
    assert moved["SUMMARY"] == "Renamed"


def test_a_split_at_a_moved_occurrence_carries_the_edit_to_it() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "location": "Room 9",
            "dtstart": datetime(2026, 7, 13, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 12, 0, tzinfo=UTC),
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    [moved] = _overrides(calendar.created[0].stored())
    assert moved["SUMMARY"] == "Renamed"
    assert moved["LOCATION"] == "Room 9"
    assert moved["DTSTART"].dt == datetime(2026, 7, 13, 11, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("recurrence_id", "slot"),
    [(FIRST_OCCURRENCE, 6), (SECOND_OCCURRENCE, 13)],
    ids=["first", "later"],
)
def test_a_new_length_from_a_moved_occurrence_on_reaches_that_occurrence(
    recurrence_id: str, slot: int
) -> None:
    calendar = FakeCalendar(FIRST_MOVED_SERIES if slot == 6 else SERIES_WITH_OVERRIDE)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, slot, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, slot, 12, 30, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY",
        },
        recurrence_id=recurrence_id,
        this_and_future=True,
        from_editor=True,
    )

    written = calendar.created[0] if calendar.created else calendar.event
    [moved] = _overrides(written.stored())
    assert moved["DTSTART"].dt == datetime(2026, 7, slot, 11, 0, tzinfo=UTC)
    assert moved["DTEND"].dt == datetime(2026, 7, slot, 12, 30, tzinfo=UTC)
    assert _master(written.stored())["DTEND"].dt == datetime(
        2026, 7, slot, 10, 30, tzinfo=UTC
    )


@pytest.mark.parametrize(
    ("recurrence_id", "slot"),
    [(FIRST_OCCURRENCE, 6), (SECOND_OCCURRENCE, 13)],
    ids=["first", "later"],
)
def test_a_rename_from_a_longer_occurrence_on_keeps_the_length_of_the_others(
    recurrence_id: str, slot: int
) -> None:
    series = FIRST_MOVED_SERIES if slot == 6 else SERIES_WITH_OVERRIDE
    calendar = FakeCalendar(series.replace("T120000Z", "T140000Z"))

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "dtstart": datetime(2026, 7, slot, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, slot, 14, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY",
        },
        recurrence_id=recurrence_id,
        this_and_future=True,
        from_editor=True,
    )

    written = calendar.created[0] if calendar.created else calendar.event
    [longer] = _overrides(written.stored())
    assert longer["DTEND"].dt == datetime(2026, 7, slot, 14, 0, tzinfo=UTC)
    master = _master(written.stored())
    assert master["DTSTART"].dt == datetime(2026, 7, slot, 9, 0, tzinfo=UTC)
    assert master["DTEND"].dt == datetime(2026, 7, slot, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("recurrence_id", "slot"),
    [(FIRST_OCCURRENCE, 6), (SECOND_OCCURRENCE, 13)],
    ids=["first", "later"],
)
def test_a_rename_from_an_occurrence_made_all_day_keeps_the_others_timed(
    recurrence_id: str, slot: int
) -> None:
    series = FIRST_MOVED_SERIES if slot == 6 else SERIES_WITH_OVERRIDE
    calendar = FakeCalendar(
        series.replace(
            f"DTSTART:202607{slot:02}T110000Z", f"DTSTART;VALUE=DATE:202607{slot:02}"
        ).replace(
            f"DTEND:202607{slot:02}T120000Z", f"DTEND;VALUE=DATE:202607{slot + 1:02}"
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "dtstart": date(2026, 7, slot),
            "dtend": date(2026, 7, slot + 1),
            "rrule": "FREQ=WEEKLY",
        },
        recurrence_id=recurrence_id,
        this_and_future=True,
        from_editor=True,
    )

    written = (calendar.created or [calendar.event])[0].stored()
    [whole_day] = _overrides(written)
    assert whole_day["DTSTART"].dt == date(2026, 7, slot)
    assert _master(written)["SUMMARY"] == "Renamed"
    assert _master(written)["DTSTART"].dt == datetime(2026, 7, slot, 9, 0, tzinfo=UTC)
    assert _master(written)["DTEND"].dt == datetime(2026, 7, slot, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("start", "end", "day"),
    [
        (datetime(2026, 7, 6, 8, tzinfo=UTC), datetime(2026, 7, 6, 9, tzinfo=UTC), 13),
        (datetime(2026, 7, 7, 9, tzinfo=UTC), datetime(2026, 7, 7, 10, tzinfo=UTC), 14),
        (date(2026, 7, 6), date(2026, 7, 7), 13),
        (date(2026, 7, 7), date(2026, 7, 8), 14),
    ],
    ids=["earlier", "next day", "all-day", "all-day next day"],
)
@pytest.mark.usefixtures("berlin")
def test_an_occurrence_made_all_day_moves_by_the_days_of_the_series(
    start: date, end: date, day: int
) -> None:
    calendar = FakeCalendar(
        SERIES_WITH_OVERRIDE.replace(
            "DTSTART:20260713T110000Z", "DTSTART;VALUE=DATE:20260713"
        ).replace("DTEND:20260713T120000Z", "DTEND;VALUE=DATE:20260714")
    )

    update_event(
        calendar,
        "timed-1",
        {"summary": "Standup", "dtstart": start, "dtend": end, "rrule": "FREQ=WEEKLY"},
        from_editor=True,
    )

    [whole_day] = _overrides(calendar.event.stored())
    assert whole_day["DTSTART"].dt == date(2026, 7, day)
    assert whole_day["DTEND"].dt == date(2026, 7, day + 1)


EXCLUDED_START_SERIES = TIMED_SERIES.replace(
    "RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY\nEXDATE:20260706T090000Z\n"
)


CANCELED_TWICE_SERIES = EXCLUDED_START_SERIES.replace(
    "RRULE:FREQ=WEEKLY\nEXDATE:20260706T090000Z",
    "RRULE:FREQ=WEEKLY;COUNT=5\nEXDATE:20260706T090000Z,20260713T090000Z",
)


@pytest.mark.parametrize("from_editor", [False, True], ids=["action", "editor"])
@pytest.mark.parametrize(
    ("ics", "uid", "recurrence_id", "start", "end", "shown"),
    [
        (
            CANCELED_TWICE_SERIES,
            "timed-1",
            "2026-07-20 09:00:00+00:00",
            date(2026, 7, 20),
            date(2026, 7, 21),
            [date(2026, 7, 20), date(2026, 7, 27), date(2026, 8, 3)],
        ),
        (
            ALL_DAY_SERIES.replace(
                "RRULE:FREQ=DAILY\n",
                "RRULE:FREQ=WEEKLY;COUNT=5\nEXDATE;VALUE=DATE:20260706,20260713\n",
            ),
            "allday-1",
            "2026-07-20",
            datetime(2026, 7, 20, 9, 0, tzinfo=UTC),
            datetime(2026, 7, 20, 10, 0, tzinfo=UTC),
            [datetime(2026, 7, day, 9, 0, tzinfo=UTC) for day in (20, 27)]
            + [datetime(2026, 8, 3, 9, 0, tzinfo=UTC)],
        ),
    ],
    ids=["to_all_day", "to_timed"],
)
def test_switching_all_day_at_the_first_date_left_keeps_the_series_days(
    ics: str,
    uid: str,
    recurrence_id: str,
    start: datetime | date,
    end: datetime | date,
    shown: list[datetime | date],
    from_editor: bool,
) -> None:
    calendar = FakeCalendar(ics)

    update_event(
        calendar,
        uid,
        {
            "summary": "Standup",
            "dtstart": start,
            "dtend": end,
            "rrule": "FREQ=WEEKLY;COUNT=5",
        },
        recurrence_id=recurrence_id,
        this_and_future=True,
        from_editor=from_editor,
    )

    assert (
        sorted(
            item["DTSTART"].dt
            for item in recurring_ical_events.of(calendar.event.stored()).between(
                date(2026, 7, 1), date(2026, 9, 1)
            )
        )
        == shown
    )


@pytest.mark.parametrize(
    "recurrence_id", [None, FIRST_OCCURRENCE], ids=["whole", "first_date"]
)
@pytest.mark.parametrize(
    ("rule", "shown"),
    [
        ("FREQ=WEEKLY;BYDAY=WE", [(7, day) for day in (8, 15, 22, 29)]),
        ("FREQ=MONTHLY;BYMONTHDAY=15", [(7, 15), (8, 15)]),
    ],
    ids=["weekly", "monthly"],
)
def test_a_rule_the_start_is_not_on_moves_the_series_onto_its_first_date(
    rule: str, shown: list[tuple[int, int]], recurrence_id: str | None
) -> None:
    calendar = FakeCalendar(TIMED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "rrule": rule,
        },
        recurrence_id=recurrence_id,
        this_and_future=recurrence_id is not None,
        from_editor=True,
    )

    assert calendar.created == []
    assert _master(calendar.event.stored())["DTSTART"].dt == datetime(
        2026, *shown[0], 9, 0, tzinfo=UTC
    )
    assert _shown_from(calendar)[: len(shown)] == [
        datetime(2026, month, day, 9, 0, tzinfo=UTC) for month, day in shown
    ]


def test_a_rule_the_split_date_is_not_on_starts_the_rest_on_its_first_date() -> None:
    calendar = FakeCalendar(TIMED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 13, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;BYDAY=WE",
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
        from_editor=True,
    )

    [tail] = calendar.created
    assert _master(tail.stored())["DTSTART"].dt == datetime(
        2026, 7, 15, 9, 0, tzinfo=UTC
    )
    assert _shown_from(calendar)[:3] == [
        datetime(2026, 7, day, 9, 0, tzinfo=UTC) for day in (6, 15, 22)
    ]


@pytest.mark.parametrize("from_editor", [False, True], ids=["action", "editor"])
@pytest.mark.parametrize(
    "recurrence_id", [None, FIRST_OCCURRENCE], ids=["whole", "first_date"]
)
def test_a_rename_leaves_a_series_another_app_started_off_its_rule(
    recurrence_id: str | None, from_editor: bool
) -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY;COUNT=3;BYDAY=WE\n"
        )
    )
    as_stored = {
        "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
        "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
        "rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=WE",
    }

    update_event(
        calendar,
        "timed-1",
        {"summary": "Renamed", **(as_stored if from_editor else {})},
        recurrence_id=recurrence_id,
        this_and_future=recurrence_id is not None,
        from_editor=from_editor,
    )

    assert _titled_from(calendar) == [
        (datetime(2026, 7, day, 9, 0, tzinfo=UTC), "Renamed") for day in (6, 8, 15, 22)
    ]


OFF_RULE_SERIES = TIMED_SERIES.replace(
    "RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY;COUNT=3;BYDAY=WE\n"
)


@pytest.mark.parametrize(
    ("from_editor", "rule"),
    [
        (False, None),
        (True, "FREQ=WEEKLY;COUNT=3;BYDAY=WE"),
        (True, "FREQ=WEEKLY;COUNT=3;BYDAY=MO"),
    ],
    ids=["action", "stored_rule", "editor_spelling"],
)
@pytest.mark.parametrize(
    "recurrence_id", [None, FIRST_OCCURRENCE], ids=["whole", "first_date"]
)
def test_a_new_time_keeps_the_rule_of_a_series_another_app_started_off_it(
    recurrence_id: str | None, from_editor: bool, rule: str | None
) -> None:
    calendar = FakeCalendar(OFF_RULE_SERIES)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Later",
            "dtstart": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
            **({"rrule": rule} if rule else {}),
        },
        recurrence_id=recurrence_id,
        this_and_future=recurrence_id is not None,
        from_editor=from_editor,
    )

    assert _titled_from(calendar) == [
        (datetime(2026, 7, day, 10, 0, tzinfo=UTC), "Later") for day in (6, 8, 15, 22)
    ]
    assert _master(calendar.event.stored())["RRULE"]["BYDAY"] == ["WE"]


def test_a_new_day_for_a_series_started_off_its_rule_is_still_refused() -> None:
    calendar = FakeCalendar(OFF_RULE_SERIES)

    with pytest.raises(Refused) as caught:
        update_event(
            calendar,
            "timed-1",
            {
                "dtstart": datetime(2026, 7, 7, 9, 0, tzinfo=UTC),
                "dtend": datetime(2026, 7, 7, 10, 0, tzinfo=UTC),
            },
        )

    assert caught.value.key == "rrule_mismatch"


@pytest.mark.parametrize(
    ("day", "rule"), [(6, "BYDAY=MO"), (7, "BYDAY=TU")], ids=["same_time", "new_day"]
)
def test_the_start_day_the_editor_sends_without_a_new_time_becomes_the_rule(
    day: int, rule: str
) -> None:
    calendar = FakeCalendar(OFF_RULE_SERIES)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Picked",
            "dtstart": datetime(2026, 7, day, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, day, 10, 0, tzinfo=UTC),
            "rrule": f"FREQ=WEEKLY;COUNT=3;{rule}",
        },
        from_editor=True,
    )

    assert _titled_from(calendar) == [
        (datetime(2026, 7, day + week * 7, 9, 0, tzinfo=UTC), "Picked")
        for week in range(3)
    ]


def test_a_new_time_for_a_series_started_on_its_rule_stores_the_editors_rule() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace("RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY;COUNT=3\n")
    )

    update_event(
        calendar,
        "timed-1",
        {
            "dtstart": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=MO",
        },
        from_editor=True,
    )

    assert _master(calendar.event.stored())["RRULE"] == vRecur.from_ical(
        "FREQ=WEEKLY;COUNT=3;BYDAY=MO"
    )


def test_a_split_of_a_series_with_an_exclusion_rule_is_refused() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY\nEXRULE:FREQ=MONTHLY;BYDAY=1MO\n"
        )
    )

    with pytest.raises(Refused) as caught:
        update_event(
            calendar,
            "timed-1",
            {"summary": "Later"},
            recurrence_id="2026-07-27 09:00:00+00:00",
            this_and_future=True,
        )

    assert caught.value.key == "event_exclusion_rule_not_kept"
    assert calendar.created == []
    assert not calendar.event.saved


@pytest.mark.parametrize(
    "data",
    [
        {
            "dtstart": datetime(2026, 7, 7, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 7, 10, 0, tzinfo=UTC),
        },
        {
            "dtstart": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
        },
        {"rrule": "FREQ=WEEKLY;COUNT=4"},
    ],
    ids=["another_day", "another_time", "another_rule"],
)
def test_moving_or_changing_a_series_with_an_exclusion_rule_is_refused(
    data: dict,
) -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY\nEXRULE:FREQ=WEEKLY;INTERVAL=2\n"
        )
    )

    with pytest.raises(Refused) as caught:
        update_event(calendar, "timed-1", data)

    assert caught.value.key == "event_exclusion_rule_not_kept"
    assert not calendar.event.saved


def test_a_new_rule_from_the_first_date_left_of_an_exclusion_rule_is_refused() -> None:
    calendar = FakeCalendar(
        EXCLUDED_START_SERIES.replace(
            "RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY\nEXRULE:FREQ=WEEKLY;INTERVAL=2\n"
        )
    )

    with pytest.raises(Refused) as caught:
        update_event(
            calendar,
            "timed-1",
            {"summary": "Standup", "rrule": "FREQ=WEEKLY;BYDAY=MO"},
            recurrence_id=SECOND_OCCURRENCE,
            this_and_future=True,
        )

    assert caught.value.key == "event_exclusion_rule_not_kept"
    assert not calendar.event.saved


@pytest.mark.parametrize("canceled", [False, True], ids=["excluded", "canceled"])
@pytest.mark.parametrize("deleting", [False, True], ids=["update", "delete"])
def test_a_date_another_app_deleted_is_no_place_to_change_the_rest_from(
    canceled: bool, deleting: bool
) -> None:
    deleted = "20260713T090000Z"
    calendar = FakeCalendar(
        SERIES_WITH_OVERRIDE.replace(
            "SUMMARY:Standup moved", "SUMMARY:Standup moved\nSTATUS:CANCELLED"
        )
        if canceled
        else TIMED_SERIES.replace("SUMMARY", f"EXDATE:{deleted}\nSUMMARY")
    )
    edit = {} if deleting else {"data": {"summary": "Renamed"}}

    with pytest.raises(Refused) as caught:
        (delete_event if deleting else update_event)(
            calendar,
            "timed-1",
            **edit,
            recurrence_id=SECOND_OCCURRENCE,
            this_and_future=True,
        )

    assert caught.value.key == "occurrence_not_found"
    assert not calendar.event.saved
    assert not calendar.event.deleted


def test_deleting_from_the_first_occurrence_left_removes_the_whole_object() -> None:
    calendar = FakeCalendar(EXCLUDED_START_SERIES)

    delete_event(calendar, "timed-1", SECOND_OCCURRENCE, this_and_future=True)

    assert calendar.event.deleted
    assert not calendar.event.saved


EXCLUDED_START_INVITATION = EXCLUDED_START_SERIES.replace(
    "SUMMARY:Standup\n",
    "ORGANIZER:mailto:boss@example.com\n"
    "ATTENDEE;PARTSTAT=ACCEPTED:mailto:me@example.com\n"
    "ATTENDEE;PARTSTAT=ACCEPTED:mailto:bob@example.com\nSUMMARY:Standup\n",
)


def _shown_from(calendar: FakeCalendar) -> list[datetime]:
    low, high = datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 9, 1, tzinfo=UTC)
    documents = [calendar.event.stored(), *(made.stored() for made in calendar.created)]
    return sorted(
        item["DTSTART"].dt.astimezone(UTC)
        for document in documents
        for item in recurring_ical_events.of(document).between(low, high)
    )


def test_an_invitation_is_deleted_whole_from_its_first_occurrence_left() -> None:
    calendar = FakeCalendar(EXCLUDED_START_INVITATION)

    delete_event(
        calendar,
        "timed-1",
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
        addresses=ME,
    )

    assert calendar.event.deleted


def test_deleting_from_a_later_occurrence_keeps_the_first_occurrence_left() -> None:
    calendar = FakeCalendar(EXCLUDED_START_SERIES)

    delete_event(calendar, "timed-1", THIRD_OCCURRENCE, this_and_future=True)

    assert not calendar.event.deleted
    assert _shown_from(calendar) == [datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]


def test_renaming_from_a_later_occurrence_leaves_the_first_occurrence_left() -> None:
    calendar = FakeCalendar(EXCLUDED_START_SERIES)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Renamed"},
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
    )

    assert _master(calendar.event.stored())["SUMMARY"] == "Standup"
    assert _master(calendar.created[0].stored())["SUMMARY"] == "Renamed"


@pytest.mark.parametrize("organizer", ["boss", "me"])
def test_renaming_from_the_first_occurrence_left_keeps_the_uid_and_the_answers(
    organizer: str,
) -> None:
    calendar = FakeCalendar(
        EXCLUDED_START_INVITATION.replace(
            "ORGANIZER:mailto:boss@", f"ORGANIZER:mailto:{organizer}@"
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "dtstart": datetime(2026, 7, 13, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
            "description": None,
            "location": None,
            "rrule": "FREQ=WEEKLY",
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
        addresses=ME,
        from_editor=True,
    )

    assert calendar.created == []
    assert not calendar.event.deleted
    assert _master(calendar.event.stored())["SUMMARY"] == "Renamed"
    assert "NEEDS-ACTION" not in calendar.event.data
    assert _shown_from(calendar)[0] == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("rule", "hour", "shown"),
    [
        ("FREQ=WEEKLY;COUNT=4", 10, [(13, 10), (20, 10), (27, 10)]),
        ("FREQ=WEEKLY;COUNT=4;BYDAY=MO", 10, [(13, 10), (20, 10), (27, 10)]),
        ("FREQ=DAILY;COUNT=3", 9, [(13, 9), (14, 9), (15, 9)]),
        ("", 9, [(13, 9)]),
    ],
    ids=["moved", "moved_respelled", "new_rule", "no_rule"],
)
def test_an_edit_from_the_first_occurrence_left_starts_the_series_there(
    rule: str, hour: int, shown: list[tuple[int, int]]
) -> None:
    calendar = FakeCalendar(
        EXCLUDED_START_SERIES.replace("FREQ=WEEKLY", "FREQ=WEEKLY;COUNT=4")
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 13, hour, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, hour + 1, 0, tzinfo=UTC),
            "rrule": rule,
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
        from_editor=True,
    )

    assert calendar.created == []
    assert _shown_from(calendar) == [
        datetime(2026, 7, day, at, 0, tzinfo=UTC) for day, at in shown
    ]


def test_renaming_from_a_moved_first_occurrence_left_keeps_it_where_it_was() -> None:
    calendar = FakeCalendar(
        EXCLUDED_START_SERIES.replace(
            "END:VEVENT\n",
            "END:VEVENT\nBEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
            "RECURRENCE-ID:20260713T090000Z\nDTSTART:20260714T110000Z\n"
            "DTEND:20260714T120000Z\nSUMMARY:Standup\nEND:VEVENT\n",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "dtstart": datetime(2026, 7, 14, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 14, 12, 0, tzinfo=UTC),
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    assert calendar.created == []
    stored = calendar.event.stored()
    assert _master(stored)["DTSTART"].dt == datetime(2026, 7, 6, 9, 0, tzinfo=UTC)
    assert {str(item["SUMMARY"]) for item in stored.walk("VEVENT")} == {"Renamed"}
    assert _shown_from(calendar)[:2] == [
        datetime(2026, 7, 14, 11, 0, tzinfo=UTC),
        datetime(2026, 7, 20, 9, 0, tzinfo=UTC),
    ]


def test_an_occurrence_of_an_event_that_does_not_recur_is_refused() -> None:
    calendar = FakeCalendar(SINGLE_EVENT)

    with pytest.raises(Refused, match="not_recurring"):
        update_event(
            calendar, "single-1", {"summary": "x"}, recurrence_id=FIRST_OCCURRENCE
        )

    assert not calendar.event.saved


def test_a_new_organizer_for_the_series_reaches_its_exceptions() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE)

    update_event(calendar, "timed-1", {"organizer": "new@example.com"})

    for vevent in calendar.event.stored().walk("VEVENT"):
        assert str(vevent["ORGANIZER"]) == "mailto:new@example.com"
        assert int(vevent["SEQUENCE"]) == 1


INVITED_SERIES = TIMED_SERIES.replace(
    "SUMMARY:Standup\n",
    "SUMMARY:Standup\nSEQUENCE:4\nORGANIZER:mailto:boss@example.com\n"
    "ATTENDEE:mailto:me@example.com\n",
)


def test_an_edit_to_someone_elses_event_leaves_its_sequence_alone() -> None:
    calendar = FakeCalendar(INVITED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Renamed"},
        addresses=["mailto:me@example.com", "/principals/me/"],
    )

    assert int(_master(calendar.event.stored())["SEQUENCE"]) == 4


def test_an_edit_to_ones_own_event_moves_its_sequence() -> None:
    calendar = FakeCalendar(INVITED_SERIES.replace("boss@", "me@"))

    update_event(
        calendar, "timed-1", {"summary": "Renamed"}, addresses=["mailto:me@example.com"]
    )

    assert int(_master(calendar.event.stored())["SEQUENCE"]) == 5


def test_a_split_off_series_starts_a_sequence_of_its_own() -> None:
    calendar = FakeCalendar(INVITED_SERIES.replace("boss@", "me@"))

    update_event(
        calendar,
        "timed-1",
        {"summary": "Renamed"},
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
        addresses=["mailto:me@example.com"],
    )

    assert "SEQUENCE" not in _master(calendar.created[0].stored())


def test_a_moved_series_keeps_the_occurrence_its_end_named() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace("FREQ=WEEKLY", "FREQ=WEEKLY;UNTIL=20260720T090000Z")
    )

    update_event(calendar, "timed-1", _renamed(10))

    rule = _master(calendar.event.stored())["RRULE"]
    assert rule["UNTIL"] == [datetime(2026, 7, 20, 10, 0, tzinfo=UTC)]


def test_a_rule_given_with_a_floating_end_is_stored_with_it_in_utc() -> None:
    calendar = FakeCalendar(TZID_SERIES)
    master = _master(calendar.event.stored())

    update_event(
        calendar,
        master["UID"],
        {"rrule": "FREQ=WEEKLY;UNTIL=20261229T090000"},
    )

    rule = _master(calendar.event.stored())["RRULE"]
    assert rule["UNTIL"] == [datetime(2026, 12, 29, 9, 0, tzinfo=UTC)]


def test_moving_a_series_shifts_every_line_of_its_excluded_dates() -> None:
    # Apple and Thunderbird write one EXDATE per line.
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "RRULE:FREQ=WEEKLY\n",
            "RRULE:FREQ=WEEKLY\nEXDATE:20260713T090000Z\nEXDATE:20260720T090000Z\n",
        )
    )

    update_event(calendar, "timed-1", _renamed(10))

    assert _exdates(_master(calendar.event.stored())) == [
        datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
        datetime(2026, 7, 20, 10, 0, tzinfo=UTC),
    ]


THIRD_MOVED_SERIES = FIRST_MOVED_SERIES.replace(
    "RECURRENCE-ID:20260706T090000Z\nDTSTART:20260706T110000Z\nDTEND:20260706T120000Z",
    "RECURRENCE-ID:20260720T090000Z\nDTSTART:20260720T110000Z\nDTEND:20260720T120000Z",
)


def test_ending_a_series_at_a_moved_first_occurrence_keeps_its_time() -> None:
    calendar = FakeCalendar(FIRST_MOVED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup moved",
            "dtstart": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 12, 0, tzinfo=UTC),
            "rrule": "",
        },
        recurrence_id=FIRST_OCCURRENCE,
        this_and_future=True,
    )

    stored = calendar.event.stored()
    assert _overrides(stored) == []
    master = _master(stored)
    assert "RRULE" not in master
    assert master["DTSTART"].dt == datetime(2026, 7, 6, 11, 0, tzinfo=UTC)


def test_ending_a_series_from_a_moved_occurrence_on_keeps_its_time() -> None:
    calendar = FakeCalendar(THIRD_MOVED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup moved",
            "dtstart": datetime(2026, 7, 20, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 20, 12, 0, tzinfo=UTC),
            "rrule": "",
        },
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
    )

    tail = calendar.created[0].stored()
    assert _overrides(tail) == []
    assert _master(tail)["DTSTART"].dt == datetime(2026, 7, 20, 11, 0, tzinfo=UTC)


def test_a_new_rule_from_a_moved_occurrence_on_keeps_that_occurrence_moved() -> None:
    calendar = FakeCalendar(THIRD_MOVED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup moved",
            "dtstart": datetime(2026, 7, 20, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 20, 12, 0, tzinfo=UTC),
            "rrule": "FREQ=DAILY",
        },
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
    )

    tail = calendar.created[0].stored()
    assert _master(tail)["RRULE"].to_ical() == b"FREQ=DAILY"
    [override] = _overrides(tail)
    assert override["DTSTART"].dt == datetime(2026, 7, 20, 11, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("rule", "occurrence", "moved", "respelled"),
    [
        (
            "FREQ=WEEKLY;BYDAY=MO",
            THIRD_OCCURRENCE,
            datetime(2026, 7, 21, 9, 0, tzinfo=UTC),
            "FREQ=WEEKLY;BYDAY=TU",
        ),
        (
            "FREQ=MONTHLY;BYMONTHDAY=6",
            "2026-09-06 09:00:00+00:00",
            datetime(2026, 9, 7, 9, 0, tzinfo=UTC),
            "FREQ=MONTHLY;BYMONTHDAY=7",
        ),
    ],
)
def test_moving_a_tail_to_another_day_takes_the_rule_as_respelled(
    rule: str, occurrence: str, moved: datetime, respelled: str
) -> None:
    calendar = FakeCalendar(TIMED_SERIES.replace("FREQ=WEEKLY", rule))

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": moved,
            "dtend": moved + timedelta(hours=1),
            "rrule": respelled,
        },
        recurrence_id=occurrence,
        this_and_future=True,
    )

    tail = _master(calendar.created[0].stored())
    assert tail["DTSTART"].dt == moved
    assert tail["RRULE"].to_ical() == respelled.encode()


def test_a_new_rule_for_a_tail_takes_what_is_left_of_an_echoed_count() -> None:
    calendar = FakeCalendar(COUNTED_SERIES)

    update_event(
        calendar,
        "counted-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 20, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 20, 10, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;INTERVAL=2;COUNT=10",
        },
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
    )

    rule = _master(calendar.created[0].stored())["RRULE"]
    assert rule["INTERVAL"] == [2]
    assert rule["COUNT"] == [8]


def test_a_tail_leaves_a_to_do_sharing_the_resource_and_the_method_behind() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace("VERSION:2.0\n", "VERSION:2.0\nMETHOD:REQUEST\n").replace(
            "END:VCALENDAR",
            "BEGIN:VTODO\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
            "SUMMARY:Prepare\nEND:VTODO\nEND:VCALENDAR",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {"summary": "Tail"},
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
    )

    tail = calendar.created[0].stored()
    assert tail.walk("VTODO") == []
    assert "METHOD" not in tail


def test_a_zoned_series_ending_on_a_date_splits_at_its_last_occurrence(
    berlin,
) -> None:
    calendar = FakeCalendar(
        TZID_SERIES.replace("T090000", "T003000")
        .replace("T100000", "T013000")
        .replace("RRULE:FREQ=WEEKLY", "RRULE:FREQ=WEEKLY;UNTIL=20260720")
    )

    update_event(
        calendar,
        "tz-1",
        {"summary": "Tail"},
        recurrence_id="2026-07-20 00:30:00+02:00",
        this_and_future=True,
    )

    assert len(calendar.created) == 1
    assert _master(calendar.event.stored())["RRULE"]["UNTIL"] == [
        datetime(2026, 7, 12, 22, 30, tzinfo=UTC)
    ]


def test_an_occurrence_decades_into_a_daily_series_can_be_edited() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace("20260706T", "19980101T").replace(
            "FREQ=WEEKLY", "FREQ=DAILY"
        )
    )

    update_event(
        calendar,
        "timed-1",
        {"summary": "Once"},
        recurrence_id="2026-09-22 09:00:00+00:00",
    )

    [override] = _overrides(calendar.event.stored())
    assert override["SUMMARY"] == "Once"


def test_deleting_a_detached_instance_leaves_the_others_unrevised() -> None:
    calendar = FakeCalendar(
        """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:orphans-1
DTSTAMP:20260101T000000Z
SEQUENCE:3
RECURRENCE-ID:20260713T090000Z
DTSTART:20260713T110000Z
DTEND:20260713T120000Z
SUMMARY:One
END:VEVENT
BEGIN:VEVENT
UID:orphans-1
DTSTAMP:20260101T000000Z
SEQUENCE:3
RECURRENCE-ID:20260720T090000Z
DTSTART:20260720T110000Z
DTEND:20260720T120000Z
SUMMARY:Two
END:VEVENT
END:VCALENDAR
"""
    )

    delete_event(calendar, "orphans-1", SECOND_OCCURRENCE)

    [kept] = calendar.event.stored().walk("VEVENT")
    assert kept["SUMMARY"] == "Two"
    assert kept["SEQUENCE"] == 3
    assert kept["DTSTAMP"].dt == datetime(2026, 1, 1, tzinfo=UTC)


def test_moving_a_series_revises_the_exceptions_it_moves() -> None:
    calendar = FakeCalendar(SERIES_WITH_OVERRIDE_AND_EXDATE)

    update_event(calendar, "timed-1", _renamed(10))

    [override] = _overrides(calendar.event.stored())
    assert override["RECURRENCE-ID"].dt == datetime(2026, 7, 13, 10, 0, tzinfo=UTC)
    assert override["DTSTAMP"].dt > datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("frequency", ["SECONDLY", "MINUTELY"])
def test_a_rule_denser_than_hourly_is_refused(frequency: str) -> None:
    calendar = FakeCalendar(TIMED_SERIES)

    with pytest.raises(Refused, match="rrule_too_dense"):
        update_event(calendar, "timed-1", {"rrule": f"FREQ={frequency}"})

    assert not calendar.event.saved


MONDAY_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:mon-1
DTSTAMP:20260101T000000Z
DTSTART;TZID=Europe/Berlin:20260706T090000
DTEND;TZID=Europe/Berlin:20260706T100000
RRULE:FREQ=WEEKLY;UNTIL=20260831T070000Z
EXDATE;TZID=Europe/Berlin:20260713T090000
EXDATE;TZID=Europe/Berlin:20260727T090000
SUMMARY:Standup
END:VEVENT
BEGIN:VEVENT
UID:mon-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID;TZID=Europe/Berlin:20260803T090000
DTSTART;TZID=Europe/Berlin:20260803T110000
DTEND;TZID=Europe/Berlin:20260803T120000
SUMMARY:Standup moved
END:VEVENT
END:VCALENDAR
"""
BERLIN = ZoneInfo("Europe/Berlin")
NEW_YORK = ZoneInfo("America/New_York")
# As the editor sends it: its own BYDAY, and UNTIL still at the old end date.
TUESDAYS = "FREQ=WEEKLY;BYDAY=TU;UNTIL=20260831T070000Z"


def _dates(values) -> list[date]:
    return [value.astimezone(BERLIN).date() for value in values]


def test_moving_a_series_to_another_weekday_takes_its_exceptions_along() -> None:
    calendar = FakeCalendar(MONDAY_SERIES)

    update_event(
        calendar,
        "mon-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 7, 9, 0, tzinfo=BERLIN),
            "dtend": datetime(2026, 7, 7, 10, 0, tzinfo=BERLIN),
            "rrule": TUESDAYS,
        },
    )

    stored = calendar.event.stored()
    assert _dates(_exdates(_master(stored))) == [date(2026, 7, 14), date(2026, 7, 28)]
    [override] = _overrides(stored)
    assert _dates([override["RECURRENCE-ID"].dt]) == [date(2026, 8, 4)]


def test_moving_the_rest_of_a_series_to_another_weekday_takes_its_exceptions() -> None:
    calendar = FakeCalendar(MONDAY_SERIES)

    update_event(
        calendar,
        "mon-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 21, 9, 0, tzinfo=BERLIN),
            "dtend": datetime(2026, 7, 21, 10, 0, tzinfo=BERLIN),
            "rrule": TUESDAYS,
        },
        recurrence_id="2026-07-20 07:00:00+00:00",
        this_and_future=True,
    )

    tail = calendar.created[0].stored()
    assert _dates(_exdates(_master(tail))) == [date(2026, 7, 28)]
    [override] = _overrides(tail)
    assert _dates([override["RECURRENCE-ID"].dt]) == [date(2026, 8, 4)]


ORGANIZED_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:invite-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY
ORGANIZER:mailto:me@example.com
ATTENDEE;PARTSTAT=ACCEPTED:mailto:me@example.com
ATTENDEE;PARTSTAT=ACCEPTED:mailto:bob@example.com
SUMMARY:Planning
END:VEVENT
BEGIN:VEVENT
UID:invite-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260803T090000Z
DTSTART:20260803T110000Z
DTEND:20260803T120000Z
ORGANIZER:mailto:me@example.com
ATTENDEE;PARTSTAT=ACCEPTED:mailto:me@example.com
ATTENDEE;PARTSTAT=DECLINED:mailto:bob@example.com
SUMMARY:Planning moved
END:VEVENT
END:VCALENDAR
"""


def test_a_split_off_series_asks_the_attendees_again_but_not_its_organizer() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)

    update_event(
        calendar,
        "invite-1",
        {"summary": "Planning, new room"},
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
        addresses=ME,
    )

    tail = calendar.created[0].stored()
    for component in tail.walk("VEVENT"):
        replies = {
            str(attendee): str(attendee.params["PARTSTAT"])
            for attendee in component["ATTENDEE"]
        }
        assert replies == {
            "mailto:me@example.com": "ACCEPTED",
            "mailto:bob@example.com": "NEEDS-ACTION",
        }


UNORGANIZED_SERIES = TIMED_SERIES.replace(
    "SUMMARY:", "ATTENDEE:mailto:bob@example.com\nSUMMARY:"
)


def test_an_organizer_named_for_one_occurrence_is_the_whole_series_one() -> None:
    """RFC 6638 3.1: one organizer for every component of the object."""
    calendar = FakeCalendar(UNORGANIZED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Moved", "attendees": ["bob@example.com", "ann@example.com"]},
        recurrence_id=SECOND_OCCURRENCE,
        own_address="mailto:me@example.com",
    )

    organizers = {
        str(component.get("ORGANIZER"))
        for component in calendar.event.stored().walk("VEVENT")
    }
    assert organizers == {"mailto:me@example.com"}


def test_an_organizer_named_for_a_split_reaches_the_exceptions_it_carries() -> None:
    calendar = FakeCalendar(TAIL_OVERRIDE_SERIES)

    update_event(
        calendar,
        "o-1",
        {"summary": "Onwards", "attendees": ["bob@example.com"]},
        recurrence_id="2026-07-20T09:00:00+00:00",
        this_and_future=True,
        own_address="mailto:me@example.com",
    )

    tail = calendar.created[0].stored()
    organizers = [str(component.get("ORGANIZER")) for component in tail.walk("VEVENT")]
    assert organizers == ["mailto:me@example.com", "mailto:me@example.com"]


@pytest.mark.parametrize(
    ("recurrence_id", "this_and_future"),
    [(None, False), (SECOND_OCCURRENCE, False), (SECOND_OCCURRENCE, True)],
    ids=["series", "occurrence", "onwards"],
)
def test_renaming_an_event_with_attendees_but_no_organizer_invites_nobody(
    recurrence_id: str | None, this_and_future: bool
) -> None:
    calendar = FakeCalendar(UNORGANIZED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Renamed"},
        recurrence_id=recurrence_id,
        this_and_future=this_and_future,
        own_address="mailto:me@example.com",
    )

    written = [calendar.event.stored(), *(item.stored() for item in calendar.created)]
    components = [item for document in written for item in document.walk("VEVENT")]
    assert "Renamed" in {str(component["SUMMARY"]) for component in components}
    assert not any("ORGANIZER" in component for component in components)


def test_a_date_until_on_a_timed_series_ends_with_that_day() -> None:
    """RFC 5545 3.3.10 wants UNTIL in the value type of DTSTART."""
    calendar = FakeCalendar(TZID_SERIES)

    update_event(calendar, "tz-1", {"rrule": "FREQ=DAILY;UNTIL=20260710"})

    until = _master(calendar.event.stored())["RRULE"]["UNTIL"][0]
    assert until == datetime(2026, 7, 10, 21, 59, 59, tzinfo=UTC)


def test_a_series_that_stops_recurring_loses_its_exclusion_rule_too() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "RRULE:FREQ=WEEKLY", "RRULE:FREQ=WEEKLY\nEXRULE:FREQ=MONTHLY"
        )
    )

    update_event(calendar, "timed-1", {"rrule": ""})

    assert "EXRULE" not in _master(calendar.event.stored())


@pytest.mark.parametrize(
    ("recurrence_id", "this_and_future"),
    [(None, False), (SECOND_OCCURRENCE, False), (SECOND_OCCURRENCE, True)],
    ids=["series", "occurrence", "onwards"],
)
@pytest.mark.parametrize("description", ["Agenda in the doc", None])
def test_a_description_reaches_the_part_of_the_series_edited(
    recurrence_id: str | None, this_and_future: bool, description: str | None
) -> None:
    calendar = FakeCalendar(DETAILED_SERIES)

    update_event(
        calendar,
        "detailed-1",
        {"description": description},
        recurrence_id=recurrence_id,
        this_and_future=this_and_future,
    )

    if this_and_future:
        edited = _master(calendar.created[0].stored())
    elif recurrence_id:
        [edited] = _overrides(calendar.event.stored())
    else:
        edited = _master(calendar.event.stored())
    assert edited.get("DESCRIPTION") == description


ME = ["mailto:me@example.com"]


def _replies(component) -> dict[str, str]:
    held = component.get("ATTENDEE")
    lines = held if isinstance(held, list) else [held]
    return {str(line): str(line.params.get("PARTSTAT", "")) for line in lines}


def test_answering_one_occurrence_leaves_the_rest_of_the_series_open() -> None:
    from custom_components.ha_caldav.recurrence import respond_to_invitation

    calendar = FakeCalendar(INVITED_SERIES)

    respond_to_invitation(calendar, "timed-1", "DECLINED", ME, SECOND_OCCURRENCE)

    stored = calendar.event.stored()
    [override] = _overrides(stored)
    assert override["RECURRENCE-ID"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    assert override["DTSTART"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    assert _replies(override) == {"mailto:me@example.com": "DECLINED"}
    assert _replies(_master(stored)) == {"mailto:me@example.com": ""}
    assert int(override["SEQUENCE"]) == 4


def test_answering_an_occurrence_that_has_an_exception_answers_that_one() -> None:
    from custom_components.ha_caldav.recurrence import respond_to_invitation

    calendar = FakeCalendar(
        SERIES_WITH_OVERRIDE.replace(
            "SUMMARY:Standup moved\n",
            "SUMMARY:Standup moved\nORGANIZER:mailto:boss@example.com\n"
            "ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:me@example.com\n",
        )
    )

    respond_to_invitation(calendar, "timed-1", "ACCEPTED", ME, SECOND_OCCURRENCE)

    stored = calendar.event.stored()
    [override] = _overrides(stored)
    assert _replies(override) == {"mailto:me@example.com": "ACCEPTED"}
    assert "ATTENDEE" not in _master(stored)


def test_answering_a_day_the_series_does_not_fall_on_is_refused() -> None:
    from custom_components.ha_caldav.recurrence import respond_to_invitation

    calendar = FakeCalendar(INVITED_SERIES)

    with pytest.raises(Refused, match="occurrence_not_found"):
        respond_to_invitation(
            calendar, "timed-1", "ACCEPTED", ME, "2026-07-14 09:00:00+00:00"
        )

    assert not calendar.event.saved


def test_answering_one_occurrence_of_a_series_we_are_not_on_adds_no_exception() -> None:
    from custom_components.ha_caldav.recurrence import respond_to_invitation

    calendar = FakeCalendar(TIMED_SERIES)

    with pytest.raises(Refused, match="not_an_attendee"):
        respond_to_invitation(calendar, "timed-1", "ACCEPTED", ME, SECOND_OCCURRENCE)

    assert not calendar.event.saved


APPLE = (
    "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Apple Inc.//macOS 15.0//EN\n"
    "BEGIN:VEVENT\nUID:apple-1\nDTSTAMP:20260101T000000Z\n"
    "DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\n"
    "RRULE:FREQ=WEEKLY;COUNT=4\nSUMMARY:Dentist\nLOCATION:Main St 1\n"
    "X-APPLE-STRUCTURED-LOCATION;VALUE=URI;X-APPLE-RADIUS=70;X-TITLE=Main St 1:"
    "geo:52.520008,13.404954\nEND:VEVENT\nEND:VCALENDAR\n"
)


def _unfolded(text: str) -> str:
    return text.replace("\r\n ", "").replace("\n ", "")


def test_a_rename_keeps_the_map_location_of_apple_calendar() -> None:
    calendar = FakeCalendar(APPLE)

    update_event(calendar, "apple-1", {"summary": "Dentist, moved"})

    assert "geo:52.520008,13.404954" in _unfolded(calendar.event.data)


def test_deleting_one_occurrence_keeps_the_map_location_of_apple_calendar() -> None:
    calendar = FakeCalendar(APPLE)

    delete_event(calendar, "apple-1", "2026-07-13 09:00:00+00:00")

    assert "geo:52.520008,13.404954" in _unfolded(calendar.event.data)


@pytest.mark.parametrize(
    ("recurrence_id", "this_and_future"),
    [(None, False), (SECOND_OCCURRENCE, False), (FIRST_OCCURRENCE, True)],
    ids=["series", "occurrence", "from_the_first"],
)
def test_an_alarm_alone_is_no_new_version_and_announced_to_no_one(
    recurrence_id: str | None, this_and_future: bool
) -> None:
    calendar = FakeCalendar(INVITED_SERIES.replace("boss@", "me@"))

    update_event(
        calendar,
        "timed-1",
        {"alarms": [15]},
        recurrence_id=recurrence_id,
        this_and_future=this_and_future,
        addresses=ME,
    )

    stored = calendar.event.stored()
    edited = _overrides(stored)[0] if recurrence_id == SECOND_OCCURRENCE else None
    edited = edited if edited is not None else _master(stored)
    assert "BEGIN:VALARM" in edited.to_ical().decode()
    assert int(edited["SEQUENCE"]) == 4
    assert edited["DTSTAMP"].dt > datetime(2026, 1, 1, tzinfo=UTC)
    assert calendar.event.save_kwargs["headers"]["Schedule-Reply"] == "F"


def test_an_alarm_alone_from_a_changed_first_occurrence_is_no_new_version() -> None:
    organized = "SEQUENCE:4\nORGANIZER:mailto:me@example.com\n"
    changed_first = (
        "BEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
        f"RECURRENCE-ID:20260706T090000Z\n{organized}"
        "DTSTART:20260706T110000Z\nDTEND:20260706T120000Z\n"
        "SUMMARY:Standup moved\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "SUMMARY:Standup\n", f"SUMMARY:Standup\n{organized}"
        ).replace("END:VCALENDAR\n", changed_first)
    )

    update_event(
        calendar,
        "timed-1",
        {"alarms": [15]},
        recurrence_id=FIRST_OCCURRENCE,
        this_and_future=True,
        addresses=ME,
    )

    [changed] = _overrides(calendar.event.stored())
    assert "BEGIN:VALARM" in changed.to_ical().decode()
    assert int(changed["SEQUENCE"]) == 4


def _answers(component) -> dict[str, tuple[str, str]]:
    return {
        str(line): (str(line.params.get("PARTSTAT", "")), str(line.params.get("RSVP")))
        for line in component["ATTENDEE"]
    }


ASKED_AGAIN = {
    "mailto:me@example.com": ("ACCEPTED", "None"),
    "mailto:bob@example.com": ("NEEDS-ACTION", "TRUE"),
}


def test_the_organizer_moving_a_series_asks_the_others_again() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)

    update_event(
        calendar,
        "invite-1",
        {"summary": "Planning, new room", "rrule": "FREQ=WEEKLY;BYDAY=MO"},
        addresses=ME,
    )
    assert _answers(_master(calendar.event.stored()))["mailto:bob@example.com"] == (
        "ACCEPTED",
        "None",
    )

    update_event(
        calendar,
        "invite-1",
        {
            "dtstart": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
        },
        addresses=ME,
    )

    stored = calendar.event.stored()
    assert _answers(_master(stored)) == ASKED_AGAIN
    [override] = _overrides(stored)
    assert _answers(override) == ASKED_AGAIN


def test_another_time_zone_for_a_series_asks_the_others_again() -> None:
    """The first occurrence stays, those after a clock change don't."""
    calendar = FakeCalendar(ORGANIZED_SERIES)

    update_event(calendar, "invite-1", {"time_zone": NEW_YORK}, addresses=ME)

    assert _answers(_master(calendar.event.stored())) == ASKED_AGAIN


@pytest.mark.parametrize(
    "data",
    [
        {"dtend": datetime(2026, 7, 6, 10, 30, tzinfo=UTC)},
        {"rrule": "FREQ=DAILY"},
    ],
    ids=["end", "rule"],
)
def test_a_new_end_or_rule_asks_the_others_again_but_not_on_an_untouched_exception(
    data: dict,
) -> None:
    ics = ORGANIZED_SERIES.replace("20260803T12", "20260803T13")
    calendar = FakeCalendar(ics.replace("20260803", "20260720"))

    update_event(calendar, "invite-1", data, addresses=ME)

    stored = calendar.event.stored()
    assert _answers(_master(stored)) == ASKED_AGAIN
    [override] = _overrides(stored)
    assert _answers(override)["mailto:bob@example.com"] == ("DECLINED", "None")


def test_the_organizer_moving_one_occurrence_asks_the_others_again_for_it() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)

    update_event(
        calendar,
        "invite-1",
        {"summary": "Planning, one off"},
        recurrence_id=SECOND_OCCURRENCE,
        addresses=ME,
    )
    update_event(
        calendar,
        "invite-1",
        {
            "dtstart": datetime(2026, 7, 13, 14, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 15, 0, tzinfo=UTC),
        },
        recurrence_id=SECOND_OCCURRENCE,
        addresses=ME,
    )

    stored = calendar.event.stored()
    moved = next(
        override
        for override in _overrides(stored)
        if override["RECURRENCE-ID"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    )
    assert _answers(moved) == ASKED_AGAIN
    assert _answers(_master(stored))["mailto:bob@example.com"] == ("ACCEPTED", "None")


def test_a_move_leaves_every_address_of_the_organizer_answered() -> None:
    calendar = FakeCalendar(
        ORGANIZED_SERIES.replace(
            "ATTENDEE;PARTSTAT=ACCEPTED:mailto:me@example.com",
            "ATTENDEE;PARTSTAT=ACCEPTED:https://dav.test/principals/me/",
        )
    )

    update_event(
        calendar,
        "invite-1",
        {"dtstart": datetime(2026, 7, 6, 10, 0, tzinfo=UTC)},
        addresses=[*ME, "https://dav.test/principals/me/"],
    )

    assert _answers(_master(calendar.event.stored())) == {
        "https://dav.test/principals/me/": ("ACCEPTED", "None"),
        "mailto:bob@example.com": ("NEEDS-ACTION", "TRUE"),
    }


FOREIGN_ORGANIZER = {
    "everywhere": ORGANIZED_SERIES.replace(
        "ORGANIZER:mailto:me@", "ORGANIZER:mailto:boss@"
    ),
    "on_an_exception": ORGANIZED_SERIES.replace(
        "ORGANIZER:mailto:me@example.com\n", "", 1
    ).replace("ORGANIZER:mailto:me@", "ORGANIZER:mailto:boss@"),
}


@pytest.mark.parametrize("named", FOREIGN_ORGANIZER)
def test_an_attendee_cannot_split_an_invitation_its_organizer_sends_again(
    named: str,
) -> None:
    calendar = FakeCalendar(FOREIGN_ORGANIZER[named])

    with pytest.raises(Refused, match="invitation_split"):
        update_event(
            calendar,
            "invite-1",
            {"dtstart": datetime(2026, 7, 20, 10, 0, tzinfo=UTC)},
            recurrence_id=THIRD_OCCURRENCE,
            this_and_future=True,
            addresses=ME,
        )

    assert not calendar.event.saved
    assert calendar.created == []


@pytest.mark.parametrize("named", FOREIGN_ORGANIZER)
def test_an_attendee_cannot_delete_an_invitation_from_a_later_occurrence_on(
    named: str,
) -> None:
    calendar = FakeCalendar(FOREIGN_ORGANIZER[named])

    with pytest.raises(Refused, match="invitation_shortened"):
        delete_event(
            calendar,
            "invite-1",
            recurrence_id=THIRD_OCCURRENCE,
            this_and_future=True,
            addresses=ME,
        )
    assert not calendar.event.saved
    assert not calendar.event.deleted

    delete_event(
        calendar,
        "invite-1",
        recurrence_id="2026-07-06 09:00:00+00:00",
        this_and_future=True,
        addresses=ME,
    )
    assert calendar.event.deleted


def test_an_organizer_deletes_a_series_from_a_later_occurrence_on() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)

    delete_event(
        calendar,
        "invite-1",
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
        addresses=ME,
    )

    assert "UNTIL" in calendar.event.stored().walk("VEVENT")[0]["RRULE"]


def test_a_series_kept_at_its_length_written_as_a_duration_keeps_the_answers() -> None:
    calendar = FakeCalendar(
        ORGANIZED_SERIES.replace("DTEND:20260706T100000Z", "DURATION:PT1H", 1)
    )

    update_event(
        calendar,
        "invite-1",
        {
            "summary": "Planning, new room",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=UTC),
        },
        addresses=ME,
    )

    assert _answers(_master(calendar.event.stored()))["mailto:bob@example.com"] == (
        "ACCEPTED",
        "None",
    )


STANDUP_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:inv
DTSTAMP:20260101T000000Z
DTSTART:20260105T090000Z
DTEND:20260105T100000Z
RRULE:FREQ=DAILY;COUNT=5
SUMMARY:Standup
SEQUENCE:2
ORGANIZER:mailto:me@example.com
ATTENDEE;PARTSTAT=ACCEPTED:mailto:me@example.com
ATTENDEE;PARTSTAT=ACCEPTED:mailto:bob@example.com
END:VEVENT
END:VCALENDAR
"""


NO_END = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:ne
DTSTAMP:20260101T000000Z
DTSTART;VALUE=DATE:20260706
SUMMARY:Offsite
SEQUENCE:1
ORGANIZER:mailto:me@example.com
ATTENDEE;PARTSTAT=ACCEPTED:mailto:me@example.com
ATTENDEE;PARTSTAT=ACCEPTED:mailto:bob@example.com
END:VEVENT
END:VCALENDAR
"""


def test_a_quiet_reminder_split_the_attendees_would_never_follow_is_refused() -> None:
    alone = FakeCalendar(
        "".join(
            line
            for line in ORGANIZED_SERIES.splitlines(keepends=True)
            if not line.startswith("ATTENDEE")
        )
    )
    calendar = FakeCalendar(ORGANIZED_SERIES)

    def split(target: FakeCalendar) -> None:
        update_event(
            target,
            "invite-1",
            {"alarms": [15]},
            recurrence_id=THIRD_OCCURRENCE,
            this_and_future=True,
            addresses=ME,
        )

    split(alone)
    with pytest.raises(Refused, match="alarm_split"):
        split(calendar)

    assert alone.created
    assert not calendar.event.saved
    assert calendar.created == []


@pytest.mark.parametrize(
    ("start", "dtstart", "dtend"),
    [
        ("DTSTART;VALUE=DATE:20260706", date(2026, 7, 6), date(2026, 7, 7)),
        (
            "DTSTART:20260706T090000Z",
            datetime(2026, 7, 6, 9, tzinfo=UTC),
            datetime(2026, 7, 6, 9, tzinfo=UTC),
        ),
    ],
    ids=["all_day", "timed"],
)
def test_renaming_an_event_without_an_end_asks_no_one_again(
    start: str, dtstart: date, dtend: date
) -> None:
    calendar = FakeCalendar(NO_END.replace("DTSTART;VALUE=DATE:20260706", start))

    update_event(
        calendar,
        "ne",
        {
            "summary": "Offsite, renamed",
            "dtstart": dtstart,
            "dtend": dtend,
            "description": None,
            "location": None,
        },
        addresses=["mailto:me@example.com"],
    )

    stored = ICalendar.from_ical(calendar.event.data).walk("VEVENT")[0]
    replies = [str(attendee.params["PARTSTAT"]) for attendee in stored["ATTENDEE"]]
    assert replies == ["ACCEPTED", "ACCEPTED"]


@pytest.mark.parametrize("this_and_future", [False, True], ids=["one", "following"])
def test_without_an_own_address_an_organized_event_moved_keeps_the_replies(
    this_and_future: bool,
) -> None:
    calendar = FakeCalendar(
        STANDUP_SERIES.replace("ORGANIZER:mailto:me@", "ORGANIZER:mailto:boss@")
    )

    update_event(
        calendar,
        "inv",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 1, 7, 10, tzinfo=UTC),
            "dtend": datetime(2026, 1, 7, 11, tzinfo=UTC),
            "description": None,
            "location": None,
        },
        recurrence_id="2026-01-07T09:00:00+00:00",
        this_and_future=this_and_future,
        addresses=[],
    )

    written = [calendar.event.data, *(created.data for created in calendar.created)]
    replies = {
        str(attendee.params["PARTSTAT"])
        for data in written
        for vevent in ICalendar.from_ical(data).walk("VEVENT")
        for attendee in vevent["ATTENDEE"]
    }
    assert replies == {"ACCEPTED"}


def _thunderbird_series(rule: str, day: str = "20261102") -> str:
    return (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Mozilla.org/NONSGML Mozilla Calendar"
        " V1.1//EN\nBEGIN:VEVENT\nUID:tb-1\nDTSTAMP:20260101T000000Z\n"
        f"DTSTART;TZID=Europe/Berlin:{day}T090000\n"
        f"DTEND;TZID=Europe/Berlin:{day}T100000\n"
        f"RRULE:{rule}\nSUMMARY:Work\nEND:VEVENT\nEND:VCALENDAR\n"
    )


def _starts_in(calendar: FakeCalendar, zone: ZoneInfo) -> list[datetime]:
    low, high = datetime(2026, 11, 1, tzinfo=UTC), datetime(2029, 4, 1, tzinfo=UTC)
    documents = [calendar.event.stored(), *(made.stored() for made in calendar.created)]
    return sorted(
        item["DTSTART"].dt.astimezone(zone)
        for document in documents
        for item in recurring_ical_events.of(document).between(low, high)
    )


def _moved_in_the_editor(
    calendar: FakeCalendar, rule: str, start: datetime, **kwargs
) -> None:
    update_event(
        calendar,
        "tb-1",
        {
            "summary": "Work",
            "dtstart": start,
            "dtend": start + timedelta(hours=1),
            "description": None,
            "location": None,
            "rrule": rule,
        },
        from_editor=True,
        **kwargs,
    )


# What ha-recurrence-rule-editor.ts sends for these once the start moves.
_CUT_BY_THE_EDITOR = [
    ("FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR", "FREQ=DAILY", "20261102"),
    ("FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1", "FREQ=MONTHLY", "20261130"),
    ("FREQ=MONTHLY;BYMONTHDAY=2,16", "FREQ=MONTHLY;BYMONTHDAY=2", "20261102"),
    ("FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU;COUNT=5", "FREQ=YEARLY;COUNT=5", "20270328"),
    ("FREQ=MONTHLY;BYDAY=1MO;BYMONTH=1,4,7,10", "FREQ=MONTHLY;BYDAY=+1MO", "20270104"),
    (
        "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,SU;WKST=SU",
        "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,SU",
        "20261102",
    ),
]


@pytest.mark.parametrize(("stored", "sent", "day"), _CUT_BY_THE_EDITOR)
def test_moving_a_series_in_the_editor_keeps_the_parts_it_cannot_show(
    stored: str, sent: str, day: str
) -> None:
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeCalendar(_thunderbird_series(stored, day))
    before = _starts_in(calendar, berlin)
    start = datetime.strptime(f"{day}T10", "%Y%m%dT%H").replace(tzinfo=berlin)

    _moved_in_the_editor(calendar, sent, start)

    assert _starts_in(calendar, berlin) == [m + timedelta(hours=1) for m in before]


def test_moving_a_weekday_series_from_an_occurrence_on_keeps_the_weekends_free() -> (
    None
):
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeCalendar(_thunderbird_series("FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR"))

    _moved_in_the_editor(
        calendar,
        "FREQ=DAILY",
        datetime(2026, 11, 16, 10, tzinfo=berlin),
        recurrence_id="2026-11-16T09:00:00+01:00",
        this_and_future=True,
    )

    assert [m for m in _starts_in(calendar, berlin) if m.weekday() >= 5] == []


@pytest.mark.parametrize(
    ("day", "scope"),
    [
        (2, {}),
        (18, {"recurrence_id": "20261118T140000Z", "this_and_future": True}),
    ],
    ids=["whole", "later"],
)
def test_a_time_past_midnight_in_the_zone_of_a_series_keeps_the_days_shown(
    day: int, scope: dict
) -> None:
    calendar = FakeCalendar(
        _thunderbird_series("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE")
        .replace("Europe/Berlin:20261102T10", "Asia/Tokyo:20261103T00")
        .replace("Europe/Berlin:20261102T09", "Asia/Tokyo:20261102T23")
    )
    before = _starts_in(calendar, UTC)

    _moved_in_the_editor(
        calendar,
        "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE",
        datetime(2026, 11, day, 16, tzinfo=UTC),
        **scope,
    )

    assert _starts_in(calendar, UTC) == [
        m + timedelta(hours=2 if m.date() >= date(2026, 11, day) else 0) for m in before
    ]


_LATE_EVENING = (
    _thunderbird_series("FREQ=DAILY;INTERVAL=3")
    .replace("Europe/Berlin:20261102T10", "America/New_York:20261103T00")
    .replace("Europe/Berlin:20261102T09", "America/New_York:20261102T23")
)


def _with_exception(ics: str, slot: str, start: str, end: str) -> str:
    return ics.replace(
        "END:VCALENDAR",
        "BEGIN:VEVENT\nUID:tb-1\nDTSTAMP:20260101T000000Z\n"
        f"RECURRENCE-ID;TZID=America/New_York:{slot}\nDTSTART;{start}\nDTEND;{end}\n"
        "SUMMARY:Work\nEND:VEVENT\nEND:VCALENDAR",
    )


@pytest.mark.usefixtures("berlin")
def test_a_new_end_from_an_occurrence_made_all_day_keeps_the_days_of_the_rest() -> None:
    calendar = FakeCalendar(
        _with_exception(
            _LATE_EVENING.replace("T230000", "T223000").replace(
                "DAILY;INTERVAL=3", "WEEKLY;BYDAY=MO"
            ),
            "20261109T223000",
            "VALUE=DATE:20261109",
            "VALUE=DATE:20261110",
        ).replace("America/New_York", "Europe/London")
    )

    update_event(
        calendar,
        "tb-1",
        {
            "summary": "Work",
            "dtstart": date(2026, 11, 9),
            "dtend": date(2026, 11, 10),
            "rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=MO",
        },
        recurrence_id="20261109T223000Z",
        this_and_future=True,
        from_editor=True,
    )

    [tail] = [made.stored() for made in calendar.created]
    london = ZoneInfo("Europe/London")
    assert _master(tail)["DTSTART"].dt == datetime(2026, 11, 9, 22, 30, tzinfo=london)
    [whole_day] = _overrides(tail)
    assert whole_day["DTSTART"].dt == date(2026, 11, 9)


@pytest.mark.usefixtures("berlin")
def test_a_series_in_another_zone_made_all_day_keeps_the_day_of_a_later_date() -> None:
    calendar = FakeCalendar(
        _with_exception(
            _LATE_EVENING,
            "20261105T230000",
            "TZID=America/New_York:20261106T010000",
            "TZID=America/New_York:20261106T020000",
        )
    )

    update_event(
        calendar,
        "tb-1",
        {
            "summary": "Work",
            "dtstart": date(2026, 11, 3),
            "dtend": date(2026, 11, 4),
            "rrule": "FREQ=DAILY;INTERVAL=3",
        },
        from_editor=True,
    )

    [later] = _overrides(calendar.event.stored())
    assert later["RECURRENCE-ID"].dt == later["DTSTART"].dt == date(2026, 11, 6)


@pytest.mark.parametrize("wkst", ["", ";WKST=SU"], ids=["default", "sunday"])
@pytest.mark.usefixtures("berlin")
def test_a_series_in_another_zone_made_all_day_takes_the_days_shown(wkst: str) -> None:
    calendar = FakeCalendar(
        _LATE_EVENING.replace(
            "FREQ=DAILY;INTERVAL=3", f"FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE,SU{wkst}"
        )
    )
    before = _starts_in(calendar, UTC)

    update_event(
        calendar,
        "tb-1",
        {
            "summary": "Work",
            "dtstart": date(2026, 11, 3),
            "dtend": date(2026, 11, 4),
            "rrule": "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE,SU",
        },
        from_editor=True,
    )

    after = recurring_ical_events.of(calendar.event.stored()).between(
        date(2026, 11, 1), date(2027, 11, 1)
    )
    assert sorted(item["DTSTART"].dt for item in after) == [
        start.date() for start in before if start.date() < date(2027, 11, 1)
    ]


@pytest.mark.usefixtures("berlin")
def test_making_a_series_all_day_from_an_occurrence_moved_earlier_keeps_the_day() -> (
    None
):
    calendar = FakeCalendar(
        _with_exception(
            _LATE_EVENING.replace("America/New_York", "Asia/Tokyo")
            .replace("20261103T00", "20261103T01")
            .replace("20261102T23", "20261103T00"),
            "20261103T000000",
            "TZID=Asia/Tokyo:20261102T230000",
            "TZID=Asia/Tokyo:20261103T000000",
        ).replace(
            "RECURRENCE-ID;TZID=America/New_York", "RECURRENCE-ID;TZID=Asia/Tokyo"
        )
    )

    update_event(
        calendar,
        "tb-1",
        {
            "summary": "Work",
            "dtstart": date(2026, 11, 2),
            "dtend": date(2026, 11, 3),
            "rrule": "FREQ=DAILY;INTERVAL=3",
        },
        recurrence_id="20261102T150000Z",
        this_and_future=True,
        from_editor=True,
    )

    assert _master(calendar.event.stored())["DTSTART"].dt == date(2026, 11, 2)


@pytest.mark.parametrize(
    ("rule", "sent", "kept"),
    [
        ("FREQ=WEEKLY;BYDAY=MO,TH", "FREQ=WEEKLY;BYDAY=MO,TH", "MO,TH"),
        ("FREQ=WEEKLY;BYDAY=TH", "FREQ=WEEKLY;COUNT=3;BYDAY=FR", "TH"),
    ],
    ids=["renamed", "ended"],
)
@pytest.mark.usefixtures("berlin")
def test_an_edit_from_an_occurrence_made_all_day_keeps_the_weekdays_of_the_series(
    rule: str, sent: str, kept: str
) -> None:
    calendar = FakeCalendar(
        _with_exception(
            _LATE_EVENING.replace("FREQ=DAILY;INTERVAL=3", rule),
            "20261112T230000",
            "VALUE=DATE:20261113",
            "VALUE=DATE:20261114",
        )
    )

    update_event(
        calendar,
        "tb-1",
        {
            "summary": "Renamed",
            "dtstart": date(2026, 11, 13),
            "dtend": date(2026, 11, 14),
            "rrule": sent,
        },
        recurrence_id="20261113T040000Z",
        this_and_future=True,
        from_editor=True,
    )

    [tail] = [_master(made.stored()) for made in calendar.created]
    new_york = ZoneInfo("America/New_York")
    assert tail["DTSTART"].dt == datetime(2026, 11, 12, 23, tzinfo=new_york)
    assert ",".join(tail["RRULE"]["BYDAY"]) == kept


@pytest.mark.usefixtures("berlin")
def test_a_series_another_app_ends_late_in_its_zone_ends_that_day_once_all_day() -> (
    None
):
    calendar = FakeCalendar(
        _LATE_EVENING.replace("20261102T23", "20261102T12")
        .replace("20261103T00", "20261102T13")
        .replace("INTERVAL=3", "UNTIL=20261105T045959Z")
    )

    update_event(
        calendar,
        "tb-1",
        {
            "summary": "Work",
            "dtstart": date(2026, 11, 2),
            "dtend": date(2026, 11, 3),
            "rrule": "FREQ=DAILY;UNTIL=20261105T045959Z",
        },
        from_editor=True,
    )

    assert _master(calendar.event.stored())["RRULE"]["UNTIL"] == [date(2026, 11, 4)]


def test_moving_a_series_with_two_monthdays_a_day_in_the_editor_keeps_both() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeCalendar(
        _thunderbird_series("FREQ=MONTHLY;BYMONTHDAY=7,21;COUNT=4", "20261207")
    )

    with pytest.raises(Refused, match="rrule_mismatch"):
        _moved_in_the_editor(
            calendar,
            "FREQ=MONTHLY;COUNT=4;BYMONTHDAY=7",
            datetime(2026, 12, 8, 9, tzinfo=berlin),
            recurrence_id="2026-12-07 09:00:00+01:00",
            this_and_future=True,
        )

    assert not calendar.event.saved
    assert b"BYMONTHDAY=7,21" in _master(calendar.event.stored())["RRULE"].to_ical()


def _with_moved(ics: str, slot: str, day: str) -> str:
    return ics.replace(
        "END:VCALENDAR",
        "BEGIN:VEVENT\nUID:tb-1\nDTSTAMP:20260101T000000Z\n"
        f"RECURRENCE-ID;TZID=Europe/Berlin:{slot}T090000\n"
        f"DTSTART;TZID=Europe/Berlin:{day}T090000\n"
        f"DTEND;TZID=Europe/Berlin:{day}T100000\n"
        "SUMMARY:Work\nEND:VEVENT\nEND:VCALENDAR",
    )


@pytest.mark.parametrize(
    ("count", "slot", "day", "shown"),
    [
        (
            4,
            "20261102",
            "20261103",
            [
                "Tue 11-03 10:00",
                "Mon 11-09 10:00",
                "Mon 11-16 10:00",
                "Mon 11-23 10:00",
            ],
        ),
        (
            6,
            "20261116",
            "20261117",
            ["Mon 11-02 09:00", "Mon 11-09 09:00", "Tue 11-17 10:00"]
            + ["Mon 11-23 10:00", "Mon 11-30 10:00", "Mon 12-07 10:00"],
        ),
    ],
    ids=["first", "later"],
)
def test_a_new_time_from_an_occurrence_moved_to_another_day_keeps_the_weekday(
    berlin, count: int, slot: str, day: str, shown: list[str]
) -> None:
    calendar = FakeCalendar(
        _with_moved(
            _thunderbird_series(f"FREQ=WEEKLY;BYDAY=MO;COUNT={count}"), slot, day
        )
    )
    moved = datetime.strptime(f"{day}T10", "%Y%m%dT%H").replace(tzinfo=BERLIN)

    _moved_in_the_editor(
        calendar,
        f"FREQ=WEEKLY;COUNT={count};BYDAY=TU",
        moved,
        recurrence_id=f"{slot[:4]}-{slot[4:6]}-{slot[6:]} 09:00:00+01:00",
        this_and_future=True,
    )

    starts = [m.strftime("%a %m-%d %H:%M") for m in _starts_in(calendar, BERLIN)]
    assert starts == shown


@pytest.mark.parametrize(
    ("slot", "day", "shown"),
    [
        (
            "20261116",
            "20261116",
            ["Mon 11-02 09:00", "Mon 11-09 09:00"]
            + [f"Mon {day} 10:00" for day in ("11-16", "11-23", "11-30", "12-07")],
        ),
        (
            "20261116",
            "20261118",
            ["Mon 11-02 09:00", "Mon 11-09 09:00"]
            + [f"Wed {day} 10:00" for day in ("11-18", "11-25", "12-02", "12-09")],
        ),
        (
            "20261102",
            "20261104",
            [
                f"Wed {day} 10:00"
                for day in ("11-04", "11-11", "11-18", "11-25", "12-02", "12-09")
            ],
        ),
    ],
    ids=["back_to_its_slot", "another_day", "from_the_first"],
)
def test_another_day_picked_from_an_occurrence_moved_off_its_day_is_the_series_day(
    berlin, slot: str, day: str, shown: list[str]
) -> None:
    moved = f"{slot[:6]}{int(slot[6:]) + 1:02d}"
    calendar = FakeCalendar(
        _with_moved(_thunderbird_series("FREQ=WEEKLY;BYDAY=MO;COUNT=6"), slot, moved)
    )
    picked = datetime.strptime(f"{day}T10", "%Y%m%dT%H").replace(tzinfo=BERLIN)

    _moved_in_the_editor(
        calendar,
        f"FREQ=WEEKLY;COUNT=6;BYDAY={picked.strftime('%a').upper()[:2]}",
        picked,
        recurrence_id=f"{slot[:4]}-{slot[4:6]}-{slot[6:]} 09:00:00+01:00",
        this_and_future=True,
    )

    starts = [m.strftime("%a %m-%d %H:%M") for m in _starts_in(calendar, BERLIN)]
    assert starts == shown
    documents = [calendar.event.stored(), *(made.stored() for made in calendar.created)]
    window = (datetime(2026, 11, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC))
    assert {
        item["DTEND"].dt - item["DTSTART"].dt
        for document in documents
        for item in recurring_ical_events.of(document).between(*window)
    } == {timedelta(hours=1)}


def _starts_as_written(calendar: FakeCalendar) -> list[str]:
    low, high = datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 9, 1, tzinfo=UTC)
    documents = [calendar.event.stored(), *(made.stored() for made in calendar.created)]
    starts = sorted(
        item["DTSTART"].dt
        for document in documents
        for item in recurring_ical_events.of(document).between(low, high)
    )
    form = "%a %m-%d %H:%M" if isinstance(starts[0], datetime) else "%a %m-%d"
    return [start.strftime(form) for start in starts]


ALL_DAY_MOVED = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:allday-1
DTSTAMP:20260101T000000Z
DTSTART;VALUE=DATE:20260706
DTEND;VALUE=DATE:20260707
RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=4
SUMMARY:Bins
END:VEVENT
BEGIN:VEVENT
UID:allday-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID;VALUE=DATE:20260720
DTSTART;VALUE=DATE:20260721
DTEND;VALUE=DATE:20260722
SUMMARY:Bins
END:VEVENT
END:VCALENDAR
"""


def test_an_all_day_series_made_from_an_occurrence_moved_an_hour_keeps_the_weekday(
    berlin,
) -> None:
    calendar = FakeCalendar(
        SERIES_WITH_OVERRIDE.replace("FREQ=WEEKLY", "FREQ=WEEKLY;BYDAY=MO")
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": date(2026, 7, 13),
            "dtend": date(2026, 7, 14),
            "rrule": "FREQ=WEEKLY;BYDAY=MO",
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
        from_editor=True,
    )

    tail = _master(calendar.created[0].stored())
    assert tail["DTSTART"].dt == date(2026, 7, 13)
    assert tail["RRULE"]["BYDAY"] == ["MO"]


@pytest.mark.parametrize(
    ("zone", "time", "until"),
    [
        ("Europe/Berlin", "003000", "20261104T233000Z"),
        ("America/New_York", "200000", "20261106T010000Z"),
    ],
    ids=["after_midnight", "evening"],
)
def test_a_series_made_all_day_in_the_editor_keeps_its_last_day(
    request, zone: str, time: str, until: str
) -> None:
    request.getfixturevalue("berlin" if zone == "Europe/Berlin" else "new_york")
    calendar = FakeCalendar(
        _thunderbird_series(f"FREQ=DAILY;UNTIL={until}")
        .replace("Europe/Berlin", zone)
        .replace("T090000", f"T{time}")
        .replace("DTEND", "X-END")
    )

    update_event(
        calendar,
        "tb-1",
        {
            "summary": "Work",
            "dtstart": date(2026, 11, 2),
            "dtend": date(2026, 11, 3),
            "rrule": f"FREQ=DAILY;UNTIL={until}",
        },
        recurrence_id=None,
        from_editor=True,
    )

    assert _master(calendar.event.stored())["RRULE"]["UNTIL"] == [date(2026, 11, 5)]


def test_a_rename_in_the_editor_keeps_the_end_of_a_floating_series(new_york) -> None:
    calendar = FakeCalendar(
        FLOATING_SERIES.replace("FREQ=WEEKLY", "FREQ=WEEKLY;UNTIL=20260727T090000")
    )

    update_event(
        calendar,
        "float-1",
        {
            "summary": "Renamed",
            "dtstart": datetime(2026, 7, 6, 9, 0, tzinfo=NEW_YORK),
            "dtend": datetime(2026, 7, 6, 10, 0, tzinfo=NEW_YORK),
            "rrule": "FREQ=WEEKLY;UNTIL=20260727T130000Z",
        },
        from_editor=True,
    )

    assert _master(calendar.event.stored())["RRULE"]["UNTIL"] == [
        datetime(2026, 7, 27, 9, 0)
    ]


@pytest.mark.parametrize("rule", ["\nRRULE:FREQ=WEEKLY", ""], ids=["series", "single"])
def test_the_last_day_picked_for_an_event_in_another_time_zone_keeps_its_occurrence(
    berlin, rule: str
) -> None:
    """The day is on the other side of a daylight saving time change."""
    calendar = FakeCalendar(
        _thunderbird_series("FREQ=WEEKLY", "20270201")
        .replace("\nRRULE:FREQ=WEEKLY", rule)
        .replace("TZID=Europe/Berlin", "TZID=Asia/Tokyo")
    )

    _moved_in_the_editor(
        calendar,
        "FREQ=WEEKLY;BYDAY=MO;UNTIL=20270502T230000Z",
        datetime(2027, 2, 1, 1, 0, tzinfo=BERLIN),
    )

    assert _starts_in(calendar, BERLIN)[-1] == datetime(2027, 5, 3, 2, tzinfo=BERLIN)
    assert _master(calendar.event.stored())["RRULE"]["UNTIL"] == [
        datetime(2027, 5, 3, tzinfo=UTC)
    ]


@pytest.mark.parametrize(
    ("day", "weekday"), [("20261109", "MO"), ("20261108", "SU")], ids=["hour", "day"]
)
def test_the_last_day_picked_from_an_occurrence_moved_earlier_keeps_its_occurrence(
    berlin, day: str, weekday: str
) -> None:
    calendar = FakeCalendar(
        _with_moved(_thunderbird_series("FREQ=WEEKLY"), "20261109", day).replace(
            f"DTSTART;TZID=Europe/Berlin:{day}T090000",
            f"DTSTART;TZID=Europe/Berlin:{day}T070000",
        )
    )

    _moved_in_the_editor(
        calendar,
        f"FREQ=WEEKLY;BYDAY={weekday};UNTIL=20261130T060000Z",
        datetime.strptime(f"{day}T07", "%Y%m%dT%H").replace(tzinfo=BERLIN),
        recurrence_id="2026-11-09 09:00:00+01:00",
        this_and_future=True,
    )

    assert _starts_in(calendar, BERLIN)[-1] == datetime(2026, 11, 30, 9, tzinfo=BERLIN)
    [tail] = calendar.created
    assert _master(tail.stored())["RRULE"]["UNTIL"] == [
        datetime(2026, 11, 30, 8, tzinfo=UTC)
    ]


def test_a_rename_in_the_editor_keeps_the_end_another_app_set_after_the_last_date(
    berlin,
) -> None:
    rule = "FREQ=DAILY;UNTIL=20261130T225959Z"
    calendar = FakeCalendar(_thunderbird_series(rule))

    _moved_in_the_editor(calendar, rule, datetime(2026, 11, 2, 9, tzinfo=BERLIN))

    assert _master(calendar.event.stored())["RRULE"]["UNTIL"] == [
        datetime(2026, 11, 30, 22, 59, 59, tzinfo=UTC)
    ]


def test_a_longer_span_from_an_all_day_occurrence_moved_a_day_keeps_the_weekday(
    berlin,
) -> None:
    calendar = FakeCalendar(ALL_DAY_MOVED)

    update_event(
        calendar,
        "allday-1",
        {
            "summary": "Bins",
            "dtstart": date(2026, 7, 21),
            "dtend": date(2026, 7, 23),
            "rrule": "FREQ=WEEKLY;COUNT=4;BYDAY=TU",
        },
        recurrence_id="2026-07-20",
        this_and_future=True,
        from_editor=True,
    )

    assert _starts_as_written(calendar) == [
        "Mon 07-06",
        "Mon 07-13",
        "Tue 07-21",
        "Mon 07-27",
    ]


def test_a_new_time_from_a_floating_occurrence_moved_a_day_keeps_the_weekday(
    berlin,
) -> None:
    calendar = FakeCalendar(
        FLOATING_SERIES.replace(
            "RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=4\n"
        ).replace(
            "END:VEVENT\n",
            "END:VEVENT\nBEGIN:VEVENT\nUID:float-1\nDTSTAMP:20260101T000000Z\n"
            "RECURRENCE-ID:20260706T090000\nDTSTART:20260707T090000\n"
            "DTEND:20260707T100000\nSUMMARY:Standup\nEND:VEVENT\n",
        )
    )

    update_event(
        calendar,
        "float-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 7, 10, tzinfo=BERLIN),
            "dtend": datetime(2026, 7, 7, 11, tzinfo=BERLIN),
            "rrule": "FREQ=WEEKLY;COUNT=4;BYDAY=TU",
        },
        recurrence_id="2026-07-06 09:00:00+02:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _starts_as_written(calendar) == [
        "Tue 07-07 10:00",
        "Mon 07-13 10:00",
        "Mon 07-20 10:00",
        "Mon 07-27 10:00",
    ]


@pytest.mark.parametrize("end", ["COUNT=6", "UNTIL=20261109T090000Z"])
def test_an_end_set_in_the_editor_applies_to_a_rule_it_cannot_show(end: str) -> None:
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeCalendar(_thunderbird_series("FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR"))

    _moved_in_the_editor(
        calendar, f"FREQ=DAILY;{end}", datetime(2026, 11, 2, 10, tzinfo=berlin)
    )

    assert [m.day for m in _starts_in(calendar, berlin)] == [2, 3, 4, 5, 6, 9]


@pytest.mark.parametrize("later", [False, True], ids=["whole", "later"])
@pytest.mark.parametrize("respelled", [False, True], ids=["as_stored", "respelled"])
def test_another_first_day_of_a_weekday_series_leaves_its_exceptions_on_their_days(
    berlin, later: bool, respelled: bool
) -> None:
    """A deleted Thursday stays deleted once the series starts on another weekday."""
    rule = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
    calendar = FakeCalendar(
        _with_moved(
            _thunderbird_series(
                f"{rule};INTERVAL=1\nEXDATE;TZID=Europe/Berlin:20261112T090000"
                if respelled
                else f"{rule}\nEXDATE;TZID=Europe/Berlin:20261112T090000"
            ),
            "20261117",
            "20261118",
        )
    )
    start = datetime(2026, 11, 9 if later else 3, 9, 30, tzinfo=BERLIN)

    _moved_in_the_editor(
        calendar,
        rule,
        start,
        recurrence_id="2026-11-06 09:00:00+01:00" if later else None,
        this_and_future=later,
    )

    shown = [m.strftime("%a %m-%d %H:%M") for m in _starts_in(calendar, BERLIN)]
    first = shown.index("Mon 11-09 09:30")
    assert shown[first : first + 10] == [
        f"{day} 09:30"
        for day in ("Mon 11-09", "Tue 11-10", "Wed 11-11", "Fri 11-13", "Mon 11-16")
        + ("Wed 11-18", "Wed 11-18", "Thu 11-19", "Fri 11-20", "Mon 11-23")
    ]
    assert shown[:first] == (
        [f"{day} 09:00" for day in ("Mon 11-02", "Tue 11-03", "Wed 11-04", "Thu 11-05")]
        if later
        else [f"{day} 09:30" for day in ("Tue 11-03", "Wed 11-04", "Thu 11-05")]
        + ["Fri 11-06 09:30"]
    )


@pytest.mark.parametrize(
    ("rule", "start", "deleted", "moved"),
    [
        ("FREQ=MONTHLY", "20270205", "20270405", "20270405"),
        ("FREQ=YEARLY", "20270105", "20280105", "20280105"),
        ("FREQ=MONTHLY;INTERVAL=3;BYDAY=1TU", "20270202", "20270406", "20270504"),
    ],
    ids=["next_month", "next_year", "every_three_months"],
)
def test_another_month_or_year_leaves_a_deleted_date_where_the_rule_still_gives_it(
    berlin, rule: str, start: str, deleted: str, moved: str
) -> None:
    first = "20260105" if rule == "FREQ=YEARLY" else "20270105"
    calendar = FakeCalendar(
        _thunderbird_series(
            f"{rule}\nEXDATE;TZID=Europe/Berlin:{deleted}T090000", first
        )
    )

    _moved_in_the_editor(
        calendar,
        rule,
        datetime.strptime(f"{start}T09", "%Y%m%dT%H").replace(tzinfo=BERLIN),
    )

    [excluded] = _master(calendar.event.stored())["EXDATE"].dts
    assert excluded.dt.strftime("%Y%m%d %H:%M") == f"{moved} 09:00"


@pytest.mark.parametrize("later", [False, True], ids=["whole", "later"])
@pytest.mark.parametrize(
    ("rule", "days", "moved"),
    [
        (
            "FREQ=MONTHLY",
            ("20260828", "20260928", "20261028"),
            ("20260929", "20261029"),
        ),
        (
            "FREQ=YEARLY",
            ("20270228", "20280228", "20290228"),
            ("20280301", "20290301"),
        ),
    ],
)
def test_another_day_of_a_rule_without_days_moves_its_exceptions_along(
    berlin, rule: str, days: tuple[str, ...], moved: tuple[str, ...], later: bool
) -> None:
    first, deleted, _ = (
        datetime.strptime(f"{day}T09", "%Y%m%dT%H").replace(tzinfo=BERLIN)
        for day in days
    )
    start = first if later else first.replace(year=first.year - 1)
    calendar = FakeCalendar(
        _with_moved(
            _thunderbird_series(
                f"{rule}\nEXDATE;TZID=Europe/Berlin:{deleted:%Y%m%dT%H%M%S}"
            ).replace("20261102", f"{start:%Y%m%d}"),
            days[2],
            days[2],
        )
    )

    _moved_in_the_editor(
        calendar,
        rule,
        (first if later else start) + timedelta(days=1),
        recurrence_id=str(first) if later else None,
        this_and_future=later,
    )

    [written] = calendar.created or [calendar.event]
    master = _master(written.stored())
    [override] = _overrides(written.stored())
    assert moved == (
        f"{master['EXDATE'].dts[0].dt:%Y%m%d}",
        f"{override['RECURRENCE-ID'].dt:%Y%m%d}",
    )


@pytest.mark.parametrize("day", [10, 15], ids=["same day", "another day"])
def test_every_month_instead_of_every_second_lasts_until_the_end_shown(
    berlin, day: int
) -> None:
    start = date(2027, 1, day)
    calendar = _trash(
        date(2027, 1, 10), "FREQ=MONTHLY;INTERVAL=2;BYMONTHDAY=10;UNTIL=20271231"
    )

    update_event(
        calendar,
        "mondays",
        {
            "dtstart": start,
            "dtend": start + timedelta(days=1),
            "rrule": f"FREQ=MONTHLY;BYMONTHDAY={day};UNTIL=20271231",
        },
        from_editor=True,
    )

    assert _master(calendar.event.stored())["RRULE"]["UNTIL"] == [date(2027, 12, 31)]


def test_a_monthly_series_with_a_time_moved_by_an_action_keeps_its_last_date(
    berlin,
) -> None:
    calendar = _trash(
        datetime(2026, 6, 30, 9, tzinfo=BERLIN), "FREQ=MONTHLY;UNTIL=20261030T225959Z"
    )

    update_event(
        calendar,
        "mondays",
        {
            "dtstart": datetime(2026, 7, 1, 9, tzinfo=BERLIN),
            "dtend": datetime(2026, 7, 1, 10, tzinfo=BERLIN),
        },
    )

    assert _days_of(calendar) == ["07-01", "08-01", "09-01", "10-01", "11-01"]


def test_a_date_put_off_by_hours_follows_a_monthly_series_to_another_weekday(
    berlin,
) -> None:
    calendar = _trash(
        datetime(2026, 10, 5, 9, tzinfo=BERLIN), "FREQ=MONTHLY;BYDAY=1MO;COUNT=3"
    )
    update_event(
        calendar,
        "mondays",
        {
            "dtstart": datetime(2026, 11, 2, 11, tzinfo=BERLIN),
            "dtend": datetime(2026, 11, 2, 12, tzinfo=BERLIN),
        },
        "2026-11-02T09:00:00+01:00",
    )
    calendar = FakeCalendar(calendar.event.data)

    update_event(
        calendar,
        "mondays",
        {
            "dtstart": datetime(2026, 10, 8, 9, tzinfo=BERLIN),
            "dtend": datetime(2026, 10, 8, 10, tzinfo=BERLIN),
            "rrule": "FREQ=MONTHLY;BYDAY=2TH;COUNT=3",
        },
        from_editor=True,
    )

    [moved] = _overrides(calendar.event.stored())
    assert moved["DTSTART"].dt == datetime(2026, 11, 12, 11, tzinfo=BERLIN)


def test_a_second_change_within_a_second_has_a_later_stamp() -> None:
    ics, stamps = ORGANIZED_SERIES, []

    for summary in ("One", "Two"):
        calendar = FakeCalendar(ics)
        update_event(calendar, "invite-1", {"summary": summary}, addresses=ME)
        ics = calendar.event.data
        stamps.append(_master(calendar.event.stored())["DTSTAMP"].dt)

    assert stamps[0] < stamps[1]


@pytest.mark.parametrize("later", [False, True], ids=["whole", "later"])
def test_a_yearly_series_with_an_end_keeps_its_last_date_past_a_leap_day(
    berlin, later: bool
) -> None:
    rule, moved = "FREQ=YEARLY;UNTIL=20280210", date(2027, 3, 12)
    calendar = _trash(date(2027, 2, 10), rule)

    update_event(
        calendar,
        "mondays",
        {"dtstart": moved, "dtend": moved + timedelta(days=1), "rrule": rule},
        "2027-02-10" if later else None,
        later,
        from_editor=True,
    )

    found = recurring_ical_events.of(calendar.event.stored()).between(_JUNE_1, (2032,))
    assert [str(item["DTSTART"].dt) for item in found] == ["2027-03-12", "2028-03-12"]


@pytest.mark.parametrize(
    ("exception", "slot", "end", "shown"),
    [
        (
            "excluded",
            "20261102",
            "20261109",
            [("11-09 09:00", 2), ("11-16 09:00", 2), ("11-23 09:00", 2)],
        ),
        (
            "moved",
            "20261102",
            "20261103",
            [("11-03 09:00", 2), ("11-09 09:00", 2), ("11-16 09:00", 2)],
        ),
        (
            "moved",
            "20261109",
            "20261110",
            [("11-02 09:00", 1), ("11-10 09:00", 2), ("11-16 09:00", 2)],
        ),
    ],
    ids=["first_left", "first_moved", "later_moved"],
)
@pytest.mark.parametrize("floating", [False, True], ids=["zoned", "floating"])
def test_an_end_given_alone_makes_a_series_as_long_as_from_the_occurrence_shown(
    berlin,
    floating: bool,
    exception: str,
    slot: str,
    end: str,
    shown: list[tuple[str, int]],
) -> None:
    ics = _thunderbird_series(
        "FREQ=WEEKLY;BYDAY=MO;COUNT=4\nEXDATE;TZID=Europe/Berlin:20261102T090000"
        if exception == "excluded"
        else "FREQ=WEEKLY;BYDAY=MO;COUNT=4"
    )
    if exception == "moved":
        ics = _with_moved(ics, slot, end)
    if floating:
        ics = ics.replace(";TZID=Europe/Berlin", "")
    calendar = FakeCalendar(ics)
    picked = end if exception == "excluded" else slot

    update_event(
        calendar,
        "tb-1",
        {"dtend": datetime.strptime(f"{end}T11", "%Y%m%dT%H").replace(tzinfo=BERLIN)},
        recurrence_id=f"{picked[:4]}-{picked[4:6]}-{picked[6:]} 09:00:00+01:00",
        this_and_future=True,
    )

    documents = [calendar.event.stored(), *(made.stored() for made in calendar.created)]
    spans = sorted(
        (item["DTSTART"].dt, item["DTEND"].dt - item["DTSTART"].dt)
        for document in documents
        for item in recurring_ical_events.of(document).between(
            datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 31, tzinfo=UTC)
        )
    )
    assert [
        (start.strftime("%m-%d %H:%M"), length // timedelta(hours=1))
        for start, length in spans[:3]
    ] == shown


@pytest.mark.parametrize("canceled", [False, True], ids=["excluded", "canceled"])
@pytest.mark.parametrize("later", [False, True], ids=["whole", "later"])
def test_an_occurrence_put_on_a_deleted_day_of_its_series_shows_there(
    berlin, later: bool, canceled: bool
) -> None:
    rule = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
    day = "20261110" if later else "20261103"
    ics = _thunderbird_series(
        rule if canceled else f"{rule}\nEXDATE;TZID=Europe/Berlin:{day}T090000"
    )
    if canceled:
        ics = _with_moved(ics, day, day).replace(
            "SUMMARY:Work\nEND:VEVENT\nEND:VCALENDAR",
            "SUMMARY:Work\nSTATUS:CANCELLED\nEND:VEVENT\nEND:VCALENDAR",
        )
    calendar = FakeCalendar(ics)
    start = datetime.strptime(f"{day}T09", "%Y%m%dT%H").replace(tzinfo=BERLIN)

    _moved_in_the_editor(
        calendar,
        rule,
        start,
        recurrence_id="2026-11-09 09:00:00+01:00" if later else None,
        this_and_future=later,
    )

    [written] = calendar.created or [calendar.event]
    assert _master(written.stored())["DTSTART"].dt == start
    assert "EXDATE" not in _master(written.stored())
    assert not _overrides(written.stored())


@pytest.mark.parametrize("slot", ["20261102", "20261109"], ids=["first", "later"])
def test_a_new_time_from_a_longer_occurrence_keeps_the_length_of_the_others(
    berlin, slot: str
) -> None:
    rule = "FREQ=WEEKLY;BYDAY=MO"
    longer = f"DTEND;TZID=Europe/Berlin:{slot}T100000\nSUMMARY:Work\nEND:VEVENT\nEND:VC"
    calendar = FakeCalendar(
        _with_moved(_thunderbird_series(rule), slot, slot).replace(
            longer, longer.replace("T100000", "T120000")
        )
    )
    start = datetime.strptime(f"{slot}T10", "%Y%m%dT%H").replace(tzinfo=BERLIN)

    update_event(
        calendar,
        "tb-1",
        {"dtstart": start, "dtend": start + timedelta(hours=3), "rrule": rule},
        recurrence_id=str(start - timedelta(hours=1)),
        this_and_future=True,
        from_editor=True,
    )

    [written] = calendar.created or [calendar.event]
    lengths = [
        component["DTEND"].dt - component["DTSTART"].dt
        for component in (
            _master(written.stored()),
            *_overrides(written.stored()),
        )
    ]
    assert lengths == [timedelta(hours=1), timedelta(hours=3)]


def test_a_series_started_on_the_day_of_a_changed_occurrence_keeps_the_change(
    berlin,
) -> None:
    rule = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
    calendar = FakeCalendar(
        _with_moved(_thunderbird_series(rule), "20261103", "20261103").replace(
            "SUMMARY:Work\nEND:VEVENT\nEND:VCALENDAR",
            "SUMMARY:Party\nEND:VEVENT\nEND:VCALENDAR",
        )
    )

    _moved_in_the_editor(calendar, rule, datetime(2026, 11, 3, 9, tzinfo=BERLIN))

    [changed] = _overrides(calendar.event.stored())
    assert changed["SUMMARY"] == "Party"
    assert changed["RECURRENCE-ID"].dt == datetime(2026, 11, 3, 9, tzinfo=BERLIN)


@pytest.mark.parametrize(
    ("stored", "sent"),
    [
        ("FREQ=MONTHLY;BYDAY=1MO", "FREQ=MONTHLY;BYDAY=+1MO"),
        ("FREQ=MONTHLY;INTERVAL=1;BYMONTHDAY=2", "FREQ=MONTHLY;BYMONTHDAY=2"),
    ],
    ids=["weekday", "apple_monthday"],
)
@pytest.mark.parametrize("later", [False, True], ids=["whole", "later"])
def test_another_day_the_monthly_rule_does_not_give_is_refused_in_any_spelling(
    berlin, stored: str, sent: str, later: bool
) -> None:
    calendar = FakeCalendar(_thunderbird_series(stored))
    start = datetime(2026, 11, 3, 9, tzinfo=BERLIN)
    part = {}
    if later:
        slot = "2026-12-07" if "BYDAY" in stored else "2026-12-02"
        start = datetime(2026, 12, 9, 9, tzinfo=BERLIN)
        part = {"recurrence_id": f"{slot} 09:00:00+01:00", "this_and_future": True}

    with pytest.raises(Refused) as caught:
        _moved_in_the_editor(calendar, sent, start, **part)

    assert caught.value.key == "rrule_mismatch"
    assert not calendar.event.saved
    assert not calendar.created


@pytest.mark.parametrize("every", ["", ";INTERVAL=2"], ids=["moved", "and_respaced"])
@pytest.mark.parametrize("later", [False, True], ids=["whole", "later"])
@pytest.mark.parametrize(
    ("stored", "sent", "day"),
    [
        ("FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1", "FREQ=MONTHLY", "20261130"),
        ("FREQ=YEARLY;BYMONTH=11;BYDAY=1MO", "FREQ=YEARLY", "20261102"),
        ("FREQ=MONTHLY;BYDAY=MO;BYSETPOS=1", "FREQ=MONTHLY;BYDAY=MO", "20261102"),
        ("FREQ=MONTHLY;BYDAY=1MO", "FREQ=MONTHLY;BYDAY=+1MO", "20261102"),
        ("FREQ=MONTHLY;BYMONTHDAY=2", "FREQ=MONTHLY;BYMONTHDAY=2", "20261102"),
        ("FREQ=WEEKLY;BYDAY=MO,WE", "FREQ=WEEKLY;BYDAY=MO,WE", "20261102"),
    ],
    ids=["last_workday", "yearly", "nextcloud", "thunderbird", "monthday", "two_days"],
)
def test_a_day_the_rule_does_not_give_is_refused_with_a_new_interval_too(
    berlin, stored: str, sent: str, day: str, later: bool, every: str
) -> None:
    calendar = FakeCalendar(_thunderbird_series(stored, day))
    start, part = _starts_in(calendar, BERLIN)[1 if later else 0], {}
    if later:
        part = {"recurrence_id": start.isoformat(), "this_and_future": True}

    with pytest.raises(Refused) as caught:
        _moved_in_the_editor(calendar, sent + every, start + timedelta(days=1), **part)

    assert caught.value.key == "rrule_mismatch"
    assert not calendar.event.saved
    assert not calendar.created


@pytest.mark.parametrize("extra", ["", ";WKST=MO"])
def test_a_yearly_date_another_app_spelled_out_can_be_moved(berlin, extra: str) -> None:
    rule = f"FREQ=YEARLY;BYMONTH=11;BYMONTHDAY=2{extra}"
    calendar = FakeCalendar(_thunderbird_series(rule, "20261102"))

    _moved_in_the_editor(
        calendar, "FREQ=YEARLY", datetime(2026, 11, 3, 9, tzinfo=BERLIN)
    )

    days = [start.strftime("%Y%m%d") for start in _starts_in(calendar, BERLIN)[:2]]
    assert days == ["20261103", "20271103"]


@pytest.mark.parametrize("later", [False, True], ids=["whole", "later"])
@pytest.mark.parametrize("hour", [9, 11])
@pytest.mark.parametrize(
    ("rule", "days"),
    [
        ("FREQ=DAILY", 2),
        ("FREQ=DAILY;INTERVAL=2", 4),
        ("FREQ=WEEKLY;BYDAY=MO", 7),
        ("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO", 14),
        ("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", 7),
        ("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;COUNT=40", 7),
    ],
)
def test_a_series_put_off_leaves_its_deleted_and_changed_dates_on_their_days(
    berlin, rule: str, days: int, hour: int, later: bool
) -> None:
    calendar = FakeCalendar(_thunderbird_series(rule, "20261102"))
    slots = _starts_in(calendar, BERLIN)
    picked = slots[1 if later else 0]
    start = (picked + timedelta(days=days)).replace(hour=hour)
    deleted, changed = [slot for slot in slots if slot.date() > start.date()][1:3]
    calendar = FakeCalendar(
        _with_moved(
            _thunderbird_series(
                f"{rule}\nEXDATE;TZID=Europe/Berlin:{deleted:%Y%m%dT%H%M%S}", "20261102"
            ),
            f"{changed:%Y%m%d}",
            f"{changed:%Y%m%d}",
        )
    )
    part = {}
    if later:
        part = {"recurrence_id": picked.isoformat(), "this_and_future": True}

    _moved_in_the_editor(calendar, rule, start, **part)

    stored = (calendar.created[-1] if later else calendar.event).stored()
    assert [value.date() for value in _exdates(_master(stored))] == [deleted.date()]
    [override] = _overrides(stored)
    assert override["RECURRENCE-ID"].dt == changed.replace(hour=hour)


@pytest.mark.parametrize(
    ("until", "sent"),
    [("20261209T230000Z", "20261210"), ("20261216T225959Z", "20261216")],
)
def test_a_midnight_series_moved_from_a_whole_day_date_keeps_its_last_date(
    berlin, until: str, sent: str
) -> None:
    calendar = FakeCalendar(
        _with_moved(
            _thunderbird_series(f"FREQ=WEEKLY;UNTIL={until}", "20261105"),
            "20261112",
            "20261112",
        )
        .replace("T090000", "T000000")
        .replace("T100000", "T010000")
        .replace(
            "DTSTART;TZID=Europe/Berlin:20261112T000000", "DTSTART;VALUE=DATE:20261112"
        )
        .replace(
            "DTEND;TZID=Europe/Berlin:20261112T010000", "DTEND;VALUE=DATE:20261113"
        )
    )

    update_event(
        calendar,
        "tb-1",
        {
            "summary": "Work",
            "dtstart": date(2026, 11, 13),
            "dtend": date(2026, 11, 14),
            "rrule": f"FREQ=WEEKLY;BYDAY=FR;UNTIL={sent}",
        },
        recurrence_id="2026-11-12T00:00:00+01:00",
        this_and_future=True,
        from_editor=True,
    )

    tail = recurring_ical_events.of(calendar.created[-1].stored())
    assert [item["DTSTART"].dt for item in tail.between(2026, 2028)] == [
        date(2026, 11, 13) + timedelta(weeks=week) for week in range(5)
    ]


@pytest.mark.parametrize("later", [False, True], ids=["whole", "later"])
@pytest.mark.parametrize(
    ("rule", "sent", "days"),
    [
        ("FREQ=WEEKLY", "FREQ=WEEKLY;BYDAY=MO", 7),
        ("FREQ=WEEKLY;INTERVAL=2", "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO", 14),
        ("FREQ=MONTHLY", "FREQ=MONTHLY;BYMONTHDAY=2", 0),
        ("FREQ=MONTHLY;BYDAY=1MO", "FREQ=MONTHLY;BYDAY=1MO", 0),
    ],
)
def test_a_series_leaves_its_deleted_date_when_put_off_to_its_next_one(
    berlin, rule: str, sent: str, days: int, later: bool
) -> None:
    slots = _starts_in(FakeCalendar(_thunderbird_series(rule)), BERLIN)
    picked = slots[1 if later else 0]
    start = picked + timedelta(days=days) if days else slots[2 if later else 1]
    calendar = FakeCalendar(
        _thunderbird_series(
            f"{rule}\nEXDATE;TZID=Europe/Berlin:{slots[4]:%Y%m%dT%H%M%S}"
        )
    )
    part = {}
    if later:
        part = {"recurrence_id": picked.isoformat(), "this_and_future": True}

    _moved_in_the_editor(calendar, sent, start, **part)

    shown = _starts_in(calendar, BERLIN)
    assert slots[4] not in shown
    assert slots[5] in shown


@pytest.mark.parametrize(("clock", "hour"), [("T233000Z", 13), ("T120000Z", 0)])
def test_a_daily_series_in_utc_keeps_its_deleted_day_with_another_time(
    berlin, clock: str, hour: int
) -> None:
    text = (
        _thunderbird_series("FREQ=DAILY\nEXDATE:20261106T090000")
        .replace(";TZID=Europe/Berlin", "")
        .replace("DTEND:20261102T100000\n", "")
        .replace("T090000", clock)
    )
    before = _starts_in(FakeCalendar(text), BERLIN)
    calendar = FakeCalendar(text)

    _moved_in_the_editor(calendar, "FREQ=DAILY", before[0].replace(hour=hour))

    shown = _starts_in(calendar, BERLIN)
    assert [day.date() for day in shown[:20]] == [day.date() for day in before[:20]]


def test_a_changed_first_date_moved_onto_a_canceled_one_keeps_what_it_holds(
    berlin,
) -> None:
    ics = _with_moved(_thunderbird_series("FREQ=WEEKLY"), "20261102", "20261102")
    ics = ics.replace(
        "SUMMARY:Work\nEND:VEVENT\nEND:VCALENDAR",
        "ATTACH:https://example.com/a\nSUMMARY:Work\nEND:VEVENT\nEND:VCALENDAR",
    )
    ics = _with_moved(ics, "20261109", "20261109")
    ics = ics.replace(
        "SUMMARY:Work\nEND:VEVENT\nEND:VCALENDAR",
        "STATUS:CANCELLED\nSUMMARY:Work\nEND:VEVENT\nEND:VCALENDAR",
    )
    calendar = FakeCalendar(ics)

    _moved_in_the_editor(
        calendar, "FREQ=WEEKLY;BYDAY=MO", datetime(2026, 11, 9, 9, tzinfo=BERLIN)
    )

    [override] = _overrides(calendar.event.stored())
    assert override["RECURRENCE-ID"].dt == datetime(2026, 11, 9, 9, tzinfo=BERLIN)
    assert ("ATTACH" in override, "STATUS" in override) == (True, False)


@pytest.mark.parametrize("rule", ["FREQ=WEEKLY;BYDAY=MO", "FREQ=WEEKLY;BYDAY=MO,TU"])
@pytest.mark.parametrize("later", [False, True], ids=["whole", "later"])
def test_a_series_put_off_by_a_week_with_an_action_ends_a_week_later(
    berlin, later: bool, rule: str
) -> None:
    calendar = FakeCalendar(
        _thunderbird_series(f"{rule};UNTIL=20261221T080000Z", "20261102")
    )
    before = _starts_in(calendar, BERLIN)
    first = before[2] if later else None
    start = (first or before[0]) + timedelta(days=7)
    part = {}
    if first:
        part = {"recurrence_id": first.isoformat(), "this_and_future": True}

    update_event(
        calendar,
        "tb-1",
        {"dtstart": start, "dtend": start + timedelta(hours=1)},
        **part,
    )

    kept = [day for day in before if first and day < first]
    assert _starts_in(calendar, BERLIN) == [
        *kept,
        *(day + timedelta(days=7) for day in before[len(kept) :]),
    ]


@pytest.mark.parametrize("later", [False, True], ids=["whole", "later"])
@pytest.mark.parametrize(("month", "hour"), [(-1, 11), (1, 11), (-1, 9), (1, 9)])
def test_a_monthly_series_moved_by_a_month_with_an_action_keeps_its_last_date(
    berlin, month: int, hour: int, later: bool
) -> None:
    calendar = FakeCalendar(
        _thunderbird_series("FREQ=MONTHLY;UNTIL=20270323T080000Z", "20261123")
    )
    picked = _starts_in(calendar, BERLIN)[1 if later else 0]
    start = picked.replace(hour=hour) + relativedelta(months=month)
    part = {}
    if later:
        part = {"recurrence_id": picked.isoformat(), "this_and_future": True}

    update_event(
        calendar,
        "tb-1",
        {"dtstart": start, "dtend": start + timedelta(hours=1)},
        **part,
    )

    assert _starts_in(calendar, BERLIN)[-1] == datetime(
        2027, 3, 23, hour, tzinfo=BERLIN
    )


@pytest.mark.parametrize("day", ["20261102", "20261109"])
def test_a_longer_date_takes_a_new_length_given_from_there_on(berlin, day: str) -> None:
    ics = _with_moved(_thunderbird_series("FREQ=WEEKLY"), day, day)
    calendar = FakeCalendar(
        ics.replace(
            f"DTEND;TZID=Europe/Berlin:{day}T100000\nSUMMARY",
            f"DTEND;TZID=Europe/Berlin:{day}T110000\nSUMMARY",
        )
    )
    start = datetime.strptime(f"{day}09", "%Y%m%d%H").replace(tzinfo=BERLIN)

    update_event(
        calendar,
        "tb-1",
        {"summary": "Work", "dtstart": start, "dtend": start + timedelta(hours=3)},
        recurrence_id=start.isoformat(),
        this_and_future=True,
        from_editor=True,
    )

    shown = recurring_ical_events.of(
        (calendar.created or [calendar.event])[-1].stored()
    ).between(datetime(2026, 11, int(day[-2:]), tzinfo=UTC), date(2026, 11, 30))
    assert {item["DTEND"].dt - item["DTSTART"].dt for item in shown} == {
        timedelta(hours=3)
    }


@pytest.mark.parametrize(
    ("clock", "hours", "excluded"),
    [
        ("2330", 1, "20261106 00:30"),
        ("0030", -1, "20261104 23:30"),
        ("1800", 11, "20261106 05:00"),
        ("1800", 13, "20261105 07:00"),
        ("0900", 23, "20261105 08:00"),
        ("0900", 25, "20261105 10:00"),
    ],
)
def test_a_daily_series_moved_past_midnight_takes_a_deleted_date_to_the_nearer_day(
    berlin, clock: str, hours: int, excluded: str
) -> None:
    text = _thunderbird_series(
        "FREQ=DAILY\nEXDATE;TZID=Europe/Berlin:20261105T090000", "20261102"
    ).replace("T090000", f"T{clock}00")
    calendar = FakeCalendar(text.replace("DTEND;TZID=Europe/Berlin", "X-END"))
    start = datetime.strptime(f"20261102{clock}", "%Y%m%d%H%M").replace(tzinfo=BERLIN)

    _moved_in_the_editor(calendar, "FREQ=DAILY", start + timedelta(hours=hours))

    [value] = _exdates(_master(calendar.event.stored()))
    assert value.astimezone(BERLIN).strftime("%Y%m%d %H:%M") == excluded


@pytest.mark.parametrize("later", [False, True], ids=["whole", "later"])
@pytest.mark.parametrize(
    ("weeks", "held"),
    [(1, False), (1, True), (-1, False)],
    ids=["put_off", "onto_a_changed_one", "brought_forward"],
)
def test_the_changed_date_a_series_is_moved_from_goes_along(
    berlin, weeks: int, later: bool, held: bool
) -> None:
    rule, picked = "FREQ=WEEKLY;BYDAY=MO", "20261116" if later else "20261109"
    first, start = (
        datetime.strptime(f"{day}T09", "%Y%m%dT%H").replace(tzinfo=BERLIN)
        for day in ("20261102" if later else picked, picked)
    )
    moved = start + timedelta(weeks=weeks)
    onto = f"{moved:%Y%m%d}"
    text = _with_moved(_thunderbird_series(rule, f"{first:%Y%m%d}"), picked, picked)
    if held:
        text = "SUMMARY:Exam".join(
            _with_moved(text, onto, onto).rsplit("SUMMARY:Work", 1)
        )
    calendar = FakeCalendar(text)
    part = {}
    if later:
        part = {"recurrence_id": start.isoformat(), "this_and_future": True}

    _moved_in_the_editor(calendar, rule, moved, **part)

    stored = (calendar.created[-1] if later else calendar.event).stored()
    [override] = _overrides(stored)
    assert override["RECURRENCE-ID"].dt.strftime("%Y%m%d") == onto
    assert override["SUMMARY"] == ("Exam" if held else "Work")


def test_moving_a_first_monday_series_of_nextcloud_by_a_week_does_not_make_it_weekly(
    berlin,
) -> None:
    calendar = FakeCalendar(_thunderbird_series("FREQ=MONTHLY;BYDAY=MO;BYSETPOS=1"))

    with pytest.raises(Refused) as caught:
        _moved_in_the_editor(
            calendar, "FREQ=MONTHLY;BYDAY=MO", datetime(2026, 11, 9, 9, tzinfo=BERLIN)
        )

    assert caught.value.key == "rrule_mismatch"
    assert not calendar.event.saved


@pytest.mark.parametrize("ends", ["", ";COUNT=9", ";UNTIL=20280630T080000Z"])
@pytest.mark.parametrize("later", [False, True], ids=["whole", "later"])
@pytest.mark.parametrize(
    ("stored", "sent", "day"),
    [
        ("FREQ=MONTHLY;BYDAY=MO;BYSETPOS=1", "FREQ=MONTHLY;BYDAY=MO", "20261102"),
        ("FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1", "FREQ=MONTHLY", "20261130"),
        ("FREQ=MONTHLY;BYMONTHDAY=2,16", "FREQ=MONTHLY;BYMONTHDAY=2", "20261102"),
        ("FREQ=YEARLY;BYMONTH=11;BYDAY=1MO", "FREQ=YEARLY", "20261102"),
    ],
    ids=["first_monday", "last_workday", "two_days", "yearly"],
)
def test_a_new_interval_from_the_editor_keeps_the_days_it_cannot_show(
    berlin, stored: str, sent: str, day: str, later: bool, ends: str
) -> None:
    calendar = FakeCalendar(_thunderbird_series(stored, day))
    start = datetime.strptime(f"{day}T09", "%Y%m%dT%H").replace(tzinfo=BERLIN)
    kept, scope = [], {}
    if later:
        kept, start = [start], _starts_in(calendar, BERLIN)[1]
        scope = {"recurrence_id": start.isoformat(), "this_and_future": True}
    wanted = _starts_in(
        FakeCalendar(
            _thunderbird_series(f"{stored};INTERVAL=2{ends}", f"{start:%Y%m%d}")
        ),
        BERLIN,
    )

    _moved_in_the_editor(calendar, f"{sent};INTERVAL=2{ends}", start, **scope)

    assert _starts_in(calendar, BERLIN) == kept + wanted


def test_a_new_interval_from_the_editor_is_written_as_sent() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeCalendar(_thunderbird_series("FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR"))

    _moved_in_the_editor(
        calendar, "FREQ=DAILY;INTERVAL=2", datetime(2026, 11, 2, 10, tzinfo=berlin)
    )

    assert calendar.event.stored().walk("VEVENT")[0]["RRULE"].to_ical() == (
        b"FREQ=DAILY;INTERVAL=2"
    )


def test_an_action_writes_the_rule_as_given() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeCalendar(_thunderbird_series("FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR"))

    update_event(
        calendar,
        "tb-1",
        {"dtstart": datetime(2026, 11, 2, 10, tzinfo=berlin), "rrule": "FREQ=DAILY"},
    )

    assert calendar.event.stored().walk("VEVENT")[0]["RRULE"].to_ical() == (
        b"FREQ=DAILY"
    )


_NEW_YORK_SERIES = (
    "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Apple Inc.//macOS 15.0//EN\n"
    "BEGIN:VEVENT\nUID:tb-1\nDTSTAMP:20260101T000000Z\n"
    "DTSTART;TZID=America/New_York:20261207T200000\n"
    "DTEND;TZID=America/New_York:20261207T210000\n"
    "RRULE:{rule}\nSUMMARY:Call\nEND:VEVENT\nEND:VCALENDAR\n"
)


@pytest.mark.parametrize(
    ("stored", "sent"),
    [
        ("FREQ=WEEKLY;BYDAY=MO", "FREQ=WEEKLY;BYDAY=TU"),
        ("FREQ=MONTHLY;BYMONTHDAY=7", "FREQ=MONTHLY;BYMONTHDAY=8"),
    ],
)
def test_the_editor_moving_a_series_of_another_zone_keeps_its_day(
    berlin, stored: str, sent: str
) -> None:
    new_york = ZoneInfo("America/New_York")
    calendar = FakeCalendar(_NEW_YORK_SERIES.format(rule=stored))
    before = _starts_in(calendar, new_york)

    _moved_in_the_editor(
        calendar, sent, datetime(2026, 12, 8, 3, tzinfo=ZoneInfo("Europe/Berlin"))
    )

    assert _starts_in(calendar, new_york) == [m + timedelta(hours=1) for m in before]


def test_the_editor_moving_a_series_of_another_zone_keeps_what_it_cannot_show(
    berlin,
) -> None:
    calendar = FakeCalendar(
        _NEW_YORK_SERIES.format(rule="FREQ=WEEKLY;BYDAY=MO;WKST=SU")
    )

    _moved_in_the_editor(
        calendar,
        "FREQ=WEEKLY;BYDAY=TU",
        datetime(2026, 12, 8, 3, tzinfo=ZoneInfo("Europe/Berlin")),
    )

    assert calendar.event.stored().walk("VEVENT")[0]["RRULE"].to_ical() == (
        b"FREQ=WEEKLY;BYDAY=MO;WKST=SU"
    )


def test_a_single_day_picked_in_the_editor_is_written_as_sent(berlin) -> None:
    calendar = FakeCalendar(_NEW_YORK_SERIES.format(rule="FREQ=WEEKLY;BYDAY=MO"))

    _moved_in_the_editor(
        calendar,
        "FREQ=WEEKLY;BYDAY=WE",
        datetime(2026, 12, 8, 3, tzinfo=ZoneInfo("Europe/Berlin")),
    )

    assert calendar.event.stored().walk("VEVENT")[0]["RRULE"]["BYDAY"] == ["WE"]


@pytest.mark.parametrize(
    ("stored", "sent", "moved_to", "first", "written"),
    [
        (
            "FREQ=WEEKLY;BYDAY=MO;WKST=SU",
            "FREQ=WEEKLY;BYDAY=TU",
            date(2026, 11, 3),
            [date(2026, 11, 3), date(2026, 11, 10), date(2026, 11, 17)],
            b"FREQ=WEEKLY;BYDAY=TU;WKST=SU",
        ),
        (
            "FREQ=YEARLY;BYMONTH=11;BYMONTHDAY=2",
            "FREQ=YEARLY",
            date(2026, 11, 3),
            [date(2026, 11, 3), date(2027, 11, 3), date(2028, 11, 3)],
            b"FREQ=YEARLY",
        ),
    ],
)
def test_moving_a_series_to_another_day_in_the_editor_moves_it(
    stored: str, sent: str, moved_to: date, first: list[date], written: bytes
) -> None:
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeCalendar(_thunderbird_series(stored))

    _moved_in_the_editor(
        calendar, sent, datetime(*moved_to.timetuple()[:3], 9, tzinfo=berlin)
    )

    assert [m.date() for m in _starts_in(calendar, berlin)[:3]] == first
    assert calendar.event.stored().walk("VEVENT")[0]["RRULE"].to_ical() == written


@pytest.mark.parametrize(
    ("stored", "day", "sent", "start"),
    [
        (
            "FREQ=WEEKLY;BYDAY=MO,WE;WKST=SU",
            "20261102",
            "FREQ=WEEKLY;BYDAY=MO,WE,FR",
            date(2026, 11, 2),
        ),
        (
            "FREQ=WEEKLY;BYDAY=MO,WE;WKST=SU",
            "20261102",
            "FREQ=WEEKLY;BYDAY=MO",
            date(2026, 11, 2),
        ),
        (
            "FREQ=WEEKLY;BYDAY=MO,WE;WKST=SU",
            "20261102",
            "FREQ=WEEKLY;BYDAY=TU,TH",
            date(2026, 11, 3),
        ),
        (
            "FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1",
            "20261130",
            "FREQ=MONTHLY;BYMONTHDAY=-1",
            date(2026, 11, 30),
        ),
    ],
    ids=["day_added", "day_removed", "days_switched", "last_day_picked"],
)
def test_a_rule_changed_in_the_editor_is_written_as_sent(
    stored: str, day: str, sent: str, start: date
) -> None:
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeCalendar(_thunderbird_series(stored, day))

    _moved_in_the_editor(
        calendar, sent, datetime(*start.timetuple()[:3], 9, tzinfo=berlin)
    )

    assert calendar.event.stored().walk("VEVENT")[0]["RRULE"].to_ical() == (
        sent.encode()
    )


_OUTLOOK_EVENT = (
    "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Microsoft Corporation//Outlook 16.0"
    " MIMEDIR//EN\nBEGIN:VEVENT\nUID:alt-1\nDTSTAMP:20260101T000000Z\n"
    "DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\nSUMMARY:Review\n"
    "DESCRIPTION;LANGUAGE=en:Agenda\n"
    "X-ALT-DESC;FMTTYPE=text/html:<html><body><p>Agenda</p></body></html>\n"
    'LOCATION;ALTREP="https://example.com/room":Main St 1\n'
    "GEO:52.520008;13.404954\n"
    "X-APPLE-STRUCTURED-LOCATION;VALUE=URI;X-APPLE-RADIUS=70;X-TITLE=Main St 1:"
    "geo:52.520008,13.404954\nEND:VEVENT\nEND:VCALENDAR\n"
)


@pytest.mark.parametrize(
    ("field", "copy"),
    [
        ("description", "X-ALT-DESC"),
        ("location", "X-APPLE-STRUCTURED-LOCATION"),
        ("location", "GEO"),
    ],
)
def test_a_changed_text_drops_the_copy_another_client_keeps_of_it(
    field: str, copy: str
) -> None:
    calendar = FakeCalendar(_OUTLOOK_EVENT)

    update_event(calendar, "alt-1", {field: "Changed"})

    assert copy not in calendar.event.stored().walk("VEVENT")[0]


def test_an_unchanged_text_keeps_the_copy_another_client_keeps_of_it() -> None:
    calendar = FakeCalendar(_OUTLOOK_EVENT)

    update_event(
        calendar,
        "alt-1",
        {"summary": "Renamed", "description": "Agenda", "location": "Main St 1"},
    )

    vevent = calendar.event.stored().walk("VEVENT")[0]
    for copy in ("X-ALT-DESC", "X-APPLE-STRUCTURED-LOCATION"):
        assert copy in vevent
    assert "GEO" in vevent


def test_an_unchanged_text_keeps_its_language_and_alternative_link() -> None:
    calendar = FakeCalendar(_OUTLOOK_EVENT)

    update_event(
        calendar,
        "alt-1",
        {"summary": "Renamed", "description": "Agenda", "location": "Main St 1"},
    )

    vevent = calendar.event.stored().walk("VEVENT")[0]
    assert vevent["DESCRIPTION"].params["LANGUAGE"] == "en"
    assert vevent["LOCATION"].params["ALTREP"] == "https://example.com/room"


def _escaped(summary: str, description: str, location: str) -> str:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//other//EN\r\nBEGIN:VEVENT\r\n"
        "UID:esc-1\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20260706T090000Z\r\n"
        f"DTEND:20260706T100000Z\r\nSUMMARY;LANGUAGE=de:{summary}\r\n"
        f"DESCRIPTION;LANGUAGE=de:{description}\r\n"
        "X-ALT-DESC;FMTTYPE=text/html:<p>Agenda</p>\r\n"
        f'LOCATION;ALTREP="https://example.com/room":{location}\r\n'
        f"GEO:52.520008;13.404954\r\nCOMMENT:{description}\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )


ESCAPED = [
    pytest.param(r"Share \\\\server\\new", "Agenda", "Room A", id="summary"),
    pytest.param("Review", r"Copy to C:\\New", "Room A", id="description"),
    pytest.param("Review", "Agenda", r"Room \"A\" at \\\\nas", id="location"),
]


@pytest.mark.parametrize(("summary", "description", "location"), ESCAPED)
def test_an_unchanged_text_with_escapes_keeps_its_parameters_and_copies(
    summary: str, description: str, location: str
) -> None:
    ics = _escaped(summary, description, location)
    calendar = FakeCalendar(ics)
    shown = to_event(vobject.readOne(ics).vevent)

    update_event(
        calendar,
        "esc-1",
        {
            "summary": shown.summary,
            "dtstart": datetime(2026, 7, 6, 8, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 9, tzinfo=UTC),
            "description": shown.description,
            "location": shown.location,
        },
        from_editor=True,
    )

    vevent = calendar.event.stored().walk("VEVENT")[0]
    assert vevent["DESCRIPTION"].params["LANGUAGE"] == "de"
    assert "X-ALT-DESC" in vevent
    assert vevent["LOCATION"].params["ALTREP"] == "https://example.com/room"
    assert "GEO" in vevent


@pytest.mark.parametrize(("summary", "description", "location"), ESCAPED)
def test_an_edit_leaves_every_text_with_escapes_reading_as_before(
    summary: str, description: str, location: str
) -> None:
    ics = _escaped(summary, description, location)
    calendar = FakeCalendar(ics)
    before = vobject.readOne(ics).vevent

    update_event(calendar, "esc-1", {"dtstart": datetime(2026, 7, 6, 8, tzinfo=UTC)})

    after = vobject.readOne(calendar.event.data).vevent
    for name in ("summary", "description", "location", "comment"):
        assert getattr(after, name).value == getattr(before, name).value


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(
            "URL:https://example.com/?next=https%3A%2F%2Fa.example%2Cb", id="link"
        ),
        pytest.param(r"CATEGORIES:Smith\, John,Work", id="categories"),
    ],
)
def test_an_edit_keeps_an_encoded_link_and_a_category_with_a_comma(line: str) -> None:
    ics = _escaped("Review", "Agenda", "Room A").replace(
        "END:VEVENT", f"{line}\r\nEND:VEVENT"
    )
    calendar = FakeCalendar(ics)
    name = line.split(":", 1)[0].lower()

    update_event(calendar, "esc-1", {"dtstart": datetime(2026, 7, 6, 8, tzinfo=UTC)})

    after = vobject.readOne(calendar.event.data).vevent
    assert (
        getattr(after, name).value == getattr(vobject.readOne(ics).vevent, name).value
    )


def test_a_title_and_location_the_panel_sends_without_line_breaks_stay_as_written() -> (
    None
):
    ics = _escaped(r"Sync\nnightly", "Agenda", r"Room A\nsecond floor")
    calendar = FakeCalendar(ics)
    shown = to_event(vobject.readOne(ics).vevent)

    update_event(
        calendar,
        "esc-1",
        {
            "summary": shown.summary.replace("\n", ""),
            "dtstart": shown.start,
            "dtend": shown.end,
            "description": "Changed",
            "location": (shown.location or "").replace("\n", ""),
        },
        from_editor=True,
    )

    vevent = calendar.event.stored().walk("VEVENT")[0]
    assert str(vevent["SUMMARY"]) == "Sync\nnightly"
    assert str(vevent["LOCATION"]) == "Room A\nsecond floor"
    assert vevent["LOCATION"].params["ALTREP"] == "https://example.com/room"
    assert "GEO" in vevent


def test_a_title_changed_beyond_its_line_breaks_is_saved() -> None:
    calendar = FakeCalendar(_escaped(r"Sync\nnightly", "Agenda", "Room A"))

    update_event(calendar, "esc-1", {"summary": "Sync nightly"})

    assert str(calendar.event.stored().walk("VEVENT")[0]["SUMMARY"]) == "Sync nightly"


def test_renaming_one_occurrence_keeps_the_answers() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)

    update_event(
        calendar,
        "invite-1",
        {"summary": "Renamed"},
        recurrence_id=SECOND_OCCURRENCE,
        addresses=ME,
    )

    [renamed, _] = sorted(
        _overrides(calendar.event.stored()), key=lambda o: o["RECURRENCE-ID"].dt
    )
    assert _answers(renamed)["mailto:bob@example.com"][0] == "ACCEPTED"


def _titled_from(calendar: FakeCalendar) -> list[tuple[datetime, str]]:
    low, high = datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 9, 1, tzinfo=UTC)
    return sorted(
        (item["DTSTART"].dt.astimezone(UTC), str(item["SUMMARY"]))
        for item in recurring_ical_events.of(calendar.event.stored()).between(low, high)
        if str(item.get("STATUS", "")) != "CANCELLED"
    )


START_CANCELED_INVITATION = EXCLUDED_START_INVITATION.replace(
    "EXDATE:20260706T090000Z\n", ""
).replace(
    "END:VCALENDAR",
    "BEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
    "RECURRENCE-ID:20260706T090000Z\nDTSTART:20260706T090000Z\n"
    "DTEND:20260706T100000Z\nSTATUS:CANCELLED\n"
    "ORGANIZER:mailto:boss@example.com\n"
    "ATTENDEE;PARTSTAT=ACCEPTED:mailto:me@example.com\nSUMMARY:Standup\n"
    "END:VEVENT\nEND:VCALENDAR",
)


def test_a_canceled_start_lets_an_invitation_be_deleted_whole_from_the_next() -> None:
    calendar = FakeCalendar(START_CANCELED_INVITATION)

    delete_event(
        calendar,
        "timed-1",
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
        addresses=ME,
    )

    assert calendar.event.deleted


def test_a_canceled_start_lets_an_invitation_be_renamed_whole_from_the_next() -> None:
    calendar = FakeCalendar(START_CANCELED_INVITATION)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "dtstart": datetime(2026, 7, 13, 9, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 10, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY",
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
        addresses=ME,
        from_editor=True,
    )

    assert calendar.created == []
    assert str(_master(calendar.event.stored())["SUMMARY"]) == "Renamed"


def test_a_rename_from_the_first_date_left_after_an_excluded_and_a_canceled_one() -> (
    None
):
    calendar = FakeCalendar(
        EXCLUDED_START_SERIES.replace(
            "END:VCALENDAR",
            "BEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
            "RECURRENCE-ID:20260713T090000Z\nDTSTART:20260713T090000Z\n"
            "DTEND:20260713T100000Z\nSTATUS:CANCELLED\nSUMMARY:Standup\n"
            "END:VEVENT\nEND:VCALENDAR",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "dtstart": datetime(2026, 7, 20, 9, tzinfo=UTC),
            "dtend": datetime(2026, 7, 20, 10, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY",
        },
        recurrence_id="2026-07-20 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert calendar.created == []
    assert str(_master(calendar.event.stored())["SUMMARY"]) == "Renamed"


def test_a_rename_in_the_dialog_keeps_a_location_with_an_unescaped_comma() -> None:
    ics = TIMED_SERIES.replace(
        "SUMMARY:Standup\n", "SUMMARY:Standup\nLOCATION:Main St 1, Berlin\n"
    ).replace("RRULE:FREQ=WEEKLY\n", "")
    calendar = FakeCalendar(ics)
    shown = to_event(vobject.readOne(ics).vevent)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Renamed", "location": shown.location},
    )

    assert str(_master(calendar.event.stored())["LOCATION"]) == "Main St 1, Berlin"


def test_a_rename_in_the_dialog_keeps_a_location_ending_in_a_backslash() -> None:
    ics = TIMED_SERIES.replace(
        "SUMMARY:Standup\n", "SUMMARY:Standup\nLOCATION:C:\\\\Share\\\n"
    ).replace("RRULE:FREQ=WEEKLY\n", "")
    calendar = FakeCalendar(ics)
    shown = to_event(vobject.readOne(ics).vevent)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Renamed", "location": shown.location},
    )

    assert shown.location == "C:\\Share\\"
    assert str(_master(calendar.event.stored())["LOCATION"]) == "C:\\Share\\"


def test_a_rename_in_the_dialog_keeps_a_location_ending_in_an_escaped_backslash() -> (
    None
):
    ics = TIMED_SERIES.replace(
        "SUMMARY:Standup\n", "SUMMARY:Standup\nLOCATION:C:\\\\Share\\\\\n"
    ).replace("RRULE:FREQ=WEEKLY\n", "")
    calendar = FakeCalendar(ics)
    shown = to_event(vobject.readOne(ics).vevent)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Renamed", "location": shown.location},
    )

    assert shown.location == "C:\\Share\\"
    assert str(_master(calendar.event.stored())["LOCATION"]) == "C:\\Share\\"


@pytest.mark.parametrize(
    ("deleted", "picked", "dates"),
    [
        (["20260706"], date(2026, 7, 8), [8, 9, 10, 13]),
        (["20260706"], date(2026, 7, 9), [9, 10, 13, 14]),
        (["20260706"], date(2026, 7, 6), [6, 7, 8, 9]),
        (["20260706", "20260707"], date(2026, 7, 9), [9, 10, 13, 14]),
    ],
)
def test_a_series_without_its_first_dates_starts_on_the_day_picked(
    deleted: list[str], picked: date, dates: list[int]
) -> None:
    calendar = FakeCalendar(
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//t//EN\nBEGIN:VEVENT\nUID:w-1\n"
        "DTSTAMP:20260101T000000Z\nDTSTART;VALUE=DATE:20260706\n"
        "DTEND;VALUE=DATE:20260707\nRRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR\n"
        + "".join(f"EXDATE;VALUE=DATE:{day}\n" for day in deleted)
        + "SUMMARY:Standup\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    first = "2026-07-07" if len(deleted) == 1 else "2026-07-08"

    update_event(
        calendar,
        "w-1",
        {
            "rrule": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
            "dtstart": picked,
            "dtend": picked + timedelta(days=1),
        },
        first,
        True,
        from_editor=True,
    )

    listed = recurring_ical_events.of(calendar.event.stored()).between(
        date(2026, 7, 1), date(2026, 7, 20)
    )
    assert sorted(item["DTSTART"].dt.day for item in listed)[:4] == dates


def test_deleting_from_a_later_date_keeps_an_exception_shown_before_it() -> None:
    """An app that moves a series may leave an exception on a day it no longer has."""
    calendar = FakeCalendar(
        SERIES_WITH_OVERRIDE.replace("DTSTAMP", "EXDATE:20260706T090000Z\nDTSTAMP", 1)
        .replace("RECURRENCE-ID:20260713", "RECURRENCE-ID:20260708")
        .replace(":20260713T1", ":20260708T1")
    )

    delete_event(calendar, "timed-1", SECOND_OCCURRENCE, this_and_future=True)

    assert not calendar.event.deleted
    assert [item["DTSTART"].dt.day for item in _overrides(calendar.event.stored())] == [
        8
    ]


def test_a_new_length_from_a_changed_first_occurrence_asks_its_attendees_again() -> (
    None
):
    calendar = FakeCalendar(
        FIRST_MOVED_SERIES.replace(
            "DTSTART:",
            "ORGANIZER:mailto:me@example.com\n"
            "ATTENDEE;PARTSTAT=ACCEPTED:mailto:ann@example.com\nDTSTART:",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "dtstart": datetime(2026, 7, 6, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 6, 12, 30, tzinfo=UTC),
        },
        recurrence_id=FIRST_OCCURRENCE,
        this_and_future=True,
        addresses=["mailto:me@example.com"],
    )

    [moved] = _overrides(calendar.event.stored())
    assert moved["ATTENDEE"].params["PARTSTAT"] == "NEEDS-ACTION"


def test_a_later_split_at_the_same_date_leaves_the_series_split_off_before() -> None:
    def split(ics: str, summary: str) -> str:
        calendar = FakeCalendar(ics)
        update_event(
            calendar,
            "timed-1",
            {"summary": summary},
            recurrence_id=SECOND_OCCURRENCE,
            this_and_future=True,
        )
        return calendar.created[0].url

    first = split(TIMED_SERIES, "Course B")
    extended = TIMED_SERIES.replace("DTSTAMP:2026", "DTSTAMP:2027")

    assert split(TIMED_SERIES, "Course B") == first
    assert split(TIMED_SERIES, "Course C") == first
    assert split(extended, "Course B") != first


@pytest.mark.parametrize("mark", ["-20260601T090000Z", "-20260601T090000Z-0a1b2c3d"])
def test_a_series_split_off_before_gets_a_uid_no_longer_than_that(mark: str) -> None:
    calendar = FakeCalendar(TIMED_SERIES.replace("timed-1", f"timed-1{mark}"))

    update_event(
        calendar,
        f"timed-1{mark}",
        {"summary": "Course B"},
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    (uid,) = _uids(calendar.created[0].stored())
    assert uid.startswith("timed-1-20260713T090000Z-")
    assert len(uid) == len("timed-1-20260713T090000Z-0a1b2c3d")


def test_a_floating_series_moved_onto_a_gap_keeps_its_deleted_dates() -> None:
    ny = ZoneInfo("America/New_York")
    calendar = FakeCalendar(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VEVENT\r\nUID:float-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260308T000000\r\nDTEND:20260308T010000\r\n"
        "RRULE:FREQ=WEEKLY;COUNT=12\r\nEXDATE:20260510T000000\r\n"
        "SUMMARY:Backup\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ny)
    try:
        update_event(
            calendar,
            "float-1",
            {
                "dtstart": datetime(2026, 3, 8, 2, tzinfo=ny),
                "dtend": datetime(2026, 3, 8, 3, tzinfo=ny),
            },
        )
    finally:
        dt_util.set_default_time_zone(previous)

    assert _exdates(_master(calendar.event.stored())) == [datetime(2026, 5, 10, 2)]


def test_an_all_day_series_drops_the_duration_of_a_timed_exception() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "END:VCALENDAR",
            "BEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
            "RECURRENCE-ID:20260713T090000Z\nDTSTART:20260713T110000Z\n"
            "DURATION:PT1H\nSUMMARY:Later\nEND:VEVENT\nEND:VCALENDAR",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {"dtstart": date(2026, 7, 6), "dtend": date(2026, 7, 7)},
    )

    (override,) = _overrides(calendar.event.stored())
    assert "DURATION" not in override
    assert override["DTEND"].dt == date(2026, 7, 14)


def test_a_change_from_a_moved_first_date_on_is_a_new_version_of_that_date() -> None:
    calendar = FakeCalendar(
        ORGANIZED_SERIES.replace(
            "RECURRENCE-ID:20260803T090000Z", "RECURRENCE-ID:20260706T090000Z"
        ).replace("20260803T", "20260706T")
    )

    update_event(
        calendar,
        "invite-1",
        {"summary": "Renamed"},
        recurrence_id="2026-07-06 09:00:00+00:00",
        this_and_future=True,
        addresses=ME,
    )

    first = next(
        item
        for item in _overrides(calendar.event.stored())
        if item["RECURRENCE-ID"].dt == datetime(2026, 7, 6, 9, tzinfo=UTC)
    )
    assert int(first["SEQUENCE"]) == 1


INVITED_WITH_EXCEPTION = ORGANIZED_SERIES.replace(
    "ORGANIZER:mailto:me@", "ORGANIZER:mailto:boss@"
)
WITHOUT_ATTENDEES = "".join(
    line
    for line in ORGANIZED_SERIES.splitlines(keepends=True)
    if not line.startswith(("ORGANIZER", "ATTENDEE"))
)
SOGO = "https://dav.test/SOGo/dav/me/Calendar/personal/invite-1.ics"
MOVED_DATE = "2026-08-03 09:00:00+00:00"


def _written(calendar: FakeCalendar, url: str) -> list[ICalendar]:
    """Return every write of the stored event, on a server that checks its version."""
    event, writes = calendar.event, []
    event.url = url
    held = event.data

    def load() -> None:
        event.icalendar_instance = ICalendar.from_ical(held)
        event.props = {dav.GetEtag.tag: f'"{len(writes)}"'}

    def put(_url, body, headers=None):
        nonlocal held
        if (headers or {}).get("If-Match") != f'"{len(writes)}"':
            return SimpleNamespace(status=412)
        held = body
        writes.append(ICalendar.from_ical(body))
        return SimpleNamespace(status=204)

    event.load = load
    event.client = SimpleNamespace(put=put, request=event.client.request)
    load()
    return writes


@pytest.mark.parametrize(
    ("url", "sequences"),
    [(SOGO, [0, 1]), ("https://dav.test/cal/invite-1.ics", [1])],
    ids=["sogo", "other"],
)
@pytest.mark.parametrize(
    "change", ["rename", "delete_one", "delete_future", "change_future"]
)
def test_sogo_gets_a_change_to_a_series_with_exceptions_twice(
    url: str, sequences: list[int], change: str
) -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, url)

    if change == "rename":
        update_event(calendar, "invite-1", {"summary": "Renamed"}, addresses=ME)
    elif change == "change_future":
        update_event(
            calendar,
            "invite-1",
            {"summary": "Renamed"},
            recurrence_id="2026-08-10 09:00:00+00:00",
            this_and_future=True,
            addresses=ME,
        )
    else:
        delete_event(
            calendar,
            "invite-1",
            SECOND_OCCURRENCE,
            this_and_future=change == "delete_future",
            addresses=ME,
        )

    masters = [_master(write) for write in writes]
    assert [int(master.get("SEQUENCE", 0)) for master in masters] == sequences


@pytest.mark.parametrize(
    ("ics", "data", "recurrence_id"),
    [
        (ORGANIZED_SERIES, {"summary": "Renamed"}, MOVED_DATE),
        (ORGANIZED_SERIES, {"alarms": [10]}, None),
        (INVITED_SERIES, {"summary": "Renamed"}, None),
        (INVITED_WITH_EXCEPTION, {"summary": "Renamed"}, None),
        (INVITED_WITH_EXCEPTION, {"description": "Notes"}, MOVED_DATE),
        (ORGANIZED_SERIES, {"alarms": [10]}, MOVED_DATE),
        (WITHOUT_ATTENDEES, {"summary": "Renamed"}, None),
    ],
    ids=[
        "exception",
        "alarm",
        "no_exceptions",
        "invited",
        "invited_date",
        "alarm_of_a_date",
        "no_attendees",
    ],
)
def test_sogo_gets_other_changes_once(
    ics: str, data: dict, recurrence_id: str | None
) -> None:
    calendar = FakeCalendar(ics)
    writes = _written(calendar, SOGO)
    uid = next(iter(_uids(calendar.event.stored())))

    update_event(calendar, uid, data, recurrence_id=recurrence_id, addresses=ME)

    assert len(writes) == 1


def test_sogo_hears_of_the_attendees_of_a_series_ended_at_a_date_without_them() -> None:
    head, exception = ORGANIZED_SERIES.split("END:VEVENT\n", 1)
    alone = "".join(
        line
        for line in exception.replace("20260803T", "20260706T").splitlines(True)
        if not line.startswith(("ORGANIZER", "ATTENDEE"))
    )
    calendar = FakeCalendar(f"{head}END:VEVENT\n{alone}")
    writes = _written(calendar, SOGO)

    update_event(
        calendar,
        "invite-1",
        {"rrule": ""},
        recurrence_id="2026-07-06 09:00:00+00:00",
        this_and_future=True,
        addresses=ME,
    )

    assert ["ATTENDEE" in _master(write) for write in writes] == [True, False]
    assert ["RRULE" in _master(write) for write in writes] == [True, False]


def test_an_invited_account_declines_a_changed_date_it_deletes_on_sogo() -> None:
    calendar = FakeCalendar(INVITED_WITH_EXCEPTION)
    writes = _written(calendar, SOGO)

    delete_event(calendar, "invite-1", MOVED_DATE, addresses=ME)

    (stored,) = writes
    (override,) = _overrides(stored)
    assert str(override["STATUS"]) == "CANCELLED"
    assert _replies(override)["mailto:me@example.com"] == "DECLINED"
    assert _replies(_master(stored))["mailto:me@example.com"] == "ACCEPTED"
    assert _exdates(_master(stored)) == []


def test_an_invited_account_declines_any_date_of_a_series_with_exceptions_on_sogo() -> (
    None
):
    calendar = FakeCalendar(INVITED_WITH_EXCEPTION)
    writes = _written(calendar, SOGO)

    delete_event(calendar, "invite-1", SECOND_OCCURRENCE, addresses=ME)

    (stored,) = writes
    slot = datetime(2026, 7, 13, 9, tzinfo=UTC)
    (deleted,) = [v for v in _overrides(stored) if v["RECURRENCE-ID"].dt == slot]
    assert str(deleted["STATUS"]) == "CANCELLED"
    assert _replies(deleted)["mailto:me@example.com"] == "DECLINED"
    assert _exdates(_master(stored)) == []


def test_an_account_invited_to_single_dates_declines_the_one_it_deletes_on_sogo() -> (
    None
):
    head, exception = INVITED_WITH_EXCEPTION.split("END:VEVENT\n", 1)
    preamble = head[: head.index("BEGIN:VEVENT")]
    other = exception.replace("20260803T", "20260810T")
    calendar = FakeCalendar(preamble + exception.replace("END:VCALENDAR\n", "") + other)
    writes = _written(calendar, SOGO)

    delete_event(calendar, "invite-1", MOVED_DATE, addresses=ME)
    delete_event(calendar, "invite-1", "2026-08-10 09:00:00+00:00", addresses=ME)

    (stored,) = writes
    assert {
        item["RECURRENCE-ID"].dt.day: _replies(item)["mailto:me@example.com"]
        for item in _overrides(stored)
    } == {3: "DECLINED", 10: "ACCEPTED"}
    assert calendar.event.deleted


def test_an_invited_account_removes_a_changed_date_it_deletes_elsewhere() -> None:
    calendar = FakeCalendar(INVITED_WITH_EXCEPTION)
    writes = _written(calendar, "https://dav.test/cal/invite-1.ics")

    delete_event(calendar, "invite-1", MOVED_DATE, addresses=ME)

    (stored,) = writes
    assert _overrides(stored) == []
    assert _exdates(_master(stored)) == [datetime(2026, 8, 3, 9, tzinfo=UTC)]


def _day(slot: Any) -> str:
    return f"{slot.dt:%m%d}" if slot else "series"


def _sogo(ics: str) -> tuple[FakeCalendar, dict[str, str]]:
    """Return an invited calendar that passes answers on as SOGo does, and those.

    It compares from the last component up, takes the first changed exception,
    and the series only without one. An answer loses its RSVP once stored, and
    a write gets one wherever it is missing.
    """
    calendar = FakeCalendar(ics)
    event, answers, version = calendar.event, {}, 0
    event.url = SOGO
    held = event.data

    def load() -> None:
        event.icalendar_instance = ICalendar.from_ical(held)
        event.props = {dav.GetEtag.tag: f'"{version}"'}

    def lines(component: Any) -> dict[str, Any]:
        return {str(line): line for line in component["ATTENDEE"]}

    def shown(component: Any) -> Any:
        return [
            (key, line.params["PARTSTAT"], line.params.get("RSVP", "").upper())
            for key, line in sorted(lines(component).items())
        ]

    def put(_url, body, headers=None):
        nonlocal held, version
        if (headers or {}).get("If-Match") != f'"{version}"':
            return SimpleNamespace(status=412)
        old = {
            _day(item.get("RECURRENCE-ID")): item
            for item in ICalendar.from_ical(held).walk("VEVENT")
        }
        written = ICalendar.from_ical(body)
        new = {_day(item.get("RECURRENCE-ID")): item for item in written.walk("VEVENT")}
        for item in new.values():
            for line in lines(item).values():
                line.params.setdefault("RSVP", "TRUE")
        changed = "series"
        for day, item in reversed(new.items()):
            if day != "series" and (day not in old or shown(old[day]) != shown(item)):
                changed = day
                break
        me = lines(new[changed])["mailto:me@example.com"]
        answers[changed] = str(me.params["PARTSTAT"])
        del me.params["RSVP"]
        held, version = written.to_ical().decode(), version + 1
        return SimpleNamespace(status=204)

    event.load = load
    event.client = SimpleNamespace(put=put, request=event.client.request)
    load()
    return calendar, answers


INVITED_ON_SOGO = INVITED_WITH_EXCEPTION.replace("PARTSTAT=", "RSVP=TRUE;PARTSTAT=")


def test_sogo_gets_an_answer_for_the_series_and_for_each_exception() -> None:
    head, exception = INVITED_ON_SOGO.split("END:VEVENT\n", 1)
    exception = exception.replace("END:VCALENDAR\n", "")
    later = exception.replace("20260803T", "20260810T")
    calendar, answers = _sogo(f"{head}END:VEVENT\n{later}{exception}END:VCALENDAR\n")

    respond_to_invitation(calendar, "invite-1", "TENTATIVE", ME)

    assert answers == {
        "series": "TENTATIVE",
        "0803": "TENTATIVE",
        "0810": "TENTATIVE",
    }


def test_sogo_gets_every_answer_to_single_dates_and_every_deletion() -> None:
    calendar, answers = _sogo(INVITED_ON_SOGO)

    for day, partstat in (
        ("07-13", "DECLINED"),
        ("07-20", "DECLINED"),
        ("08-03", "TENTATIVE"),
        ("07-13", "ACCEPTED"),
    ):
        respond_to_invitation(
            calendar, "invite-1", partstat, ME, f"2026-{day} 09:00:00+00:00"
        )
        calendar.event.load()
    given = dict(answers)
    delete_event(calendar, "invite-1", "2026-07-20 09:00:00+00:00", addresses=ME)
    calendar.event.load()
    delete_event(calendar, "invite-1", "2026-07-27 09:00:00+00:00", addresses=ME)
    calendar.event.load()
    delete_event(calendar, "invite-1", SECOND_OCCURRENCE, addresses=ME)

    assert given == {"0713": "ACCEPTED", "0720": "DECLINED", "0803": "TENTATIVE"}
    assert answers == {**given, "0713": "DECLINED", "0727": "DECLINED"}


def test_an_answer_to_a_series_sogo_would_not_pass_on_is_refused() -> None:
    calendar, answers = _sogo(INVITED_ON_SOGO)
    respond_to_invitation(calendar, "invite-1", "DECLINED", ME, SECOND_OCCURRENCE)
    calendar.event.load()
    given = dict(answers)

    with pytest.raises(Refused, match="series_answer_not_passed_on"):
        respond_to_invitation(calendar, "invite-1", "ACCEPTED", ME)

    assert answers == given == {"0713": "DECLINED"}


@pytest.mark.parametrize(
    "scope",
    [
        {},
        {"recurrence_id": MOVED_DATE},
        {"recurrence_id": MOVED_DATE, "this_and_future": True},
    ],
)
def test_deleting_the_only_date_one_is_invited_to_declines_it_first(
    scope: dict,
) -> None:
    head, exception = INVITED_WITH_EXCEPTION.split("END:VEVENT\n", 1)
    calendar = FakeCalendar(head.split("BEGIN:VEVENT", 1)[0] + exception)
    writes = _written(calendar, "https://dav.test/dav.php/calendars/me/c/i.ics")
    deletes = []
    calendar.event.client.request = lambda _url, _method, _body, headers: (
        deletes.append(headers) or SimpleNamespace(status=204)
    )

    delete_event(calendar, "invite-1", addresses=ME, **scope)

    [written] = writes
    [date_invited_to] = written.walk("VEVENT")
    assert "DECLINED" in {
        line.params["PARTSTAT"]
        for line in date_invited_to["ATTENDEE"]
        if ME[0] in str(line)
    }
    assert deletes == [{"If-Match": '"1"', "Schedule-Reply": "F"}]


def test_deleting_one_of_two_dates_one_is_invited_to_declines_it_first() -> None:
    head, exception = INVITED_WITH_EXCEPTION.split("END:VEVENT\n", 1)
    exception = exception.replace("END:VCALENDAR\n", "")
    later = exception.replace("20260803T", "20260810T")
    calendar = FakeCalendar(
        f"{head.split('BEGIN:VEVENT', 1)[0]}{exception}{later}END:VCALENDAR\n"
    )
    writes = _written(calendar, "https://dav.test/dav.php/calendars/me/c/i.ics")
    put = calendar.event.client.put = Mock(side_effect=calendar.event.client.put)

    delete_event(calendar, "invite-1", MOVED_DATE, addresses=ME)

    answers = [
        {
            f"{item['RECURRENCE-ID'].dt:%m%d}": line.params["PARTSTAT"]
            for item in written.walk("VEVENT")
            for line in item["ATTENDEE"]
            if ME[0] in str(line)
        }
        for written in writes
    ]
    assert answers[0]["0803"] == "DECLINED"
    assert answers[1] == {"0810": answers[0]["0810"]}
    assert answers[1]["0810"] != "DECLINED"
    assert ["Schedule-Reply" in call.args[2] for call in put.call_args_list] == [
        False,
        True,
    ]


def test_an_answer_to_a_series_elsewhere_is_written_after_one_to_a_date() -> None:
    calendar = FakeCalendar(INVITED_WITH_EXCEPTION)

    respond_to_invitation(calendar, "invite-1", "DECLINED", ME, SECOND_OCCURRENCE)
    respond_to_invitation(calendar, "invite-1", "TENTATIVE", ME)

    assert {
        _replies(item)["mailto:me@example.com"]
        for item in calendar.event.stored().walk("VEVENT")
    } == {"TENTATIVE"}


# One date bob answered, which a server stores as a copy of the series.
ANSWERED_DATE = (
    ORGANIZED_SERIES.replace("Planning moved", "Planning")
    .replace("20260803T11", "20260803T09")
    .replace("20260803T12", "20260803T10")
)


@pytest.mark.parametrize(
    ("data", "shown"),
    [
        ({"summary": "Review"}, {"SUMMARY": b"Review"}),
        ({"location": "Room 2"}, {"LOCATION": b"Room 2"}),
        ({"description": "Agenda"}, {"DESCRIPTION": b"Agenda"}),
        ({"status": "CANCELLED"}, {"STATUS": b"CANCELLED"}),
        ({"categories": ["Work"]}, {"CATEGORIES": b"Work"}),
        (
            {"dtend": datetime(2026, 7, 6, 10, 30, tzinfo=UTC)},
            {"DTSTART": b"20260803T090000Z", "DTEND": b"20260803T103000Z"},
        ),
    ],
    ids=["summary", "location", "description", "canceled", "categories", "end"],
)
@pytest.mark.parametrize("from_later_on", [False, True])
def test_a_change_to_a_series_reaches_a_date_someone_only_answered(
    data: dict, shown: dict, from_later_on: bool
) -> None:
    calendar = FakeCalendar(ANSWERED_DATE)
    scope = {}
    if from_later_on:
        scope = {"recurrence_id": SECOND_OCCURRENCE, "this_and_future": True}
        if "dtend" in data:
            data = {
                "dtstart": datetime(2026, 7, 13, 9, tzinfo=UTC),
                "dtend": datetime(2026, 7, 13, 10, 30, tzinfo=UTC),
            }

    update_event(calendar, "invite-1", data, addresses=ME, **scope)

    event = calendar.created[0] if from_later_on else calendar.event
    (override,) = _overrides(event.stored())
    assert {key: override[key].to_ical() for key in shown} == shown


def test_a_change_to_a_series_leaves_what_a_date_has_of_its_own() -> None:
    ics = ORGANIZED_SERIES.replace("20260803T12", "20260803T13").replace(
        "SUMMARY:Planning moved", "SUMMARY:Planning moved\nLOCATION:Room 1"
    )
    calendar = FakeCalendar(ics)

    update_event(
        calendar,
        "invite-1",
        {
            "summary": "Review",
            "location": "Room 2",
            "dtend": datetime(2026, 7, 6, 10, 30, tzinfo=UTC),
        },
        addresses=ME,
    )

    (override,) = _overrides(calendar.event.stored())
    assert str(override["SUMMARY"]) == "Planning moved"
    assert str(override["LOCATION"]) == "Room 1"
    assert override["DTEND"].dt == datetime(2026, 8, 3, 13, tzinfo=UTC)
    assert "SEQUENCE" not in override


def test_canceling_a_series_cancels_a_date_with_a_status_of_its_own() -> None:
    calendar = FakeCalendar(
        ORGANIZED_SERIES.replace(
            "SUMMARY:Planning moved", "SUMMARY:Planning moved\nSTATUS:TENTATIVE"
        )
    )

    update_event(calendar, "invite-1", {"status": "CANCELLED"}, addresses=ME)

    (override,) = _overrides(calendar.event.stored())
    assert str(override["STATUS"]) == "CANCELLED"


def test_the_guests_added_to_and_taken_off_a_series_are_on_its_changed_dates() -> None:
    ics = ORGANIZED_SERIES.replace(
        "SUMMARY:Planning moved",
        "ATTENDEE;PARTSTAT=ACCEPTED:mailto:guest@example.com\nSUMMARY:Planning moved",
    )
    calendar = FakeCalendar(ics)

    update_event(
        calendar,
        "invite-1",
        {"attendees": ["me@example.com", "carol@example.com"]},
        addresses=ME,
    )

    (override,) = _overrides(calendar.event.stored())
    assert _replies(override) == {
        "mailto:me@example.com": "ACCEPTED",
        "mailto:guest@example.com": "ACCEPTED",
        "mailto:carol@example.com": "NEEDS-ACTION",
    }
    assert int(override["SEQUENCE"]) == 1


def test_sogo_hears_of_a_guest_taken_off_a_series_after_its_changed_dates() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, SOGO)

    update_event(calendar, "invite-1", {"attendees": ["me@example.com"]}, addresses=ME)

    me, bob = "mailto:me@example.com", "mailto:bob@example.com"
    assert [set(_replies(_master(write))) for write in writes] == [{me, bob}, {me}]
    assert [set(_replies(_overrides(write)[0])) for write in writes] == [{me}, {me}]


def test_sogo_hears_of_the_last_guest_taken_off_a_series() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, SOGO)

    update_event(calendar, "invite-1", {"attendees": []}, addresses=ME)

    first, second = (_master(write) for write in writes)
    assert "mailto:bob@example.com" in _replies(first)
    assert "ATTENDEE" not in second


def test_a_guest_taken_off_one_date_stays_off_it_when_another_is_invited() -> None:
    bob = "ATTENDEE;PARTSTAT=DECLINED:mailto:bob@example.com\n"
    calendar = FakeCalendar(ORGANIZED_SERIES.replace(bob, ""))
    everyone = ["me@example.com", "bob@example.com", "carol@example.com"]

    update_event(calendar, "invite-1", {"attendees": everyone}, addresses=ME)

    (override,) = _overrides(calendar.event.stored())
    assert set(_replies(override)) == {
        "mailto:me@example.com",
        "mailto:carol@example.com",
    }


def test_a_longer_series_asks_again_on_a_date_it_makes_longer() -> None:
    ics = ANSWERED_DATE.replace("DTEND:20260803T100000Z", "DURATION:PT1H")
    calendar = FakeCalendar(ics)

    update_event(
        calendar,
        "invite-1",
        {"dtend": datetime(2026, 7, 6, 10, 30, tzinfo=UTC)},
        addresses=ME,
    )

    (override,) = _overrides(calendar.event.stored())
    assert override["DTEND"].dt == datetime(2026, 8, 3, 10, 30, tzinfo=UTC)
    assert "DURATION" not in override
    assert _answers(override) == ASKED_AGAIN


def test_a_date_with_a_reminder_of_its_own_keeps_it() -> None:
    alarm = "BEGIN:VALARM\nACTION:DISPLAY\nDESCRIPTION:x\nTRIGGER:-PT1H\nEND:VALARM\n"
    ics = ORGANIZED_SERIES.replace(
        "SUMMARY:Planning moved\n", f"SUMMARY:Planning moved\n{alarm}"
    )
    calendar = FakeCalendar(ics)

    update_event(calendar, "invite-1", {"alarms": [10]}, addresses=ME)

    (override,) = _overrides(calendar.event.stored())
    assert [each["TRIGGER"].dt for each in override.walk("VALARM")] == [
        timedelta(hours=-1)
    ]


def test_a_new_reminder_of_a_series_is_on_its_changed_dates_too() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)

    update_event(calendar, "invite-1", {"alarms": [10]}, addresses=ME)

    (override,) = _overrides(calendar.event.stored())
    (alarm,) = override.walk("VALARM")
    assert alarm["TRIGGER"].dt == timedelta(minutes=-10)
    assert "SEQUENCE" not in override


def test_a_series_made_tentative_leaves_a_canceled_date_canceled() -> None:
    calendar = FakeCalendar(
        ORGANIZED_SERIES.replace(
            "SUMMARY:Planning moved", "SUMMARY:Planning moved\nSTATUS:CANCELLED"
        )
    )

    update_event(calendar, "invite-1", {"status": "TENTATIVE"}, addresses=ME)

    (override,) = _overrides(calendar.event.stored())
    assert str(override["STATUS"]) == "CANCELLED"


def test_a_guest_of_one_date_invited_to_the_series_keeps_the_answer_to_it() -> None:
    calendar = FakeCalendar(
        ORGANIZED_SERIES.replace(
            "SUMMARY:Planning moved",
            "ATTENDEE;PARTSTAT=ACCEPTED:mailto:guest@example.com\n"
            "SUMMARY:Planning moved",
        )
    )
    everyone = ["me@example.com", "bob@example.com", "guest@example.com"]

    update_event(calendar, "invite-1", {"attendees": everyone}, addresses=ME)

    (override,) = _overrides(calendar.event.stored())
    assert _replies(override)["mailto:guest@example.com"] == "ACCEPTED"


def test_a_formatted_text_of_one_date_is_its_own() -> None:
    formatted = 'DESCRIPTION;ALTREP="data:text/html,%3Cb%3EAgenda%3C%2Fb%3E":Agenda'
    calendar = FakeCalendar(
        ORGANIZED_SERIES.replace("SUMMARY:Planning\n", "DESCRIPTION:Agenda\n").replace(
            "SUMMARY:Planning moved", formatted
        )
    )

    update_event(calendar, "invite-1", {"description": "None yet"}, addresses=ME)

    (override,) = _overrides(calendar.event.stored())
    assert str(override["DESCRIPTION"]) == "Agenda"


@pytest.mark.parametrize(
    ("series", "exception"),
    [
        ("DESCRIPTION:Planning", "DESCRIPTION:Planning moved"),
        ("DESCRIPTION:x\nUID:A1", "DESCRIPTION:x\nUID:B2"),
        ("DESCRIPTION:x\nUID:A1\nACKNOWLEDGED:20260701T080000Z", "DESCRIPTION:x"),
    ],
    ids=["davx5", "apple", "apple_dismissed"],
)
def test_a_new_reminder_replaces_the_same_one_as_another_app_spells_it(
    series: str, exception: str
) -> None:
    alarm = "BEGIN:VALARM\nACTION:DISPLAY\nTRIGGER:-PT15M\n{}\nEND:VALARM\nEND:VEVENT\n"
    head, changed = ORGANIZED_SERIES.split("END:VEVENT\n", 1)
    ics = head + alarm.format(series)
    ics += changed.replace("END:VEVENT\n", alarm.format(exception))
    calendar = FakeCalendar(ics)

    update_event(calendar, "invite-1", {"alarms": [30]}, addresses=ME)

    (override,) = _overrides(calendar.event.stored())
    assert [each["TRIGGER"].dt for each in override.walk("VALARM")] == [
        timedelta(minutes=-30)
    ]


def test_an_all_day_date_of_a_series_of_24_hours_keeps_its_length() -> None:
    ics = (
        ORGANIZED_SERIES.replace("DTEND:20260706T100000Z", "DTEND:20260707T090000Z")
        .replace("DTSTART:20260803T110000Z", "DTSTART;VALUE=DATE:20260803")
        .replace("DTEND:20260803T120000Z", "DTEND;VALUE=DATE:20260804")
    )
    calendar = FakeCalendar(ics)

    update_event(
        calendar,
        "invite-1",
        {"dtend": datetime(2026, 7, 6, 21, tzinfo=UTC)},
        addresses=ME,
    )

    (override,) = _overrides(calendar.event.stored())
    assert override["DTEND"].dt == date(2026, 8, 4)


def test_a_new_organizer_from_a_date_on_is_on_the_changed_dates_too() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)

    update_event(
        calendar,
        "invite-1",
        {"organizer": "new@example.com"},
        SECOND_OCCURRENCE,
        True,
        addresses=ME,
    )

    tail = calendar.created[0].stored().walk("VEVENT")
    assert [str(item["ORGANIZER"]) for item in tail] == ["mailto:new@example.com"] * 2


@pytest.mark.parametrize("hours", [1, -1])
def test_the_last_date_of_a_series_can_be_moved_with_all_that_follow(
    hours: int,
) -> None:
    ics = TIMED_SERIES.replace("FREQ=WEEKLY", "FREQ=WEEKLY;UNTIL=20260720T090000Z")
    calendar = FakeCalendar(ics)
    start = datetime(2026, 7, 20, 9 + hours, tzinfo=UTC)

    update_event(
        calendar,
        "timed-1",
        {"dtstart": start, "dtend": start + timedelta(hours=1)},
        "2026-07-20 09:00:00+00:00",
        True,
    )

    assert _master(calendar.created[0].stored())["DTSTART"].dt == start


def _moved_series(hours: int) -> tuple[FakeCalendar, list[ICalendar], dict]:
    """Return a series an edit from its first date on moved."""
    calendar = FakeCalendar(TIMED_SERIES)
    writes = _written(calendar, "https://dav.test/cal/timed-1.ics")
    start = datetime(2026, 7, 6, 9 + hours, tzinfo=UTC)
    data = {"dtstart": start, "dtend": start + timedelta(hours=1)}
    update_event(calendar, "timed-1", data, "2026-07-06 09:00:00+00:00", True)
    calendar.event.load()
    return calendar, writes, data


@pytest.mark.parametrize("hours", [1, -1])
def test_an_edit_repeated_after_a_lost_answer_moves_a_series_once(hours: int) -> None:
    calendar, writes, data = _moved_series(hours)

    with pytest.raises(Refused) as raised:
        update_event(calendar, "timed-1", data, "2026-07-06 09:00:00+00:00", True)

    assert raised.value.key == "occurrence_not_found"
    assert len(writes) == 1
    assert not calendar.created


@pytest.mark.parametrize("hours", [1, -1])
def test_deleting_from_a_date_a_series_moved_off_is_refused(hours: int) -> None:
    calendar, writes, _ = _moved_series(hours)

    with pytest.raises(Refused) as raised:
        delete_event(calendar, "timed-1", "2026-07-06 09:00:00+00:00", True)

    assert raised.value.key == "occurrence_not_found"
    assert len(writes) == 1
    assert not calendar.event.deleted


@pytest.mark.parametrize(
    ("data", "last"),
    [({"location": "Room 2"}, 3), ({"alarms": [10]}, 10)],
    ids=["place", "own_reminder"],
)
def test_sogo_compares_the_date_an_organizer_changes_first(
    data: dict, last: int
) -> None:
    head, exception = ORGANIZED_SERIES.split("END:VEVENT\n", 1)
    later = exception.replace("20260803T", "20260810T")
    exception = exception.replace("END:VCALENDAR\n", "")
    calendar = FakeCalendar(f"{head}END:VEVENT\n{exception}{later}")
    writes = _written(calendar, SOGO)

    update_event(calendar, "invite-1", data, MOVED_DATE, addresses=ME)

    (stored,) = writes
    assert stored.walk("VEVENT")[-1]["RECURRENCE-ID"].dt.day == last


@pytest.mark.parametrize("day", [SECOND_OCCURRENCE, MOVED_DATE])
def test_sogo_hears_of_a_new_description_of_one_date_with_the_series(day: str) -> None:
    """SOGo compares the time, title, place, status and guests of an exception."""
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, SOGO)

    update_event(calendar, "invite-1", {"description": "Slides"}, day, addresses=ME)

    first, second = (_master(write) for write in writes)
    assert "LAST-MODIFIED" not in first
    assert "LAST-MODIFIED" in second
    assert "SEQUENCE" not in second
    changed = [
        item
        for item in _overrides(writes[1])
        if str(item.get("DESCRIPTION")) == "Slides"
    ]
    assert [int(item.get("SEQUENCE", 0)) for item in changed] == [0]


def test_sogo_hears_of_new_guests_of_one_date_in_one_write() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, SOGO)
    guests = ["bob@example.com", "carl@example.com"]

    update_event(calendar, "invite-1", {"attendees": guests}, MOVED_DATE, addresses=ME)

    assert len(writes) == 1


@pytest.mark.parametrize("before", [ORGANIZED_SERIES, "own"])
def test_a_series_nobody_is_invited_to_any_more_lists_nobody_on_a_date(
    before: str,
) -> None:
    own = "ATTENDEE;PARTSTAT=ACCEPTED:mailto:me@example.com\n"
    if before == "own":
        before = ORGANIZED_SERIES.replace(own, "")
    calendar = FakeCalendar(before)

    update_event(calendar, "invite-1", {"attendees": []}, MOVED_DATE, addresses=ME)
    calendar = FakeCalendar(calendar.event.stored().to_ical().decode())
    update_event(calendar, "invite-1", {"attendees": []}, addresses=ME)

    vevents = calendar.event.stored().walk("VEVENT")
    assert ["ATTENDEE" in item for item in vevents] == [False, False]


def test_another_server_gets_a_new_description_of_one_date_once() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, "https://dav.test/cal/invite-1.ics")

    update_event(
        calendar, "invite-1", {"description": "Slides"}, MOVED_DATE, addresses=ME
    )

    assert len(writes) == 1


@pytest.mark.parametrize("day", [None, MOVED_DATE])
def test_sogo_is_not_told_of_a_change_to_the_own_reminders(day: str | None) -> None:
    """It passes on an event with a new time stamp, over the guests' own reminders."""
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, SOGO)

    update_event(calendar, "invite-1", {"alarms": [10]}, day, addresses=ME)

    (stored,) = writes
    for item in stored.walk("VEVENT"):
        assert item["DTSTAMP"].dt == datetime(2026, 1, 1, tzinfo=UTC)
        assert "LAST-MODIFIED" not in item


@pytest.mark.parametrize("later_on", [False, True])
def test_a_date_all_guests_were_taken_off_lists_its_organizer(later_on: bool) -> None:
    """sabre passes over an exception without attendees, and they would keep it."""
    bob = "ATTENDEE;PARTSTAT=DECLINED:mailto:bob@example.com\n"
    calendar = FakeCalendar(ORGANIZED_SERIES.replace(bob, ""))
    scope = (SECOND_OCCURRENCE, True) if later_on else (None, False)

    update_event(
        calendar, "invite-1", {"attendees": ["bob@example.com"]}, *scope, addresses=ME
    )

    event = calendar.created[0] if later_on else calendar.event
    (override,) = _overrides(event.stored())
    assert _replies(override) == {"mailto:me@example.com": "ACCEPTED"}


@pytest.mark.parametrize(
    ("url", "attendees"),
    [
        ("https://dav.test/cal/timed-1.ics", {"mailto:me@example.com": "ACCEPTED"}),
        (SOGO, None),
    ],
    ids=["sabre", "sogo"],
)
def test_a_date_loses_its_last_guest(url: str, attendees: dict | None) -> None:
    calendar = FakeCalendar(
        UNORGANIZED_SERIES.replace(
            "SUMMARY:", "ORGANIZER:mailto:me@example.com\nSUMMARY:"
        )
    )
    writes = _written(calendar, url)

    update_event(
        calendar,
        "timed-1",
        {"attendees": []},
        "2026-07-13 09:00:00+00:00",
        addresses=ME,
    )

    (override,) = _overrides(writes[-1])
    assert ("ATTENDEE" in override) is (attendees is not None)
    if attendees:
        assert _replies(override) == attendees


def test_a_series_without_guests_lists_nobody_on_its_changed_dates() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)

    update_event(calendar, "invite-1", {"attendees": []}, addresses=ME)

    assert all("ATTENDEE" not in v for v in calendar.event.stored().walk("VEVENT"))


# As SOGo 5.12.14 stores a whole-day series after one date changed on its web page.
SOGO_WEB_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Inverse inc./SOGo 5.12.14//EN
BEGIN:VEVENT
UID:days-1
DTSTAMP:20260101T000000Z
DTSTART;VALUE=DATE:20270607
DTEND;VALUE=DATE:20270608
RRULE:FREQ=WEEKLY;COUNT=5
ORGANIZER:mailto:boss@example.com
ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:me@example.com
SUMMARY:Trash
END:VEVENT
BEGIN:VEVENT
UID:days-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20270614T000000Z
DTSTART;VALUE=DATE:20270615
DTEND;VALUE=DATE:20270616
ORGANIZER:mailto:boss@example.com
ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:me@example.com
SUMMARY:Paper
END:VEVENT
END:VCALENDAR
"""


@pytest.mark.usefixtures("berlin")
@pytest.mark.parametrize("change", ["edit", "answer"])
def test_a_whole_day_date_changed_on_sogos_web_page_is_changed_in_place(
    change: str,
) -> None:
    calendar = FakeCalendar(SOGO_WEB_SERIES)
    picked = "2027-06-14 00:00:00+00:00"

    if change == "edit":
        update_event(calendar, "days-1", {"summary": "Glass"}, picked)
    else:
        respond_to_invitation(calendar, "days-1", "ACCEPTED", ME, picked)

    [changed] = _overrides(calendar.event.stored())
    assert changed["RECURRENCE-ID"].dt == date(2027, 6, 14)
    assert changed["DTSTART"].dt == date(2027, 6, 15)
    assert str(changed["SUMMARY"]) == ("Glass" if change == "edit" else "Paper")


@pytest.mark.usefixtures("berlin")
def test_a_whole_day_date_changed_on_sogos_web_page_is_deleted() -> None:
    calendar = FakeCalendar(SOGO_WEB_SERIES)

    delete_event(calendar, "days-1", "2027-06-14 00:00:00+00:00")

    assert _overrides(calendar.event.stored()) == []


@pytest.mark.usefixtures("berlin")
def test_an_exception_at_a_time_of_day_of_a_whole_day_series_keeps_its_name() -> None:
    calendar = FakeCalendar(
        SOGO_WEB_SERIES.replace("T000000Z\nDTSTART", "T080000Z\nDTSTART")
    )

    update_event(calendar, "days-1", {"summary": "Glass"}, "2027-06-21")

    names = {item["RECURRENCE-ID"].dt for item in _overrides(calendar.event.stored())}
    assert names == {datetime(2027, 6, 14, 8, tzinfo=UTC), date(2027, 6, 21)}


@pytest.mark.parametrize(
    ("rule", "picked", "until"),
    [
        ("FREQ=WEEKLY", "2027-06-21", date(2027, 6, 14)),
        ("FREQ=WEEKLY;BYDAY=MO,TH", "2027-06-21", date(2027, 6, 17)),
        ("FREQ=DAILY", "2027-06-21", date(2027, 6, 20)),
        ("FREQ=MONTHLY", "2027-08-07", date(2027, 8, 6)),
    ],
)
def test_a_whole_day_series_cut_short_ends_where_sogos_web_page_ends_it_too(
    rule: str, picked: str, until: date
) -> None:
    calendar = FakeCalendar(ALL_DAY_FROM_JUNE.replace("FREQ=WEEKLY", rule))

    delete_event(calendar, "days-2", picked, True)

    assert _master(calendar.event.stored())["RRULE"]["UNTIL"] == [until]


ALL_DAY_FROM_JUNE = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:days-2
DTSTAMP:20260101T000000Z
DTSTART;VALUE=DATE:20270607
DTEND;VALUE=DATE:20270608
RRULE:FREQ=WEEKLY
SUMMARY:Trash
END:VEVENT
END:VCALENDAR
"""


def test_new_reminders_on_a_date_without_guests_add_no_guest() -> None:
    alone = ORGANIZED_SERIES.replace(
        "ATTENDEE;PARTSTAT=ACCEPTED:mailto:me@example.com\n"
        "ATTENDEE;PARTSTAT=DECLINED:mailto:bob@example.com\n",
        "",
    )
    calendar = FakeCalendar(alone)

    update_event(calendar, "invite-1", {"alarms": [10]}, MOVED_DATE, addresses=ME)

    [moved] = _overrides(calendar.event.stored())
    assert "ATTENDEE" not in moved
    assert moved.walk("VALARM")


def test_sogo_hears_of_a_canceled_date_in_one_write() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, SOGO)

    update_event(
        calendar, "invite-1", {"status": "CANCELLED"}, MOVED_DATE, addresses=ME
    )

    [ical] = writes
    assert _states(ical) == [(False, ""), (True, "CANCELLED")]


def test_a_date_listing_only_its_organizer_keeps_that_line() -> None:
    me = "ATTENDEE;PARTSTAT=ACCEPTED:mailto:me@example.com\n"
    ics = ORGANIZED_SERIES.replace(
        "ATTENDEE;PARTSTAT=ACCEPTED:mailto:bob@example.com\n", ""
    ).replace("ATTENDEE;PARTSTAT=DECLINED:mailto:bob@example.com\n", "")
    calendar = FakeCalendar(ics.replace(me, "", 1))

    update_event(calendar, "invite-1", {"summary": "New"}, addresses=ME)

    [moved] = _overrides(calendar.event.stored())
    assert "ATTENDEE" in moved


def test_another_date_of_an_event_that_does_not_repeat_is_refused_as_such() -> None:
    calendar = FakeCalendar(SINGLE_EVENT)
    uid = str(_master(calendar.event.stored())["UID"])

    with pytest.raises(Refused, match="not_recurring"):
        update_event(
            calendar, uid, {"summary": "New"}, "2026-08-03 09:00:00+00:00", True
        )


ALL_DAY_SERIES_OF_ME = (
    "BEGIN:VEVENT".join(SOGO_WEB_SERIES.split("BEGIN:VEVENT")[:2]) + "END:VCALENDAR\n"
)


def _states(ical: ICalendar) -> list[tuple[bool, str]]:
    return [
        ("RECURRENCE-ID" in item, str(item.get("STATUS", "")))
        for item in ical.walk("VEVENT")
    ]


@pytest.mark.parametrize("held", ["", "STATUS:TENTATIVE\n"])
def test_a_canceled_date_leaves_the_status_of_the_series_last_for_sabre(
    held: str,
) -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES.replace("RRULE", f"{held}RRULE"))
    writes = _written(calendar, "https://dav.test/cal/invite-1.ics")

    update_event(
        calendar, "invite-1", {"status": "CANCELLED"}, MOVED_DATE, addresses=ME
    )

    status = "TENTATIVE" if held else "CONFIRMED"
    # Nextcloud takes the first cancellation back, so it is told twice.
    assert [_states(ical) for ical in writes] == [
        [(True, "CANCELLED"), (False, status)]
    ] * 2
    [first, second] = [_overrides(ical)[0] for ical in writes]
    assert first["SEQUENCE"] == second["SEQUENCE"]


@pytest.mark.parametrize("scope", [(), ("2026-07-06T09:00:00Z", True)])
def test_sogo_adds_a_new_guest_of_a_series_to_its_exceptions_itself(
    scope: tuple,
) -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, SOGO)
    guests = ["bob@example.com", "ann@example.com"]

    update_event(calendar, "invite-1", {"attendees": guests}, *scope, addresses=ME)

    assert [_master(write).to_ical().count(b"ann@") for write in writes] == [0, 1]
    assert not any(b"ann@" in _overrides(write)[0].to_ical() for write in writes)


@pytest.mark.parametrize(
    ("url", "sequence"), [(SOGO, None), ("https://dav.test/cal/invite-1.ics", 1)]
)
def test_sogo_takes_an_answer_to_a_date_after_its_series_was_renamed(
    url: str, sequence: int | None
) -> None:
    calendar = FakeCalendar(
        ORGANIZED_SERIES.replace("SUMMARY:Planning moved", "SUMMARY:Planning")
    )
    writes = _written(calendar, url)

    update_event(calendar, "invite-1", {"summary": "New"}, addresses=ME)

    [moved] = _overrides(writes[-1])
    assert (str(moved["SUMMARY"]), moved.get("SEQUENCE")) == ("New", sequence)


def test_a_new_guest_of_a_split_off_series_is_on_its_exceptions_on_sogo() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)
    _written(calendar, SOGO)
    guests = ["bob@example.com", "ann@example.com"]

    update_event(
        calendar,
        "invite-1",
        {"attendees": guests},
        SECOND_OCCURRENCE,
        True,
        addresses=ME,
    )

    [tail] = calendar.created
    invited = [_replies(item).keys() for item in tail.stored().walk("VEVENT")]
    assert ["mailto:ann@example.com" in each for each in invited] == [True, True]


CANCELED_DATE = ORGANIZED_SERIES.replace(
    "RECURRENCE-ID", "STATUS:CANCELLED\nRECURRENCE-ID"
)


@pytest.mark.parametrize("url", [SOGO, "https://dav.test/cal/invite-1.ics"])
def test_a_split_before_a_canceled_date_leaves_the_new_series_confirmed(
    url: str,
) -> None:
    calendar = FakeCalendar(CANCELED_DATE)
    _written(calendar, url)

    update_event(
        calendar, "invite-1", {"summary": "New"}, SECOND_OCCURRENCE, True, addresses=ME
    )

    [tail] = calendar.created
    states = _states(tail.stored())
    # SOGo takes the first component of a new object for the series.
    assert states == (
        [(False, ""), (True, "CANCELLED")]
        if url == SOGO
        else [(True, "CANCELLED"), (False, "CONFIRMED")]
    )


def test_a_moved_series_with_a_canceled_date_is_written_twice_for_nextcloud() -> None:
    calendar = FakeCalendar(CANCELED_DATE)
    writes = _written(calendar, "https://dav.test/cal/invite-1.ics")
    start = _master(calendar.event.stored())["DTSTART"].dt + timedelta(hours=1)

    update_event(
        calendar,
        "invite-1",
        {"dtstart": start, "dtend": start + timedelta(hours=1)},
        addresses=ME,
    )

    [first, second] = [_master(write)["SEQUENCE"] for write in writes]
    assert first == second


@pytest.mark.parametrize(
    ("series", "guests", "writes"),
    [
        (CANCELED_DATE, ["bob@example.com", "ann@example.com"], 2),
        (CANCELED_DATE, [], 1),
        (ORGANIZED_SERIES, ["bob@example.com", "ann@example.com"], 1),
    ],
)
def test_a_guest_invited_after_a_date_was_canceled_learns_of_it_on_nextcloud(
    series: str, guests: list[str], writes: int
) -> None:
    calendar = FakeCalendar(series)
    written = _written(calendar, "https://dav.test/cal/invite-1.ics")

    update_event(calendar, "invite-1", {"attendees": guests}, addresses=ME)

    assert len(written) == writes


@pytest.mark.parametrize(
    ("status", "order"),
    [
        ("CANCELLED", ["20270316T100000", "20270309T090000Z", ""]),
        ("TENTATIVE", ["", "20270316T100000", "20270309T090000Z"]),
    ],
)
def test_an_answer_names_its_date_in_the_zone_sabre_reads_it_in(
    status: str, order: list[str]
) -> None:
    zoned = SOGO_WEB_SERIES.split("BEGIN:VEVENT")[0]
    for lines in (
        "RRULE:FREQ=WEEKLY;COUNT=5",
        f"RECURRENCE-ID:20270309T090000Z\nSTATUS:{status}",
        "RECURRENCE-ID;TZID=Europe/Berlin:20270316T100000",
    ):
        day = {"RR": "02", "RE": "09" if "0309" in lines else "16"}[lines[:2]]
        zoned += (
            f"BEGIN:VEVENT\nUID:invite-1\nDTSTAMP:20260101T000000Z\n{lines}\n"
            f"DTSTART;TZID=Europe/Berlin:202703{day}T100000\nDURATION:PT1H\n"
            "ORGANIZER:mailto:boss@example.com\n"
            "ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:me@example.com\nEND:VEVENT\n"
        )
    calendar = FakeCalendar(zoned + "END:VCALENDAR\n")

    respond_to_invitation(
        calendar, "invite-1", "DECLINED", ME, "2027-03-16T10:00:00+01:00"
    )

    names = [
        item["RECURRENCE-ID"].to_ical().decode() if "RECURRENCE-ID" in item else ""
        for item in calendar.event.stored().walk("VEVENT")
    ]
    assert names == order
    has_status = "STATUS" in _master(calendar.event.stored())
    assert has_status == (status == "CANCELLED")


def test_a_canceled_date_of_an_own_series_leaves_the_series_alone() -> None:
    calendar = FakeCalendar(TIMED_SERIES)
    writes = _written(calendar, "https://dav.test/cal/timed-1.ics")

    update_event(
        calendar, "timed-1", {"status": "CANCELLED"}, SECOND_OCCURRENCE, addresses=ME
    )

    [ical] = writes
    assert _states(ical) == [(False, ""), (True, "CANCELLED")]


def test_an_answer_to_a_series_with_a_canceled_date_reaches_a_sabre_organizer() -> None:
    canceled = SOGO_WEB_SERIES.replace("DTSTART", "STATUS:CANCELLED\nDTSTART").replace(
        "STATUS:CANCELLED\nDTSTART", "DTSTART", 1
    )
    calendar = FakeCalendar(canceled)

    respond_to_invitation(calendar, "days-1", "ACCEPTED", ME)

    assert _states(calendar.event.stored())[-1] == (False, "CONFIRMED")


@pytest.mark.parametrize("lines", ["EXDATE:20270614\n", "EXDATE:20270614\n" * 2])
def test_dates_sabre_left_out_for_a_guest_go_back_as_dates(lines: str) -> None:
    calendar = FakeCalendar(ALL_DAY_SERIES_OF_ME.replace("RRULE", f"{lines}RRULE"))

    respond_to_invitation(calendar, "days-1", "ACCEPTED", ME)

    written = calendar.event.stored().to_ical().decode()
    assert "EXDATE;VALUE=DATE:20270614" in written
    assert "EXDATE:" not in written


def test_excluded_times_keep_their_kind() -> None:
    calendar = FakeCalendar(
        ORGANIZED_SERIES.replace("RRULE", "EXDATE:20260713T090000Z\nRRULE")
    )

    respond_to_invitation(calendar, "invite-1", "ACCEPTED", ME)

    assert "EXDATE:20260713T090000Z" in calendar.event.stored().to_ical().decode()


_NINE = datetime(2026, 6, 1, 9, tzinfo=BERLIN)
_JUNE_1 = date(2026, 6, 1)


def _mondays(start: datetime | date, until: str, days: str = "MO") -> FakeCalendar:
    return _trash(start, f"FREQ=WEEKLY;BYDAY={days};UNTIL={until}")


def _trash(start: datetime | date, rule: str) -> FakeCalendar:
    timed = isinstance(start, datetime)
    zone = f";TZID={start.tzinfo}" if timed and start.tzinfo else ""
    begins = f"{zone}:{start:%Y%m%dT%H%M%S}" if timed else f";VALUE=DATE:{start:%Y%m%d}"
    return FakeCalendar(
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//test//EN\nBEGIN:VEVENT\n"
        f"UID:mondays\nDTSTAMP:20260101T000000Z\nDTSTART{begins}\n"
        f"DURATION:{'PT1H' if timed else 'P1D'}\n"
        f"RRULE:{rule}\nSUMMARY:Trash\n"
        "END:VEVENT\nEND:VCALENDAR\n"
    )


def _days_of(calendar: FakeCalendar) -> list[str]:
    documents = [calendar.event.stored(), *(made.stored() for made in calendar.created)]
    return sorted(
        f"{item['DTSTART'].dt:%m-%d}"
        for document in documents
        for item in recurring_ical_events.of(document).between(_JUNE_1, (2028,))
    )


@pytest.mark.parametrize(
    ("start", "until", "moved", "sent", "days"),
    [
        # Nextcloud Calendar ends a series a second before the first date cut off.
        (
            _NINE,
            "20260629T065959Z",
            _NINE + timedelta(hours=1),
            "BYDAY=MO;UNTIL=20260629T100000",
            ["06-01", "06-08", "06-15", "06-22"],
        ),
        (
            _NINE,
            "20260629T065959Z",
            _JUNE_1,
            "BYDAY=MO;UNTIL=20260629",
            ["06-01", "06-08", "06-15", "06-22"],
        ),
        (
            _NINE,
            "20260622T070000Z",
            _NINE + timedelta(days=1),
            "BYDAY=TU;UNTIL=20260622T090000",
            ["06-02", "06-09", "06-16", "06-23"],
        ),
        (
            _JUNE_1,
            "20260622",
            _JUNE_1 + timedelta(days=1),
            "BYDAY=TU;UNTIL=20260622",
            ["06-02", "06-09", "06-16", "06-23"],
        ),
        (
            _JUNE_1,
            "20260628",
            _JUNE_1 + timedelta(days=1),
            "BYDAY=TU;UNTIL=20260628",
            ["06-02", "06-09", "06-16", "06-23"],
        ),
        (
            _NINE,
            "20260622T070000Z",
            _JUNE_1 + timedelta(days=1),
            "BYDAY=TU;UNTIL=20260622",
            ["06-02", "06-09", "06-16", "06-23"],
        ),
        # Several weekdays stay the same ones.
        (
            _NINE,
            "20260615T070000Z",
            _NINE + timedelta(days=1, hours=1),
            "BYDAY=MO,TU;UNTIL=20260615T100000",
            ["06-02", "06-08", "06-09", "06-15"],
        ),
        (
            _NINE,
            "20260615T070000Z",
            _JUNE_1 + timedelta(days=1),
            "BYDAY=MO,TU;UNTIL=20260615",
            ["06-02", "06-08", "06-09", "06-15"],
        ),
        (
            _JUNE_1,
            "20260615",
            _JUNE_1 + timedelta(days=1),
            "BYDAY=MO,TU;UNTIL=20260615",
            ["06-02", "06-08", "06-09", "06-15"],
        ),
        # Another end or another rule is meant as it was entered.
        (
            _NINE,
            "20260629T065959Z",
            _NINE + timedelta(hours=1),
            "BYDAY=MO;UNTIL=20260615T100000",
            ["06-01", "06-08", "06-15"],
        ),
        (
            _NINE,
            "20260629T065959Z",
            _NINE + timedelta(hours=1),
            "INTERVAL=2;BYDAY=MO;UNTIL=20260629T100000",
            ["06-01", "06-15", "06-29"],
        ),
        (
            _JUNE_1,
            "20260629",
            _JUNE_1 + timedelta(days=1),
            "BYDAY=TU;UNTIL=20260615",
            ["06-02", "06-09"],
        ),
    ],
)
def test_a_series_moved_in_the_editor_keeps_its_last_date(
    berlin,
    start: datetime | date,
    until: str,
    moved: datetime | date,
    sent: str,
    days: list[str],
) -> None:
    calendar = _mondays(start, until, "MO,TU" if "MO,TU" in sent else "MO")
    length = timedelta(hours=1) if isinstance(moved, datetime) else timedelta(days=1)

    update_event(
        calendar,
        "mondays",
        {
            "summary": "Trash",
            "dtstart": moved,
            "dtend": moved + length,
            "rrule": f"FREQ=WEEKLY;{sent}",
        },
        from_editor=True,
    )

    assert _days_of(calendar) == days


@pytest.mark.parametrize(
    ("first", "rule", "moved", "sent", "days"),
    [
        (
            _NINE,
            "BYMONTHDAY=1;UNTIL=20260901T070000Z",
            _NINE + timedelta(days=1),
            "UNTIL=20260901T090000",
            ["06-02", "07-02", "08-02", "09-02"],
        ),
        (
            _NINE,
            "BYDAY=1MO;UNTIL=20260907T070000Z",
            _NINE + timedelta(days=1),
            "BYDAY=+1TU;UNTIL=20260907T090000",
            ["06-02", "07-07", "08-04", "09-01"],
        ),
        (
            date(2026, 7, 31),
            "BYMONTHDAY=31;UNTIL=20261130",
            date(2026, 7, 30),
            "BYMONTHDAY=30;UNTIL=20261130",
            ["07-30", "08-30", "09-30", "10-30"],
        ),
        (
            date(2026, 6, 30),
            "BYMONTHDAY=30;UNTIL=20260930",
            date(2026, 7, 1),
            "BYMONTHDAY=1;UNTIL=20260930",
            ["07-01", "08-01", "09-01", "10-01"],
        ),
        (
            _NINE,
            "BYMONTHDAY=1;UNTIL=20260901T070000Z",
            _NINE + timedelta(days=1),
            "UNTIL=20260801T090000",
            ["06-02", "07-02"],
        ),
        (
            date(2026, 12, 31),
            "BYMONTHDAY=31;UNTIL=20270331",
            date(2027, 1, 1),
            "BYMONTHDAY=1;UNTIL=20270331",
            ["01-01", "02-01", "03-01", "04-01"],
        ),
        (
            _NINE,
            "BYMONTHDAY=1;UNTIL=20260901T070000Z",
            _NINE,
            "BYDAY=+1MO;UNTIL=20260901T090000",
            ["06-01", "07-06", "08-03"],
        ),
    ],
    ids=[
        "day",
        "weekday",
        "from the 31st",
        "into the next month",
        "new end",
        "into the next year",
        "another kind of day",
    ],
)
def test_a_monthly_series_moved_to_another_day_reaches_its_last_month(
    berlin,
    first: datetime | date,
    rule: str,
    moved: datetime | date,
    sent: str,
    days: list[str],
) -> None:
    calendar = _trash(first, f"FREQ=MONTHLY;{rule}")
    length = timedelta(hours=1) if isinstance(moved, datetime) else timedelta(days=1)

    update_event(
        calendar,
        "mondays",
        {
            "dtstart": moved,
            "dtend": moved + length,
            "rrule": f"FREQ=MONTHLY;{sent}",
        },
        from_editor=True,
    )

    assert _days_of(calendar) == days


def test_a_monthly_series_from_another_time_zone_moved_a_day_keeps_its_last_date(
    berlin,
) -> None:
    start = datetime(2026, 6, 1, 9, tzinfo=ZoneInfo("America/New_York"))
    calendar = _trash(start, "FREQ=MONTHLY;BYMONTHDAY=1;UNTIL=20260901T130000Z")
    shown = start.astimezone(ZoneInfo("Europe/Berlin")) + timedelta(days=1)

    update_event(
        calendar,
        "mondays",
        {
            "dtstart": shown,
            "dtend": shown + timedelta(hours=1),
            "rrule": "FREQ=MONTHLY;UNTIL=20260901T150000",
        },
        from_editor=True,
    )

    assert _days_of(calendar) == ["06-02", "07-02", "08-02", "09-02"]
    rule = _master(calendar.event.stored())["RRULE"]
    assert rule["UNTIL"] == [datetime(2026, 9, 2, 13, tzinfo=UTC)]


def _failing(calendar: FakeCalendar, writes: list[ICalendar], times: int) -> None:
    """Have the server go away after the first write, for a number of requests."""
    put, left = calendar.event.client.put, [None] * times

    def flaky(*args: object, **kwargs: object) -> Any:
        if writes and left:
            left.pop()
            raise requests.ConnectionError("gone")
        return put(*args, **kwargs)

    calendar.event.client.put = flaky


def test_a_moved_series_is_finished_on_sogo_after_a_lost_connection() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, SOGO)
    _failing(calendar, writes, 1)
    start = _master(calendar.event.stored())["DTSTART"].dt + timedelta(hours=1)

    update_event(
        calendar,
        "invite-1",
        {"dtstart": start, "dtend": start + timedelta(hours=1)},
        addresses=ME,
    )

    assert [_master(write)["DTSTART"].dt == start for write in writes] == [False, True]


def test_sogo_hears_of_the_end_of_a_series_after_its_changed_dates_went() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, SOGO)

    update_event(
        calendar, "invite-1", {"summary": "New"}, SECOND_OCCURRENCE, True, addresses=ME
    )

    assert [
        ("UNTIL" in _master(write)["RRULE"], len(_overrides(write))) for write in writes
    ] == [(False, 0), (True, 0)]


def test_a_split_that_fails_on_sogo_keeps_the_changed_dates() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, SOGO)
    _failing(calendar, writes, 2)
    fetch = calendar.event_by_uid

    def fetch_anew(uid: str) -> FakeEvent:
        calendar.event.load()
        return fetch(uid)

    calendar.event_by_uid = fetch_anew

    with pytest.raises(requests.ConnectionError):
        update_event(
            calendar,
            "invite-1",
            {"location": "Hall"},
            "2026-07-27T09:00:00+00:00",
            True,
            addresses=ME,
        )

    [tail] = calendar.created
    assert [item["SUMMARY"] for item in _overrides(tail.stored())] == ["Planning moved"]
    assert not tail.deleted


@pytest.mark.usefixtures("berlin")
def test_a_split_that_never_reached_sogo_leaves_no_second_series() -> None:
    calendar = FakeCalendar(SOGO_WEB_SERIES)
    _written(calendar, SOGO)
    calendar.event.client.put = Mock(side_effect=requests.ConnectionError("gone"))
    fetch = calendar.event_by_uid

    def fetch_anew(uid: str) -> FakeEvent:
        calendar.event.load()
        return fetch(uid)

    calendar.event_by_uid = fetch_anew

    with pytest.raises(requests.ConnectionError):
        update_event(calendar, "days-1", {"summary": "New"}, "2027-06-14", True)

    [tail] = calendar.created
    assert tail.deleted


@pytest.mark.parametrize(
    ("kept", "sequence"), [(0, "SEQUENCE:7\n"), (1, "SEQUENCE:7\n"), (0, "")]
)
def test_a_change_to_a_date_sabre_stored_twice_leaves_it_once(
    kept: int, sequence: str
) -> None:
    [first, exception] = ORGANIZED_SERIES.split("BEGIN:VEVENT")[1:]
    exception = exception.replace("END:VCALENDAR\n", "")
    doubles = [exception, exception]
    doubles[kept] = exception.replace("UID:", f"{sequence}LOCATION:Hall\nUID:", 1)
    head = ORGANIZED_SERIES.split("BEGIN:VEVENT")[0]
    parts = [head, first, *doubles]
    calendar = FakeCalendar("BEGIN:VEVENT".join(parts) + "END:VCALENDAR\n")

    update_event(
        calendar,
        "invite-1",
        {"summary": "Final"},
        "2026-08-03T09:00:00+00:00",
        addresses=ME,
    )

    [left] = _overrides(calendar.event.stored())
    assert (left["SUMMARY"], left["LOCATION"]) == ("Final", "Hall")


@pytest.mark.parametrize(
    ("change", "picked", "onward"),
    [
        ({"summary": "New"}, None, False),
        ({"summary": "New"}, SECOND_OCCURRENCE, False),
        ({"summary": "New"}, SECOND_OCCURRENCE, True),
        (None, SECOND_OCCURRENCE, False),
        (None, SECOND_OCCURRENCE, True),
    ],
    ids=["edit", "edit one", "edit onward", "delete one", "delete onward"],
)
@pytest.mark.parametrize("granted", ["read", "write-content", "write"])
def test_a_change_the_account_may_not_make_on_sogo_is_refused(
    granted: str, change: dict | None, picked: str | None, onward: bool
) -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, SOGO)
    answer = propfind_answer({SOGO: {CurrentUserPrivilegeSet.tag: None}})
    [rights] = answer.tree.iter(CurrentUserPrivilegeSet.tag)
    ET.SubElement(ET.SubElement(rights, "{DAV:}privilege"), f"{{DAV:}}{granted}")
    calendar.event.get_properties = Mock(return_value=answer)
    allowed = granted == "write"

    with nullcontext() if allowed else pytest.raises(AuthorizationError):
        if change is None:
            delete_event(calendar, "invite-1", picked, onward, addresses=ME)
        else:
            update_event(calendar, "invite-1", change, picked, onward, addresses=ME)

    assert bool(writes) == allowed
    assert bool(calendar.created) == (allowed and onward and change is not None)


@pytest.mark.parametrize(
    ("home", "start", "until", "moved", "sent", "days"),
    [
        (
            "America/New_York",
            datetime(2026, 6, 30, 20),
            "20261001T000000Z",
            datetime(2026, 6, 27, 20),
            "BYMONTHDAY=27;UNTIL=20260930T200000",
            ["06-27", "07-27", "08-27", "09-27"],
        ),
        (
            "Europe/Berlin",
            datetime(2026, 7, 1, 0, 30),
            "20260930T223000Z",
            datetime(2026, 7, 5, 0, 30),
            "BYMONTHDAY=5;UNTIL=20261001T003000",
            ["07-05", "08-05", "09-05", "10-05"],
        ),
    ],
    ids=["evening west of UTC", "after midnight east of UTC"],
)
def test_a_monthly_series_in_another_month_by_utc_keeps_its_last_date(
    home: str,
    start: datetime,
    until: str,
    moved: datetime,
    sent: str,
    days: list[str],
) -> None:
    previous, zone = dt_util.get_default_time_zone(), ZoneInfo(home)
    dt_util.set_default_time_zone(zone)
    try:
        start, moved = start.replace(tzinfo=zone), moved.replace(tzinfo=zone)
        calendar = _trash(start, f"FREQ=MONTHLY;BYMONTHDAY={start.day};UNTIL={until}")
        update_event(
            calendar,
            "mondays",
            {
                "dtstart": moved,
                "dtend": moved + timedelta(hours=1),
                "rrule": f"FREQ=MONTHLY;{sent}",
            },
            start.isoformat(),
            True,
            from_editor=True,
        )
        assert _days_of(calendar) == days
    finally:
        dt_util.set_default_time_zone(previous)


@pytest.mark.parametrize("onward", [False, True])
@pytest.mark.parametrize(
    ("start", "rule", "moved", "days"),
    [
        (
            date(2026, 6, 30),
            "FREQ=MONTHLY;UNTIL=20261030",
            date(2026, 7, 1),
            ["07-01", "08-01", "09-01", "10-01", "11-01"],
        ),
        (
            date(2026, 6, 15),
            "FREQ=MONTHLY;BYMONTHDAY=15;UNTIL=20260815",
            date(2026, 7, 15),
            ["07-15", "08-15", "09-15"],
        ),
        (
            _NINE,
            "FREQ=MONTHLY;UNTIL=20260901T070000Z",
            _NINE + timedelta(days=30),
            ["07-01", "08-01", "09-01", "10-01"],
        ),
    ],
    ids=["into the next month", "by one month", "by one month, timed"],
)
def test_a_monthly_series_moved_across_a_month_keeps_its_last_date(
    berlin,
    start: datetime | date,
    rule: str,
    moved: datetime | date,
    days: list[str],
    onward: bool,
) -> None:
    calendar = _trash(start, rule)
    length = timedelta(hours=1) if isinstance(moved, datetime) else timedelta(days=1)

    update_event(
        calendar,
        "mondays",
        {
            "dtstart": moved,
            "dtend": moved + length,
            "rrule": rule.replace("070000Z", "090000"),
        },
        start.isoformat() if onward else None,
        onward,
        from_editor=True,
    )

    assert _days_of(calendar) == days


@pytest.mark.parametrize("onward", [False, True])
def test_a_monthly_series_moved_by_an_action_keeps_its_last_date(
    berlin, onward: bool
) -> None:
    calendar = _trash(date(2026, 6, 30), "FREQ=MONTHLY;UNTIL=20261030")
    moved = date(2026, 7, 1)

    update_event(
        calendar,
        "mondays",
        {"dtstart": moved, "dtend": moved + timedelta(days=1)},
        "2026-06-30" if onward else None,
        onward,
    )

    assert _days_of(calendar) == ["07-01", "08-01", "09-01", "10-01", "11-01"]
    assert _master(calendar.event.stored())["RRULE"]["UNTIL"] == [date(2026, 11, 1)]


def test_a_deleted_date_of_a_whole_day_series_follows_it_into_the_next_month(
    berlin,
) -> None:
    ics = _trash(date(2026, 6, 30), "FREQ=MONTHLY;COUNT=4").event.data
    calendar = FakeCalendar(
        ics.replace("SUMMARY", "EXDATE;VALUE=DATE:20260730\nSUMMARY")
    )
    moved = date(2026, 7, 1)

    update_event(
        calendar, "mondays", {"dtstart": moved, "dtend": moved + timedelta(days=1)}
    )

    assert _days_of(calendar) == ["07-01", "09-01", "10-01"]
    [gone] = _master(calendar.event.stored())["EXDATE"].dts
    assert gone.dt == date(2026, 8, 1)


def test_a_deleted_date_of_a_series_on_two_days_a_month_stays_deleted(berlin) -> None:
    ics = _trash(_NINE, "FREQ=MONTHLY;COUNT=5;BYMONTHDAY=1,15").event.data
    calendar = FakeCalendar(
        ics.replace("SUMMARY", "EXDATE;TZID=Europe/Berlin:20260701T090000\nSUMMARY")
    )
    moved = _NINE + timedelta(hours=1)

    update_event(
        calendar, "mondays", {"dtstart": moved, "dtend": moved + timedelta(hours=1)}
    )

    assert _days_of(calendar) == ["06-01", "06-15", "07-15", "08-01"]


def test_a_monthly_series_moved_off_the_day_of_its_rule_is_refused(berlin) -> None:
    calendar = _trash(date(2026, 6, 15), "FREQ=MONTHLY;BYMONTHDAY=15;COUNT=3")
    moved = date(2026, 6, 10)

    with pytest.raises(Refused, match="rrule_mismatch"):
        update_event(
            calendar, "mondays", {"dtstart": moved, "dtend": moved + timedelta(days=1)}
        )


@pytest.mark.parametrize("onward", [False, True])
def test_exceptions_follow_a_monthly_series_to_another_weekday(
    berlin, onward: bool
) -> None:
    second_tuesday = datetime(2026, 6, 9, 9, tzinfo=ZoneInfo("Europe/Berlin"))
    calendar = _trash(second_tuesday, "FREQ=MONTHLY;COUNT=4;BYDAY=2TU")
    ical = calendar.event.stored()
    master = _master(ical)
    master.add("EXDATE", datetime(2026, 7, 14, 7, tzinfo=UTC))
    other = ICalEvent.from_ical(master.to_ical())
    for key in ("RRULE", "EXDATE", "DTSTART", "DTEND", "SUMMARY"):
        other.pop(key, None)
    other.add("RECURRENCE-ID", datetime(2026, 8, 11, 7, tzinfo=UTC))
    other.add("DTSTART", datetime(2026, 8, 11, 9, tzinfo=UTC))
    other.add("SUMMARY", "Other")
    ical.add_component(other)
    calendar = FakeCalendar(ical.to_ical().decode())
    moved = second_tuesday + timedelta(days=2)

    update_event(
        calendar,
        "mondays",
        {
            "dtstart": moved,
            "dtend": moved + timedelta(hours=1),
            "rrule": "FREQ=MONTHLY;COUNT=4;BYDAY=+2TH",
        },
        second_tuesday.isoformat() if onward else None,
        onward,
        from_editor=True,
    )

    stored = calendar.event.stored()
    assert _days_of(calendar) == ["06-11", "08-13", "09-10"]
    [other] = _overrides(stored)
    assert other["RECURRENCE-ID"].to_ical() == b"20260813T070000Z"
    assert other["DTSTART"].dt == datetime(2026, 8, 13, 9, tzinfo=UTC)


def test_another_weekday_does_not_carry_a_weekly_series_past_its_end(berlin) -> None:
    calendar = _mondays(_NINE, "20260615T070000Z")

    update_event(
        calendar,
        "mondays",
        {
            "dtstart": _NINE,
            "dtend": _NINE + timedelta(hours=1),
            "rrule": "FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20260615T090000",
        },
        from_editor=True,
    )

    assert _days_of(calendar) == ["06-01", "06-03", "06-08", "06-10", "06-15"]


@pytest.mark.parametrize(
    "missing", ["2031-01-01T10:00:00+00:00", "2026-07-13T10:00:00+00:00"]
)
def test_a_date_the_series_does_not_have_is_not_deleted(missing: str) -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)

    with pytest.raises(Refused, match="occurrence_not_found"):
        delete_event(calendar, "invite-1", missing)


def test_a_canceled_date_can_be_deleted() -> None:
    calendar = FakeCalendar(CANCELED_DATE)
    [canceled] = _overrides(calendar.event.stored())
    named = canceled["RECURRENCE-ID"].dt.isoformat()

    delete_event(calendar, "invite-1", named, addresses=ME)

    assert not _overrides(calendar.event.stored())


def test_a_date_deleted_before_can_be_deleted_again() -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)

    for _ in range(2):
        delete_event(calendar, "invite-1", SECOND_OCCURRENCE)

    assert calendar.event.stored().to_ical().count(b"EXDATE") == 1


@pytest.mark.parametrize("until", ["20260621T180000Z", "20260622T180000Z"])
def test_a_whole_day_series_given_a_time_keeps_its_last_date_west_of_utc(
    until: str,
) -> None:
    previous, zone = dt_util.get_default_time_zone(), ZoneInfo("America/New_York")
    dt_util.set_default_time_zone(zone)
    try:
        calendar = _mondays(_JUNE_1, "20260622")
        start = datetime(2026, 6, 1, 14, tzinfo=zone)
        update_event(
            calendar,
            "mondays",
            {
                "dtstart": start,
                "dtend": start + timedelta(hours=1),
                "rrule": f"FREQ=WEEKLY;BYDAY=MO;UNTIL={until}",
            },
            from_editor=True,
        )
        assert _days_of(calendar) == ["06-01", "06-08", "06-15", "06-22"]
    finally:
        dt_util.set_default_time_zone(previous)


def test_a_floating_series_cut_off_at_midnight_gains_no_date(berlin) -> None:
    calendar = _mondays(_NINE.replace(tzinfo=None), "20260628T235959")
    start = _NINE + timedelta(hours=1)

    update_event(
        calendar,
        "mondays",
        {
            "dtstart": start,
            "dtend": start + timedelta(hours=1),
            "rrule": "FREQ=WEEKLY;BYDAY=MO;UNTIL=20260629T080000Z",
        },
        from_editor=True,
    )

    assert _days_of(calendar) == ["06-01", "06-08", "06-15", "06-22"]


def test_the_end_of_a_whole_day_series_is_read_as_the_editor_shows_it() -> None:
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo("America/New_York"))
    try:
        calendar = _mondays(_JUNE_1, "20260622")
        update_event(
            calendar,
            "mondays",
            {
                "dtstart": date(2026, 6, 2),
                "dtend": date(2026, 6, 3),
                "rrule": "FREQ=WEEKLY;BYDAY=TU;UNTIL=20260621",
            },
            from_editor=True,
        )
    finally:
        dt_util.set_default_time_zone(previous)

    assert _days_of(calendar) == ["06-02", "06-09", "06-16", "06-23"]


@pytest.mark.parametrize("first", [None, "2026-06-15T09:00:00+02:00"])
def test_a_series_made_whole_day_gains_no_date_at_its_end(
    berlin, first: str | None
) -> None:
    calendar = _mondays(_NINE, "20260629T065959Z")
    day = date(2026, 6, 15) if first else _JUNE_1

    update_event(
        calendar,
        "mondays",
        {"dtstart": day, "dtend": day + timedelta(days=1)},
        first,
        first is not None,
    )

    assert _days_of(calendar) == ["06-01", "06-08", "06-15", "06-22"]


def test_a_changed_date_at_midnight_utc_keeps_its_time(berlin) -> None:
    calendar = FakeCalendar(
        ORGANIZED_SERIES.replace("T090000Z", "T000000Z").replace("T100000Z", "T010000Z")
    )

    update_event(calendar, "invite-1", {"summary": "Plan"}, addresses=ME)

    [override] = _overrides(calendar.event.stored())
    assert override["RECURRENCE-ID"].dt == datetime(2026, 8, 3, tzinfo=UTC)


def test_an_answer_to_a_date_sogo_would_not_save_is_refused() -> None:
    calendar, answers = _sogo(INVITED_ON_SOGO)
    answer = propfind_answer({SOGO: {CurrentUserPrivilegeSet.tag: None}})
    [rights] = answer.tree.iter(CurrentUserPrivilegeSet.tag)
    ET.SubElement(ET.SubElement(rights, "{DAV:}privilege"), "{DAV:}read")
    calendar.event.get_properties = Mock(return_value=answer)

    with pytest.raises(AuthorizationError):
        respond_to_invitation(calendar, "invite-1", "DECLINED", ME, SECOND_OCCURRENCE)

    assert answers == {}


_AT_NINE = datetime(2026, 11, 26, 9, tzinfo=BERLIN)


@pytest.mark.parametrize(
    ("start", "rule", "sent", "until"),
    [
        (_AT_NINE, "FREQ=YEARLY;BYMONTH=11;BYDAY=4TH", "FREQ=YEARLY", "20301128"),
        (
            _AT_NINE,
            "FREQ=YEARLY;BYMONTH=11;BYDAY=TH;BYSETPOS=4",
            "FREQ=YEARLY",
            "20301128",
        ),
        (
            _AT_NINE.replace(day=30),
            "FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1",
            "FREQ=MONTHLY",
            "20270331",
        ),
        (
            _AT_NINE.replace(month=10, day=13),
            "FREQ=MONTHLY;BYDAY=2TU,4TU",
            "FREQ=MONTHLY",
            "20261208",
        ),
    ],
    ids=["thanksgiving", "thanksgiving_nextcloud", "last_workday", "two_tuesdays"],
)
@pytest.mark.parametrize("later", [False, True], ids=["whole", "later"])
@pytest.mark.parametrize("from_editor", [True, False], ids=["editor", "action"])
def test_a_series_moved_by_an_hour_keeps_its_last_date(
    berlin,
    start: datetime,
    rule: str,
    sent: str,
    until: str,
    later: bool,
    from_editor: bool,
) -> None:
    calendar = _trash(start, f"{rule};UNTIL={until}T225959Z")
    before = _starts_until_2035(calendar)
    at = before[1] if later else start
    data = {"dtstart": at + timedelta(hours=1), "dtend": at + timedelta(hours=2)}
    if from_editor:
        data["rrule"] = f"{sent};UNTIL={until}T100000"

    update_event(
        calendar,
        "mondays",
        data,
        at.isoformat() if later else None,
        later,
        from_editor=from_editor,
    )

    assert [item.date() for item in _starts_until_2035(calendar)] == [
        item.date() for item in before
    ]


def _starts_until_2035(calendar: FakeCalendar) -> list[datetime]:
    documents = [calendar.event.stored(), *(made.stored() for made in calendar.created)]
    return sorted(
        item["DTSTART"].dt
        for document in documents
        for item in recurring_ical_events.of(document).between((2026,), (2035,))
    )


@pytest.mark.parametrize(
    ("day", "rule", "sent"),
    [
        (_AT_NINE.replace(month=10, day=13), "FREQ=MONTHLY;BYDAY=2TU,4TU", "MONTHLY"),
        (
            _AT_NINE.replace(month=2, day=10),
            "FREQ=YEARLY;BYMONTH=2,8;BYMONTHDAY=10",
            "YEARLY",
        ),
        (
            _AT_NINE.replace(month=10, day=13),
            "FREQ=MONTHLY;BYDAY=TU;BYSETPOS=2,4",
            "MONTHLY;BYDAY=TU",
        ),
    ],
)
def test_moving_a_series_in_the_editor_does_not_drop_the_dates_it_cannot_show(
    berlin, day: datetime, rule: str, sent: str
) -> None:
    calendar = _trash(day, rule)
    later = day + timedelta(days=1)

    with pytest.raises(Refused) as caught:
        update_event(
            calendar,
            "mondays",
            {
                "dtstart": later,
                "dtend": later + timedelta(hours=1),
                "rrule": f"FREQ={sent}",
            },
            from_editor=True,
        )

    assert caught.value.key == "rrule_mismatch"
    assert not calendar.event.saved


@pytest.mark.parametrize(
    ("sent", "last"),
    [
        ("FREQ=WEEKLY;BYDAY=MO,WE", date(2026, 11, 2)),
        ("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO", date(2026, 11, 2)),
        ("FREQ=DAILY", date(2026, 11, 2)),
    ],
)
def test_a_new_rule_west_of_utc_keeps_the_last_day_of_a_whole_day_series(
    sent: str, last: date
) -> None:
    dt_util.set_default_time_zone(ZoneInfo("America/New_York"))
    start = date(2026, 10, 5)
    calendar = _trash(start, "FREQ=WEEKLY;BYDAY=MO;UNTIL=20261102")

    update_event(
        calendar,
        "mondays",
        {
            "dtstart": start,
            "dtend": start + timedelta(days=1),
            "rrule": f"{sent};UNTIL=20261101",
        },
        from_editor=True,
    )

    assert _starts_until_2035(calendar)[-1] == last


def test_a_yearly_series_moved_past_february_keeps_its_last_date(berlin) -> None:
    start = datetime(2027, 2, 10, 9, tzinfo=BERLIN)
    calendar = _trash(start, "FREQ=YEARLY;UNTIL=20320210T225959Z")

    update_event(
        calendar,
        "mondays",
        {"dtstart": start.replace(month=3), "dtend": start.replace(month=3, hour=10)},
    )

    assert [item.year for item in _starts_until_2035(calendar)] == [*range(2027, 2033)]


def test_a_later_day_with_a_new_interval_keeps_the_last_month(berlin) -> None:
    start = datetime(2026, 11, 10, 9, tzinfo=BERLIN)
    calendar = _trash(start, "FREQ=MONTHLY;UNTIL=20270310T080000Z")

    update_event(
        calendar,
        "mondays",
        {
            "dtstart": start.replace(day=17),
            "dtend": start.replace(day=17, hour=10),
            "rrule": "FREQ=MONTHLY;INTERVAL=2;UNTIL=20270310T090000",
        },
        from_editor=True,
    )

    assert [f"{item:%m-%d}" for item in _starts_until_2035(calendar)] == [
        "11-17",
        "01-17",
        "03-17",
    ]


def _whole_day_edited(rule: str, start: date, sent: str) -> list[date]:
    """Return the dates of a series from 5 October 2026 on after a dialog edit."""
    calendar = _trash(date(2026, 10, 5), rule)
    update_event(
        calendar,
        "mondays",
        {"dtstart": start, "dtend": start + timedelta(days=1), "rrule": sent},
        from_editor=True,
    )
    return _starts_until_2035(calendar)


@pytest.mark.parametrize("days", [-1, 0, 1, 8, 30])
@pytest.mark.parametrize(
    ("zone", "until"),
    [
        ("Europe/Berlin", "20261101T230000Z"),
        ("Pacific/Auckland", "20261101T110000Z"),
        ("America/New_York", "20261102T050000Z"),
    ],
)
def test_a_whole_day_series_ended_in_nextcloud_calendar_keeps_its_dates_when_moved(
    zone: str, until: str, days: int
) -> None:
    dt_util.set_default_time_zone(ZoneInfo(zone))
    rule = f"FREQ=WEEKLY;BYDAY=MO;UNTIL={until}"
    dates = _starts_until_2035(_trash(date(2026, 10, 5), rule))
    start = date(2026, 10, 5) + timedelta(days=days)
    weekday = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")[start.weekday()]

    moved = _whole_day_edited(
        rule, start, f"FREQ=WEEKLY;BYDAY={weekday};UNTIL=20261102"
    )

    assert moved == [day + timedelta(days=days) for day in dates]


@pytest.mark.parametrize("last", [8, 9, 11])
def test_another_last_day_picked_for_a_series_ended_in_nextcloud_calendar_is_kept(
    last: int,
) -> None:
    dt_util.set_default_time_zone(ZoneInfo("America/New_York"))

    dates = _whole_day_edited(
        "FREQ=DAILY;UNTIL=20261010T040000Z",
        date(2026, 10, 5),
        f"FREQ=DAILY;UNTIL=202610{last:02}",
    )

    assert dates[-1] == date(2026, 10, last)


@pytest.mark.parametrize(
    ("zone", "rule"),
    [
        ("Europe/Berlin", "FREQ=DAILY;UNTIL=20261009T220000Z"),
        ("Europe/Berlin", "FREQ=WEEKLY;BYDAY=MO;UNTIL=20261102T230000Z"),
        ("Pacific/Auckland", "FREQ=DAILY;UNTIL=20261009T110000Z"),
        ("America/New_York", "FREQ=DAILY;UNTIL=20261010T040000Z"),
        ("America/New_York", "FREQ=DAILY;UNTIL=20261010"),
    ],
)
def test_a_whole_day_series_keeps_its_dates_with_its_rule_left_alone(
    zone: str, rule: str
) -> None:
    dt_util.set_default_time_zone(ZoneInfo(zone))
    dates = _starts_until_2035(_trash(date(2026, 10, 5), rule))

    assert _whole_day_edited(rule, date(2026, 10, 5), rule) == dates


def test_a_date_without_one_of_the_attendees_is_named_in_utc() -> None:
    attendees = "".join(f"ATTENDEE:mailto:{name}@example.com\n" for name in "ab")
    organizer = f"ORGANIZER:{ME[0]}\n"
    calendar = FakeCalendar(
        TZID_SERIES.replace("SUMMARY", f"{organizer}{attendees}SUMMARY")
    )

    update_event(
        calendar,
        "tz-1",
        {"attendees": ["a@example.com"]},
        recurrence_id="2026-07-13T07:00:00Z",
        own_address=ME[0],
        addresses=ME,
    )

    assert b"RECURRENCE-ID:20260713T070000Z\r\n" in calendar.event.stored().to_ical()


@pytest.mark.parametrize("field", ["summary", "description"])
def test_sogo_takes_an_answer_to_a_date_after_its_description_changed(
    field: str,
) -> None:
    calendar = FakeCalendar(ORGANIZED_SERIES)
    writes = _written(calendar, SOGO)
    [held] = _overrides(calendar.event.stored())
    before = int(held.get("SEQUENCE", 0))

    update_event(
        calendar,
        "invite-1",
        {field: "New"},
        held["RECURRENCE-ID"].dt.isoformat(),
        addresses=ME,
    )

    [changed] = _overrides(writes[-1])
    assert int(changed.get("SEQUENCE", 0)) == before + (field == "summary")
