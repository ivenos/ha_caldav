from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock, patch

from caldav.lib.error import DAVError, ReportError
from caldav.lib.url import URL
from conftest import RecordingClient, stored
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME, CONF_VERIFY_SSL
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import icalendar
from icalendar import Calendar as ICalCalendar
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser
import voluptuous as vol

from custom_components.ha_caldav.connection import calendar_key
from custom_components.ha_caldav.const import (
    CONF_CALENDAR_OPTIONS,
    CONF_CALENDARS,
    CONF_READ_ONLY,
    DOMAIN,
)
from custom_components.ha_caldav.coordinator import UNFILTERED, components_of
from custom_components.ha_caldav.services import (
    CREATE_JOURNAL_SCHEMA,
    DELETE_CALENDAR_SCHEMA,
    UPDATE_JOURNAL_SCHEMA,
)

ENTRY_DATA = {
    CONF_URL: "https://cloud.example.com/remote.php/dav",
    CONF_USERNAME: "iven",
    CONF_PASSWORD: "secret",
    CONF_VERIFY_SSL: True,
}

ICS = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
    "BEGIN:VEVENT\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
    "DTSTART:20260706T090000Z\r\nDTEND:20260706T100000Z\r\nSUMMARY:Standup\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)


def _calendar(name: str) -> Mock:
    calendar = Mock()
    calendar.name = name
    calendar.url = f"https://cloud.example.com/remote.php/dav/{name}"
    calendar.search.return_value = []
    return calendar


def _record_writes(calendar: Mock) -> None:
    calendar.client = RecordingClient()
    calendar.client.url = URL("https://cloud.example.com/")
    calendar.url = URL(calendar.url)


def _search_item(summary: str) -> Mock:
    item = stored(ICS.replace("Standup", summary))
    return item


async def _setup(
    hass: HomeAssistant,
    calendars: list[Mock] | None = None,
    options: dict | None = None,
):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="iven",
        data=ENTRY_DATA,
        options=options or {},
        unique_id="x",
    )
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = (
            calendars if calendars is not None else [_calendar("Personal")]
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def _managed(entry, name: str):
    return next(item for item in entry.runtime_data.calendars if item.name == name)


async def test_search_returns_the_events_that_carry_the_text(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.search.return_value = [_search_item("Dentist")]

    result = await hass.services.async_call(
        DOMAIN,
        "search_events",
        {"entity_id": "calendar.personal", "text": "dent"},
        blocking=True,
        return_response=True,
    )

    events = result["calendar.personal"]["events"]
    assert [event["summary"] for event in events] == ["Dentist"]
    assert calendar.search.call_args.kwargs == {"event": True, **UNFILTERED}


async def test_search_can_target_another_field(hass: HomeAssistant) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.search.return_value = [
        stored(ICS),
        stored(ICS.replace("SUMMARY:Standup", "SUMMARY:Trip\r\nLOCATION:Berlin")),
    ]

    result = await hass.services.async_call(
        DOMAIN,
        "search_events",
        {
            "entity_id": "calendar.personal",
            "text": "Berlin",
            "field": "location",
        },
        blocking=True,
        return_response=True,
    )

    events = result["calendar.personal"]["events"]
    assert [event["summary"] for event in events] == ["Trip"]


async def test_free_busy_flattens_the_periods(hass: HomeAssistant) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.freebusy_request.return_value = Mock(
        icalendar_instance=icalendar.Calendar.from_ical(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
            "BEGIN:VFREEBUSY\r\nDTSTART:20260706T000000Z\r\nDTEND:20260707T000000Z\r\n"
            "FREEBUSY:20260706T090000Z/20260706T100000Z\r\n"
            "FREEBUSY;FBTYPE=BUSY:20260706T140000Z/PT1H\r\n"
            "END:VFREEBUSY\r\nEND:VCALENDAR\r\n"
        )
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_free_busy",
        {
            "entity_id": "calendar.personal",
            "start": "2026-07-06 00:00:00",
            "end": "2026-07-07 00:00:00",
        },
        blocking=True,
        return_response=True,
    )

    periods = result["calendar.personal"]["periods"]
    assert len(periods) == 2
    assert periods[0]["start"].startswith("2026-07-06T09:00:00")
    assert periods[0]["end"].startswith("2026-07-06T10:00:00")
    # The second half of a period may be a duration rather than an end.
    assert periods[1]["end"].startswith("2026-07-06T15:00:00")


async def test_create_event_carries_the_extra_properties(hass: HomeAssistant) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.create_event") as create:
        await hass.services.async_call(
            DOMAIN,
            "create_event",
            {
                "entity_id": "calendar.personal",
                "summary": "Standup",
                "start_date_time": "2026-07-06 09:00:00",
                "end_date_time": "2026-07-06 10:00:00",
                "url": "https://meet.example.com/x",
                "categories": ["work"],
                "alarms": [15],
                "priority": 3,
            },
            blocking=True,
        )

    data = create.call_args.args[1]
    assert data["summary"] == "Standup"
    # The datetime selector sends a naive value, which caldav would resolve against
    # the OS timezone.
    assert data["dtstart"].tzinfo is not None
    assert data["dtstart"] == dt_util.as_local(datetime(2026, 7, 6, 9, 0))
    assert data["url"] == "https://meet.example.com/x"
    assert data["categories"] == ["work"]
    assert data["alarms"] == [15]
    assert data["priority"] == 3


async def test_update_event_only_forwards_the_named_fields(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.update_event") as update:
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "status": "CANCELLED",
            },
            blocking=True,
        )

    data = update.call_args.args[2]
    assert data == {"status": "CANCELLED"}
    assert update.call_args.args[1] == "uid-1"


@pytest.mark.parametrize(
    ("given", "forwarded"), [("Agenda", "Agenda"), ("", None), (None, None)]
)
async def test_update_event_forwards_a_description_and_clears_an_empty_one(
    hass: HomeAssistant, given: str | None, forwarded: str | None
) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.update_event") as update:
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {"entity_id": "calendar.personal", "uid": "uid-1", "description": given},
            blocking=True,
        )

    assert update.call_args.args[2] == {"description": forwarded}


async def test_update_event_forwards_the_recurrence_range(hass: HomeAssistant) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.update_event") as update:
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "summary": "Renamed",
                "recurrence_id": "2026-07-13 09:00:00+00:00",
                "recurrence_range": "THISANDFUTURE",
            },
            blocking=True,
        )

    assert update.call_args.args[3] == "2026-07-13 09:00:00+00:00"
    assert update.call_args.args[4] is True


async def test_an_occurrence_a_template_rendered_empty_edits_the_series(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.update_event") as update:
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "summary": "Renamed",
                "recurrence_id": "",
                "recurrence_range": "",
            },
            blocking=True,
        )

    assert update.call_args.args[3] is None
    assert update.call_args.args[4] is False


async def test_delete_event_removes_the_whole_series_by_default(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.delete_event") as delete:
        await hass.services.async_call(
            DOMAIN,
            "delete_event",
            {"entity_id": "calendar.personal", "uid": "uid-1"},
            blocking=True,
        )

    assert delete.call_args.args[1:] == ("uid-1", None, False)


async def test_delete_event_forwards_the_occurrence_and_its_range(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.delete_event") as delete:
        await hass.services.async_call(
            DOMAIN,
            "delete_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "recurrence_id": "2026-07-13 09:00:00+00:00",
                "recurrence_range": "thisandfuture",
            },
            blocking=True,
        )

    assert delete.call_args.args[1:] == ("uid-1", "2026-07-13 09:00:00+00:00", True)


@pytest.mark.parametrize(
    ("action", "fields"),
    [("update_event", {"summary": "Renamed"}), ("delete_event", {})],
)
async def test_an_action_is_not_held_to_an_etag_the_calendar_cached(
    hass: HomeAssistant, action: str, fields: dict
) -> None:
    await _setup(hass)
    entity = hass.data["entity_components"]["calendar"].get_entity("calendar.personal")
    entity.coordinator.etags = {"uid-1": '"read by the panel"'}

    with patch(f"custom_components.ha_caldav.calendar.{action}") as write:
        await hass.services.async_call(
            DOMAIN,
            action,
            {"entity_id": "calendar.personal", "uid": "uid-1", **fields},
            blocking=True,
        )

    assert write.call_args.kwargs["expected_etag"] is None
    assert "uid-1" not in entity.coordinator.etags


async def test_a_delete_with_a_range_but_no_occurrence_deletes_nothing(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with (
        patch("custom_components.ha_caldav.calendar.delete_event") as delete,
        pytest.raises(vol.Invalid),
    ):
        await hass.services.async_call(
            DOMAIN,
            "delete_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "recurrence_range": "THISANDFUTURE",
            },
            blocking=True,
        )

    assert delete.call_count == 0


async def test_move_event_writes_to_the_target_and_refreshes_it(
    hass: HomeAssistant,
) -> None:
    source, target = _calendar("Personal"), _calendar("Work")
    entry = await _setup(hass, [source, target])

    with (
        patch("custom_components.ha_caldav.services.move_event") as move,
        patch.object(_managed(entry, "Work").coordinator, "async_refresh") as refresh,
    ):
        await hass.services.async_call(
            DOMAIN,
            "move_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "target_entity_id": "calendar.work",
            },
            blocking=True,
        )

    assert move.call_args.args[0] is source
    assert move.call_args.args[1] is target
    assert move.call_args.args[2] == "uid-1"
    assert move.call_args.args[3] is False
    refresh.assert_called_once()


async def test_move_to_something_that_is_not_ours_is_rejected(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "move_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "target_entity_id": "calendar.somewhere_else",
            },
            blocking=True,
        )

    assert refusal.value.translation_key == "unknown_target"


async def test_export_returns_the_document(hass: HomeAssistant) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])

    with patch(
        "custom_components.ha_caldav.services.export_ics", return_value=ICS
    ) as export:
        result = await hass.services.async_call(
            DOMAIN,
            "export_ics",
            {"entity_id": "calendar.personal", "uid": "uid-1"},
            blocking=True,
            return_response=True,
        )

    assert result["calendar.personal"]["ics"] == ICS
    assert export.call_args.args[1] == "uid-1"


async def test_a_uid_a_template_rendered_empty_exports_the_whole_calendar(
    hass: HomeAssistant,
) -> None:
    await _setup(hass, [_calendar("Personal")])

    with patch(
        "custom_components.ha_caldav.services.export_ics", return_value=ICS
    ) as export:
        await hass.services.async_call(
            DOMAIN,
            "export_ics",
            {"entity_id": "calendar.personal", "uid": ""},
            blocking=True,
            return_response=True,
        )

    assert export.call_args.args[1] is None


async def test_import_forwards_the_document(hass: HomeAssistant) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.services.import_ics") as importer:
        await hass.services.async_call(
            DOMAIN,
            "import_ics",
            {"entity_id": "calendar.personal", "ics": ICS},
            blocking=True,
        )

    assert importer.call_args.args[1] == ICS


async def test_setting_a_color_refreshes_the_color_poller(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    entry = await _setup(hass, [calendar])

    with (
        patch("custom_components.ha_caldav.services.set_calendar_color") as setter,
        patch.object(entry.runtime_data.colors, "async_request_refresh") as refresh,
    ):
        await hass.services.async_call(
            DOMAIN,
            "set_calendar_color",
            {"entity_id": "calendar.personal", "color": "#00679e"},
            blocking=True,
        )

    assert setter.call_args.args[0] is calendar
    assert setter.call_args.args[1] == "#00679e"
    refresh.assert_called_once()


async def test_invitation_needs_a_scheduling_server(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    assert entry.runtime_data.address_set == []

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "respond_to_invitation",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "response": "accept",
            },
            blocking=True,
        )

    assert refusal.value.translation_key == "no_scheduling"


async def test_invitation_maps_the_response_onto_a_partstat(
    hass: HomeAssistant,
) -> None:
    entry = await _setup(hass)
    entry.runtime_data.address_set = ["mailto:iven@example.com"]

    with patch("custom_components.ha_caldav.services.respond_to_invitation") as respond:
        await hass.services.async_call(
            DOMAIN,
            "respond_to_invitation",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "response": "decline",
            },
            blocking=True,
        )

    assert respond.call_args.args[2] == "DECLINED"
    assert respond.call_args.args[3] == ["mailto:iven@example.com"]


async def test_create_calendar_reloads_the_account(hass: HomeAssistant) -> None:
    entry = await _setup(hass)

    with (
        patch("custom_components.ha_caldav.services.create_calendar") as create,
        patch.object(hass.config_entries, "async_reload", return_value=True) as reload,
    ):
        await hass.services.async_call(
            DOMAIN,
            "create_calendar",
            {
                "config_entry_id": entry.entry_id,
                "name": "Holidays",
                "components": ["VEVENT"],
            },
            blocking=True,
        )

    assert create.call_args.args[1] == "Holidays"
    assert create.call_args.args[2] == ["VEVENT"]
    reload.assert_called_once_with(entry.entry_id)


async def test_a_new_calendar_needs_a_name(hass: HomeAssistant) -> None:
    entry = await _setup(hass)

    with (
        patch("custom_components.ha_caldav.services.create_calendar") as create,
        pytest.raises(vol.Invalid),
    ):
        await hass.services.async_call(
            DOMAIN,
            "create_calendar",
            {"config_entry_id": entry.entry_id, "name": ""},
            blocking=True,
        )

    create.assert_not_called()


async def test_a_name_of_only_spaces_is_no_name(hass: HomeAssistant) -> None:
    entry = await _setup(hass)

    with (
        patch("custom_components.ha_caldav.services.create_calendar") as create,
        pytest.raises(vol.Invalid),
    ):
        await hass.services.async_call(
            DOMAIN,
            "create_calendar",
            {"config_entry_id": entry.entry_id, "name": "   "},
            blocking=True,
        )

    create.assert_not_called()


async def test_a_read_only_account_gets_no_new_calendar(hass: HomeAssistant) -> None:
    entry = await _setup(hass, options={CONF_READ_ONLY: True})

    with (
        patch("custom_components.ha_caldav.services.create_calendar") as create,
        pytest.raises(ServiceValidationError) as refusal,
    ):
        await hass.services.async_call(
            DOMAIN,
            "create_calendar",
            {"config_entry_id": entry.entry_id, "name": "Holidays"},
            blocking=True,
        )

    assert refusal.value.translation_key == "read_only"
    create.assert_not_called()


async def test_a_new_calendar_is_added_to_an_explicit_selection(
    hass: HomeAssistant,
) -> None:
    entry = await _setup(hass, options={CONF_CALENDARS: ["Personal"]})

    with (
        patch("custom_components.ha_caldav.services.create_calendar") as create,
        patch("custom_components.ha_caldav.caldav.DAVClient") as client,
    ):
        create.return_value.url = "https://dav.example.com/remote.php/dav/Holidays/"
        client.return_value.principal.return_value.calendars.return_value = []
        await hass.services.async_call(
            DOMAIN,
            "create_calendar",
            {"config_entry_id": entry.entry_id, "name": "Holidays"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert entry.options[CONF_CALENDARS] == [
        "/remote.php/dav/Personal",
        "/remote.php/dav/Holidays",
    ]


async def test_deleting_a_calendar_removes_it_and_its_entities(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    entry = await _setup(hass, [calendar])
    registry = er.async_get(hass)
    assert registry.async_get("calendar.personal") is not None

    with (
        patch("custom_components.ha_caldav.services.delete_calendar") as delete,
        patch("custom_components.ha_caldav.caldav.DAVClient") as client,
    ):
        client.return_value.principal.return_value.calendars.return_value = []
        await hass.services.async_call(
            DOMAIN,
            "delete_calendar",
            {"config_entry_id": entry.entry_id, "name": "Personal"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert delete.call_args.args[0] is calendar
    assert registry.async_get("calendar.personal") is None
    assert registry.async_get("todo.personal") is None


async def test_deleting_a_calendar_by_a_name_a_template_left_a_space_on_finds_it(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    entry = await _setup(hass, [calendar])

    with (
        patch("custom_components.ha_caldav.services.delete_calendar") as delete,
        patch("custom_components.ha_caldav.caldav.DAVClient") as client,
    ):
        client.return_value.principal.return_value.calendars.return_value = []
        await hass.services.async_call(
            DOMAIN,
            "delete_calendar",
            {"config_entry_id": entry.entry_id, "name": " Personal "},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert delete.call_args.args[0] is calendar


@pytest.mark.parametrize(
    "names",
    [("Personal ",), ("Personal", "Personal ")],
    ids=["alone", "beside_one_without_the_space"],
)
async def test_a_calendar_whose_own_name_ends_in_a_space_is_deleted_by_that_name(
    hass: HomeAssistant, names: tuple[str, ...]
) -> None:
    calendars = [_calendar(name) for name in names]
    calendars[-1].url = "https://cloud.example.com/remote.php/dav/spaced"
    entry = await _setup(hass, calendars)

    with (
        patch("custom_components.ha_caldav.services.delete_calendar") as delete,
        patch("custom_components.ha_caldav.caldav.DAVClient") as client,
    ):
        client.return_value.principal.return_value.calendars.return_value = []
        await hass.services.async_call(
            DOMAIN,
            "delete_calendar",
            {"config_entry_id": entry.entry_id, "name": "Personal "},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert delete.call_args.args[0] is calendars[-1]


@pytest.mark.parametrize(
    ("names", "named"),
    [(("Personal", "Personal"), "Personal"), (("Personal", "Personal "), " Personal")],
    ids=["same_name", "same_name_without_spaces"],
)
async def test_deleting_an_ambiguous_calendar_is_refused(
    hass: HomeAssistant, names: tuple[str, str], named: str
) -> None:
    first, second = (_calendar(name) for name in names)
    second.url = "https://cloud.example.com/remote.php/dav/Personal-2"
    entry = await _setup(hass, [first, second])

    with (
        patch("custom_components.ha_caldav.services.delete_calendar") as delete,
        pytest.raises(ServiceValidationError) as refusal,
    ):
        await hass.services.async_call(
            DOMAIN,
            "delete_calendar",
            {"config_entry_id": entry.entry_id, "name": named},
            blocking=True,
        )

    assert refusal.value.translation_key == "ambiguous_calendar"
    delete.assert_not_called()


async def test_deleting_a_delegated_calendar_is_refused(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    _managed(entry, "Personal").addresses = ["mailto:boss@example.com"]

    with (
        patch("custom_components.ha_caldav.services.delete_calendar") as delete,
        pytest.raises(ServiceValidationError) as refusal,
    ):
        await hass.services.async_call(
            DOMAIN,
            "delete_calendar",
            {"config_entry_id": entry.entry_id, "name": "Personal"},
            blocking=True,
        )

    assert refusal.value.translation_key == "delegated_calendar"
    delete.assert_not_called()


async def test_deleting_a_calendar_that_is_not_there_is_rejected(
    hass: HomeAssistant,
) -> None:
    entry = await _setup(hass)

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "delete_calendar",
            {"config_entry_id": entry.entry_id, "name": "Nope"},
            blocking=True,
        )

    assert refusal.value.translation_key == "unknown_calendar"


async def test_an_unknown_account_is_rejected(hass: HomeAssistant) -> None:
    await _setup(hass)

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "create_calendar",
            {"config_entry_id": "nope", "name": "Holidays"},
            blocking=True,
        )

    assert refusal.value.translation_key == "unknown_account"


async def test_an_account_of_another_integration_is_rejected(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)
    other = MockConfigEntry(domain="local_calendar", state=ConfigEntryState.LOADED)
    other.add_to_hass(hass)

    with (
        patch("custom_components.ha_caldav.services.create_calendar") as create,
        pytest.raises(ServiceValidationError) as refusal,
    ):
        await hass.services.async_call(
            DOMAIN,
            "create_calendar",
            {"config_entry_id": other.entry_id, "name": "Holidays"},
            blocking=True,
        )

    assert refusal.value.translation_key == "unknown_account"
    create.assert_not_called()


async def test_a_server_error_becomes_a_home_assistant_error(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.search.side_effect = DAVError(
        "500 Server Error at 'https://cloud.example.com/dav/iven/personal/'"
    )

    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            DOMAIN,
            "search_events",
            {"entity_id": "calendar.personal", "text": "x"},
            blocking=True,
            return_response=True,
        )

    # The collection url carries the account name.
    assert "cloud.example.com" not in str(raised.value)


async def test_the_search_window_reaches_past_both_ends_for_times_without_a_zone(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    start = datetime.now(UTC).replace(microsecond=0)

    await hass.services.async_call(
        DOMAIN,
        "search_events",
        {
            "entity_id": "calendar.personal",
            "text": "x",
            "start": start.isoformat(),
            "end": (start + timedelta(days=1)).isoformat(),
        },
        blocking=True,
        return_response=True,
    )

    asked = calendar.search.call_args.kwargs["start"]
    assert asked == start - timedelta(days=35, hours=14)
    assert calendar.search.call_args.kwargs["end"] == start + timedelta(hours=38)


async def test_a_search_leaves_out_what_the_server_sent_from_outside_the_window(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    start = datetime(2026, 7, 6, tzinfo=UTC)

    def at(summary: str, moment: datetime):
        end = moment + timedelta(hours=1)
        return stored(
            "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\nBEGIN:VEVENT\n"
            f"UID:{summary}\nDTSTAMP:20260101T000000Z\n"
            f"DTSTART:{moment:%Y%m%dT%H%M%S}Z\nDTEND:{end:%Y%m%dT%H%M%S}Z\n"
            f"SUMMARY:{summary}\nEND:VEVENT\nEND:VCALENDAR\n"
        )

    calendar.search.return_value = [
        at("Before", start - timedelta(hours=3)),
        at("Inside", start + timedelta(hours=9)),
        at("After", start + timedelta(days=1, hours=2)),
    ]

    result = await hass.services.async_call(
        DOMAIN,
        "search_events",
        {
            "entity_id": "calendar.personal",
            "start": start.isoformat(),
            "end": (start + timedelta(days=1)).isoformat(),
        },
        blocking=True,
        return_response=True,
    )

    events = result["calendar.personal"]["events"]
    assert [event["summary"] for event in events] == ["Inside"]


async def test_an_all_day_event_keeps_its_date_value_type(hass: HomeAssistant) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.create_event") as create:
        await hass.services.async_call(
            DOMAIN,
            "create_event",
            {
                "entity_id": "calendar.personal",
                "summary": "Holiday",
                "start_date": "2026-07-06",
                "end_date": "2026-07-07",
            },
            blocking=True,
        )

    data = create.call_args.args[1]
    assert not isinstance(data["dtstart"], datetime)
    assert data["dtstart"] == date(2026, 7, 6)


async def test_a_start_cannot_be_given_as_a_date_and_a_time_at_once(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "create_event",
            {
                "entity_id": "calendar.personal",
                "summary": "Ambiguous",
                "start_date": "2026-07-06",
                "start_date_time": "2026-07-06 09:00:00",
                "end_date": "2026-07-07",
            },
            blocking=True,
        )


async def test_an_event_needs_a_start_and_an_end(hass: HomeAssistant) -> None:
    await _setup(hass)

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "create_event",
            {
                "entity_id": "calendar.personal",
                "summary": "Open ended",
                "start_date_time": "2026-07-06 09:00:00",
            },
            blocking=True,
        )


async def test_an_all_day_field_refuses_a_value_carrying_a_time(
    hass: HomeAssistant,
) -> None:
    """cv.date takes a datetime unchanged, datetime being a subclass of date."""
    await _setup(hass)

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "create_event",
            {
                "entity_id": "calendar.personal",
                "summary": "Holiday",
                "start_date": datetime(2026, 7, 6, 9, 0),
                "end_date": date(2026, 7, 7),
            },
            blocking=True,
        )


async def test_a_date_paired_with_a_datetime_is_refused(hass: HomeAssistant) -> None:
    await _setup(hass)

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "create_event",
            {
                "entity_id": "calendar.personal",
                "summary": "Broken",
                "start_date": "2026-07-06",
                "end_date_time": "2026-07-06 10:00:00",
            },
            blocking=True,
        )

    assert refusal.value.translation_key == "mixed_time_types"


async def test_a_misspelled_recurrence_range_is_refused(hass: HomeAssistant) -> None:
    await _setup(hass)

    with pytest.raises(vol.Invalid, match="recurrence_range"):
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "summary": "Renamed",
                "recurrence_id": "2026-07-13 09:00:00+00:00",
                "recurrence_range": "this_and_future",
            },
            blocking=True,
        )


async def test_a_read_only_calendar_refuses_every_write_service(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar], options={CONF_READ_ONLY: True})

    for service, data in (
        (
            "create_event",
            {
                "summary": "x",
                "start_date_time": "2026-07-06 09:00:00",
                "end_date_time": "2026-07-06 10:00:00",
            },
        ),
        ("update_event", {"uid": "uid-1", "summary": "x"}),
        ("delete_event", {"uid": "uid-1"}),
        ("import_ics", {"ics": ICS}),
        ("set_calendar_color", {"color": "#00679e"}),
        ("share_calendar", {"user": "ann"}),
        ("unshare_calendar", {"user": "ann"}),
        ("move_event", {"uid": "uid-1", "target_entity_id": "calendar.personal"}),
        ("respond_to_invitation", {"uid": "uid-1", "response": "accept"}),
        ("create_journal", {"summary": "x"}),
        ("update_journal", {"uid": "note-1", "summary": "x"}),
        ("delete_journal", {"uid": "note-1"}),
    ):
        with pytest.raises(ServiceValidationError) as refusal:
            await hass.services.async_call(
                DOMAIN,
                service,
                {"entity_id": "calendar.personal", **data},
                blocking=True,
            )
        assert refusal.value.translation_key == "read_only", service


async def test_moving_into_a_read_only_calendar_is_refused(
    hass: HomeAssistant,
) -> None:
    source, target = _calendar("Personal"), _calendar("Work")
    await _setup(
        hass,
        [source, target],
        options={
            CONF_CALENDAR_OPTIONS: {calendar_key(target.url): {CONF_READ_ONLY: True}}
        },
    )

    with (
        patch("custom_components.ha_caldav.services.move_event") as move,
        pytest.raises(ServiceValidationError) as refusal,
    ):
        await hass.services.async_call(
            DOMAIN,
            "move_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "target_entity_id": "calendar.work",
            },
            blocking=True,
        )

    assert refusal.value.translation_key == "read_only"
    move.assert_not_called()


async def test_an_unloaded_account_is_rejected(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    # Reaching runtime_data on an unloaded entry raises AttributeError instead.
    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "create_calendar",
            {"config_entry_id": entry.entry_id, "name": "Holidays"},
            blocking=True,
        )

    assert refusal.value.translation_key == "unknown_account"


async def test_pushing_a_color_makes_the_entity_follow_the_server_again(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    entity = hass.data["entity_components"]["calendar"].get_entity("calendar.personal")
    entity._picked = True

    await hass.services.async_call(
        DOMAIN,
        "set_calendar_color",
        {"entity_id": "calendar.personal", "color": "#123456"},
        blocking=True,
    )

    assert entity._picked is False
    assert calendar.set_properties.call_count == 1


async def test_a_color_set_on_the_to_do_list_makes_the_calendar_follow_the_server(
    hass: HomeAssistant,
) -> None:
    """Core hands an action its entities in no fixed order, so a call on both may
    run for the list alone."""
    await _setup(hass, [_calendar("Personal")])
    entity = hass.data["entity_components"]["calendar"].get_entity("calendar.personal")
    entity._picked = True

    await hass.services.async_call(
        DOMAIN,
        "set_calendar_color",
        {"entity_id": "todo.personal", "color": "#123456"},
        blocking=True,
    )

    assert entity._picked is False


async def test_an_event_that_ends_before_it_starts_is_refused(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with (
        patch("custom_components.ha_caldav.calendar.create_event") as create,
        pytest.raises(ServiceValidationError) as refusal,
    ):
        await hass.services.async_call(
            DOMAIN,
            "create_event",
            {
                "entity_id": "calendar.personal",
                "summary": "Backwards",
                "start_date_time": "2026-07-06 10:00:00",
                "end_date_time": "2026-07-06 09:00:00",
            },
            blocking=True,
        )

    assert refusal.value.translation_key == "end_before_start"
    assert create.call_count == 0


async def test_move_to_another_integrations_calendar_is_rejected(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)
    foreign = MockConfigEntry(domain="google", unique_id="google-1")
    foreign.add_to_hass(hass)
    foreign.mock_state(hass, ConfigEntryState.LOADED)
    er.async_get(hass).async_get_or_create(
        "calendar",
        "google",
        "some-google-id",
        suggested_object_id="google_work",
        config_entry=foreign,
    )

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "move_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "target_entity_id": "calendar.google_work",
            },
            blocking=True,
        )

    assert refusal.value.translation_key == "unknown_target"
    # Teardown unloads every loaded entry, and nothing set this one up.
    foreign.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def test_a_move_refreshes_the_calendar_it_came_from(
    hass: HomeAssistant,
) -> None:
    source, target = _calendar("Personal"), _calendar("Work")
    entry = await _setup(hass, [source, target])

    with (
        patch("custom_components.ha_caldav.services.move_event"),
        patch.object(
            _managed(entry, "Personal").coordinator, "async_refresh"
        ) as refresh,
    ):
        await hass.services.async_call(
            DOMAIN,
            "move_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "target_entity_id": "calendar.work",
            },
            blocking=True,
        )

    refresh.assert_called_once()


async def test_a_free_busy_answer_the_library_cannot_read_is_reported(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    calendar.freebusy_request.return_value = Mock(spec=[])
    await _setup(hass, [calendar])

    with pytest.raises(HomeAssistantError) as failure:
        await hass.services.async_call(
            DOMAIN,
            "get_free_busy",
            {
                "entity_id": "calendar.personal",
                "start": "2026-07-06 00:00:00",
                "end": "2026-07-07 00:00:00",
            },
            blocking=True,
            return_response=True,
        )

    assert failure.value.translation_key == "server_error"


async def test_create_event_forwards_the_recurrence_rule(hass: HomeAssistant) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.create_event") as create:
        await hass.services.async_call(
            DOMAIN,
            "create_event",
            {
                "entity_id": "calendar.personal",
                "summary": "Standup",
                "start_date_time": "2026-07-06 09:00:00",
                "end_date_time": "2026-07-06 10:00:00",
                "rrule": "FREQ=WEEKLY;BYDAY=MO",
            },
            blocking=True,
        )

    assert create.call_args.args[1]["rrule"] == "FREQ=WEEKLY;BYDAY=MO"


async def test_update_event_forwards_the_recurrence_rule(hass: HomeAssistant) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.update_event") as update:
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "rrule": "FREQ=DAILY",
            },
            blocking=True,
        )

    assert update.call_args.args[2] == {"rrule": "FREQ=DAILY"}


async def test_an_empty_rule_is_how_a_recurrence_is_removed(
    hass: HomeAssistant,
) -> None:
    # Expanding strips RRULE from what the frontend echoes back.
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.update_event") as update:
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {"entity_id": "calendar.personal", "uid": "uid-1", "rrule": ""},
            blocking=True,
        )

    assert update.call_args.args[2] == {"rrule": ""}


async def test_moving_into_a_calendar_the_caller_may_not_control_is_refused(
    hass: HomeAssistant,
) -> None:
    """Home Assistant checks POLICY_CONTROL for entities named in a target, not for
    one named in a field like target_entity_id."""
    from homeassistant.auth.permissions import PolicyPermissions
    from homeassistant.exceptions import Unauthorized

    await _setup(hass, [_calendar("Personal"), _calendar("Private")])
    user = MockUser()
    user.add_to_hass(hass)
    user.permissions = PolicyPermissions(
        {"entities": {"entity_ids": {"calendar.personal": True}}}, user.id
    )

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "move_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "target_entity_id": "calendar.private",
            },
            blocking=True,
            context=Context(user_id=user.id),
        )


async def test_a_caller_who_may_control_both_calendars_moves_the_event(
    hass: HomeAssistant,
) -> None:
    from homeassistant.auth.permissions import PolicyPermissions

    await _setup(hass, [_calendar("Personal"), _calendar("Private")])
    user = MockUser()
    user.add_to_hass(hass)
    user.permissions = PolicyPermissions(
        {
            "entities": {
                "entity_ids": {"calendar.personal": True, "calendar.private": True}
            }
        },
        user.id,
    )

    with patch("custom_components.ha_caldav.services.move_event") as move:
        await hass.services.async_call(
            DOMAIN,
            "move_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "target_entity_id": "calendar.private",
            },
            blocking=True,
            context=Context(user_id=user.id),
        )

    move.assert_called_once()


def test_an_event_that_ends_when_it_starts_is_refused() -> None:
    """end_date reads as "the last day", and that pair is invalid per RFC 5545."""
    from custom_components.ha_caldav.services import _check_span

    with pytest.raises(ServiceValidationError):
        _check_span(date(2026, 8, 6), date(2026, 8, 6))


def test_a_window_that_ends_before_it_starts_is_refused() -> None:
    """A server answers a backwards window with nothing."""
    from custom_components.ha_caldav.services import _check_window

    with pytest.raises(ServiceValidationError):
        _check_window(
            datetime(2026, 8, 7, tzinfo=UTC), datetime(2026, 8, 6, tzinfo=UTC)
        )
    _check_window(None, None)


def test_an_update_naming_nothing_but_a_uid_is_refused() -> None:
    from custom_components.ha_caldav.services import UPDATE_EVENT_SCHEMA

    with pytest.raises(vol.Invalid):
        UPDATE_EVENT_SCHEMA({"entity_id": "calendar.x", "uid": "uid-1"})

    UPDATE_EVENT_SCHEMA({"entity_id": "calendar.x", "uid": "uid-1", "summary": "New"})


def test_a_color_the_read_path_could_not_recognize_is_refused() -> None:
    import voluptuous as voluptuous_schema

    from custom_components.ha_caldav.const import ATTR_COLOR
    from custom_components.ha_caldav.services import COLOR_SCHEMA

    schema = voluptuous_schema.Schema(COLOR_SCHEMA)
    schema({ATTR_COLOR: "#00679e"})

    with pytest.raises(voluptuous_schema.Invalid):
        schema({ATTR_COLOR: "banana"})


async def test_replying_to_an_invitation_clears_the_events_etag(
    hass: HomeAssistant,
) -> None:
    """The reply is a PUT, and the refresh behind it is debounced."""
    entry = await _setup(hass)
    entity = hass.data["entity_components"]["calendar"].get_entity("calendar.personal")
    entity.coordinator.etags = {"uid-1": '"e"'}
    entry.runtime_data.address_set = ["mailto:iven@example.com"]

    with patch("custom_components.ha_caldav.services.respond_to_invitation"):
        await hass.services.async_call(
            DOMAIN,
            "respond_to_invitation",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "response": "accept",
            },
            blocking=True,
        )

    assert "uid-1" not in entity.coordinator.etags


async def test_deleting_a_calendar_takes_its_key_out_of_the_selection(
    hass: HomeAssistant,
) -> None:
    entry = await _setup(
        hass,
        [_calendar("Personal"), _calendar("Work")],
        options={CONF_CALENDARS: ["/remote.php/dav/Personal", "/remote.php/dav/Work"]},
    )

    with (
        patch("custom_components.ha_caldav.services.delete_calendar"),
        patch("custom_components.ha_caldav.caldav.DAVClient") as client,
    ):
        client.return_value.principal.return_value.calendars.return_value = [
            _calendar("Work")
        ]
        await hass.services.async_call(
            DOMAIN,
            "delete_calendar",
            {"config_entry_id": entry.entry_id, "name": "Personal"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert entry.options[CONF_CALENDARS] == ["/remote.php/dav/Work"]


async def test_the_only_selected_calendar_is_not_deleted(hass: HomeAssistant) -> None:
    """With the selection empty, every other calendar of the account would load."""
    entry = await _setup(
        hass,
        [_calendar("Personal"), _calendar("Work")],
        options={CONF_CALENDARS: ["/remote.php/dav/Personal"]},
    )

    with (
        patch("custom_components.ha_caldav.services.delete_calendar") as delete,
        pytest.raises(ServiceValidationError) as refusal,
    ):
        await hass.services.async_call(
            DOMAIN,
            "delete_calendar",
            {"config_entry_id": entry.entry_id, "name": "Personal"},
            blocking=True,
        )

    assert refusal.value.translation_key == "last_selected_calendar"
    delete.assert_not_called()


async def test_a_move_between_two_accounts_sharing_a_path_is_allowed(
    hass: HomeAssistant,
) -> None:
    here = _calendar("Personal")
    await _setup(hass, [here])

    there = Mock()
    there.name = "Personal"
    there.url = "https://nc.work.example/remote.php/dav/Personal"
    there.search.return_value = []
    other = MockConfigEntry(
        domain=DOMAIN,
        title="work",
        data={**ENTRY_DATA, CONF_URL: "https://nc.work.example/remote.php/dav"},
        unique_id="y",
    )
    other.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [there]
        await hass.config_entries.async_setup(other.entry_id)
        await hass.async_block_till_done()

    with patch("custom_components.ha_caldav.services.move_event") as move:
        await hass.services.async_call(
            DOMAIN,
            "move_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "target_entity_id": "calendar.personal_2",
            },
            blocking=True,
        )

    assert move.call_args.args[1] is there


async def test_a_search_is_read_off_the_event_loop(hass: HomeAssistant) -> None:
    """vobject parses an item the first time its components are asked for."""
    import threading

    from custom_components.ha_caldav import services

    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    seen: list[str] = []
    original = services._found_events

    def record(*args):
        seen.append(threading.current_thread().name)
        return original(*args)

    with patch.object(services, "_found_events", record):
        await hass.services.async_call(
            DOMAIN,
            "search_events",
            {"entity_id": "calendar.personal", "text": "standup"},
            blocking=True,
            return_response=True,
        )

    assert seen and all(name != threading.main_thread().name for name in seen)


async def test_a_window_that_starts_and_ends_at_the_same_moment_is_allowed(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.freebusy_request.return_value = Mock(
        icalendar_instance=ICalCalendar.from_ical(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
            "BEGIN:VFREEBUSY\r\nEND:VFREEBUSY\r\nEND:VCALENDAR\r\n"
        )
    )
    moment = "2026-07-06 09:00:00"

    response = await hass.services.async_call(
        DOMAIN,
        "get_free_busy",
        {"entity_id": "calendar.personal", "start": moment, "end": moment},
        blocking=True,
        return_response=True,
    )

    assert response == {"calendar.personal": {"periods": []}}


async def test_a_target_named_by_a_user_who_no_longer_exists_is_refused(
    hass: HomeAssistant,
) -> None:
    """Core refuses a call from a user who no longer exists before the service runs."""
    from homeassistant.core import Context
    from homeassistant.exceptions import UnknownUser

    from custom_components.ha_caldav.services import _async_check_control

    await _setup(hass)
    entity = hass.data["entity_components"]["calendar"].get_entity("calendar.personal")
    call = Mock(context=Context(user_id="nobody-by-that-id"))

    with pytest.raises(UnknownUser):
        await _async_check_control(entity, call, "calendar.work")


@pytest.mark.parametrize(
    ("field", "sent", "written"),
    [
        ("status", "tentative", "TENTATIVE"),
        ("transparency", "transparent", "TRANSPARENT"),
        ("classification", "confidential", "CONFIDENTIAL"),
    ],
)
async def test_a_lowercase_option_reaches_the_write_path_as_its_rfc_name(
    hass: HomeAssistant, field: str, sent: str, written: str
) -> None:
    """hassfest holds a selector's option keys to [a-z0-9-_]+, so the picker cannot
    offer OPAQUE or THISANDFUTURE as the value itself."""
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.create_event") as create:
        await hass.services.async_call(
            DOMAIN,
            "create_event",
            {
                "entity_id": "calendar.personal",
                "summary": "Standup",
                "start_date_time": "2026-07-06 09:00:00",
                "end_date_time": "2026-07-06 10:00:00",
                field: sent,
            },
            blocking=True,
        )

    assert create.call_args.args[1][field] == written


async def test_the_rfc_spelling_is_still_accepted(hass: HomeAssistant) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.create_event") as create:
        await hass.services.async_call(
            DOMAIN,
            "create_event",
            {
                "entity_id": "calendar.personal",
                "summary": "Standup",
                "start_date_time": "2026-07-06 09:00:00",
                "end_date_time": "2026-07-06 10:00:00",
                "status": "CONFIRMED",
            },
            blocking=True,
        )

    assert create.call_args.args[1]["status"] == "CONFIRMED"


async def test_a_recurrence_range_without_an_occurrence_is_refused(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with (
        patch("custom_components.ha_caldav.calendar.update_event") as update,
        pytest.raises(vol.Invalid),
    ):
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "summary": "Renamed",
                "recurrence_range": "THISANDFUTURE",
            },
            blocking=True,
        )

    assert update.call_count == 0


async def test_a_search_window_that_ends_before_it_starts_is_refused(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.search.reset_mock()

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "search_events",
            {
                "entity_id": "calendar.personal",
                "text": "dent",
                "start": "2026-07-07 00:00:00",
                "end": "2026-07-06 00:00:00",
            },
            blocking=True,
            return_response=True,
        )

    assert refusal.value.translation_key == "end_before_start"
    calendar.search.assert_not_called()


async def test_a_free_busy_window_that_ends_before_it_starts_is_refused(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "get_free_busy",
            {
                "entity_id": "calendar.personal",
                "start": "2026-07-07 00:00:00",
                "end": "2026-07-06 00:00:00",
            },
            blocking=True,
            return_response=True,
        )

    assert refusal.value.translation_key == "end_before_start"
    calendar.freebusy_request.assert_not_called()


async def test_an_event_created_with_attendees_names_the_account_as_organizer(
    hass: HomeAssistant,
) -> None:
    """RFC 5546 3 requires it, and sabre/dav answers 500 on deleting an object that
    lists attendees without one."""
    calendar = _calendar("Personal")
    _record_writes(calendar)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        principal = client.return_value.principal.return_value
        principal.calendars.return_value = [calendar]
        principal.calendar_user_address_set.return_value = [
            "mailto:iven@example.com",
            "/remote.php/dav/principals/users/iven/",
        ]
        entry = MockConfigEntry(
            domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x"
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    await hass.services.async_call(
        DOMAIN,
        "create_event",
        {
            "entity_id": "calendar.personal",
            "summary": "Review",
            "start_date_time": "2026-07-06 09:00:00",
            "end_date_time": "2026-07-06 10:00:00",
            "attendees": ["bob@example.com"],
        },
        blocking=True,
    )

    body = calendar.client.bodies[-1]
    assert "ORGANIZER:mailto:iven@example.com" in body
    assert "ATTENDEE" in body


async def test_a_search_hit_the_read_path_cannot_place_is_left_out(
    hass: HomeAssistant,
) -> None:
    """A server matches a text search on the resource, not on the component."""
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    todo_only = stored(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
        "BEGIN:VTODO\r\nUID:uid-2\r\nDTSTAMP:20260101T000000Z\r\n"
        "SUMMARY:Dentist\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
    )
    calendar.search.return_value = [todo_only, _search_item("Dentist")]

    result = await hass.services.async_call(
        DOMAIN,
        "search_events",
        {"entity_id": "calendar.personal", "text": "dent"},
        blocking=True,
        return_response=True,
    )

    events = result["calendar.personal"]["events"]
    assert [event["summary"] for event in events] == ["Dentist"]


async def test_free_busy_periods_written_on_one_line_are_all_reported(
    hass: HomeAssistant,
) -> None:
    """RFC 5545 3.8.2.6 lets one FREEBUSY line carry several periods, and icalendar
    hands those back as a list where a single period comes back bare."""
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.freebusy_request.return_value = Mock(
        icalendar_instance=icalendar.Calendar.from_ical(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
            "BEGIN:VFREEBUSY\r\nDTSTART:20260706T000000Z\r\nDTEND:20260707T000000Z\r\n"
            "FREEBUSY:20260706T090000Z/20260706T100000Z,20260706T140000Z/PT1H\r\n"
            "END:VFREEBUSY\r\nEND:VCALENDAR\r\n"
        )
    )

    result = await hass.services.async_call(
        DOMAIN,
        "get_free_busy",
        {
            "entity_id": "calendar.personal",
            "start": "2026-07-06 00:00:00",
            "end": "2026-07-07 00:00:00",
        },
        blocking=True,
        return_response=True,
    )

    periods = result["calendar.personal"]["periods"]
    assert [period["end"] for period in periods] == [
        "2026-07-06T10:00:00+00:00",
        "2026-07-06T15:00:00+00:00",
    ]


async def _free_busy_periods(hass: HomeAssistant, answer: str) -> list[dict]:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.freebusy_request.return_value = Mock(
        icalendar_instance=ICalCalendar.from_ical(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
            f"{answer}END:VCALENDAR\r\n"
        )
    )
    result = await hass.services.async_call(
        DOMAIN,
        "get_free_busy",
        {
            "entity_id": "calendar.personal",
            "start": "2026-07-06 00:00:00",
            "end": "2026-07-07 00:00:00",
        },
        blocking=True,
        return_response=True,
    )
    return result["calendar.personal"]["periods"]


async def test_a_free_busy_answer_of_one_component_per_busy_span_is_reported(
    hass: HomeAssistant,
) -> None:
    span = (
        "BEGIN:VFREEBUSY\r\nDTSTART:20260706T{}0000Z\r\nDTEND:20260706T{}0000Z\r\n"
        "DTSTAMP:20260101T000000Z\r\nFBTYPE:BUSY\r\nEND:VFREEBUSY\r\n"
    )

    periods = await _free_busy_periods(
        hass, span.format("09", "10") + span.format("14", "15")
    )

    assert periods == [
        {"start": "2026-07-06T09:00:00+00:00", "end": "2026-07-06T10:00:00+00:00"},
        {"start": "2026-07-06T14:00:00+00:00", "end": "2026-07-06T15:00:00+00:00"},
    ]


async def test_the_range_a_free_busy_answer_covers_is_not_reported_busy(
    hass: HomeAssistant,
) -> None:
    periods = await _free_busy_periods(
        hass,
        "BEGIN:VFREEBUSY\r\nDTSTART:20260706T000000Z\r\nDTEND:20260707T000000Z\r\n"
        "DTSTAMP:20260101T000000Z\r\nEND:VFREEBUSY\r\n",
    )

    assert periods == []


async def test_an_update_carries_the_window_it_was_given(hass: HomeAssistant) -> None:
    entry = await _setup(hass)

    with (
        patch.object(_managed(entry, "Personal").coordinator, "async_refresh"),
        patch("custom_components.ha_caldav.calendar.update_event") as write,
    ):
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "start_date_time": "2026-07-06 11:00:00",
                "end_date_time": "2026-07-06 12:00:00",
            },
            blocking=True,
        )

    data = write.call_args.args[2]
    assert data["dtstart"] == dt_util.as_local(
        dt_util.parse_datetime("2026-07-06 11:00:00")
    )
    assert data["dtend"] == dt_util.as_local(
        dt_util.parse_datetime("2026-07-06 12:00:00")
    )


async def test_moving_an_event_onto_its_own_calendar_is_refused(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "move_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "target_entity_id": "calendar.personal",
            },
            blocking=True,
        )

    assert refusal.value.translation_key == "same_calendar"


async def test_moving_into_an_account_that_is_not_loaded_is_refused(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)
    asleep = MockConfigEntry(
        domain=DOMAIN,
        title="work",
        data={**ENTRY_DATA, CONF_URL: "https://nc.work.example/remote.php/dav"},
        unique_id="y",
    )
    asleep.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "calendar",
        DOMAIN,
        f"{asleep.entry_id}-/remote.php/dav/Personal",
        suggested_object_id="work_personal",
        config_entry=asleep,
    )
    assert asleep.state is not ConfigEntryState.LOADED

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "move_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "target_entity_id": "calendar.work_personal",
            },
            blocking=True,
        )

    assert refusal.value.translation_key == "unknown_target"


async def test_moving_onto_a_calendar_the_account_no_longer_holds_is_refused(
    hass: HomeAssistant,
) -> None:
    """A registry entry outlives the calendar it was made for."""
    entry = await _setup(hass)
    er.async_get(hass).async_get_or_create(
        "calendar",
        DOMAIN,
        f"{entry.entry_id}-/remote.php/dav/Gone",
        suggested_object_id="gone",
        config_entry=entry,
    )

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "move_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "target_entity_id": "calendar.gone",
            },
            blocking=True,
        )

    assert refusal.value.translation_key == "unknown_target"


async def test_search_returns_the_extra_properties(hass: HomeAssistant) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    item = stored(
        ICS.replace(
            "SUMMARY:Standup", "SUMMARY:Standup\r\nURL:https://meet.example.com/x"
        )
    )
    calendar.search.return_value = [item]

    result = await hass.services.async_call(
        DOMAIN,
        "search_events",
        {"entity_id": "calendar.personal", "text": "stand"},
        blocking=True,
        return_response=True,
    )

    events = result["calendar.personal"]["events"]
    assert events[0]["url"] == "https://meet.example.com/x"


async def test_a_search_within_a_window_answers_with_each_occurrence(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.search.return_value = [
        stored(ICS.replace("SUMMARY:", "RRULE:FREQ=WEEKLY;COUNT=2\r\nSUMMARY:"))
    ]

    response = await hass.services.async_call(
        DOMAIN,
        "search_events",
        {
            "entity_id": "calendar.personal",
            "text": "Standup",
            "start": "2026-07-01T00:00:00+00:00",
            "end": "2026-07-31T00:00:00+00:00",
        },
        blocking=True,
        return_response=True,
    )

    events = response["calendar.personal"]["events"]
    assert [event["recurrence_id"] for event in events] == [
        "2026-07-06 09:00:00+00:00",
        "2026-07-13 09:00:00+00:00",
    ]


async def test_one_series_that_cannot_be_expanded_leaves_the_other_matches(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    lunar = ICS.replace("uid-1", "lunar").replace(
        "SUMMARY:", "RRULE:RSCALE=CHINESE;FREQ=YEARLY\r\nSUMMARY:"
    )
    calendar.search.return_value = [stored(lunar), stored(ICS)]

    response = await hass.services.async_call(
        DOMAIN,
        "search_events",
        {
            "entity_id": "calendar.personal",
            "text": "Standup",
            "start": "2026-07-01T00:00:00+00:00",
            "end": "2026-07-31T00:00:00+00:00",
        },
        blocking=True,
        return_response=True,
    )

    assert [event["uid"] for event in response["calendar.personal"]["events"]] == [
        "uid-1"
    ]


@pytest.mark.parametrize(
    "window",
    [{}, {"start": "2026-07-01T00:00:00+00:00", "end": "2026-07-31T00:00:00+00:00"}],
)
async def test_a_search_does_not_tell_upper_and_lower_case_apart(
    hass: HomeAssistant, window: dict[str, str]
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])

    def search(**query: str) -> list[Mock]:
        # caldav filters by text with upper and lower case kept apart.
        return [stored(ICS)] if query.get("summary", "Standup") in "Standup" else []

    calendar.search.side_effect = search

    async def found(text: str) -> list[str]:
        response = await hass.services.async_call(
            DOMAIN,
            "search_events",
            {"entity_id": "calendar.personal", "text": text, **window},
            blocking=True,
            return_response=True,
        )
        return [event["summary"] for event in response["calendar.personal"]["events"]]

    assert await found("standUP") == ["Standup"]
    assert await found("lunch") == []


@pytest.mark.parametrize(
    ("line", "text"),
    [
        ("SUMMARY:Annual board mee\r\n ting", "Board Meeting"),
        ("SUMMARY:Lunch\\, late", "lunch, LATE"),
        ("SUMMARY:Lunch\\: late", "lunch: LATE"),
        ('SUMMARY:The \\"late\\" lunch', '"LATE" lunch'),
        ("SUMMARY:x\r\nDESCRIPTION:one\\ntwo", "one\ntwo"),
    ],
)
async def test_a_search_finds_a_text_however_the_server_folds_or_escapes_it(
    hass: HomeAssistant, line: str, text: str
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.search.return_value = [stored(ICS.replace("SUMMARY:Standup", line))]

    response = await hass.services.async_call(
        DOMAIN,
        "search_events",
        {
            "entity_id": "calendar.personal",
            "text": text,
            "field": "description" if "\n" in text else "summary",
        },
        blocking=True,
        return_response=True,
    )

    assert len(response["calendar.personal"]["events"]) == 1


async def test_a_search_parses_only_objects_that_hold_the_text(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    other = stored("this is no calendar")
    calendar.search.return_value = [other, stored(ICS)]

    with patch(
        "custom_components.ha_caldav.services.components_of", wraps=components_of
    ) as parsed:
        response = await hass.services.async_call(
            DOMAIN,
            "search_events",
            {"entity_id": "calendar.personal", "text": "standup"},
            blocking=True,
            return_response=True,
        )

    assert parsed.call_count == 1
    assert len(response["calendar.personal"]["events"]) == 1


async def test_a_text_found_in_one_exception_leaves_the_other_occurrences_out(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.search.return_value = [
        stored(
            ICS.replace(
                "BEGIN:VEVENT",
                "BEGIN:VEVENT\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
                "RECURRENCE-ID:20260713T090000Z\r\nDTSTART:20260713T110000Z\r\n"
                "DTEND:20260713T120000Z\r\nSUMMARY:Dentist\r\nEND:VEVENT\r\n"
                "BEGIN:VEVENT",
                1,
            ).replace("SUMMARY:Standup", "RRULE:FREQ=WEEKLY\r\nSUMMARY:Standup")
        )
    ]

    response = await hass.services.async_call(
        DOMAIN,
        "search_events",
        {
            "entity_id": "calendar.personal",
            "text": "Dentist",
            "start": "2026-07-01T00:00:00+00:00",
            "end": "2026-07-31T00:00:00+00:00",
        },
        blocking=True,
        return_response=True,
    )

    events = response["calendar.personal"]["events"]
    assert [event["summary"] for event in events] == ["Dentist"]


async def test_a_search_without_a_window_answers_with_the_series_itself(
    hass: HomeAssistant,
) -> None:
    # RFC 5545 leaves the order open, so an exception may come first.
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    item = stored(
        ICS.replace(
            "BEGIN:VEVENT",
            "BEGIN:VEVENT\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
            "RECURRENCE-ID:20260713T090000Z\r\nDTSTART:20260713T110000Z\r\n"
            "DTEND:20260713T120000Z\r\nSUMMARY:Moved\r\nEND:VEVENT\r\n"
            "BEGIN:VEVENT",
            1,
        ).replace("SUMMARY:Standup", "RRULE:FREQ=WEEKLY\r\nSUMMARY:Standup")
    )
    calendar.search.return_value = [item]

    response = await hass.services.async_call(
        DOMAIN,
        "search_events",
        {"entity_id": "calendar.personal", "text": "Standup"},
        blocking=True,
        return_response=True,
    )

    assert "expand" not in calendar.search.call_args.kwargs
    [event] = response["calendar.personal"]["events"]
    assert event["summary"] == "Standup"
    assert event["recurrence_id"] is None


async def test_a_read_only_calendar_is_not_deleted(hass: HomeAssistant) -> None:
    entry = await _setup(hass, options={CONF_READ_ONLY: True})

    with (
        patch("custom_components.ha_caldav.services.delete_calendar") as delete,
        pytest.raises(ServiceValidationError, match="read-only"),
    ):
        await hass.services.async_call(
            DOMAIN,
            "delete_calendar",
            {"config_entry_id": entry.entry_id, "name": "Personal"},
            blocking=True,
        )

    delete.assert_not_called()


READ_ONLY_PERSONAL = {
    CONF_CALENDAR_OPTIONS: {"/remote.php/dav/Personal": {CONF_READ_ONLY: True}}
}


async def test_a_copy_may_come_out_of_a_read_only_calendar(
    hass: HomeAssistant,
) -> None:
    await _setup(hass, [_calendar("Personal"), _calendar("Work")], READ_ONLY_PERSONAL)

    with patch("custom_components.ha_caldav.services.move_event") as move:
        await hass.services.async_call(
            DOMAIN,
            "move_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "target_entity_id": "calendar.work",
                "keep_original": True,
            },
            blocking=True,
        )

    move.assert_called_once()


async def test_a_move_out_of_a_read_only_calendar_is_refused(
    hass: HomeAssistant,
) -> None:
    await _setup(hass, [_calendar("Personal"), _calendar("Work")], READ_ONLY_PERSONAL)

    with (
        patch("custom_components.ha_caldav.services.move_event") as move,
        pytest.raises(ServiceValidationError, match="read-only"),
    ):
        await hass.services.async_call(
            DOMAIN,
            "move_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "target_entity_id": "calendar.work",
            },
            blocking=True,
        )

    move.assert_not_called()


async def test_the_calendar_actions_exist_while_the_account_retries(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.side_effect = DAVError("down")
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.services.has_service(DOMAIN, "create_event")
    assert hass.services.has_service(DOMAIN, "search_events")


async def test_an_alarm_takes_its_action_in_either_spelling(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.create_event") as create:
        await hass.services.async_call(
            DOMAIN,
            "create_event",
            {
                "entity_id": "calendar.personal",
                "summary": "Standup",
                "start_date_time": "2026-07-06T09:00:00+00:00",
                "end_date_time": "2026-07-06T10:00:00+00:00",
                "alarms": [{"minutes_before": 5, "action": "audio", "related": "end"}],
            },
            blocking=True,
        )

    [alarm] = create.call_args.args[1]["alarms"]
    assert (alarm["action"], alarm["related"]) == ("AUDIO", "END")


@pytest.mark.parametrize("service", ["create_calendar", "delete_calendar"])
async def test_only_an_administrator_manages_calendars(
    hass: HomeAssistant, service: str
) -> None:
    entry = await _setup(hass)
    user = MockUser().add_to_hass(hass)

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            {"config_entry_id": entry.entry_id, "name": "Personal"},
            blocking=True,
            context=Context(user_id=user.id),
        )


async def test_an_empty_text_from_an_automation_clears_the_field(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.update_event") as update:
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "location": "",
                "url": "",
            },
            blocking=True,
        )

    data = update.call_args.args[2]
    assert data["location"] is None
    assert data["url"] is None


async def test_a_found_event_without_a_place_can_be_created_again(
    hass: HomeAssistant,
) -> None:
    """search_events returns null for a description or a place an event lacks."""
    calendar = _calendar("Personal")
    _record_writes(calendar)
    await _setup(hass, [calendar])

    await hass.services.async_call(
        DOMAIN,
        "create_event",
        {
            "entity_id": "calendar.personal",
            "summary": "Standup",
            "start_date_time": "2026-07-06 09:00:00",
            "end_date_time": "2026-07-06 10:00:00",
            "description": None,
            "location": None,
        },
        blocking=True,
    )

    [event] = ICalCalendar.from_ical(calendar.client.bodies[-1]).walk("VEVENT")
    assert not {"DESCRIPTION", "LOCATION"} & set(event)


EMPTY_EXTRAS = ["attendees", "categories", "organizer", "url", "attachments"]


@pytest.mark.parametrize("field", EMPTY_EXTRAS)
async def test_an_empty_text_on_an_edit_clears_the_property(
    hass: HomeAssistant, field: str
) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.update_event") as update:
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {"entity_id": "calendar.personal", "uid": "uid-1", field: ""},
            blocking=True,
        )

    assert update.call_args.args[2] == {field: None}


@pytest.mark.parametrize("field", EMPTY_EXTRAS)
async def test_an_empty_text_on_a_new_event_writes_no_property(
    hass: HomeAssistant, field: str
) -> None:
    calendar = _calendar("Personal")
    _record_writes(calendar)
    await _setup(hass, [calendar])

    await hass.services.async_call(
        DOMAIN,
        "create_event",
        {
            "entity_id": "calendar.personal",
            "summary": "Standup",
            "start_date_time": "2026-07-06 09:00:00",
            "end_date_time": "2026-07-06 10:00:00",
            field: "",
        },
        blocking=True,
    )

    [event] = ICalCalendar.from_ical(calendar.client.bodies[-1]).walk("VEVENT")
    assert not {"ATTENDEE", "ORGANIZER", "CATEGORIES", "URL", "ATTACH"} & set(event)


async def test_an_empty_rule_on_a_new_event_is_no_rule(hass: HomeAssistant) -> None:
    calendar = _calendar("Personal")
    _record_writes(calendar)
    await _setup(hass, [calendar])

    await hass.services.async_call(
        DOMAIN,
        "create_event",
        {
            "entity_id": "calendar.personal",
            "summary": "Once",
            "start_date_time": "2026-07-06 09:00:00",
            "end_date_time": "2026-07-06 10:00:00",
            "rrule": "",
            "location": "",
        },
        blocking=True,
    )

    written = calendar.client.bodies[-1]
    assert "RRULE" not in written
    assert "LOCATION" not in written


async def test_deleting_one_of_several_selected_calendars_keeps_the_others(
    hass: HomeAssistant,
) -> None:
    personal, work = _calendar("Personal"), _calendar("Work")
    entry = await _setup(
        hass,
        [personal, work],
        options={
            CONF_CALENDARS: ["/remote.php/dav/Personal", "/remote.php/dav/Work"],
            CONF_CALENDAR_OPTIONS: {
                "/remote.php/dav/Personal": {CONF_READ_ONLY: False},
                "/remote.php/dav/Work": {CONF_READ_ONLY: True},
            },
        },
    )

    with (
        patch("custom_components.ha_caldav.services.delete_calendar"),
        patch("custom_components.ha_caldav.caldav.DAVClient") as client,
    ):
        client.return_value.principal.return_value.calendars.return_value = [work]
        await hass.services.async_call(
            DOMAIN,
            "delete_calendar",
            {"config_entry_id": entry.entry_id, "name": "Personal"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert entry.options[CONF_CALENDARS] == ["/remote.php/dav/Work"]
    assert entry.options[CONF_CALENDAR_OPTIONS] == {
        "/remote.php/dav/Work": {CONF_READ_ONLY: True}
    }


async def test_deleting_a_calendar_whose_path_ends_in_todo_spares_its_neighbor(
    hass: HomeAssistant,
) -> None:
    work, work_todo = _calendar("work"), _calendar("work-todo")
    entry = await _setup(hass, [work, work_todo])
    registry = er.async_get(hass)
    removed: list[str] = []
    remove = registry.async_remove

    def recording(entity_id: str) -> None:
        removed.append(entity_id)
        remove(entity_id)

    with (
        patch("custom_components.ha_caldav.services.delete_calendar"),
        patch("custom_components.ha_caldav.caldav.DAVClient") as client,
        patch.object(registry, "async_remove", recording),
    ):
        client.return_value.principal.return_value.calendars.return_value = [work]
        await hass.services.async_call(
            DOMAIN,
            "delete_calendar",
            {"config_entry_id": entry.entry_id, "name": "work-todo"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert sorted(removed) == [
        "calendar.work_todo",
        "event.work_todo_reminders",
        "todo.work_todo",
    ]


async def test_a_search_without_a_text_returns_every_event_of_the_window(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.search.return_value = [_search_item("Dentist")]

    result = await hass.services.async_call(
        DOMAIN,
        "search_events",
        {
            "entity_id": "calendar.personal",
            "start": "2026-07-01 00:00:00",
            "end": "2026-08-01 00:00:00",
        },
        blocking=True,
        return_response=True,
    )

    assert len(result["calendar.personal"]["events"]) == 1
    searched = set(calendar.search.call_args.kwargs)
    assert searched == {"event", "start", "end", *UNFILTERED}


async def test_a_time_a_template_rendered_with_an_offset_lands_in_the_local_zone(
    hass: HomeAssistant,
) -> None:
    """An offset names no zone, and a zone without a name has no definition."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    calendar = _calendar("Personal")
    _record_writes(calendar)
    await _setup(hass, [calendar])

    await hass.services.async_call(
        DOMAIN,
        "create_event",
        {
            "entity_id": "calendar.personal",
            "summary": "Standup",
            "start_date_time": "2026-07-06T09:00:00+02:00",
            "end_date_time": "2026-07-06T10:00:00+02:00",
        },
        blocking=True,
    )

    body = calendar.client.bodies[-1]
    assert "DTSTART;TZID=Europe/Berlin:20260706T090000" in body
    assert "TZID:Europe/Berlin" in body


async def test_an_event_is_created_in_the_zone_it_names(hass: HomeAssistant) -> None:
    calendar = _calendar("Personal")
    _record_writes(calendar)
    await _setup(hass, [calendar])

    await hass.services.async_call(
        DOMAIN,
        "create_event",
        {
            "entity_id": "calendar.personal",
            "summary": "Standup",
            "start_date_time": "2026-07-06 09:00:00",
            "end_date_time": "2026-07-06 10:00:00",
            "time_zone": "America/New_York",
            "rrule": "FREQ=WEEKLY",
        },
        blocking=True,
    )

    body = calendar.client.bodies[-1]
    assert "DTSTART;TZID=America/New_York:20260706T090000" in body
    assert "DTEND;TZID=America/New_York:20260706T100000" in body
    assert "TZID:America/New_York" in body


@pytest.mark.parametrize("blank", ["", " "])
async def test_an_event_created_with_a_blank_time_zone_lands_in_the_local_zone(
    hass: HomeAssistant, blank: str
) -> None:
    await hass.config.async_set_time_zone("Europe/Berlin")
    calendar = _calendar("Personal")
    _record_writes(calendar)
    await _setup(hass, [calendar])

    await hass.services.async_call(
        DOMAIN,
        "create_event",
        {
            "entity_id": "calendar.personal",
            "summary": "Standup",
            "start_date_time": "2026-07-06 09:00:00",
            "end_date_time": "2026-07-06 10:00:00",
            "time_zone": blank,
        },
        blocking=True,
    )

    assert "DTSTART;TZID=Europe/Berlin:20260706T090000" in calendar.client.bodies[-1]


async def test_an_update_hands_the_zone_it_names_to_the_write(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.update_event") as update:
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "start_date_time": "2026-07-06 09:00:00",
                "time_zone": "America/New_York",
            },
            blocking=True,
        )

    data = update.call_args.args[2]
    assert str(data["time_zone"]) == "America/New_York"
    assert data["dtstart"].replace(tzinfo=None) == datetime(2026, 7, 6, 9, 0)
    assert str(data["dtstart"].tzinfo) == "America/New_York"


async def test_a_zone_nobody_knows_is_refused(hass: HomeAssistant) -> None:
    await _setup(hass)

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "time_zone": "Mars/Base",
            },
            blocking=True,
        )

    assert refusal.value.translation_key == "unknown_time_zone"


@pytest.mark.parametrize("blank", ["", " "])
async def test_a_time_zone_a_template_rendered_blank_reads_as_left_out(
    hass: HomeAssistant, blank: str
) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.update_event") as update:
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "start_date_time": "2026-07-06 09:00:00",
                "time_zone": blank,
            },
            blocking=True,
        )

    assert "time_zone" not in update.call_args.args[2]


@pytest.mark.parametrize("blank", ["", " "])
async def test_an_update_naming_only_a_blank_time_zone_is_refused(
    hass: HomeAssistant, blank: str
) -> None:
    await _setup(hass)

    with (
        patch("custom_components.ha_caldav.calendar.update_event") as update,
        pytest.raises(vol.Invalid),
    ):
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {"entity_id": "calendar.personal", "uid": "uid-1", "time_zone": blank},
            blocking=True,
        )

    update.assert_not_called()


async def test_an_alarm_takes_a_fixed_time_instead_of_an_offset(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.calendar.create_event") as create:
        await hass.services.async_call(
            DOMAIN,
            "create_event",
            {
                "entity_id": "calendar.personal",
                "summary": "Standup",
                "start_date_time": "2026-07-06 09:00:00",
                "end_date_time": "2026-07-06 10:00:00",
                "alarms": [{"at": "2026-07-05 18:00:00", "action": "email"}],
            },
            blocking=True,
        )

    [alarm] = create.call_args.args[1]["alarms"]
    assert alarm["at"] == dt_util.as_local(datetime(2026, 7, 5, 18, 0))
    assert alarm["action"] == "EMAIL"


@pytest.mark.parametrize(
    "alarm", [{"action": "display"}, {"minutes_before": 5, "at": "2026-07-05 18:00:00"}]
)
async def test_an_alarm_needs_exactly_one_moment_to_fire_at(
    hass: HomeAssistant, alarm: dict
) -> None:
    await _setup(hass)

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {"entity_id": "calendar.personal", "uid": "uid-1", "alarms": [alarm]},
            blocking=True,
        )


async def test_a_file_outside_the_allowed_folders_is_not_attached(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with (
        patch("custom_components.ha_caldav.calendar.update_event") as update,
        pytest.raises(ServiceValidationError, match="not allowed to read"),
    ):
        await hass.services.async_call(
            DOMAIN,
            "update_event",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "attachments": [{"path": "/etc/passwd"}],
            },
            blocking=True,
        )

    update.assert_not_called()


async def test_a_file_from_an_allowed_folder_is_embedded(
    hass: HomeAssistant, tmp_path
) -> None:
    file = tmp_path / "note.txt"
    file.write_bytes(b"hello world")
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    calendar = _calendar("Personal")
    _record_writes(calendar)
    await _setup(hass, [calendar])

    await hass.services.async_call(
        DOMAIN,
        "create_event",
        {
            "entity_id": "calendar.personal",
            "summary": "Standup",
            "start_date_time": "2026-07-06 09:00:00",
            "end_date_time": "2026-07-06 10:00:00",
            "attachments": [{"path": str(file)}],
        },
        blocking=True,
    )

    body = calendar.client.bodies[-1].replace("\r\n ", "")
    assert "FILENAME=note.txt" in body
    assert "aGVsbG8gd29ybGQ=" in body


INVITATION = ICS.replace(
    "SUMMARY:Standup\r\n",
    "SUMMARY:Standup\r\nORGANIZER:mailto:boss@example.com\r\n"
    "ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:iven@example.com\r\n",
)


def _invitation(ics: str) -> Mock:
    item = stored(ics)
    return item


async def test_the_open_invitations_are_the_events_nobody_answered_for_us(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    entry = await _setup(hass, [calendar])
    entry.runtime_data.address_set = ["mailto:iven@example.com"]
    calendar.search.return_value = [
        _invitation(INVITATION),
        _invitation(
            INVITATION.replace("uid-1", "uid-2").replace("NEEDS-ACTION", "ACCEPTED")
        ),
        _invitation(
            INVITATION.replace("uid-1", "uid-5\r\nSTATUS:CANCELLED").replace(
                "Standup", "Canceled"
            )
        ),
        _invitation(INVITATION.replace("uid-1", "uid-3").replace("boss@", "iven@")),
        _invitation(ICS.replace("uid-1", "uid-4")),
    ]

    result = await hass.services.async_call(
        DOMAIN,
        "get_invitations",
        {"entity_id": "calendar.personal", "start": "2026-07-01 00:00:00"},
        blocking=True,
        return_response=True,
    )

    [invitation] = result["calendar.personal"]["invitations"]
    assert invitation["uid"] == "uid-1"
    assert invitation["organizer"] == "boss@example.com"
    assert set(calendar.search.call_args.kwargs) == {"event", "start", *UNFILTERED}


async def test_an_invitation_without_a_reply_status_counts_as_open(
    hass: HomeAssistant,
) -> None:
    """RFC 5545 3.2.12 reads a missing PARTSTAT as NEEDS-ACTION."""
    calendar = _calendar("Personal")
    entry = await _setup(hass, [calendar])
    entry.runtime_data.address_set = ["mailto:iven@example.com"]
    calendar.search.return_value = [
        _invitation(INVITATION.replace(";PARTSTAT=NEEDS-ACTION", ""))
    ]

    result = await hass.services.async_call(
        DOMAIN,
        "get_invitations",
        {"entity_id": "calendar.personal", "start": "2026-07-01 00:00:00"},
        blocking=True,
        return_response=True,
    )

    assert len(result["calendar.personal"]["invitations"]) == 1


async def test_one_occurrence_asked_again_is_listed_beside_its_answered_series(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    entry = await _setup(hass, [calendar])
    entry.runtime_data.address_set = ["mailto:iven@example.com"]
    series = INVITATION.replace("NEEDS-ACTION", "ACCEPTED").replace(
        "SUMMARY:Standup\r\n", "SUMMARY:Standup\r\nRRULE:FREQ=WEEKLY\r\n"
    )
    moved = (
        "BEGIN:VEVENT\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "RECURRENCE-ID:20260713T090000Z\r\nDTSTART:20260713T110000Z\r\n"
        "DTEND:20260713T120000Z\r\nSUMMARY:Standup moved\r\n"
        "ORGANIZER:mailto:boss@example.com\r\n"
        "ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:iven@example.com\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    calendar.search.return_value = [
        _invitation(series.replace("END:VCALENDAR\r\n", moved))
    ]

    result = await hass.services.async_call(
        DOMAIN,
        "get_invitations",
        {"entity_id": "calendar.personal", "start": "2026-07-01 00:00:00"},
        blocking=True,
        return_response=True,
    )

    [invitation] = result["calendar.personal"]["invitations"]
    assert invitation["summary"] == "Standup moved"
    assert invitation["recurrence_id"] is not None


_BERLIN = "Europe/Berlin"


def _whole_days(uid: str, day: int, *lines: str, ics: str = ICS) -> Mock:
    dates = f"DTSTART;VALUE=DATE:202703{day:02}\r\nX-WAS:"
    text = ics.replace("uid-1", uid).replace("DTSTART:", dates)
    text = text.replace("DTEND:20260706T100000Z\r\n", "")
    extra = "".join(f"{line}\r\n" for line in lines)
    return stored(text.replace("SUMMARY:", f"{extra}SUMMARY:"))


@pytest.mark.parametrize(
    ("window", "found"),
    [
        ({"start": "2027-03-10 00:00:00"}, ["10", "11", "weekly", "ends 10"]),
        ({"end": "2027-03-10 00:00:00"}, ["9", "weekly", "ends 9", "ends 10"]),
        ({"end": "2027-03-10 00:30:00"}, ["9", "10", "weekly", "ends 9", "ends 10"]),
    ],
    ids=["start", "end", "end after midnight"],
)
async def test_a_search_open_on_one_side_counts_days_in_home_assistant(
    hass: HomeAssistant, window: dict[str, str], found: list[str]
) -> None:
    """A server places a date in UTC."""
    await hass.config.async_set_time_zone(_BERLIN)
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.search.return_value = [
        *(_whole_days(str(day), day) for day in (9, 10, 11)),
        _whole_days("weekly", 9, "RRULE:FREQ=WEEKLY"),
        _whole_days("ends 9", 7, "RRULE:FREQ=DAILY;COUNT=3"),
        _whole_days("ends 10", 7, "RRULE:FREQ=DAILY;UNTIL=20270310"),
    ]

    response = await hass.services.async_call(
        DOMAIN,
        "search_events",
        {"entity_id": "calendar.personal", **window},
        blocking=True,
        return_response=True,
    )

    events = response["calendar.personal"]["events"]
    assert [event["uid"] for event in events] == found
    assert all(event["recurrence_id"] is None for event in events)


async def test_a_series_that_cannot_be_expanded_is_found_from_a_start_on(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.search.return_value = [
        _whole_days("lunar", 9, "RRULE:RSCALE=CHINESE;FREQ=YEARLY")
    ]

    response = await hass.services.async_call(
        DOMAIN,
        "search_events",
        {"entity_id": "calendar.personal", "start": "2027-04-01 00:00:00"},
        blocking=True,
        return_response=True,
    )

    assert len(response["calendar.personal"]["events"]) == 1


async def test_invitations_of_a_window_leave_out_the_days_around_it(
    hass: HomeAssistant,
) -> None:
    await hass.config.async_set_time_zone(_BERLIN)
    calendar = _calendar("Personal")
    entry = await _setup(hass, [calendar])
    entry.runtime_data.address_set = ["mailto:iven@example.com"]
    weekly = _whole_days("weekly", 8, "RRULE:FREQ=WEEKLY", ics=INVITATION)
    moved = "".join(
        f"BEGIN:VEVENT\r\nUID:weekly\r\nDTSTAMP:20260101T000000Z\r\n"
        f"RECURRENCE-ID;VALUE=DATE:202703{day}\r\nDTSTART;VALUE=DATE:202703{to}\r\n"
        "SUMMARY:Moved\r\nORGANIZER:mailto:boss@example.com\r\n"
        "ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:iven@example.com\r\nEND:VEVENT\r\n"
        for day, to in ((15, 16), (22, 23))
    )
    calendar.search.return_value = [
        *(_whole_days(str(day), day, ics=INVITATION) for day in (9, 10, 17)),
        stored(weekly.data.replace("END:VCALENDAR", f"{moved}END:VCALENDAR")),
        _whole_days("over", 2, "RRULE:FREQ=WEEKLY;COUNT=2", ics=INVITATION),
    ]

    result = await hass.services.async_call(
        DOMAIN,
        "get_invitations",
        {
            "entity_id": "calendar.personal",
            "start": "2027-03-10 00:00:00",
            "end": "2027-03-17 00:00:00",
        },
        blocking=True,
        return_response=True,
    )

    invitations = result["calendar.personal"]["invitations"]
    assert [(each["uid"], each["start"]) for each in invitations] == [
        ("10", "2027-03-10"),
        ("weekly", "2027-03-08"),
        ("weekly", "2027-03-16"),
    ]


@pytest.mark.parametrize(
    ("action", "answer"),
    [("search_events", "events"), ("get_invitations", "invitations")],
)
async def test_a_very_long_daily_series_on_baikal_fails_no_search(
    hass: HomeAssistant, action: str, answer: str
) -> None:
    calendar = _calendar("Personal")
    entry = await _setup(hass, [calendar])
    entry.runtime_data.address_set = ["mailto:iven@example.com"]
    held = [_whole_days(str(day), day, ics=INVITATION) for day in (9, 10, 11)]

    def search(**kwargs):
        if "start" in kwargs or "end" in kwargs:
            raise ReportError("MaxInstancesExceededException")
        return held

    calendar.search.side_effect = search

    result = await hass.services.async_call(
        DOMAIN,
        action,
        {
            "entity_id": "calendar.personal",
            "start": "2027-03-10 00:00:00",
            "end": "2027-03-11 00:00:00",
        },
        blocking=True,
        return_response=True,
    )

    assert [each["uid"] for each in result["calendar.personal"][answer]] == ["10"]


async def test_invitations_need_a_scheduling_server(hass: HomeAssistant) -> None:
    await _setup(hass)

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "get_invitations",
            {"entity_id": "calendar.personal"},
            blocking=True,
            return_response=True,
        )

    assert refusal.value.translation_key == "no_scheduling"


@pytest.mark.parametrize(
    ("action", "data", "answers"),
    [
        ("get_invitations", {}, True),
        ("respond_to_invitation", {"uid": "uid-1", "response": "accept"}, False),
        (
            "get_free_busy",
            {
                "start": "2026-07-06 00:00:00",
                "end": "2026-07-07 00:00:00",
                "attendees": ["ann@example.com"],
            },
            True,
        ),
    ],
)
async def test_an_address_without_an_outbox_is_no_scheduling_server(
    hass: HomeAssistant, action: str, data: dict, answers: bool
) -> None:
    from lxml import etree

    calendar = _calendar("Personal")
    calendar.freebusy_request.return_value = _busy()
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        principal = client.return_value.principal.return_value
        principal.calendars.return_value = [calendar]
        principal.calendar_user_address_set.return_value = ["/iven/"]
        principal.get_properties.return_value = Mock(
            tree=etree.XML(
                b'<d:multistatus xmlns:d="DAV:"'
                b' xmlns:c="urn:ietf:params:xml:ns:caldav">'
                b"<d:response><d:propstat><d:prop><c:schedule-outbox-URL/></d:prop>"
                b"<d:status>HTTP/1.1 404 Not Found</d:status></d:propstat>"
                b"</d:response></d:multistatus>"
            )
        )
        entry = MockConfigEntry(
            domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x"
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.runtime_data.address_set
    assert entry.runtime_data.scheduling is False

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            action,
            {"entity_id": "calendar.personal", **data},
            blocking=True,
            return_response=answers,
        )

    expected = "no_free_busy" if action == "get_free_busy" else "no_scheduling"
    assert refusal.value.translation_key == expected


async def test_a_reply_forwards_the_occurrence_it_names(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    entry.runtime_data.address_set = ["mailto:iven@example.com"]

    with patch("custom_components.ha_caldav.services.respond_to_invitation") as respond:
        await hass.services.async_call(
            DOMAIN,
            "respond_to_invitation",
            {
                "entity_id": "calendar.personal",
                "uid": "uid-1",
                "recurrence_id": "2026-07-13 09:00:00+00:00",
                "response": "tentative",
            },
            blocking=True,
        )

    assert respond.call_args.args[2:] == (
        "TENTATIVE",
        ["mailto:iven@example.com"],
        "2026-07-13 09:00:00+00:00",
    )


def _busy(periods: str = "") -> Mock:
    return Mock(
        icalendar_instance=icalendar.Calendar.from_ical(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
            "BEGIN:VFREEBUSY\r\nDTSTART:20260706T000000Z\r\nDTEND:20260707T000000Z\r\n"
            f"{periods}END:VFREEBUSY\r\nEND:VCALENDAR\r\n"
        )
    )


async def test_free_busy_asks_the_server_about_the_attendees_named(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    calendar.freebusy_request.return_value = _busy()
    entry = await _setup(hass, [calendar])
    entry.runtime_data.address_set = ["mailto:iven@example.com"]
    busy = {"ann@example.com": [], "nobody@example.com": None}

    with patch(
        "custom_components.ha_caldav.services.attendee_free_busy", return_value=busy
    ) as ask:
        result = await hass.services.async_call(
            DOMAIN,
            "get_free_busy",
            {
                "entity_id": "calendar.personal",
                "start": "2026-07-06 00:00:00",
                "end": "2026-07-07 00:00:00",
                "attendees": ["ann@example.com", "nobody@example.com"],
            },
            blocking=True,
            return_response=True,
        )

    assert result["calendar.personal"] == {"periods": [], "attendees": busy}
    assert ask.call_args.args[3:] == (
        ["ann@example.com", "nobody@example.com"],
        ["mailto:iven@example.com"],
    )


async def test_free_busy_of_others_needs_a_scheduling_server(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    calendar.freebusy_request.return_value = _busy()
    await _setup(hass, [calendar])

    with pytest.raises(ServiceValidationError) as refusal:
        await hass.services.async_call(
            DOMAIN,
            "get_free_busy",
            {
                "entity_id": "calendar.personal",
                "start": "2026-07-06 00:00:00",
                "end": "2026-07-07 00:00:00",
                "attendees": ["ann@example.com"],
            },
            blocking=True,
            return_response=True,
        )

    assert refusal.value.translation_key == "no_free_busy"


async def test_a_blank_sharee_is_refused_before_the_server_is_asked(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with (
        patch("custom_components.ha_caldav.services.share_calendar") as share,
        pytest.raises(vol.Invalid),
    ):
        await hass.services.async_call(
            DOMAIN,
            "share_calendar",
            {"entity_id": "calendar.personal", "user": "  "},
            blocking=True,
        )

    share.assert_not_called()


async def test_blank_attendees_ask_about_nobody_else(hass: HomeAssistant) -> None:
    calendar = _calendar("Personal")
    await _setup(hass, [calendar])
    calendar.freebusy_request.return_value.icalendar_instance.walk.return_value = []

    with patch("custom_components.ha_caldav.services.attendee_free_busy") as asked:
        result = await hass.services.async_call(
            DOMAIN,
            "get_free_busy",
            {
                "entity_id": "calendar.personal",
                "start": "2026-07-06T00:00:00",
                "end": "2026-07-07T00:00:00",
                "attendees": "",
            },
            blocking=True,
            return_response=True,
        )

    asked.assert_not_called()
    assert "attendees" not in result["calendar.personal"]


@pytest.mark.parametrize("action", ["share_calendar", "unshare_calendar"])
async def test_a_delegated_calendar_is_shared_only_by_its_owner(
    hass: HomeAssistant, action: str
) -> None:
    entry = await _setup(hass)
    _managed(entry, "Personal").addresses = ["mailto:boss@example.com"]

    with (
        patch(f"custom_components.ha_caldav.services.{action}") as written,
        pytest.raises(ServiceValidationError) as refusal,
    ):
        await hass.services.async_call(
            DOMAIN,
            action,
            {"entity_id": "calendar.personal", "user": "ann"},
            blocking=True,
        )

    assert refusal.value.translation_key == "delegated_share"
    written.assert_not_called()


@pytest.mark.parametrize("schema", [CREATE_JOURNAL_SCHEMA, UPDATE_JOURNAL_SCHEMA])
def test_a_blank_journal_status_reads_as_left_out(schema: vol.All) -> None:
    data = {"entity_id": ["calendar.personal"], "summary": "Notes", "status": ""}
    if schema is UPDATE_JOURNAL_SCHEMA:
        data["uid"] = "uid-1"

    assert schema(data)["status"] is None


async def test_a_time_zone_with_spaces_around_it_is_found(hass: HomeAssistant) -> None:
    calendar = _calendar("Personal")
    _record_writes(calendar)
    await _setup(hass, [calendar])

    await hass.services.async_call(
        DOMAIN,
        "create_event",
        {
            "entity_id": "calendar.personal",
            "summary": "Standup",
            "start_date_time": "2026-07-06 09:00:00",
            "end_date_time": "2026-07-06 10:00:00",
            "time_zone": "America/New_York ",
        },
        blocking=True,
    )

    assert "DTSTART;TZID=America/New_York:20260706T090000" in calendar.client.bodies[-1]


@pytest.mark.parametrize("blank", ["", " "])
def test_delete_calendar_refuses_a_blank_name(blank: str) -> None:
    with pytest.raises(vol.Invalid):
        DELETE_CALENDAR_SCHEMA({"config_entry_id": "entry", "name": blank})
