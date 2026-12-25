from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from homeassistant.util import dt as dt_util
from icalendar import Calendar as ICalCalendar, Event as ICalEvent, vCalAddress
import pytest
import vobject

from custom_components.ha_caldav.errors import Refused
from custom_components.ha_caldav.extras import apply_extras, parse_rule, read_extras


def _vevent(body: str):
    ics = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//test//EN\n"
        f"BEGIN:VEVENT\nUID:test-1\nDTSTAMP:20260101T000000Z\n"
        f"DTSTART:20260706T090000Z\nDTEND:20260706T100000Z\nSUMMARY:x\n{body}\n"
        "END:VEVENT\nEND:VCALENDAR\n"
    )
    return vobject.readOne(ics).vevent


def _component() -> ICalEvent:
    event = ICalEvent()
    event.add("UID", "test-1")
    event.add("SUMMARY", "x")
    return event


def _written(component: ICalEvent) -> str:
    """Return the serialized event unfolded: RFC 5545 folds lines at 75 octets."""
    calendar = ICalCalendar()
    calendar.add("prodid", "-//test//EN")
    calendar.add("version", "2.0")
    calendar.add_component(component)
    return calendar.to_ical().decode("utf-8").replace("\r\n ", "")


def test_absent_properties_produce_no_attributes() -> None:
    assert read_extras(_vevent("LOCATION:Office")) == {}


def test_meeting_link_and_flags_are_read() -> None:
    extras = read_extras(
        _vevent(
            "URL:https://meet.example.com/standup\n"
            "STATUS:confirmed\nTRANSP:TRANSPARENT\nCLASS:private\nPRIORITY:2"
        )
    )

    assert extras == {
        "url": "https://meet.example.com/standup",
        "status": "CONFIRMED",
        "transparency": "TRANSPARENT",
        "classification": "PRIVATE",
        "priority": 2,
    }


def test_a_priority_that_is_not_a_number_is_skipped() -> None:
    assert "priority" not in read_extras(_vevent("PRIORITY:high"))


def test_categories_are_flattened_over_repeated_lines() -> None:
    extras = read_extras(_vevent("CATEGORIES:work,travel\nCATEGORIES:billable"))

    assert extras["categories"] == ["work", "travel", "billable"]


def test_attendees_keep_their_parameters() -> None:
    extras = read_extras(
        _vevent(
            "ORGANIZER:mailto:boss@example.com\n"
            "ATTENDEE;CN=Ann;PARTSTAT=ACCEPTED;ROLE=REQ-PARTICIPANT:"
            "mailto:ann@example.com\n"
            "ATTENDEE:mailto:bob@example.com"
        )
    )

    assert extras["organizer"] == "boss@example.com"
    assert extras["attendees"] == [
        {
            "email": "ann@example.com",
            "name": "Ann",
            "status": "ACCEPTED",
            "role": "REQ-PARTICIPANT",
        },
        {"email": "bob@example.com"},
    ]


def test_an_attendee_name_is_read_through_the_escaping_of_its_parameter() -> None:
    """RFC 6868 escapes what a parameter value cannot hold literally, and vobject
    hands the escapes back as they stand."""
    extras = read_extras(
        _vevent("ATTENDEE;CN=\"Jane ^'JJ^' Doe^nHead of ^^\":mailto:jane@example.com")
    )

    assert extras["attendees"] == [
        {"email": "jane@example.com", "name": 'Jane "JJ" Doe\nHead of ^'}
    ]


def test_an_attendee_name_does_not_grow_each_time_it_is_written_back() -> None:
    once = read_extras(_vevent("ATTENDEE;CN=\"Jane ^'JJ^' Doe\":mailto:j@e.test"))

    twice = once
    for _ in range(3):
        component = _component()
        apply_extras(component, twice)
        twice = read_extras(vobject.readOne(_written(component)).vevent)

    assert twice["attendees"][0]["name"] == once["attendees"][0]["name"]
    assert twice["attendees"][0]["name"] == 'Jane "JJ" Doe'


def test_relative_alarms_are_reported_as_minutes_before() -> None:
    vevent = vobject.readOne(
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\nBEGIN:VEVENT\n"
        "UID:a\nDTSTAMP:20260101T000000Z\nDTSTART:20260706T090000Z\n"
        "DTEND:20260706T100000Z\nSUMMARY:x\n"
        "BEGIN:VALARM\nACTION:DISPLAY\nTRIGGER:-PT15M\nDESCRIPTION:Soon\n"
        "END:VALARM\nEND:VEVENT\nEND:VCALENDAR\n"
    ).vevent

    assert read_extras(vevent)["alarms"] == [
        {"minutes_before": 15, "action": "DISPLAY", "description": "Soon"}
    ]


def test_an_alarm_at_a_fixed_time_reads_as_that_time() -> None:
    vevent = vobject.readOne(
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\nBEGIN:VEVENT\n"
        "UID:a\nDTSTAMP:20260101T000000Z\nDTSTART:20260706T090000Z\n"
        "DTEND:20260706T100000Z\nSUMMARY:x\n"
        "BEGIN:VALARM\nACTION:DISPLAY\nTRIGGER;VALUE=DATE-TIME:20260706T084500Z\n"
        "DESCRIPTION:Soon\nEND:VALARM\nEND:VEVENT\nEND:VCALENDAR\n"
    ).vevent

    at = dt_util.as_local(datetime(2026, 7, 6, 8, 45, tzinfo=UTC)).isoformat()
    assert read_extras(vevent)["alarms"] == [
        {"at": at, "action": "DISPLAY", "description": "Soon"}
    ]


def test_an_email_alarm_reads_with_its_subject_and_recipients() -> None:
    vevent = _vevent(
        "BEGIN:VALARM\nACTION:EMAIL\nTRIGGER:-P1D\nSUMMARY:Tomorrow\n"
        "DESCRIPTION:Standup\nATTENDEE:mailto:ann@example.com\nEND:VALARM"
    )

    assert read_extras(vevent)["alarms"] == [
        {
            "minutes_before": 1440,
            "action": "EMAIL",
            "description": "Standup",
            "summary": "Tomorrow",
            "attendees": ["ann@example.com"],
        }
    ]


def test_a_field_nobody_named_is_left_alone() -> None:
    component = _component()
    component.add("URL", "https://kept.example.com")

    apply_extras(component, {"status": "CONFIRMED"})

    assert str(component["URL"]) == "https://kept.example.com"
    assert str(component["STATUS"]) == "CONFIRMED"


def test_an_explicit_none_clears_the_property() -> None:
    component = _component()
    component.add("URL", "https://gone.example.com")

    apply_extras(component, {"url": None})

    assert "URL" not in component


def test_attendees_are_written_with_the_parameters_a_server_expects() -> None:
    component = _component()

    apply_extras(
        component,
        {"attendees": ["bob@example.com", {"email": "ann@example.com", "name": "Ann"}]},
    )

    written = _written(component)
    assert "mailto:bob@example.com" in written
    assert "CN=Ann" in written
    assert "PARTSTAT=NEEDS-ACTION" in written
    assert "RSVP=TRUE" in written


def test_writing_attendees_replaces_the_previous_list() -> None:
    component = _component()
    apply_extras(component, {"attendees": ["old@example.com"]})

    apply_extras(component, {"attendees": ["new@example.com"]})

    written = _written(component)
    assert "old@example.com" not in written
    assert "new@example.com" in written


def test_alarms_become_valarms_with_a_negative_trigger() -> None:
    component = _component()

    apply_extras(component, {"alarms": [15, {"minutes_before": 60, "action": "AUDIO"}]})

    written = _written(component)
    assert written.count("BEGIN:VALARM") == 2
    assert "TRIGGER:-PT15M" in written
    assert "TRIGGER:-PT1H" in written
    assert "ACTION:AUDIO" in written


def test_an_alarm_at_a_fixed_time_is_written_in_utc() -> None:
    """RFC 5545 3.8.6.3 wants an absolute trigger in UTC and marked as a DATE-TIME."""
    component = _component()
    at = datetime(2026, 7, 6, 10, 45, tzinfo=ZoneInfo("Europe/Berlin"))

    apply_extras(component, {"alarms": [{"at": at}]})

    assert "TRIGGER;VALUE=DATE-TIME:20260706T084500Z" in _written(component)


def test_an_email_alarm_goes_to_the_attendees_it_names() -> None:
    component = _component()

    apply_extras(
        component,
        {
            "alarms": [
                {
                    "minutes_before": 60,
                    "action": "EMAIL",
                    "attendees": ["ann@example.com"],
                }
            ]
        },
    )

    written = _written(component)
    assert "ACTION:EMAIL" in written
    assert "ATTENDEE:mailto:ann@example.com" in written
    assert "SUMMARY:x" in written
    assert "DESCRIPTION:Reminder" in written


def test_an_email_alarm_without_attendees_goes_to_the_account() -> None:
    component = _component()

    apply_extras(
        component,
        {"alarms": [{"minutes_before": 60, "action": "EMAIL"}]},
        "mailto:me@example.com",
    )

    assert "ATTENDEE:mailto:me@example.com" in _written(component)


def test_an_email_alarm_is_not_sent_to_a_principal_url() -> None:
    component = _component()

    with pytest.raises(Refused, match="email_alarm_needs_recipient"):
        apply_extras(
            component,
            {"alarms": [{"minutes_before": 60, "action": "EMAIL"}]},
            "http://dav.example.com:5232/jane/",
        )


def test_an_email_alarm_with_nobody_to_send_it_to_is_refused() -> None:
    component = _component()

    with pytest.raises(Refused, match="email_alarm_needs_recipient"):
        apply_extras(component, {"alarms": [{"minutes_before": 60, "action": "EMAIL"}]})


def test_an_email_alarm_already_there_is_kept_without_anybody_to_send_it_to() -> None:
    alarm = "BEGIN:VALARM\nACTION:EMAIL\nTRIGGER:-PT1H\nDESCRIPTION:Soon\nEND:VALARM\n"
    component = ICalEvent.from_ical(f"BEGIN:VEVENT\nUID:e-1\n{alarm}END:VEVENT\n")

    apply_extras(
        component,
        {"alarms": [{"minutes_before": 60, "action": "EMAIL", "attendees": []}]},
    )

    assert _written(component).count("ACTION:EMAIL") == 1


def test_the_alarm_apple_calendar_marks_no_reminder_with_is_not_read() -> None:
    vevent = _vevent(
        "BEGIN:VALARM\nACTION:NONE\nTRIGGER;VALUE=DATE-TIME:19760401T005545Z\nEND:VALARM"
    )

    assert "alarms" not in read_extras(vevent)


def test_an_alarm_named_again_keeps_what_another_client_stored_on_it() -> None:
    """RFC 9074 has a client record on the alarm that it was dismissed."""
    component = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\n"
        "UID:e-1\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20260706T090000Z\r\n"
        "BEGIN:VALARM\r\nUID:alarm-1\r\nACTION:DISPLAY\r\nTRIGGER:-PT15M\r\n"
        "DESCRIPTION:Soon\r\nACKNOWLEDGED:20260706T085000Z\r\nEND:VALARM\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    ).walk("VEVENT")[0]

    apply_extras(component, {"alarms": [15, 30]})

    written = _written(component)
    assert written.count("BEGIN:VALARM") == 2
    assert "UID:alarm-1" in written
    assert "ACKNOWLEDGED:20260706T085000Z" in written
    assert "DESCRIPTION:Soon" in written


def test_setting_the_alarms_replaces_one_at_a_fixed_time() -> None:
    component = _component()
    apply_extras(
        component, {"alarms": [{"at": datetime(2026, 7, 6, 8, 0, tzinfo=UTC)}]}
    )

    apply_extras(component, {"alarms": [30]})

    written = _written(component)
    assert written.count("BEGIN:VALARM") == 1
    assert "TRIGGER:-PT30M" in written


def test_attachments_are_read_as_links_and_embedded_files() -> None:
    vevent = _vevent(
        "ATTACH;FMTTYPE=application/pdf;FILENAME=agenda.pdf:"
        "https://example.com/agenda.pdf\n"
        "ATTACH;FMTTYPE=text/plain;ENCODING=BASE64;VALUE=BINARY;FILENAME=n.txt:"
        "aGVsbG8gd29ybGQ="
    )

    assert read_extras(vevent)["attachments"] == [
        {
            "url": "https://example.com/agenda.pdf",
            "name": "agenda.pdf",
            "media_type": "application/pdf",
        },
        {"size": 11, "name": "n.txt", "media_type": "text/plain"},
    ]


def test_a_link_is_attached_with_its_name_and_type() -> None:
    component = _component()

    apply_extras(
        component,
        {
            "attachments": [
                "https://example.com/plain",
                {
                    "url": "https://example.com/agenda.pdf",
                    "name": "agenda.pdf",
                    "media_type": "application/pdf",
                },
            ]
        },
    )

    written = _written(component)
    assert "ATTACH:https://example.com/plain" in written
    assert (
        "ATTACH;FILENAME=agenda.pdf;FMTTYPE=application/pdf:"
        "https://example.com/agenda.pdf" in written
    )


def test_a_file_is_embedded_and_reads_back_with_its_size(tmp_path) -> None:
    file = tmp_path / "note.txt"
    file.write_bytes(b"hello world")
    component = _component()
    component.add("DTSTART", datetime(2026, 7, 6, 9, 0, tzinfo=UTC))

    apply_extras(
        component, {"attachments": [{"path": str(file), "media_type": "text/plain"}]}
    )

    written = _written(component)
    assert "ENCODING=BASE64" in written
    assert "aGVsbG8gd29ybGQ=" in written
    assert read_extras(vobject.readOne(written).vevent)["attachments"] == [
        {"size": 11, "name": "note.txt", "media_type": "text/plain"}
    ]


def test_a_file_that_is_not_there_is_refused(tmp_path) -> None:
    with pytest.raises(Refused, match="attachment_unreadable"):
        apply_extras(_component(), {"attachments": [{"path": str(tmp_path / "no")}]})


def test_attachments_read_back_and_written_again_stay_as_they_are() -> None:
    """A stored line keeps the parameters this integration does not model."""
    component = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\n"
        "UID:e-1\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20260706T090000Z\r\n"
        "ATTACH;FMTTYPE=application/pdf;MANAGED-ID=m1:https://example.com/a.pdf\r\n"
        "ATTACH;ENCODING=BASE64;FILENAME=n.txt;VALUE=BINARY:aGVsbG8gd29ybGQ=\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    ).walk("VEVENT")[0]
    read = read_extras(vobject.readOne(_written(component)).vevent)["attachments"]

    apply_extras(component, {"attachments": read})

    written = _written(component)
    assert "MANAGED-ID=m1" in written
    assert "FILENAME=n.txt;VALUE=BINARY:aGVsbG8gd29ybGQ=" in written
    assert written.count("ATTACH") == 2


def test_an_embedded_file_no_longer_named_is_dropped() -> None:
    component = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\n"
        "UID:e-1\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20260706T090000Z\r\n"
        "ATTACH;ENCODING=BASE64;VALUE=BINARY;FILENAME=n.txt:aGVsbG8gd29ybGQ=\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    ).walk("VEVENT")[0]

    apply_extras(component, {"attachments": ["https://example.com/a.pdf"]})

    written = _written(component)
    assert "BINARY" not in written
    assert "ATTACH:https://example.com/a.pdf" in written


def test_an_embedded_file_the_item_does_not_hold_is_refused() -> None:
    with pytest.raises(Refused, match="attachment_not_found"):
        apply_extras(_component(), {"attachments": [{"name": "gone.txt"}]})


def test_clearing_alarms_removes_every_valarm() -> None:
    component = _component()
    apply_extras(component, {"alarms": [15]})

    apply_extras(component, {"alarms": []})

    assert "BEGIN:VALARM" not in _written(component)


def test_a_round_trip_survives_both_libraries() -> None:
    component = _component()
    component.add("DTSTART", datetime(2026, 7, 6, 9, 0, tzinfo=UTC))
    apply_extras(
        component,
        {
            "url": "https://meet.example.com/x",
            "categories": ["work"],
            "status": "TENTATIVE",
            "priority": 5,
            "alarms": [10],
            "attendees": [{"email": "ann@example.com", "name": "Ann"}],
        },
    )

    back = read_extras(vobject.readOne(_written(component)).vevent)

    assert back["url"] == "https://meet.example.com/x"
    assert back["categories"] == ["work"]
    assert back["status"] == "TENTATIVE"
    assert back["priority"] == 5
    assert back["alarms"] == [
        {"minutes_before": 10, "action": "DISPLAY", "description": "Reminder"}
    ]
    # Writing fills in the parameters RFC 5545 wants, so they come back too.
    assert back["attendees"] == [
        {
            "email": "ann@example.com",
            "name": "Ann",
            "status": "NEEDS-ACTION",
            "role": "REQ-PARTICIPANT",
        }
    ]


def test_an_attendee_who_stays_keeps_what_the_server_recorded() -> None:
    component = _component()
    component.add(
        "ATTENDEE",
        _held_attendee("mailto:ann@example.com", PARTSTAT="ACCEPTED", CUTYPE="GROUP"),
        encode=False,
    )

    apply_extras(
        component, {"attendees": [{"email": "ann@example.com", "name": "Ann Meier"}]}
    )

    written = _written(component)
    assert "PARTSTAT=ACCEPTED" in written
    assert "CUTYPE=GROUP" in written
    assert 'CN="Ann Meier"' in written


def test_a_named_status_still_overrides_the_one_on_the_server() -> None:
    component = _component()
    component.add(
        "ATTENDEE", _held_attendee("mailto:ann@example.com", PARTSTAT="ACCEPTED")
    )

    apply_extras(
        component, {"attendees": [{"email": "ann@example.com", "status": "DECLINED"}]}
    )

    assert "PARTSTAT=DECLINED" in _written(component)


def _held_attendee(address: str, **params: str):
    from icalendar import vCalAddress, vText

    held = vCalAddress(address)
    for name, value in params.items():
        held.params[name] = vText(value)
    return held


def _valarms(written: str) -> list[str]:
    return [part.split("END:VALARM")[0] for part in written.split("BEGIN:VALARM")[1:]]


def test_a_display_alarm_gets_the_description_rfc_5545_requires() -> None:
    component = _component()

    apply_extras(component, {"alarms": [{"minutes_before": 15, "action": "DISPLAY"}]})

    assert "DESCRIPTION:Reminder" in _valarms(_written(component))[0]


def test_an_audio_alarm_gets_no_description() -> None:
    component = _component()

    apply_extras(
        component,
        {
            "alarms": [
                {"minutes_before": 15, "action": "DISPLAY"},
                {"minutes_before": 30, "action": "AUDIO", "description": "ignored"},
            ]
        },
    )

    # RFC 5545 does not permit a DESCRIPTION on an AUDIO alarm.
    display, audio = _valarms(_written(component))
    assert "DESCRIPTION" in display
    assert "DESCRIPTION" not in audio


def test_an_alarm_can_hang_off_the_end_of_the_event() -> None:
    component = _component()

    apply_extras(component, {"alarms": [{"minutes_before": 5, "related": "END"}]})

    assert "RELATED=END" in _written(component)


def test_an_alarm_related_to_the_end_reads_back_as_such() -> None:
    extras = read_extras(
        _vevent(
            "BEGIN:VALARM\nACTION:DISPLAY\nDESCRIPTION:Reminder\n"
            "TRIGGER;RELATED=END:-PT5M\nEND:VALARM"
        )
    )

    assert extras["alarms"] == [
        {
            "minutes_before": 5,
            "related": "END",
            "action": "DISPLAY",
            "description": "Reminder",
        }
    ]


def test_an_address_that_already_names_a_scheme_is_left_alone() -> None:
    component = _component()

    apply_extras(
        component,
        {
            "attendees": ["mailto:iven@example.com"],
            "organizer": "mailto:boss@example.com",
        },
    )

    written = _written(component)
    assert "mailto:mailto:" not in written
    assert written.count("mailto:iven@example.com") == 1
    assert "ORGANIZER:mailto:boss@example.com" in written


def test_a_sub_minute_alarm_still_reads_as_one_minute_before() -> None:
    event = _vevent(
        "BEGIN:VALARM\nACTION:DISPLAY\nDESCRIPTION:x\nTRIGGER:-PT90S\nEND:VALARM"
    )

    assert read_extras(event)["alarms"] == [
        {"minutes_before": 2, "action": "DISPLAY", "description": "x"}
    ]


def test_an_address_is_compared_without_its_scheme_or_case() -> None:
    from custom_components.ha_caldav.extras import comparable_address

    assert comparable_address(" MailTo:User@Example.com ") == "user@example.com"


def test_clearing_the_categories_removes_the_property() -> None:
    component = _component()
    apply_extras(component, {"categories": ["work"]})

    apply_extras(component, {"categories": []})

    assert "CATEGORIES" not in _written(component)


def test_categories_are_reported_without_blanks_or_padding() -> None:
    event = _vevent("CATEGORIES: work ,,home")

    assert read_extras(event)["categories"] == ["work", "home"]


def test_an_all_day_until_keeps_its_date_wherever_this_runs() -> None:
    """Google writes a DATE start with a UTC UNTIL."""
    from custom_components.ha_caldav.extras import rule_from

    document = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VEVENT\r\nUID:s\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20260706\r\n"
        "RRULE:FREQ=DAILY;UNTIL=20260731T000000Z\r\nSUMMARY:S\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    master = next(iter(document.walk("VEVENT")))

    moments = list(rule_from(master["RRULE"], master["DTSTART"].dt))

    assert moments[-1].date() == date(2026, 7, 31)
    assert len(moments) == 26


def test_a_floating_until_is_read_in_local_terms_not_in_utc() -> None:
    """RFC 5545 3.3.10 has the UNTIL of a floating series be local time too."""
    from custom_components.ha_caldav.extras import rule_from

    document = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VEVENT\r\nUID:f\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260105T200000\r\n"
        "RRULE:FREQ=WEEKLY;UNTIL=20260202T190000Z\r\nSUMMARY:F\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    master = next(iter(document.walk("VEVENT")))
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(ZoneInfo("Europe/Berlin"))
    try:
        moments = list(rule_from(master["RRULE"], master["DTSTART"].dt))
    finally:
        dt_util.set_default_time_zone(previous)

    assert moments[-1] == datetime(2026, 2, 2, 20, 0)


def test_naming_the_same_organizer_again_keeps_their_parameters() -> None:
    event = ICalEvent.from_ical(
        "BEGIN:VEVENT\r\nUID:u\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260706T090000Z\r\n"
        'ORGANIZER;CN=The Boss;SENT-BY="mailto:pa@example.com"'
        ":mailto:boss@example.com\r\nEND:VEVENT\r\n"
    )

    apply_extras(event, {"organizer": "boss@example.com"})

    assert event["ORGANIZER"].params["CN"] == "The Boss"
    assert event["ORGANIZER"].params["SENT-BY"] == "mailto:pa@example.com"


def test_a_different_organizer_does_not_inherit_the_old_parameters() -> None:
    event = ICalEvent.from_ical(
        "BEGIN:VEVENT\r\nUID:u\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260706T090000Z\r\n"
        "ORGANIZER;CN=The Boss:mailto:boss@example.com\r\nEND:VEVENT\r\n"
    )

    apply_extras(event, {"organizer": "someone@example.com"})

    assert str(event["ORGANIZER"]) == "mailto:someone@example.com"
    assert "CN" not in event["ORGANIZER"].params


def test_an_attendee_who_already_answered_is_not_asked_again() -> None:
    """RSVP=TRUE re-requests a reply, and the server relays that."""
    event = ICalEvent.from_ical(
        "BEGIN:VEVENT\r\nUID:u\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260706T090000Z\r\n"
        "ATTENDEE;PARTSTAT=ACCEPTED;CN=Iven:mailto:iven@example.com\r\n"
        "END:VEVENT\r\n"
    )

    apply_extras(
        event,
        {"attendees": [{"email": "iven@example.com", "status": "ACCEPTED"}]},
    )

    attendee = event["ATTENDEE"]
    attendee = attendee[0] if isinstance(attendee, list) else attendee
    assert "RSVP" not in attendee.params
    assert str(attendee.params["PARTSTAT"]) == "ACCEPTED"


def test_an_attendee_added_for_the_first_time_is_asked_to_reply() -> None:
    event = ICalEvent.from_ical(
        "BEGIN:VEVENT\r\nUID:u\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260706T090000Z\r\nEND:VEVENT\r\n"
    )

    apply_extras(event, {"attendees": ["new@example.com"]})

    attendee = event["ATTENDEE"]
    attendee = attendee[0] if isinstance(attendee, list) else attendee
    assert str(attendee.params["RSVP"]) == "TRUE"


def test_attendees_written_without_an_organizer_get_one() -> None:
    """RFC 5546 3 requires ORGANIZER wherever ATTENDEE appears, and sabre/dav
    answers 500 on deleting an object without one."""
    from custom_components.ha_caldav.extras import apply_extras

    component = ICalEvent()
    apply_extras(
        component,
        {"attendees": ["ada@example.com"]},
        own_address="mailto:iven@example.com",
    )

    assert str(component["ORGANIZER"]) == "mailto:iven@example.com"


def test_an_organizer_the_server_already_holds_is_not_claimed() -> None:
    from custom_components.ha_caldav.extras import apply_extras

    component = ICalEvent()
    component.add("organizer", "mailto:ada@example.com")
    apply_extras(
        component,
        {"attendees": ["bob@example.com"]},
        own_address="mailto:iven@example.com",
    )

    assert str(component["ORGANIZER"]) == "mailto:ada@example.com"


def test_an_event_without_attendees_gets_no_organizer() -> None:
    from custom_components.ha_caldav.extras import apply_extras

    component = ICalEvent()
    apply_extras(component, {"summary": "Alone"}, own_address="mailto:iven@example.com")

    assert component.get("ORGANIZER") is None


def test_an_edit_leaving_the_attendees_alone_claims_no_organizer() -> None:
    from custom_components.ha_caldav.extras import apply_extras

    component = ICalEvent()
    component.add("attendee", "mailto:ada@example.com")
    apply_extras(
        component,
        {"url": "https://example.com/notes", "categories": ["work"]},
        own_address="mailto:iven@example.com",
    )

    assert component.get("ORGANIZER") is None


def test_clearing_the_organizer_of_attendees_names_the_account() -> None:
    from custom_components.ha_caldav.extras import apply_extras

    component = ICalEvent()
    component.add("organizer", "mailto:ada@example.com")
    component.add("attendee", "mailto:bob@example.com")
    apply_extras(component, {"organizer": None}, own_address="mailto:iven@example.com")

    assert str(component["ORGANIZER"]) == "mailto:iven@example.com"


@pytest.mark.parametrize("interval", ["1", "2", "12"])
def test_an_ordinary_interval_is_accepted(interval: str) -> None:
    """Many clients write INTERVAL=1 out explicitly."""
    from custom_components.ha_caldav.extras import rule_from

    document = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VEVENT\r\nUID:i\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260706T090000Z\r\n"
        f"RRULE:FREQ=DAILY;INTERVAL={interval};COUNT=3\r\nSUMMARY:S\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    master = next(iter(document.walk("VEVENT")))

    moments = list(rule_from(master["RRULE"], master["DTSTART"].dt))

    assert len(moments) == 3
    assert moments[1] - moments[0] == timedelta(days=int(interval))


def test_a_line_break_in_the_organizer_does_not_reach_the_content_line() -> None:
    """icalendar asserts on an unescaped line break."""
    from custom_components.ha_caldav.extras import apply_extras

    component = ICalEvent()

    apply_extras(component, {"organizer": "ada@example.com\r\nEND:VEVENT"})

    lines = component.to_ical().decode("utf-8").splitlines()
    assert lines == [
        "BEGIN:VEVENT",
        "ORGANIZER:ada@example.com END:VEVENT",
        "END:VEVENT",
    ]


def test_a_line_break_in_the_url_does_not_reach_the_content_line() -> None:
    from custom_components.ha_caldav.extras import apply_extras

    component = ICalEvent()

    apply_extras(component, {"url": "https://meet.example.com/x\r\nEND:VEVENT"})

    lines = component.to_ical().decode("utf-8").splitlines()
    assert lines == [
        "BEGIN:VEVENT",
        "URL:https://meet.example.com/x END:VEVENT",
        "END:VEVENT",
    ]


def test_a_line_break_in_an_attendee_does_not_reach_the_content_line() -> None:
    """A YAML folded scalar leaves a trailing newline, and icalendar asserts on a
    line feed but writes a bare carriage return into the document."""
    from custom_components.ha_caldav.extras import apply_extras

    component = ICalEvent()

    apply_extras(component, {"attendees": ["guest@example.com\r\nEND:VEVENT"]})

    document = component.to_ical().decode("utf-8")
    lines = document.replace("\r\n ", "").splitlines()
    assert lines == [
        "BEGIN:VEVENT",
        "ATTENDEE;PARTSTAT=NEEDS-ACTION;ROLE=REQ-PARTICIPANT;RSVP=TRUE:"
        "guest@example.com END:VEVENT",
        "END:VEVENT",
    ]


def test_an_organizer_named_by_principal_url_stays_a_url() -> None:
    """RFC 6638 lets calendar-user-address-set name a principal by its url, which
    sabre/dav and Nextcloud return for an account with no mail address."""
    component = _component()

    apply_extras(
        component,
        {"attendees": ["ann@example.com"]},
        "/remote.php/dav/principals/users/iven/",
    )

    assert str(component["ORGANIZER"]) == "/remote.php/dav/principals/users/iven/"


@pytest.mark.parametrize(
    "entry",
    [
        *(f"ann@example.com{by}bob@example.com" for by in (", ", ",", "; ", " ")),
        "Bob <bob@example.com>",
    ],
)
def test_more_than_an_address_in_one_entry_is_refused(entry: str) -> None:

    with pytest.raises(Refused, match="not_an_address"):
        apply_extras(_component(), {"attendees": [entry]})


@pytest.mark.parametrize("field", ["organizer", "attendees"])
def test_a_name_without_an_address_is_refused(field: str) -> None:
    value = "Bob" if field == "organizer" else ["ann@example.com", "Bob"]

    with pytest.raises(Refused) as refusal:
        apply_extras(_component(), {field: value})

    assert refusal.value.key == "not_an_address"
    assert refusal.value.placeholders == {"value": "Bob"}


def test_an_attendee_stored_without_an_address_can_stay() -> None:
    component = _component()
    component.add("ATTENDEE", vCalAddress("Bob"), encode=False)

    apply_extras(component, {"attendees": ["Bob", "ann@example.com"]})

    assert "ATTENDEE;" in _written(component)
    assert ":Bob" in _written(component)


@pytest.mark.parametrize(
    "text",
    ["every week", "", "FREQ=WEEKLY; BYDAY=MO", "INTERVAL=2", "RRULE:FREQ=WEEKLY"],
)
def test_a_rule_that_is_none_is_named_in_the_refusal(text: str) -> None:
    with pytest.raises(Refused) as refusal:
        parse_rule(text)

    assert refusal.value.key == "invalid_rrule"
    assert refusal.value.placeholders == {"reason": text}
