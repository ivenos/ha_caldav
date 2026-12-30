from datetime import UTC, datetime
import logging

import caldav
from caldav.davclient import requests
from icalendar import Calendar as ICalCalendar, vText
from icalendar.parser import Contentline
import pytest
import recurring_ical_events
import vobject

from custom_components.ha_caldav.patches import apply

DONE = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VTODO\r\n"
    "UID:t-1\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Done\r\n"
    "STATUS:COMPLETED\r\nCOMPLETED:20260105T120000Z\r\nEND:VTODO\r\n"
    "END:VCALENDAR\r\n"
)


def test_text_that_reads_like_a_completion_date_is_left_as_written() -> None:
    apply()
    body = "Deal COMPLETED:20260101 - archive the tickets COMPLETED:3 of 5"

    todo = caldav.Todo(data=DONE.replace("SUMMARY:Done", f"DESCRIPTION:{body}"))

    assert todo.vobject_instance.vtodo.description.value == body
    assert str(todo.icalendar_component["DESCRIPTION"]) == body


BROKEN_BERLIN = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
    "BEGIN:VTIMEZONE\r\nTZID:Europe/Berlin\r\nBEGIN:STANDARD\r\n"
    "DTSTART:19701025T030000\r\nTZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\n"
    "END:STANDARD\r\nEND:VTIMEZONE\r\n"
    "BEGIN:VEVENT\r\nUID:winter\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART;TZID=Europe/Berlin:20260106T090000\r\nSUMMARY:x\r\nEND:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)
SUMMER = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
    "BEGIN:VEVENT\r\nUID:summer\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART;TZID=Europe/Berlin:20260706T090000\r\nSUMMARY:x\r\nEND:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)


def test_one_object_with_a_broken_zone_does_not_move_the_next_one() -> None:
    """vobject keeps the first VTIMEZONE it reads under a TZID for the process."""
    apply()
    vobject.readOne(BROKEN_BERLIN)

    start = vobject.readOne(SUMMER).vevent.dtstart.value

    assert start.astimezone(UTC) == datetime(2026, 7, 6, 7, 0, tzinfo=UTC)


def _listed_transitions(tzid: str) -> str:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        f"BEGIN:VTIMEZONE\r\nTZID:{tzid}\r\n"
        "BEGIN:STANDARD\r\nDTSTART:20241027T030000\r\n"
        "RDATE:20251026T030000,20261025T030000,20271031T030000\r\n"
        "TZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\nEND:STANDARD\r\n"
        "BEGIN:DAYLIGHT\r\nDTSTART:20240331T020000\r\n"
        "RDATE:20250330T020000,20260329T020000,20270328T020000\r\n"
        "TZOFFSETFROM:+0100\r\nTZOFFSETTO:+0200\r\nEND:DAYLIGHT\r\n"
        "END:VTIMEZONE\r\n"
        "BEGIN:VEVENT\r\nUID:listed\r\nDTSTAMP:20260101T000000Z\r\n"
        f"DTSTART;TZID={tzid}:20260706T090000\r\nSUMMARY:x\r\nEND:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


@pytest.mark.parametrize("tzid", ["Europe/Berlin", "Listed transitions"])
def test_a_zone_listing_its_transitions_on_one_line_is_read(tzid: str) -> None:
    apply()

    read = vobject.readOne(_listed_transitions(tzid))
    again = vobject.readOne(read.serialize())

    for calendar in (read, again):
        start = calendar.vevent.dtstart.value
        assert start.astimezone(UTC) == datetime(2026, 7, 6, 7, 0, tzinfo=UTC)


def test_the_session_cookies_a_server_sets_stay_out_of_the_debug_log(
    caplog,
) -> None:
    apply()
    headers = requests.structures.CaseInsensitiveDict(
        {"Date": "today", "Set-Cookie": "nc_session_id=secret; path=/"}
    )

    with caplog.at_level(logging.DEBUG, logger="caldav"):
        logging.getLogger("caldav").debug("response headers: " + str(headers))

    assert "secret" not in caplog.text
    assert "today" in caplog.text


def test_the_fixes_go_in_once_however_often_the_integration_is_set_up() -> None:
    apply()
    fix = caldav.lib.vcal.fix
    lookup = vobject.icalendar.getTzid
    decode = vobject.icalendar.TextBehavior.decode.__func__

    apply()

    assert caldav.lib.vcal.fix is fix
    assert vobject.icalendar.getTzid is lookup
    assert vobject.icalendar.TextBehavior.decode.__func__ is decode
    assert len(logging.getLogger("caldav").filters) == 1


def test_a_text_with_an_unescaped_comma_is_read_whole() -> None:
    apply()

    vevent = vobject.readOne(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\n"
        "UID:e-1\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20260706T090000Z\r\n"
        "SUMMARY:Lunch\\, then review\r\nLOCATION:Main St 1, Berlin\r\n"
        "DESCRIPTION:Bring laptop, charger\\nand notes\r\nEND:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    ).vevent

    assert vevent.summary.value == "Lunch, then review"
    assert vevent.location.value == "Main St 1, Berlin"
    assert vevent.description.value == "Bring laptop, charger\nand notes"


def _texts(value: str) -> str:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\n"
        "UID:e-1\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20260706T090000Z\r\n"
        f"DESCRIPTION;LANGUAGE=de:{value}\r\nX-ALT-DESC:{value}\r\nEND:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


ESCAPED_TEXTS = [
    r"Share \\\\server\\new",
    r"Copy to C:\\New",
    r"Room \"A\"",
    r"Path a\\,b and a\;b",
    r"Link https://example.com/?q=a%2Cb%3A%5C",
    r"Odd a\:b",
]


@pytest.mark.parametrize("value", ESCAPED_TEXTS)
def test_icalendar_reads_a_text_as_home_assistant_shows_it(value: str) -> None:
    apply()

    shown = vobject.readOne(_texts(value)).vevent.description.value
    vevent = ICalCalendar.from_ical(_texts(value)).walk("VEVENT")[0]

    assert str(vevent["DESCRIPTION"]) == shown


@pytest.mark.parametrize("value", ESCAPED_TEXTS)
def test_a_text_icalendar_writes_back_reads_as_it_did(value: str) -> None:
    apply()

    written = ICalCalendar.from_ical(_texts(value)).to_ical().decode("utf-8")

    before, after = (
        vobject.readOne(_texts(value)).vevent,
        vobject.readOne(written).vevent,
    )
    assert after.description.value == before.description.value
    assert after.x_alt_desc.value == before.x_alt_desc.value


def test_a_backslash_before_a_capital_n_is_written_as_a_backslash() -> None:
    apply()

    assert vText("C:\\New").to_ical() == b"C:\\\\New"


def test_a_colon_escaped_in_a_parameter_does_not_start_the_value() -> None:
    apply()

    assert Contentline(r"SUMMARY;X-A=b\:Hi: there").parts()[2].written == " there"


def test_icalendar_keeps_an_encoded_link_as_written() -> None:
    apply()
    link = "https://example.com/?next=https%3A%2F%2Fa.example%2Cb%3Bc%5Cd"

    vevent = ICalCalendar.from_ical(
        _texts("Agenda").replace("X-ALT", f"URL:{link}\r\nX-ALT")
    )

    assert str(vevent.walk("VEVENT")[0]["URL"]) == link


def test_icalendar_splits_categories_only_at_unescaped_commas() -> None:
    apply()

    vevent = ICalCalendar.from_ical(
        _texts("Agenda").replace("X-ALT", "CATEGORIES:Smith\\, John,Work\r\nX-ALT")
    ).walk("VEVENT")[0]

    assert [str(item) for item in vevent["CATEGORIES"].cats] == ["Smith, John", "Work"]


def test_an_escaped_colon_reads_as_a_colon_in_both_libraries() -> None:
    apply()
    ics = _texts(r"Call a\:b at 10\\:30")

    shown = vobject.readOne(ics).vevent.description.value
    read = str(ICalCalendar.from_ical(ics).walk("VEVENT")[0]["DESCRIPTION"])

    assert shown == read == r"Call a:b at 10\:30"


@pytest.mark.parametrize(
    "line",
    ["DTEND:", "DTEND;VALUE=TEXT:later", "DURATION:", "EXDATE:", "EXDATE;VALUE=TEXT:x"],
)
def test_an_unreadable_time_does_not_cost_a_series_its_dates(line: str) -> None:
    apply()
    document = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\n"
        "UID:e-1\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20260105T090000Z\r\n"
        f"RRULE:FREQ=DAILY;COUNT=3\r\n{line}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )

    found = recurring_ical_events.of(document).between((2026, 1, 1), (2026, 2, 1))

    assert len(found) == 3


def test_a_readable_exception_date_beside_an_unreadable_one_is_kept() -> None:
    apply()
    vevent = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\n"
        "UID:e-1\r\nDTSTART:20260105T090000Z\r\nRRULE:FREQ=DAILY;COUNT=3\r\n"
        "EXDATE:20260106T090000Z\r\nEXDATE:\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    ).walk("VEVENT")[0]

    assert vevent["EXDATE"].dts[0].dt == datetime(2026, 1, 6, 9, tzinfo=UTC)
    assert "EXDATE" in {name for name, _ in vevent.errors}
