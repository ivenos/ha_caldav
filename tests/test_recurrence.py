from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from caldav.elements import dav
from caldav.lib.error import DAVError, NotFoundError
from caldav.lib.url import URL
from conftest import written_through
from homeassistant.util import dt as dt_util
from icalendar import Calendar as ICalendar
import pytest
import recurring_ical_events
import vobject

from custom_components.ha_caldav.coordinator import to_event
from custom_components.ha_caldav.errors import Refused
from custom_components.ha_caldav.recurrence import (
    delete_event,
    parse_recurrence_id,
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
RDATE:20260709T090000Z
RDATE:20260723T090000Z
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
RDATE;VALUE=DATE:20260709,20260723
EXDATE;VALUE=DATE:20260713,20260727
SUMMARY:Bins
END:VEVENT
END:VCALENDAR
"""

# RFC 2445 allowed a repeated UID and old clients still write one.
DOUBLED_UID_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:timed-1
UID:timed-1-copy
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

# Berlin leaves CEST on 2026-10-25.
DST_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:dst-1
DTSTAMP:20260101T000000Z
DTSTART;TZID=Europe/Berlin:20261011T090000
DTEND;TZID=Europe/Berlin:20261011T100000
RRULE:FREQ=WEEKLY
RDATE:20261024T070000Z
SUMMARY:Standup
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


def test_delete_whole_series() -> None:
    calendar = FakeCalendar(TIMED_SERIES)
    delete_event(calendar, "timed-1")
    assert calendar.event.deleted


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


def test_delete_single_occurrence_floating_series_stays_floating() -> None:
    calendar = FakeCalendar(FLOATING_SERIES)
    delete_event(calendar, "float-1", recurrence_id="2026-07-13 09:00:00")

    exdates = _exdates(_master(calendar.event.stored()))
    assert exdates == [datetime(2026, 7, 13, 9, 0)]
    assert exdates[0].tzinfo is None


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


def _rdates(component) -> list:
    rdate = component.get("RDATE")
    if rdate is None:
        return []
    entries = rdate if isinstance(rdate, list) else [rdate]
    return [dt.dt for entry in entries for dt in entry.dts]


def test_split_keeps_each_added_and_excluded_date_on_its_own_side() -> None:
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
    assert _rdates(head) == [datetime(2026, 7, 9, 9, 0, tzinfo=UTC)]
    assert _exdates(head) == [datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]
    assert _rdates(tail) == [datetime(2026, 7, 23, 9, 0, tzinfo=UTC)]
    assert _exdates(tail) == [datetime(2026, 7, 27, 9, 0, tzinfo=UTC)]


def test_delete_this_and_future_drops_the_added_dates_after_the_cut() -> None:
    calendar = FakeCalendar(DATED_SERIES)

    delete_event(
        calendar, "dated-1", recurrence_id=THIRD_OCCURRENCE, this_and_future=True
    )

    head = _master(calendar.event.stored())
    assert _rdates(head) == [datetime(2026, 7, 9, 9, 0, tzinfo=UTC)]
    assert _exdates(head) == [datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]


ADDED_DATE = "2026-07-09 09:00:00+00:00"


def test_a_split_at_an_added_date_leaves_that_date_as_an_event_of_its_own() -> None:
    """A series anchored on a date its rule does not produce would be rescheduled."""
    calendar = FakeCalendar(DATED_SERIES)

    update_event(
        calendar,
        "dated-1",
        {"summary": "Onwards"},
        recurrence_id=ADDED_DATE,
        this_and_future=True,
    )

    single, tail = (_only_vevent(created.data) for created in calendar.created)
    assert single["UID"] == "dated-1-20260709T090000Z"
    assert single["DTSTART"].dt == datetime(2026, 7, 9, 9, 0, tzinfo=UTC)
    assert single["DTEND"].dt == datetime(2026, 7, 9, 10, 0, tzinfo=UTC)
    assert single["SUMMARY"] == "Onwards"
    assert not any(key in single for key in ("RRULE", "RDATE", "RECURRENCE-ID"))
    # The slot of the 13th is excluded, so the rule carries on from the 20th.
    assert tail["UID"] == "dated-1-20260720T090000Z"
    assert tail["DTSTART"].dt == datetime(2026, 7, 20, 9, 0, tzinfo=UTC)
    assert tail["SUMMARY"] == "Onwards"
    assert _rdates(tail) == [datetime(2026, 7, 23, 9, 0, tzinfo=UTC)]
    assert _exdates(tail) == [datetime(2026, 7, 27, 9, 0, tzinfo=UTC)]
    head = _master(calendar.event.stored())
    assert head["SUMMARY"] == "Standup"
    assert head["RRULE"]["UNTIL"] == [datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]
    assert _rdates(head) == []
    assert _exdates(head) == [datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]


def test_an_added_date_split_off_on_its_own_asks_its_attendees_again() -> None:
    calendar = FakeCalendar(
        DATED_SERIES.replace(
            "SUMMARY:Standup",
            "ATTENDEE;PARTSTAT=ACCEPTED:mailto:iven@example.com\nSUMMARY:Standup",
        )
    )

    update_event(
        calendar,
        "dated-1",
        {"summary": "Onwards"},
        recurrence_id=ADDED_DATE,
        this_and_future=True,
    )

    single = _only_vevent(calendar.created[0].data)
    assert str(single["ATTENDEE"].params["PARTSTAT"]) == "NEEDS-ACTION"


def test_a_split_at_an_added_date_moves_the_series_as_far_as_that_date() -> None:
    calendar = FakeCalendar(DATED_SERIES)

    update_event(
        calendar,
        "dated-1",
        {
            "dtstart": datetime(2026, 7, 9, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 9, 12, 30, tzinfo=UTC),
        },
        recurrence_id=ADDED_DATE,
        this_and_future=True,
    )

    single, tail = (_only_vevent(created.data) for created in calendar.created)
    assert single["DTSTART"].dt == datetime(2026, 7, 9, 11, 0, tzinfo=UTC)
    assert single["DTEND"].dt == datetime(2026, 7, 9, 12, 30, tzinfo=UTC)
    assert tail["DTSTART"].dt == datetime(2026, 7, 20, 11, 0, tzinfo=UTC)
    assert tail["DTEND"].dt == datetime(2026, 7, 20, 12, 30, tzinfo=UTC)
    assert _rdates(tail) == [datetime(2026, 7, 23, 11, 0, tzinfo=UTC)]


def test_every_added_date_before_the_next_slot_leaves_with_the_split() -> None:
    calendar = FakeCalendar(
        DATED_SERIES.replace(
            "RDATE:20260709T090000Z", "RDATE:20260709T090000Z,20260710T090000Z"
        ).replace("EXDATE:20260713T090000Z\n", "")
    )

    update_event(
        calendar,
        "dated-1",
        {"summary": "Onwards"},
        recurrence_id=ADDED_DATE,
        this_and_future=True,
    )

    first, second, tail = (_only_vevent(created.data) for created in calendar.created)
    assert first["DTSTART"].dt == datetime(2026, 7, 9, 9, 0, tzinfo=UTC)
    assert second["DTSTART"].dt == datetime(2026, 7, 10, 9, 0, tzinfo=UTC)
    assert second["SUMMARY"] == "Onwards"
    assert tail["DTSTART"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    assert _rdates(_master(calendar.event.stored())) == []


def test_an_exception_on_an_added_date_becomes_the_event_split_off_there() -> None:
    calendar = FakeCalendar(
        DATED_SERIES.replace(
            "END:VCALENDAR",
            "BEGIN:VEVENT\nUID:dated-1\nDTSTAMP:20260101T000000Z\n"
            "RECURRENCE-ID:20260709T090000Z\nDTSTART:20260709T140000Z\n"
            "DTEND:20260709T150000Z\nSUMMARY:Extra\nLOCATION:Room 2\n"
            "END:VEVENT\nEND:VCALENDAR",
        )
    )

    update_event(
        calendar,
        "dated-1",
        {"summary": "Onwards"},
        recurrence_id=ADDED_DATE,
        this_and_future=True,
    )

    single = _only_vevent(calendar.created[0].data)
    assert single["DTSTART"].dt == datetime(2026, 7, 9, 14, 0, tzinfo=UTC)
    assert single["LOCATION"] == "Room 2"
    assert single["SUMMARY"] == "Onwards"
    assert _overrides(calendar.event.stored()) == []


def test_a_split_at_an_added_date_leaves_the_next_exception_where_it_was() -> None:
    calendar = FakeCalendar(
        SERIES_WITH_OVERRIDE.replace(
            "RRULE:FREQ=WEEKLY", "RRULE:FREQ=WEEKLY\nRDATE:20260709T090000Z"
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Onwards",
            "dtstart": datetime(2026, 7, 9, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 9, 10, 0, tzinfo=UTC),
        },
        recurrence_id=ADDED_DATE,
        this_and_future=True,
    )

    tail = ICalendar.from_ical(calendar.created[1].data)
    assert _master(tail)["DTSTART"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    [moved] = _overrides(tail)
    assert moved["RECURRENCE-ID"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    assert moved["DTSTART"].dt == datetime(2026, 7, 13, 11, 0, tzinfo=UTC)


def test_a_split_at_an_added_date_keeps_the_later_times_of_its_ranged_exception() -> (
    None
):
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "RRULE:FREQ=WEEKLY", "RRULE:FREQ=WEEKLY\nRDATE:20260709T090000Z"
        ).replace(
            "END:VCALENDAR",
            "BEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
            "RECURRENCE-ID;RANGE=THISANDFUTURE:20260709T090000Z\n"
            "DTSTART:20260709T110000Z\nDTEND:20260709T120000Z\n"
            "SUMMARY:Standup moved\nEND:VEVENT\nEND:VCALENDAR",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Onwards",
            "dtstart": datetime(2026, 7, 9, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 9, 12, 0, tzinfo=UTC),
        },
        recurrence_id=ADDED_DATE,
        this_and_future=True,
    )

    tail = ICalendar.from_ical(calendar.created[1].data)
    assert _master(tail)["DTSTART"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    [ranged] = _overrides(tail)
    assert ranged["RECURRENCE-ID"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    assert ranged["DTSTART"].dt == datetime(2026, 7, 13, 11, 0, tzinfo=UTC)
    assert _is_ranged(ranged)


def test_a_failed_split_at_an_added_date_takes_back_everything_it_wrote() -> None:
    from caldav.davclient import requests

    calendar = FakeCalendar(
        DATED_SERIES, save_error=requests.Timeout("boom"), refetch_ics=DATED_SERIES
    )

    with pytest.raises(requests.Timeout):
        update_event(
            calendar,
            "dated-1",
            {"summary": "Onwards"},
            recurrence_id=ADDED_DATE,
            this_and_future=True,
        )

    assert [created.deleted for created in calendar.created] == [True, True]


def test_a_moved_split_shifts_the_added_dates_in_wall_clock() -> None:
    calendar = FakeCalendar(DST_SERIES)

    update_event(
        calendar,
        "dst-1",
        {
            "summary": "A day later",
            "dtstart": datetime(2026, 10, 19, 7, 0, tzinfo=UTC),
            "dtend": datetime(2026, 10, 19, 8, 0, tzinfo=UTC),
        },
        recurrence_id="2026-10-18 07:00:00+00:00",
        this_and_future=True,
    )

    tail = _only_vevent(calendar.created[0].data)
    moved = _rdates(tail)[0].astimezone(ZoneInfo("Europe/Berlin"))
    assert moved.date() == date(2026, 10, 25)
    assert moved.hour == 9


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


def test_an_all_day_series_becomes_timed_with_its_added_and_excluded_days() -> None:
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
    assert _rdates(master) == [
        datetime(2026, 7, 9, 9, 0, tzinfo=BERLIN),
        datetime(2026, 7, 23, 9, 0, tzinfo=BERLIN),
    ]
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

RDATE_ONLY_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:dated-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RDATE:20260709T090000Z
RDATE:20260716T090000Z
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""


def _occurrences(component) -> set:
    return {component["DTSTART"].dt} | {
        value.astimezone(UTC) for value in _rdates(component)
    }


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


def test_a_series_made_only_of_rdates_can_be_split() -> None:
    calendar = FakeCalendar(RDATE_ONLY_SERIES)

    update_event(
        calendar,
        "dated-1",
        {
            "summary": "Later half",
            "dtstart": datetime(2026, 7, 16, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 16, 10, 0, tzinfo=UTC),
        },
        recurrence_id="2026-07-16 09:00:00+00:00",
        this_and_future=True,
    )

    head = _master(calendar.event.stored())
    assert _rdates(head) == [datetime(2026, 7, 9, 9, 0, tzinfo=UTC)]
    tail = _only_vevent(calendar.created[0].data)
    assert tail["SUMMARY"] == "Later half"


def test_the_occurrence_a_series_is_cut_at_belongs_to_the_tail() -> None:
    calendar = FakeCalendar(RDATE_ONLY_SERIES)

    update_event(
        calendar,
        "dated-1",
        {
            "summary": "Later half",
            "dtstart": datetime(2026, 7, 9, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 9, 10, 0, tzinfo=UTC),
        },
        recurrence_id="2026-07-09 09:00:00+00:00",
        this_and_future=True,
    )

    # RFC 5545 counts an RDATE repeating DTSTART as one occurrence.
    head = _master(calendar.event.stored())
    tail = _only_vevent(calendar.created[0].data)
    assert _occurrences(head) == {datetime(2026, 7, 6, 9, 0, tzinfo=UTC)}
    assert _occurrences(tail) == {
        datetime(2026, 7, 9, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 16, 9, 0, tzinfo=UTC),
    }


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


GOOGLE_ALL_DAY_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:google-1
DTSTAMP:20260101T000000Z
DTSTART;VALUE=DATE:20260706
DTEND;VALUE=DATE:20260707
RRULE:FREQ=WEEKLY;UNTIL=20260831T215959Z
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""


def test_deleting_from_an_all_day_series_bounded_in_utc() -> None:
    # Google writes a DATE start with a UTC UNTIL, and dateutil refuses the pair.
    calendar = FakeCalendar(GOOGLE_ALL_DAY_SERIES)

    delete_event(calendar, "google-1", "2026-07-13")

    assert _exdates(_master(calendar.event.stored())) == [date(2026, 7, 13)]


def test_updating_one_occurrence_of_a_series_bounded_in_utc() -> None:
    calendar = FakeCalendar(GOOGLE_ALL_DAY_SERIES)

    update_event(calendar, "google-1", {"summary": "Moved"}, recurrence_id="2026-07-13")

    overrides = _overrides(calendar.event.stored())
    assert str(overrides[0]["SUMMARY"]) == "Moved"


def test_splitting_a_series_bounded_in_utc() -> None:
    calendar = FakeCalendar(GOOGLE_ALL_DAY_SERIES)

    update_event(
        calendar,
        "google-1",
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
RDATE:20260709T090000Z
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
    assert "RDATE" not in override
    assert "EXDATE" not in override


def test_a_new_override_goes_on_from_the_sequence_of_its_series() -> None:
    """RFC 5546 2.1.4: an attendee holds the instance at the series' SEQUENCE and
    takes a lower one for stale."""
    calendar = FakeCalendar(DATED_MASTER.replace("RRULE:", "SEQUENCE:5\nRRULE:"))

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


BOUNDED_WITH_LATER_RDATE = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:bounded-2
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY;UNTIL=20260720T090000Z
RDATE:20260810T090000Z
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

MULTI_VALUE_RDATE = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:multi-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY;COUNT=2
RDATE:20260709T090000Z,20260723T090000Z
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

RDATE_HEAD_SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:rdate-only-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RDATE:20260709T090000Z
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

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


def test_a_cut_past_the_rules_own_end_leaves_until_alone() -> None:
    calendar = FakeCalendar(BOUNDED_WITH_LATER_RDATE)

    delete_event(
        calendar,
        "bounded-2",
        recurrence_id="2026-08-10 09:00:00+00:00",
        this_and_future=True,
    )

    rrule = _master(calendar.event.stored())["RRULE"]
    assert rrule["UNTIL"][0] == datetime(2026, 7, 20, 9, 0, tzinfo=UTC)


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


def test_a_split_divides_a_multi_value_date_line() -> None:
    calendar = FakeCalendar(MULTI_VALUE_RDATE)

    update_event(
        calendar,
        "multi-1",
        {"summary": "Later"},
        recurrence_id="2026-07-23 09:00:00+00:00",
        this_and_future=True,
    )

    head = {v.astimezone(UTC) for v in _rdates(_master(calendar.event.stored()))}
    tail = {v.astimezone(UTC) for v in _rdates(_master(calendar.created[0].stored()))}
    assert head == {datetime(2026, 7, 9, 9, 0, tzinfo=UTC)}
    assert datetime(2026, 7, 9, 9, 0, tzinfo=UTC) not in tail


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


def test_an_rdate_only_series_becomes_all_day_with_its_dates() -> None:
    calendar = FakeCalendar(RDATE_HEAD_SERIES)

    update_event(
        calendar,
        "rdate-only-1",
        {"summary": "Standup", "dtstart": date(2026, 7, 6), "dtend": date(2026, 7, 7)},
    )

    master = _master(calendar.event.stored())
    assert master["DTSTART"].dt == date(2026, 7, 6)
    assert _rdates(master) == [date(2026, 7, 9)]


def test_the_head_of_an_rdate_only_series_can_be_edited() -> None:
    # RFC 5545 counts DTSTART itself as the first occurrence.
    calendar = FakeCalendar(RDATE_HEAD_SERIES)

    update_event(
        calendar, "rdate-only-1", {"summary": "Moved"}, recurrence_id=FIRST_OCCURRENCE
    )

    assert str(_overrides(calendar.event.stored())[0]["SUMMARY"]) == "Moved"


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


def test_a_dst_boundary_occurrence_can_start_a_this_and_future_split() -> None:
    calendar = FakeCalendar(NIGHT_JOB_SERIES)

    update_event(
        calendar,
        "dst-1",
        {"summary": "Renamed"},
        recurrence_id="2026-03-29T03:30:00+02:00",
        this_and_future=True,
    )

    assert len(calendar.created) == 1
    tail = _master(calendar.created[0].stored())
    assert str(tail["SUMMARY"]) == "Renamed"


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


def test_a_series_edit_moves_its_version_on_by_one() -> None:
    calendar = FakeCalendar(TIMED_SERIES)

    update_event(calendar, "timed-1", {"summary": "Renamed"})

    assert int(_master(calendar.event.stored())["SEQUENCE"]) == 1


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


def _by_slot(ical: ICalendar) -> dict:
    return {item["RECURRENCE-ID"].dt: item for item in _overrides(ical)}


def _is_ranged(component) -> bool:
    return component["RECURRENCE-ID"].params.get("RANGE") == "THISANDFUTURE"


def test_one_occurrence_under_a_ranged_exception_is_edited_as_it_shows() -> None:
    calendar = FakeCalendar(RANGED_SERIES)

    update_event(
        calendar, "timed-1", {"summary": "Renamed"}, recurrence_id=THIRD_OCCURRENCE
    )

    found = _by_slot(calendar.event.stored())
    single = found[datetime(2026, 7, 20, 9, 0, tzinfo=UTC)]
    assert single["SUMMARY"] == "Renamed"
    assert single["DTSTART"].dt == datetime(2026, 7, 20, 11, 0, tzinfo=UTC)
    assert single["DTEND"].dt == datetime(2026, 7, 20, 12, 0, tzinfo=UTC)
    assert not _is_ranged(single)
    ranged = found[datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]
    assert ranged["SUMMARY"] == "Standup moved"
    assert _is_ranged(ranged)


def test_an_occurrence_under_a_ranged_exception_takes_its_fields_from_it() -> None:
    calendar = FakeCalendar(RANGED_SERIES)

    update_event(
        calendar, "timed-1", {"description": "Notes"}, recurrence_id=THIRD_OCCURRENCE
    )

    single = _by_slot(calendar.event.stored())[datetime(2026, 7, 20, 9, 0, tzinfo=UTC)]
    assert single["SUMMARY"] == "Standup moved"
    assert single["DESCRIPTION"] == "Notes"


def test_editing_the_occurrence_a_ranged_exception_sits_on_hands_its_range_on() -> None:
    calendar = FakeCalendar(RANGED_SERIES)

    update_event(
        calendar, "timed-1", {"summary": "This one"}, recurrence_id=SECOND_OCCURRENCE
    )

    found = _by_slot(calendar.event.stored())
    own = found[datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]
    assert own["SUMMARY"] == "This one"
    assert not _is_ranged(own)
    successor = found[datetime(2026, 7, 20, 9, 0, tzinfo=UTC)]
    assert successor["SUMMARY"] == "Standup moved"
    assert successor["DTSTART"].dt == datetime(2026, 7, 20, 11, 0, tzinfo=UTC)
    assert successor["DTEND"].dt == datetime(2026, 7, 20, 12, 0, tzinfo=UTC)
    assert _is_ranged(successor)


def test_a_range_is_not_handed_on_past_an_exception_of_the_next_occurrence() -> None:
    calendar = FakeCalendar(
        RANGED_SERIES.replace(
            "END:VCALENDAR",
            "BEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
            "RECURRENCE-ID:20260720T090000Z\nDTSTART:20260720T150000Z\n"
            "DTEND:20260720T160000Z\nSUMMARY:Once\nEND:VEVENT\nEND:VCALENDAR",
        )
    )

    update_event(
        calendar, "timed-1", {"summary": "This one"}, recurrence_id=SECOND_OCCURRENCE
    )

    found = _by_slot(calendar.event.stored())
    assert found[datetime(2026, 7, 20, 9, 0, tzinfo=UTC)]["SUMMARY"] == "Once"
    successor = found[datetime(2026, 7, 27, 9, 0, tzinfo=UTC)]
    assert successor["SUMMARY"] == "Standup moved"
    assert _is_ranged(successor)


def test_deleting_one_occurrence_under_a_ranged_exception_excludes_its_slot() -> None:
    calendar = FakeCalendar(RANGED_SERIES)

    delete_event(calendar, "timed-1", THIRD_OCCURRENCE)

    stored = calendar.event.stored()
    assert _exdates(_master(stored)) == [datetime(2026, 7, 20, 9, 0, tzinfo=UTC)]
    [ranged] = _overrides(stored)
    assert _is_ranged(ranged)


def test_deleting_the_occurrence_a_ranged_exception_sits_on_keeps_the_later_ones() -> (
    None
):
    calendar = FakeCalendar(RANGED_SERIES)

    delete_event(calendar, "timed-1", SECOND_OCCURRENCE)

    stored = calendar.event.stored()
    assert _exdates(_master(stored)) == [datetime(2026, 7, 13, 9, 0, tzinfo=UTC)]
    [successor] = _overrides(stored)
    assert successor["RECURRENCE-ID"].dt == datetime(2026, 7, 20, 9, 0, tzinfo=UTC)
    assert successor["DTSTART"].dt == datetime(2026, 7, 20, 11, 0, tzinfo=UTC)
    assert _is_ranged(successor)


def test_a_split_under_a_ranged_exception_takes_its_values_along() -> None:
    calendar = FakeCalendar(RANGED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {"location": "Room 2"},
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
    )

    [kept] = _overrides(calendar.event.stored())
    assert kept["RECURRENCE-ID"].dt == datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    assert _is_ranged(kept)
    assert "LOCATION" not in kept
    tail = ICalendar.from_ical(calendar.created[0].data)
    assert _master(tail)["DTSTART"].dt == datetime(2026, 7, 20, 9, 0, tzinfo=UTC)
    [carried] = _overrides(tail)
    assert carried["RECURRENCE-ID"].dt == datetime(2026, 7, 20, 9, 0, tzinfo=UTC)
    assert carried["DTSTART"].dt == datetime(2026, 7, 20, 11, 0, tzinfo=UTC)
    assert carried["SUMMARY"] == "Standup moved"
    assert carried["LOCATION"] == "Room 2"
    assert _is_ranged(carried)


def test_a_split_moved_under_a_ranged_exception_moves_what_it_shows() -> None:
    calendar = FakeCalendar(RANGED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {
            "dtstart": datetime(2026, 7, 20, 12, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 20, 13, 0, tzinfo=UTC),
        },
        recurrence_id=THIRD_OCCURRENCE,
        this_and_future=True,
    )

    tail = ICalendar.from_ical(calendar.created[0].data)
    assert _master(tail)["DTSTART"].dt == datetime(2026, 7, 20, 10, 0, tzinfo=UTC)
    [carried] = _overrides(tail)
    assert carried["RECURRENCE-ID"].dt == datetime(2026, 7, 20, 10, 0, tzinfo=UTC)
    assert carried["DTSTART"].dt == datetime(2026, 7, 20, 12, 0, tzinfo=UTC)
    assert carried["DTEND"].dt == datetime(2026, 7, 20, 13, 0, tzinfo=UTC)


def test_moving_a_whole_series_carries_its_extra_and_canceled_dates() -> None:
    series = TIMED_SERIES.replace(
        "RRULE:FREQ=WEEKLY",
        "RRULE:FREQ=WEEKLY\nRDATE:20260709T090000Z\nEXDATE:20260720T090000Z",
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
    assert master["RDATE"].dts[0].dt == datetime(2026, 7, 9, 9, 30, tzinfo=UTC)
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


GOOGLE_MIDNIGHT_SERIES = """BEGIN:VCALENDAR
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
    """Google writes an aware UNTIL against a DATE start."""
    calendar = FakeCalendar(GOOGLE_MIDNIGHT_SERIES)

    update_event(
        calendar,
        "midnight-1",
        {"summary": "Renamed"},
        recurrence_id="2026-07-10",
        this_and_future=True,
    )

    assert calendar.created


def test_the_last_day_of_an_all_day_series_can_be_deleted(new_york) -> None:
    calendar = FakeCalendar(GOOGLE_MIDNIGHT_SERIES)

    delete_event(calendar, "midnight-1", "2026-07-10", this_and_future=True)

    master = _master(calendar.event.stored())
    assert str(master["RRULE"].to_ical().decode()) == "FREQ=DAILY;UNTIL=20260709"


def test_a_ranged_exception_moves_to_the_next_occurrence_of_a_new_rule() -> None:
    calendar = FakeCalendar(RANGED_SERIES)

    update_event(calendar, "timed-1", {"rrule": "FREQ=WEEKLY;INTERVAL=2"})

    [ranged] = _overrides(calendar.event.stored())
    assert ranged["RECURRENCE-ID"].dt == datetime(2026, 7, 20, 9, 0, tzinfo=UTC)
    assert ranged["DTSTART"].dt == datetime(2026, 7, 20, 11, 0, tzinfo=UTC)
    assert ranged["SUMMARY"] == "Standup moved"
    assert _is_ranged(ranged)


def test_a_ranged_exception_moves_with_its_series() -> None:
    calendar = FakeCalendar(RANGED_SERIES)

    update_event(
        calendar,
        "timed-1",
        {
            "dtstart": datetime(2026, 7, 7, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 7, 10, 0, tzinfo=UTC),
        },
    )

    [ranged] = _overrides(calendar.event.stored())
    assert ranged["RECURRENCE-ID"].dt == datetime(2026, 7, 14, 9, 0, tzinfo=UTC)
    assert ranged["DTSTART"].dt == datetime(2026, 7, 14, 11, 0, tzinfo=UTC)
    assert _is_ranged(ranged)


def test_a_ranged_exception_stays_ranged_when_its_series_becomes_all_day() -> None:
    calendar = FakeCalendar(RANGED_SERIES)

    update_event(
        calendar, "timed-1", {"dtstart": date(2026, 7, 6), "dtend": date(2026, 7, 7)}
    )

    [override] = _overrides(calendar.event.stored())
    assert override["RECURRENCE-ID"].dt == date(2026, 7, 13)
    assert _is_ranged(override)


def test_renaming_a_series_with_a_ranged_exception_is_still_allowed() -> None:
    ranged = SERIES_WITH_OVERRIDE_FIRST.replace(
        "RECURRENCE-ID:20260713T090000Z",
        "RECURRENCE-ID;RANGE=THISANDFUTURE:20260713T090000Z",
    )
    calendar = FakeCalendar(ranged)

    update_event(calendar, "timed-1", {"summary": "Renamed"})

    assert calendar.event.saved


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
    from custom_components.ha_caldav.recurrence import _on_rule

    assert _on_rule(master, override["RECURRENCE-ID"].dt)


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
    assert excluded.astimezone(ny).strftime("%Y-%m-%d %H:%M") == "2026-03-15 02:30"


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
def test_deleting_from_a_dense_series_does_not_walk_it(this_and_future: bool) -> None:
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
    assert str(tail["UID"]) == "allday-1-20260709T000000"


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
    assert str(tail["UID"]) == "timed-1-20260713T090000Z"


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
RDATE:20260709T090000Z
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


def test_moving_an_all_day_series_shifts_its_dates_by_the_days_asked_for(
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
    assert master["EXDATE"].dts[0].dt == date(2026, 7, 27)
    assert override["RECURRENCE-ID"].dt == date(2026, 7, 20)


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
    assert master["RDATE"].dts[0].dt == datetime(2026, 7, 9, 9, 0, tzinfo=UTC)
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
    assert master["RDATE"].dts[0].dt == datetime(2026, 7, 9, 10, 0, tzinfo=UTC)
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
    [("head", "20260709"), ("tail", "20260723")],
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
    assert f"RDATE;VALUE=DATE:{kept}" in body
    assert "\r\nRDATE:" not in body


def test_moving_a_dated_series_keeps_the_parameters_of_the_shifted_dates() -> None:
    calendar = FakeCalendar(ALL_DAY_DATED_SERIES)

    update_event(
        calendar,
        "allday-dated-1",
        {"dtstart": date(2026, 7, 7), "dtend": date(2026, 7, 8)},
    )

    body = calendar.event.data
    assert "RDATE;VALUE=DATE:20260710,20260724" in body
    assert "EXDATE;VALUE=DATE:20260714,20260728" in body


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


def test_a_split_of_an_object_with_a_repeated_uid_names_the_tail_once() -> None:
    """icalendar hands a repeated property back as a list."""
    calendar = FakeCalendar(DOUBLED_UID_SERIES)

    update_event(
        calendar,
        "timed-1",
        {"summary": "Standup moved"},
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    tail = _only_vevent(calendar.created[0].data)
    assert str(tail["UID"]) == "timed-1-20260713T090000Z"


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


EXCLUDED_START_SERIES = TIMED_SERIES.replace(
    "RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY\nEXDATE:20260706T090000Z\n"
)


def test_a_split_leaving_no_occurrence_before_it_removes_the_head() -> None:
    # Nextcloud refuses to store an object without a single instance.
    calendar = FakeCalendar(
        EXCLUDED_START_SERIES.replace(
            "EXDATE:20260706T090000Z", "EXDATE:20260706T090000Z,20260713T090000Z"
        )
    )

    update_event(
        calendar,
        "timed-1",
        {"summary": "Renamed"},
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
    )

    assert calendar.event.deleted
    assert not calendar.event.saved
    assert len(calendar.created) == 1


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


@pytest.mark.parametrize(
    ("rule", "shown"),
    [("FREQ=DAILY;COUNT=3", [9, 10, 11]), ("", [9])],
    ids=["new_rule", "no_rule"],
)
@pytest.mark.parametrize("organizer", ["boss", "me"])
def test_a_new_rule_from_an_added_first_date_left_keeps_the_series_whole(
    organizer: str, rule: str, shown: list[int]
) -> None:
    calendar = FakeCalendar(
        EXCLUDED_START_INVITATION.replace(
            "ORGANIZER:mailto:boss@", f"ORGANIZER:mailto:{organizer}@"
        )
        .replace("FREQ=WEEKLY", "FREQ=WEEKLY;COUNT=4")
        .replace("EXDATE:", "RDATE:20260709T090000Z\nEXDATE:")
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 9, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 9, 10, 0, tzinfo=UTC),
            "rrule": rule,
        },
        recurrence_id=ADDED_DATE,
        this_and_future=True,
        addresses=ME,
        from_editor=True,
    )

    assert calendar.created == []
    assert not calendar.event.deleted
    master = _master(calendar.event.stored())
    assert master["UID"] == "timed-1"
    assert "RDATE" not in master
    assert _shown_from(calendar) == [
        datetime(2026, 7, day, 9, 0, tzinfo=UTC) for day in shown
    ]


@pytest.mark.parametrize(
    ("data", "shown"),
    [
        ({"summary": "Renamed"}, [9, 16]),
        ({"summary": "Renamed", "rrule": "FREQ=DAILY;COUNT=3"}, [9, 10, 11, 16]),
    ],
    ids=["renamed", "new_rule"],
)
def test_an_edit_of_added_dates_from_the_first_one_left_keeps_the_series_whole(
    data: dict, shown: list[int]
) -> None:
    calendar = FakeCalendar(
        RDATE_ONLY_SERIES.replace(
            "RDATE:20260709T090000Z\n",
            "EXDATE:20260706T090000Z\nRDATE:20260709T090000Z\n",
        )
    )

    update_event(
        calendar, "dated-1", data, recurrence_id=ADDED_DATE, this_and_future=True
    )

    assert calendar.created == []
    assert _master(calendar.event.stored())["SUMMARY"] == "Renamed"
    assert _shown_from(calendar) == [
        datetime(2026, 7, day, 9, 0, tzinfo=UTC) for day in shown
    ]


def test_a_new_rule_from_the_first_left_leaves_a_cancelled_added_date_out() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "RRULE:FREQ=WEEKLY\n",
            "RRULE:FREQ=WEEKLY;COUNT=4\nRDATE:20260709T090000Z\n"
            "EXDATE:20260706T090000Z,20260709T090000Z\n",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 13, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
            "rrule": "FREQ=DAILY;COUNT=3",
        },
        recurrence_id=SECOND_OCCURRENCE,
        this_and_future=True,
        from_editor=True,
    )

    assert calendar.created == []
    assert _shown_from(calendar) == [
        datetime(2026, 7, day, 9, 0, tzinfo=UTC) for day in (13, 14, 15)
    ]


EARLY_ADDED_DATE_SERIES = EXCLUDED_START_SERIES.replace(
    "EXDATE:", "RDATE:20260701T090000Z\nEXDATE:"
)


@pytest.mark.parametrize(
    ("ics", "uid", "occurrence", "rule"),
    [
        (EARLY_ADDED_DATE_SERIES, "timed-1", SECOND_OCCURRENCE, "FREQ=DAILY;COUNT=2"),
        (EARLY_ADDED_DATE_SERIES, "timed-1", SECOND_OCCURRENCE, ""),
        (
            RDATE_ONLY_SERIES.replace(
                "RDATE:20260709T090000Z\n",
                "EXDATE:20260706T090000Z\nRDATE:20260701T090000Z,20260709T090000Z\n",
            ),
            "dated-1",
            ADDED_DATE,
            "FREQ=DAILY;COUNT=2",
        ),
    ],
    ids=["new_rule", "no_rule", "added_dates"],
)
def test_an_edit_after_the_cancelled_start_keeps_an_added_date_before_it(
    ics: str, uid: str, occurrence: str, rule: str
) -> None:
    calendar = FakeCalendar(ics)

    update_event(
        calendar,
        uid,
        {"summary": "Standup", "rrule": rule},
        recurrence_id=occurrence,
        this_and_future=True,
    )

    assert datetime(2026, 7, 1, 9, 0, tzinfo=UTC) in _shown_from(calendar)


def test_deleting_after_the_cancelled_start_keeps_an_added_date_before_it() -> None:
    calendar = FakeCalendar(EARLY_ADDED_DATE_SERIES)

    delete_event(calendar, "timed-1", SECOND_OCCURRENCE, this_and_future=True)

    assert not calendar.event.deleted
    assert _shown_from(calendar) == [datetime(2026, 7, 1, 9, 0, tzinfo=UTC)]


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
    # The frontend writes UTC digits without the Z.
    calendar = FakeCalendar(TZID_SERIES)
    master = _master(calendar.event.stored())

    update_event(
        calendar,
        master["UID"],
        {"rrule": "FREQ=WEEKLY;UNTIL=20261229T090000"},
    )

    rule = _master(calendar.event.stored())["RRULE"]
    assert rule["UNTIL"] == [datetime(2026, 12, 29, 9, 0, tzinfo=UTC)]


def test_deleting_from_an_occurrence_onwards_keeps_an_earlier_ranged_exception() -> (
    None
):
    calendar = FakeCalendar(RANGED_SERIES)

    delete_event(calendar, "timed-1", THIRD_OCCURRENCE, this_and_future=True)

    stored = calendar.event.stored()
    assert _master(stored)["RRULE"]["UNTIL"] == [
        datetime(2026, 7, 13, 9, 0, tzinfo=UTC)
    ]
    [ranged] = _overrides(stored)
    assert _is_ranged(ranged)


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
    calendar = FakeCalendar(ORGANIZED_SERIES.replace("20260803", "20260720"))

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


def _expanded(ics: str, start: datetime, end: datetime) -> list:
    found = recurring_ical_events.of(ICalendar.from_ical(ics)).between(start, end)
    return sorted(
        (item["DTSTART"].dt.astimezone(UTC), str(item["SUMMARY"])) for item in found
    )


TWO_RANGED = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:r2
DTSTAMP:20260101T000000Z
DTSTART:20260105T090000Z
DTEND:20260105T100000Z
RRULE:FREQ=DAILY;COUNT=21
SUMMARY:Series
END:VEVENT
BEGIN:VEVENT
UID:r2
DTSTAMP:20260101T000000Z
RECURRENCE-ID;RANGE=THISANDFUTURE:20260106T090000Z
DTSTART:20260106T120000Z
DTEND:20260106T130000Z
SUMMARY:First
END:VEVENT
BEGIN:VEVENT
UID:r2
DTSTAMP:20260101T000000Z
RECURRENCE-ID;RANGE=THISANDFUTURE:20260108T090000Z
DTSTART:20260108T070000Z
DTEND:20260108T080000Z
SUMMARY:Second
END:VEVENT
END:VCALENDAR
"""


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


ADDED_THEN_CHANGED = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:ad
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY;COUNT=4
RDATE:20260709T090000Z
SUMMARY:Standup
LOCATION:Room 1
END:VEVENT
BEGIN:VEVENT
UID:ad
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260713T090000Z
DTSTART:20260713T110000Z
DTEND:20260713T120000Z
SUMMARY:Demo day
DESCRIPTION:Bring the laptop
LOCATION:Hall B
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


RANGED_BEFORE_DST = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:dst
DTSTAMP:20260101T000000Z
DTSTART;TZID=America/New_York:20260305T003000
DTEND;TZID=America/New_York:20260305T010000
RRULE:FREQ=DAILY;COUNT=8
SUMMARY:Series
END:VEVENT
BEGIN:VEVENT
UID:dst
DTSTAMP:20260101T000000Z
RECURRENCE-ID;TZID=America/New_York;RANGE=THISANDFUTURE:20260307T003000
DTSTART;TZID=America/New_York:20260307T033000
DTEND;TZID=America/New_York:20260307T040000
SUMMARY:Later
END:VEVENT
END:VCALENDAR
"""


def test_a_new_rule_keeps_the_later_of_two_ranged_exceptions_in_charge() -> None:
    calendar = FakeCalendar(TWO_RANGED)

    update_event(
        calendar,
        "r2",
        {
            "summary": "Series",
            "dtstart": datetime(2026, 1, 5, 9, tzinfo=UTC),
            "dtend": datetime(2026, 1, 5, 10, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;BYDAY=MO;COUNT=3",
        },
    )

    shown = _expanded(
        calendar.event.data,
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 2, 1, tzinfo=UTC),
    )
    assert shown == [
        (datetime(2026, 1, 5, 9, tzinfo=UTC), "Series"),
        (datetime(2026, 1, 12, 7, tzinfo=UTC), "Second"),
        (datetime(2026, 1, 19, 7, tzinfo=UTC), "Second"),
    ]


@pytest.mark.parametrize(
    "recurrence_id",
    [THIRD_OCCURRENCE, "2026-07-15T09:00:00+00:00"],
    ids=["rule_slot", "added_date"],
)
def test_a_quiet_reminder_split_the_attendees_would_never_follow_is_refused(
    recurrence_id: str,
) -> None:
    series = ORGANIZED_SERIES.replace(
        "RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY\nRDATE:20260715T090000Z\n"
    )
    alone = FakeCalendar(
        "".join(
            line
            for line in series.splitlines(keepends=True)
            if not line.startswith("ATTENDEE")
        )
    )
    calendar = FakeCalendar(series)

    def split(target: FakeCalendar) -> None:
        update_event(
            target,
            "invite-1",
            {"alarms": [15]},
            recurrence_id=recurrence_id,
            this_and_future=True,
            addresses=ME,
        )

    split(alone)
    with pytest.raises(Refused, match="alarm_split"):
        split(calendar)

    assert alone.created
    assert not calendar.event.saved
    assert calendar.created == []


def test_a_split_at_an_added_date_leaves_the_next_changed_occurrence_its_own() -> None:
    calendar = FakeCalendar(ADDED_THEN_CHANGED)

    update_event(
        calendar,
        "ad",
        {
            "summary": "Sync",
            "dtstart": datetime(2026, 7, 9, 9, tzinfo=UTC),
            "dtend": datetime(2026, 7, 9, 10, tzinfo=UTC),
            "description": None,
            "location": "Room 1",
            "rrule": "FREQ=WEEKLY;COUNT=4",
        },
        recurrence_id="2026-07-09T09:00:00+00:00",
        this_and_future=True,
    )

    shown = {}
    for data in [calendar.event.data, *(created.data for created in calendar.created)]:
        for item in recurring_ical_events.of(ICalendar.from_ical(data)).between(
            datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 8, 1, tzinfo=UTC)
        ):
            shown[item["DTSTART"].dt] = tuple(
                str(item.get(key)) for key in ("SUMMARY", "DESCRIPTION", "LOCATION")
            )
    assert shown[datetime(2026, 7, 9, 9, tzinfo=UTC)][0] == "Sync"
    assert shown[datetime(2026, 7, 20, 9, tzinfo=UTC)][0] == "Sync"
    assert shown[datetime(2026, 7, 13, 11, tzinfo=UTC)] == (
        "Demo day",
        "Bring the laptop",
        "Hall B",
    )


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


def test_an_edit_inside_a_ranged_exception_keeps_the_later_ones_over_dst() -> None:
    calendar = FakeCalendar(RANGED_BEFORE_DST)
    window = datetime(2026, 3, 1, tzinfo=UTC), datetime(2026, 4, 1, tzinfo=UTC)
    edited = datetime(2026, 3, 7, 8, 30, tzinfo=UTC)
    before = _expanded(RANGED_BEFORE_DST, *window)

    update_event(
        calendar,
        "dst",
        {
            "summary": "Once",
            "dtstart": edited,
            "dtend": edited + timedelta(minutes=30),
            "description": None,
            "location": None,
        },
        recurrence_id="2026-03-07T05:30:00+00:00",
    )

    after = _expanded(calendar.event.data, *window)
    assert [item for item in after if item[1] != "Once"] == [
        item for item in before if item[0] != edited
    ]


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


def test_a_new_time_under_a_ranged_exception_moved_a_day_keeps_its_weekday(
    berlin,
) -> None:
    calendar = FakeCalendar(
        _thunderbird_series("FREQ=WEEKLY;BYDAY=MO;COUNT=6").replace(
            "END:VCALENDAR",
            "BEGIN:VEVENT\nUID:tb-1\nDTSTAMP:20260101T000000Z\n"
            "RECURRENCE-ID;RANGE=THISANDFUTURE;TZID=Europe/Berlin:20261109T090000\n"
            "DTSTART;TZID=Europe/Berlin:20261110T090000\n"
            "DTEND;TZID=Europe/Berlin:20261110T100000\n"
            "SUMMARY:Work\nEND:VEVENT\nEND:VCALENDAR",
        )
    )

    _moved_in_the_editor(
        calendar,
        "FREQ=WEEKLY;COUNT=6;BYDAY=TU",
        datetime(2026, 11, 24, 10, tzinfo=BERLIN),
        recurrence_id="2026-11-23 09:00:00+01:00",
        this_and_future=True,
    )

    starts = [m.strftime("%a %m-%d %H:%M") for m in _starts_in(calendar, BERLIN)]
    assert starts == ["Mon 11-02 09:00", "Tue 11-10 09:00", "Tue 11-17 09:00"] + [
        "Tue 11-24 10:00",
        "Tue 12-01 10:00",
        "Tue 12-08 10:00",
    ]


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
    "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/html:<p>Agenda</p>\n"
    'LOCATION;ALTREP="https://example.com/room":Main St 1\n'
    "GEO:52.520008;13.404954\n"
    "X-APPLE-STRUCTURED-LOCATION;VALUE=URI;X-APPLE-RADIUS=70;X-TITLE=Main St 1:"
    "geo:52.520008,13.404954\nEND:VEVENT\nEND:VCALENDAR\n"
)


@pytest.mark.parametrize(
    ("field", "copy"),
    [
        ("description", "X-ALT-DESC"),
        ("description", "STYLED-DESCRIPTION"),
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
    for copy in ("X-ALT-DESC", "STYLED-DESCRIPTION", "X-APPLE-STRUCTURED-LOCATION"):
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


RANGED_ADDED_OWN = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:rao-1
DTSTAMP:20260101T000000Z
DTSTART:20260706T090000Z
DTEND:20260706T100000Z
RRULE:FREQ=WEEKLY;COUNT=6
RDATE:20260722T090000Z
SUMMARY:Series
END:VEVENT
BEGIN:VEVENT
UID:rao-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID;RANGE=THISANDFUTURE:20260713T090000Z
DTSTART:20260713T110000Z
DTEND:20260713T120000Z
SUMMARY:Ranged
END:VEVENT
BEGIN:VEVENT
UID:rao-1
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260727T090000Z
DTSTART:20260727T110000Z
DTEND:20260727T120000Z
SUMMARY:Own
END:VEVENT
END:VCALENDAR
"""


def test_an_edit_from_an_added_date_reaches_past_the_next_changed_occurrence() -> None:
    calendar = FakeCalendar(RANGED_ADDED_OWN)

    update_event(
        calendar,
        "rao-1",
        {"summary": "New"},
        recurrence_id="2026-07-22T09:00:00+00:00",
        this_and_future=True,
    )

    shown = {
        item["DTSTART"].dt.strftime("%m-%d %H"): str(item["SUMMARY"])
        for document in (
            calendar.event.stored(),
            *(c.stored() for c in calendar.created),
        )
        for item in recurring_ical_events.of(document).between(
            datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 9, 1, tzinfo=UTC)
        )
    }
    assert shown == {
        "07-06 09": "Series",
        "07-13 11": "Ranged",
        "07-20 11": "Ranged",
        "07-22 09": "New",
        "07-27 11": "Own",
        "08-03 11": "New",
        "08-10 11": "New",
    }


ADDED_FIRST_DATE_LEFT = EXCLUDED_START_SERIES.replace(
    "RRULE:FREQ=WEEKLY\n", "RRULE:FREQ=WEEKLY;COUNT=4\nRDATE:20260708T090000Z\n"
)


def test_a_new_time_from_an_added_first_date_left_keeps_the_day_of_the_series() -> None:
    calendar = FakeCalendar(ADDED_FIRST_DATE_LEFT)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 8, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 8, 11, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=4;BYDAY=WE",
        },
        recurrence_id="2026-07-08 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _shown_from(calendar) == [
        datetime(2026, 7, day, 10, 0, tzinfo=UTC) for day in (8, 13, 20, 27)
    ]


def test_a_new_time_from_an_added_date_keeps_the_day_of_the_series() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "RRULE:FREQ=WEEKLY\n",
            "RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=4\nRDATE:20260715T090000Z\n",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 15, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 15, 11, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=4;BYDAY=WE",
        },
        recurrence_id="2026-07-15 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _shown_from(calendar) == [
        datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 13, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 15, 10, 0, tzinfo=UTC),
        datetime(2026, 7, 20, 10, 0, tzinfo=UTC),
        datetime(2026, 7, 27, 10, 0, tzinfo=UTC),
    ]


def test_a_new_time_from_an_added_date_another_app_renamed_keeps_the_day() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "RRULE:FREQ=WEEKLY\n",
            "RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=4\nRDATE:20260715T090000Z\n",
        ).replace(
            "END:VCALENDAR",
            "BEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
            "RECURRENCE-ID:20260715T090000Z\nDTSTART:20260715T090000Z\n"
            "DTEND:20260715T100000Z\nSUMMARY:Standup extra\nEND:VEVENT\n"
            "END:VCALENDAR",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup extra",
            "dtstart": datetime(2026, 7, 15, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 15, 11, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=4;BYDAY=WE",
        },
        recurrence_id="2026-07-15 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _shown_from(calendar) == [
        datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 13, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 15, 10, 0, tzinfo=UTC),
        datetime(2026, 7, 20, 10, 0, tzinfo=UTC),
        datetime(2026, 7, 27, 10, 0, tzinfo=UTC),
    ]


ADDED_BEFORE_START = TIMED_SERIES.replace(
    "DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\nRRULE:FREQ=WEEKLY\n",
    "DTSTART:20260713T090000Z\nDTEND:20260713T100000Z\n"
    "RRULE:FREQ=WEEKLY;COUNT=3\nRDATE:20260708T090000Z\n",
)


def test_a_rename_from_an_added_date_before_the_start_keeps_every_date() -> None:
    calendar = FakeCalendar(ADDED_BEFORE_START)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "dtstart": datetime(2026, 7, 8, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 8, 10, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=3",
        },
        recurrence_id="2026-07-08 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _shown_from(calendar) == [
        datetime(2026, 7, 8, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 13, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 20, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 27, 9, 0, tzinfo=UTC),
    ]
    assert str(_master(calendar.event.stored())["SUMMARY"]) == "Renamed"


def test_a_new_time_from_an_added_date_before_a_zoned_start_keeps_the_day() -> None:
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeCalendar(
        ADDED_BEFORE_START.replace(
            "DTSTART:20260713T090000Z", "DTSTART;TZID=Europe/Berlin:20260713T090000"
        )
        .replace("DTEND:20260713T100000Z", "DTEND;TZID=Europe/Berlin:20260713T100000")
        .replace("RDATE:20260708T090000Z", "RDATE;TZID=Europe/Berlin:20260708T090000")
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 8, 10, 0, tzinfo=berlin),
            "dtend": datetime(2026, 7, 8, 11, 0, tzinfo=berlin),
            "rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=WE",
        },
        recurrence_id="2026-07-08 09:00:00+02:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _shown_from(calendar) == [
        datetime(2026, 7, day, 10, 0, tzinfo=berlin) for day in (8, 13, 20, 27)
    ]


def test_a_rename_of_an_all_day_series_from_an_added_date_before_the_start() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\nRRULE:FREQ=WEEKLY\n",
            "DTSTART;VALUE=DATE:20260713\nDTEND;VALUE=DATE:20260714\n"
            "RRULE:FREQ=WEEKLY;COUNT=3\nRDATE;VALUE=DATE:20260708\n",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Renamed",
            "dtstart": date(2026, 7, 8),
            "dtend": date(2026, 7, 9),
            "rrule": "FREQ=WEEKLY;COUNT=3",
        },
        recurrence_id="2026-07-08",
        this_and_future=True,
        from_editor=True,
    )

    shown = recurring_ical_events.of(calendar.event.stored()).between(
        date(2026, 7, 1), date(2026, 9, 1)
    )
    assert sorted(item["DTSTART"].dt for item in shown) == [
        date(2026, 7, day) for day in (8, 13, 20, 27)
    ]


def test_another_day_from_an_added_date_before_the_start_moves_the_series() -> None:
    calendar = FakeCalendar(ADDED_BEFORE_START)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 9, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 9, 10, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=TH",
        },
        recurrence_id="2026-07-08 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _shown_from(calendar) == [
        datetime(2026, 7, day, 9, 0, tzinfo=UTC) for day in (9, 16, 23, 30)
    ]


def test_another_day_from_an_added_date_before_an_all_day_start() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\nRRULE:FREQ=WEEKLY\n",
            "DTSTART;VALUE=DATE:20260713\nDTEND;VALUE=DATE:20260714\n"
            "RRULE:FREQ=WEEKLY;COUNT=3\nRDATE;VALUE=DATE:20260708\n",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": date(2026, 7, 9),
            "dtend": date(2026, 7, 10),
            "rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=TH",
        },
        recurrence_id="2026-07-08",
        this_and_future=True,
        from_editor=True,
    )

    assert sorted(
        item["DTSTART"].dt
        for item in recurring_ical_events.of(calendar.event.stored()).between(
            date(2026, 7, 1), date(2026, 9, 1)
        )
    ) == [date(2026, 7, day) for day in (9, 16, 23, 30)]


def test_another_day_from_an_added_first_date_left_keeps_every_date() -> None:
    calendar = FakeCalendar(ADDED_FIRST_DATE_LEFT)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 9, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 9, 10, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=4;BYDAY=TH",
        },
        recurrence_id="2026-07-08 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _shown_from(calendar) == [
        datetime(2026, 7, day, 9, 0, tzinfo=UTC) for day in (9, 16, 23, 30)
    ]


@pytest.mark.parametrize(
    "rule", ["FREQ=WEEKLY;COUNT=5;BYDAY=WE", "FREQ=WEEKLY;COUNT=5"]
)
@pytest.mark.parametrize("hour", [9, 10])
def test_a_new_count_from_an_added_date_before_the_start_keeps_the_days(
    rule: str, hour: int
) -> None:
    calendar = FakeCalendar(ADDED_BEFORE_START)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 8, hour, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 8, hour + 1, 0, tzinfo=UTC),
            "rrule": rule,
        },
        recurrence_id="2026-07-08 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    shown = _shown_from(calendar)
    assert shown[0] == datetime(2026, 7, 8, hour, 0, tzinfo=UTC)
    assert {day.weekday() for day in shown[1:]} == {0}
    assert shown[1] == datetime(2026, 7, 13, hour, 0, tzinfo=UTC)


@pytest.mark.parametrize("day", [8, 9])
def test_no_repeat_from_an_added_date_before_the_start_keeps_the_date_picked(
    day: int,
) -> None:
    calendar = FakeCalendar(ADDED_BEFORE_START)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, day, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, day, 10, 0, tzinfo=UTC),
            "rrule": "",
        },
        recurrence_id="2026-07-08 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _shown_from(calendar) == [datetime(2026, 7, day, 9, 0, tzinfo=UTC)]


TWO_ADDED_BEFORE_START = ADDED_BEFORE_START.replace(
    "RDATE:20260708T090000Z\n", "RDATE:20260701T090000Z,20260708T090000Z\n"
)


def test_another_day_from_the_first_of_two_added_dates_keeps_every_date() -> None:
    calendar = FakeCalendar(TWO_ADDED_BEFORE_START)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 2, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 2, 10, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=TH",
        },
        recurrence_id="2026-07-01 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _shown_from(calendar) == [
        datetime(2026, 7, day, 9, 0, tzinfo=UTC) for day in (2, 9, 16, 23, 30)
    ]


def test_another_day_from_the_second_of_two_added_dates_leaves_the_first() -> None:
    calendar = FakeCalendar(TWO_ADDED_BEFORE_START)

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 9, 9, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 9, 10, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=TH",
        },
        recurrence_id="2026-07-08 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _shown_from(calendar)[0] < datetime(2026, 7, 8, tzinfo=UTC)


def test_a_new_time_on_an_added_date_another_app_moved_keeps_the_series_days() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "RRULE:FREQ=WEEKLY\n",
            "RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=4\nRDATE:20260715T090000Z\n",
        ).replace(
            "END:VCALENDAR",
            "BEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
            "RECURRENCE-ID:20260715T090000Z\nDTSTART:20260716T090000Z\n"
            "DTEND:20260716T100000Z\nSUMMARY:Standup\nEND:VEVENT\n"
            "END:VCALENDAR",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Standup",
            "dtstart": datetime(2026, 7, 16, 10, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 16, 11, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=4;BYDAY=TH",
        },
        recurrence_id="2026-07-15 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _shown_from(calendar) == [
        datetime(2026, 7, 6, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 13, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 16, 10, 0, tzinfo=UTC),
        datetime(2026, 7, 20, 10, 0, tzinfo=UTC),
        datetime(2026, 7, 27, 10, 0, tzinfo=UTC),
    ]


def test_a_new_time_on_an_added_date_before_the_start_another_app_moved() -> None:
    calendar = FakeCalendar(
        ADDED_BEFORE_START.replace(
            "END:VCALENDAR",
            "BEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
            "RECURRENCE-ID:20260708T090000Z\nDTSTART:20260707T100000Z\n"
            "DTEND:20260707T110000Z\nSUMMARY:Moved\nEND:VEVENT\n"
            "END:VCALENDAR",
        )
    )

    update_event(
        calendar,
        "timed-1",
        {
            "summary": "Moved",
            "dtstart": datetime(2026, 7, 7, 11, 0, tzinfo=UTC),
            "dtend": datetime(2026, 7, 7, 12, 0, tzinfo=UTC),
            "rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=TU",
        },
        recurrence_id="2026-07-08 09:00:00+00:00",
        this_and_future=True,
        from_editor=True,
    )

    assert _shown_from(calendar) == [
        datetime(2026, 7, 7, 11, 0, tzinfo=UTC),
        *(datetime(2026, 7, day, 10, 0, tzinfo=UTC) for day in (13, 20, 27)),
    ]


def _edited_from(
    calendar: FakeCalendar,
    recurrence_id: str,
    dtstart: datetime | date,
    dtend: datetime | date,
    rrule: str,
) -> None:
    update_event(
        calendar,
        "timed-1",
        {"summary": "Standup", "dtstart": dtstart, "dtend": dtend, "rrule": rrule},
        recurrence_id=recurrence_id,
        this_and_future=True,
        from_editor=True,
    )


def _titled_from(calendar: FakeCalendar) -> list[tuple[datetime, str]]:
    low, high = datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 9, 1, tzinfo=UTC)
    return sorted(
        (item["DTSTART"].dt.astimezone(UTC), str(item["SUMMARY"]))
        for item in recurring_ical_events.of(calendar.event.stored()).between(low, high)
        if str(item.get("STATUS", "")) != "CANCELLED"
    )


def _with_exception(ics: str, slot: str, start: str, extra: str) -> str:
    return ics.replace(
        "END:VCALENDAR",
        f"BEGIN:VEVENT\nUID:timed-1\nDTSTAMP:20260101T000000Z\n"
        f"RECURRENCE-ID:{slot}\nDTSTART:{start}\n"
        f"DTEND:{start[:9]}{int(start[9:11]) + 1:02d}0000Z\n{extra}END:VEVENT\n"
        "END:VCALENDAR",
    )


THURSDAY_FROM_ADDED = (
    "2026-07-08 09:00:00+00:00",
    datetime(2026, 7, 9, 9, 0, tzinfo=UTC),
    datetime(2026, 7, 9, 10, 0, tzinfo=UTC),
)


def test_another_day_from_an_added_date_before_the_start_keeps_a_later_exclusion() -> (
    None
):
    calendar = FakeCalendar(
        ADDED_BEFORE_START.replace(
            "RDATE:20260708T090000Z\n",
            "RDATE:20260708T090000Z\nEXDATE:20260720T090000Z\n",
        )
    )

    _edited_from(calendar, *THURSDAY_FROM_ADDED, "FREQ=WEEKLY;COUNT=3;BYDAY=TH")

    assert _shown_from(calendar) == [
        datetime(2026, 7, day, 9, 0, tzinfo=UTC) for day in (9, 16, 30)
    ]


def test_another_day_from_an_added_date_before_the_start_keeps_a_later_exception() -> (
    None
):
    calendar = FakeCalendar(
        _with_exception(
            ADDED_BEFORE_START,
            "20260720T090000Z",
            "20260720T090000Z",
            "SUMMARY:Special\n",
        )
    )

    _edited_from(calendar, *THURSDAY_FROM_ADDED, "FREQ=WEEKLY;COUNT=3;BYDAY=TH")

    assert _titled_from(calendar) == [
        (datetime(2026, 7, 9, 9, 0, tzinfo=UTC), "Standup"),
        (datetime(2026, 7, 16, 9, 0, tzinfo=UTC), "Standup"),
        (datetime(2026, 7, 23, 9, 0, tzinfo=UTC), "Special"),
        (datetime(2026, 7, 30, 9, 0, tzinfo=UTC), "Standup"),
    ]


def test_another_day_from_an_added_date_keeps_an_exception_moved_off_its_slot() -> None:
    calendar = FakeCalendar(
        _with_exception(
            ADDED_BEFORE_START,
            "20260720T090000Z",
            "20260721T100000Z",
            "SUMMARY:Moved\n",
        )
    )

    _edited_from(calendar, *THURSDAY_FROM_ADDED, "FREQ=WEEKLY;COUNT=3;BYDAY=TH")

    assert _titled_from(calendar) == [
        (datetime(2026, 7, 9, 9, 0, tzinfo=UTC), "Standup"),
        (datetime(2026, 7, 16, 9, 0, tzinfo=UTC), "Standup"),
        (datetime(2026, 7, 24, 10, 0, tzinfo=UTC), "Moved"),
        (datetime(2026, 7, 30, 9, 0, tzinfo=UTC), "Standup"),
    ]
    [moved] = _overrides(calendar.event.stored())
    assert moved["RECURRENCE-ID"].dt == datetime(2026, 7, 23, 9, 0, tzinfo=UTC)


def test_another_day_from_an_added_date_keeps_a_later_date_canceled() -> None:
    calendar = FakeCalendar(
        _with_exception(
            ADDED_BEFORE_START,
            "20260720T090000Z",
            "20260720T090000Z",
            "STATUS:CANCELLED\nSUMMARY:Standup\n",
        )
    )

    _edited_from(calendar, *THURSDAY_FROM_ADDED, "FREQ=WEEKLY;COUNT=3;BYDAY=TH")

    assert _titled_from(calendar) == [
        (datetime(2026, 7, day, 9, 0, tzinfo=UTC), "Standup") for day in (9, 16, 30)
    ]
    [canceled] = _overrides(calendar.event.stored())
    assert canceled["RECURRENCE-ID"].dt == datetime(2026, 7, 23, 9, 0, tzinfo=UTC)


def test_an_all_day_series_moved_from_an_added_date_keeps_a_later_exclusion() -> None:
    calendar = FakeCalendar(
        TIMED_SERIES.replace(
            "DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\nRRULE:FREQ=WEEKLY\n",
            "DTSTART;VALUE=DATE:20260713\nDTEND;VALUE=DATE:20260714\n"
            "RRULE:FREQ=WEEKLY;COUNT=3\nRDATE;VALUE=DATE:20260708\n"
            "EXDATE;VALUE=DATE:20260720\n",
        )
    )

    _edited_from(
        calendar,
        "2026-07-08",
        date(2026, 7, 9),
        date(2026, 7, 10),
        "FREQ=WEEKLY;COUNT=3;BYDAY=TH",
    )

    assert sorted(
        item["DTSTART"].dt
        for item in recurring_ical_events.of(calendar.event.stored()).between(
            date(2026, 7, 1), date(2026, 9, 1)
        )
    ) == [date(2026, 7, day) for day in (9, 16, 30)]


def test_another_day_from_an_added_date_before_a_zoned_start_keeps_an_exclusion() -> (
    None
):
    berlin = ZoneInfo("Europe/Berlin")
    calendar = FakeCalendar(
        ADDED_BEFORE_START.replace(
            "DTSTART:20260713T090000Z", "DTSTART;TZID=Europe/Berlin:20260713T090000"
        )
        .replace("DTEND:20260713T100000Z", "DTEND;TZID=Europe/Berlin:20260713T100000")
        .replace(
            "RDATE:20260708T090000Z",
            "RDATE;TZID=Europe/Berlin:20260708T090000\n"
            "EXDATE;TZID=Europe/Berlin:20260720T090000",
        )
    )

    _edited_from(
        calendar,
        "2026-07-08 09:00:00+02:00",
        datetime(2026, 7, 9, 9, 0, tzinfo=berlin),
        datetime(2026, 7, 9, 10, 0, tzinfo=berlin),
        "FREQ=WEEKLY;COUNT=3;BYDAY=TH",
    )

    assert _shown_from(calendar) == [
        datetime(2026, 7, day, 9, 0, tzinfo=berlin) for day in (9, 16, 30)
    ]


def test_an_until_series_moved_from_an_added_date_keeps_its_exceptions() -> None:
    calendar = FakeCalendar(
        _with_exception(
            ADDED_BEFORE_START.replace(
                "RRULE:FREQ=WEEKLY;COUNT=3\n",
                "RRULE:FREQ=WEEKLY;UNTIL=20260727T090000Z\nEXDATE:20260720T090000Z\n",
            ),
            "20260727T090000Z",
            "20260727T090000Z",
            "SUMMARY:Last\n",
        )
    )

    _edited_from(
        calendar, *THURSDAY_FROM_ADDED, "FREQ=WEEKLY;UNTIL=20260730T090000Z;BYDAY=TH"
    )

    assert _titled_from(calendar) == [
        (datetime(2026, 7, 9, 9, 0, tzinfo=UTC), "Standup"),
        (datetime(2026, 7, 16, 9, 0, tzinfo=UTC), "Standup"),
        (datetime(2026, 7, 30, 9, 0, tzinfo=UTC), "Last"),
    ]


def test_a_shorter_series_from_an_added_date_keeps_exclusions_up_to_its_end() -> None:
    calendar = FakeCalendar(
        _with_exception(
            ADDED_BEFORE_START.replace(
                "RDATE:20260708T090000Z\n",
                "RDATE:20260708T090000Z\nEXDATE:20260713T090000Z\n",
            ),
            "20260727T090000Z",
            "20260727T090000Z",
            "SUMMARY:Last\n",
        )
    )

    _edited_from(calendar, *THURSDAY_FROM_ADDED, "FREQ=WEEKLY;COUNT=2;BYDAY=TH")

    assert _titled_from(calendar) == [
        (datetime(2026, 7, 9, 9, 0, tzinfo=UTC), "Standup")
    ]
    assert _overrides(calendar.event.stored()) == []


def test_a_monday_series_moved_from_an_added_date_keeps_its_exceptions() -> None:
    calendar = FakeCalendar(
        _with_exception(
            ADDED_BEFORE_START.replace(
                "RRULE:FREQ=WEEKLY;COUNT=3\n",
                "RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=4\nEXDATE:20260720T090000Z\n",
            ),
            "20260727T090000Z",
            "20260727T090000Z",
            "SUMMARY:Special\n",
        )
    )

    _edited_from(calendar, *THURSDAY_FROM_ADDED, "FREQ=WEEKLY;COUNT=4;BYDAY=TH")

    assert _titled_from(calendar) == [
        (datetime(2026, 7, 9, 9, 0, tzinfo=UTC), "Standup"),
        (datetime(2026, 7, 16, 9, 0, tzinfo=UTC), "Standup"),
        (datetime(2026, 7, 30, 9, 0, tzinfo=UTC), "Special"),
        (datetime(2026, 8, 6, 9, 0, tzinfo=UTC), "Standup"),
    ]


def test_another_day_from_an_added_first_date_left_keeps_its_exceptions() -> None:
    calendar = FakeCalendar(
        _with_exception(
            ADDED_FIRST_DATE_LEFT.replace(
                "EXDATE:20260706T090000Z\n",
                "EXDATE:20260706T090000Z,20260720T090000Z\n",
            ),
            "20260727T090000Z",
            "20260727T090000Z",
            "SUMMARY:Special\n",
        )
    )

    _edited_from(calendar, *THURSDAY_FROM_ADDED, "FREQ=WEEKLY;COUNT=4;BYDAY=TH")

    assert _titled_from(calendar) == [
        (datetime(2026, 7, 9, 9, 0, tzinfo=UTC), "Standup"),
        (datetime(2026, 7, 16, 9, 0, tzinfo=UTC), "Standup"),
        (datetime(2026, 7, 30, 9, 0, tzinfo=UTC), "Special"),
    ]


def test_another_day_from_an_added_date_drops_the_exclusion_of_a_later_added_one() -> (
    None
):
    calendar = FakeCalendar(
        TWO_ADDED_BEFORE_START.replace(
            "RDATE:20260701T090000Z,20260708T090000Z\n",
            "RDATE:20260701T090000Z,20260708T090000Z\nEXDATE:20260708T090000Z\n",
        )
    )

    _edited_from(
        calendar,
        "2026-07-01 09:00:00+00:00",
        datetime(2026, 7, 2, 9, 0, tzinfo=UTC),
        datetime(2026, 7, 2, 10, 0, tzinfo=UTC),
        "FREQ=WEEKLY;COUNT=3;BYDAY=TH",
    )

    assert _shown_from(calendar) == [
        datetime(2026, 7, day, 9, 0, tzinfo=UTC) for day in (2, 9, 16, 23)
    ]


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
