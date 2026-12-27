from collections.abc import Callable
from datetime import datetime, timedelta
from time import sleep
from typing import Any
from unittest.mock import DEFAULT, AsyncMock, Mock, patch
import xml.etree.ElementTree as ET

from caldav.davclient import requests
from caldav.elements import cdav, dav
from caldav.lib.error import AuthorizationError, NotFoundError
from conftest import propfind_answer
from homeassistant.components.blueprint import DomainBlueprints
from homeassistant.components.calendar import CalendarEvent
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_TIMEOUT,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    EVENT_STATE_CHANGED,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.ha_caldav import async_migrate_entry
from custom_components.ha_caldav.calendar import HaCaldavCalendarEntity
from custom_components.ha_caldav.capability import (
    CurrentUserPrivilegeSet,
    Delegation,
    fetch_capabilities,
)
from custom_components.ha_caldav.connection import calendar_key
from custom_components.ha_caldav.const import (
    CONF_CALENDAR_OPTIONS,
    CONF_CALENDARS,
    CONF_DAYS,
    CONF_INCLUDE_ALL_DAY,
    CONF_PRINCIPAL,
    CONF_READ_ONLY,
    DOMAIN,
    ISSUE_BUILTIN_CALDAV,
    ISSUE_HIDDEN_REMINDERS,
)
from custom_components.ha_caldav.coordinator import todo_unique_id

K = "/remote.php/dav/"
ENTRY_DATA = {
    CONF_URL: "https://cloud.example.com/remote.php/dav",
    CONF_USERNAME: "iven",
    CONF_PASSWORD: "secret",
    CONF_VERIFY_SSL: True,
}


def _calendar(name: str) -> Mock:
    calendar = Mock()
    calendar.name = name
    calendar.url = f"https://cloud.example.com/remote.php/dav/{name}"
    calendar.search.return_value = []
    return calendar


async def _setup(hass: HomeAssistant, sync_collection: bool = True):
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)
    with (
        patch("custom_components.ha_caldav.caldav.DAVClient") as client,
        patch(
            "custom_components.ha_caldav.fetch_sync_collection",
            return_value={"/remote.php/dav/Personal": sync_collection},
        ),
    ):
        client.return_value.principal.return_value.calendars.return_value = [
            _calendar("Personal")
        ]
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        entry.principal = client.return_value.principal
    return entry


def _entity(hass: HomeAssistant, domain: str, entity_id: str):
    component: EntityComponent = hass.data["entity_components"][domain]
    return component.get_entity(entity_id)


async def test_calendar_and_todo_share_one_poller(hass: HomeAssistant) -> None:
    await _setup(hass)

    calendar = _entity(hass, "calendar", "calendar.personal")
    todo = _entity(hass, "todo", "todo.personal")

    # Both live in the same collection under one sync token.
    assert calendar.coordinator is todo.coordinator


async def test_the_account_is_discovered_once_for_both_platforms(
    hass: HomeAssistant,
) -> None:
    entry = await _setup(hass)

    assert entry.principal.return_value.calendars.call_count == 1


async def _setup_with_a_board(hass: HomeAssistant, lookup: dict):
    board, personal = _calendar("Board"), _calendar("Personal")
    with patch("custom_components.ha_caldav.fetch_sync_collection", **lookup):
        entry = await _setup_with(hass, [board, personal])
    return entry, board, personal


_BOARD_WITHOUT_SYNC = {
    "return_value": {
        "/remote.php/dav/Board": False,
        "/remote.php/dav/Personal": True,
    }
}


async def test_a_calendar_without_the_sync_report_is_not_asked_for_changes(
    hass: HomeAssistant,
) -> None:
    _, board, personal = await _setup_with_a_board(hass, _BOARD_WITHOUT_SYNC)

    board.objects_by_sync_token.assert_not_called()
    board.search.assert_called()
    personal.objects_by_sync_token.assert_called()


async def test_a_calendar_without_the_sync_report_is_read_on_every_poll(
    hass: HomeAssistant,
) -> None:
    entry, board, _ = await _setup_with_a_board(hass, _BOARD_WITHOUT_SYNC)
    coordinator = next(
        item.coordinator
        for item in entry.runtime_data.calendars
        if item.calendar is board
    )
    board.search.reset_mock()

    await coordinator.async_refresh()

    board.objects_by_sync_token.assert_not_called()
    board.search.assert_called()


async def test_a_calendar_missing_from_the_answer_is_asked_for_changes(
    hass: HomeAssistant,
) -> None:
    _, board, _ = await _setup_with_a_board(
        hass, {"return_value": {"/remote.php/dav/Personal": True}}
    )

    board.objects_by_sync_token.assert_called()


async def test_a_failed_lookup_of_the_reports_keeps_the_sync_report(
    hass: HomeAssistant,
) -> None:
    _, board, personal = await _setup_with_a_board(
        hass, {"side_effect": AssertionError("weird xml")}
    )

    board.objects_by_sync_token.assert_called()
    personal.objects_by_sync_token.assert_called()


async def test_a_failed_lookup_of_the_reports_keeps_the_capabilities(
    hass: HomeAssistant,
) -> None:
    from custom_components.ha_caldav.capability import Capability

    read_only = Capability(frozenset({"VTODO"}), False)
    with (
        patch(
            "custom_components.ha_caldav.fetch_capabilities",
            return_value={"/remote.php/dav/Personal": read_only},
        ),
        patch(
            "custom_components.ha_caldav.fetch_sync_collection",
            side_effect=AssertionError("weird xml"),
        ),
    ):
        entry = await _setup_with(hass, [_calendar("Personal")])

    assert entry.runtime_data.calendars[0].capability == read_only


async def _setup_with_a_delegation(hass: HomeAssistant, lookup: dict):
    personal, board = _calendar("Personal"), _calendar("boss/board")
    home = Mock(url="https://cloud.example.com/remote.php/dav/boss/")
    with (
        patch(
            "custom_components.ha_caldav.account_calendars",
            return_value=([personal, board], [Delegation(home, [], "boss")]),
        ),
        patch("custom_components.ha_caldav.fetch_sync_collection", **lookup),
    ):
        entry = await _setup_with(hass, [personal, board])
    return entry, board, personal


async def test_a_delegated_calendar_without_the_sync_report_is_not_asked(
    hass: HomeAssistant,
) -> None:
    def reports(client, delegations=()):
        found = {"/remote.php/dav/Personal": True}
        for item in delegations:
            found[f"{calendar_key(item.home.url)}/board"] = False
        return found

    _, board, personal = await _setup_with_a_delegation(hass, {"side_effect": reports})

    board.objects_by_sync_token.assert_not_called()
    personal.objects_by_sync_token.assert_called()


async def test_the_reports_are_read_when_the_delegations_are_unknown(
    hass: HomeAssistant,
) -> None:
    board, personal = _calendar("Board"), _calendar("Personal")
    with (
        patch(
            "custom_components.ha_caldav.account_calendars",
            return_value=([board, personal], None),
        ),
        patch(
            "custom_components.ha_caldav.fetch_sync_collection",
            return_value={"/remote.php/dav/Board": False},
        ) as lookup,
    ):
        await _setup_with(hass, [board, personal])

    assert lookup.call_args.args[1] is not None
    board.objects_by_sync_token.assert_not_called()


async def test_entities_for_a_component_the_calendar_lost_are_removed(
    hass: HomeAssistant,
) -> None:
    from custom_components.ha_caldav.capability import Capability

    entry = await _setup(hass)
    registry = er.async_get(hass)
    assert registry.async_get("todo.personal") is not None

    with (
        patch("custom_components.ha_caldav.caldav.DAVClient") as client,
        patch(
            "custom_components.ha_caldav.fetch_capabilities",
            return_value={
                "/remote.php/dav/Personal": Capability(frozenset({"VEVENT"}), True)
            },
        ),
    ):
        client.return_value.principal.return_value.calendars.return_value = [
            _calendar("Personal")
        ]
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert registry.async_get("todo.personal") is None
    assert registry.async_get("calendar.personal") is not None


async def test_the_builtin_integration_on_the_same_account_is_flagged(
    hass: HomeAssistant,
) -> None:
    builtin = MockConfigEntry(
        domain="caldav",
        data={CONF_URL: ENTRY_DATA[CONF_URL], CONF_USERNAME: "iven"},
        unique_id="builtin",
    )
    builtin.add_to_hass(hass)

    entry = await _setup(hass)

    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, f"{ISSUE_BUILTIN_CALDAV}_{entry.entry_id}"
        )
        is not None
    )


async def test_the_builtin_integration_on_another_account_is_fine(
    hass: HomeAssistant,
) -> None:
    builtin = MockConfigEntry(
        domain="caldav",
        data={CONF_URL: ENTRY_DATA[CONF_URL], CONF_USERNAME: "someone-else"},
        unique_id="builtin",
    )
    builtin.add_to_hass(hass)

    entry = await _setup(hass)

    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, f"{ISSUE_BUILTIN_CALDAV}_{entry.entry_id}"
        )
        is None
    )


async def test_the_builtin_integration_added_later_on_the_same_account_is_flagged(
    hass: HomeAssistant,
) -> None:
    entry = await _setup(hass)
    builtin = MockConfigEntry(
        domain="caldav",
        data={CONF_URL: ENTRY_DATA[CONF_URL], CONF_USERNAME: "iven"},
        unique_id="builtin",
    )

    with patch("homeassistant.components.caldav.async_setup_entry", return_value=True):
        await hass.config_entries.async_add(builtin)
        await hass.async_block_till_done()

    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, f"{ISSUE_BUILTIN_CALDAV}_{entry.entry_id}"
        )
        is not None
    )


async def test_removing_the_builtin_integration_clears_the_conflict(
    hass: HomeAssistant,
) -> None:
    builtin = MockConfigEntry(
        domain="caldav",
        data={CONF_URL: ENTRY_DATA[CONF_URL], CONF_USERNAME: "iven"},
        unique_id="builtin",
    )
    builtin.add_to_hass(hass)
    entry = await _setup(hass)
    issues = ir.async_get(hass)
    issue_id = f"{ISSUE_BUILTIN_CALDAV}_{entry.entry_id}"
    assert issues.async_get_issue(DOMAIN, issue_id) is not None

    await hass.config_entries.async_remove(builtin.entry_id)
    await hass.async_block_till_done()

    assert issues.async_get_issue(DOMAIN, issue_id) is None


async def test_a_reload_keeps_a_dismissed_issue(hass: HomeAssistant) -> None:
    builtin = MockConfigEntry(
        domain="caldav",
        data={CONF_URL: ENTRY_DATA[CONF_URL], CONF_USERNAME: "iven"},
        unique_id="builtin",
    )
    builtin.add_to_hass(hass)
    entry = await _setup(hass)
    registry = ir.async_get(hass)
    issue_id = f"{ISSUE_BUILTIN_CALDAV}_{entry.entry_id}"
    ir.async_ignore_issue(hass, DOMAIN, issue_id, ignore=True)

    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [
            _calendar("Personal")
        ]
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    # Deleting an issue drops the record of its dismissal, and changing any option
    # reloads the entry.
    issue = registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.dismissed_version is not None


async def test_removing_the_entry_clears_its_issue(hass: HomeAssistant) -> None:
    builtin = MockConfigEntry(
        domain="caldav",
        data={CONF_URL: ENTRY_DATA[CONF_URL], CONF_USERNAME: "iven"},
        unique_id="builtin",
    )
    builtin.add_to_hass(hass)
    entry = await _setup(hass)
    registry = ir.async_get(hass)
    issue_id = f"{ISSUE_BUILTIN_CALDAV}_{entry.entry_id}"
    assert registry.async_get_issue(DOMAIN, issue_id)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert registry.async_get_issue(DOMAIN, issue_id) is None


async def test_the_services_are_registered(hass: HomeAssistant) -> None:
    await _setup(hass)

    assert hass.services.has_service(DOMAIN, "search_events")
    assert hass.services.has_service(DOMAIN, "create_calendar")


async def test_upcoming_event_attributes_come_from_the_snapshot(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)
    entity = _entity(hass, "calendar", "calendar.personal")
    entity.coordinator.data.extras = {"url": "https://meet.example.com/x"}

    assert entity.extra_state_attributes["url"] == "https://meet.example.com/x"


async def _connect_with(
    hass: HomeAssistant, error, url: str | None = None, **data: str
):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="iven",
        data={**ENTRY_DATA, **({CONF_URL: url} if url else {}), **data},
        unique_id="x",
    )
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.side_effect = error
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry, client


async def test_a_rejected_password_at_setup_asks_for_a_new_one(
    hass: HomeAssistant,
) -> None:
    entry, _ = await _connect_with(hass, AuthorizationError(reason="Unauthorized"))

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.error_reason_translation_key == "invalid_auth"
    assert any(
        flow["context"]["source"] == "reauth"
        for flow in hass.config_entries.flow.async_progress()
    )


async def test_a_403_is_retried_rather_than_sent_to_reauth(hass: HomeAssistant) -> None:
    # A reverse proxy or a rate limiter produces this transiently, and caldav
    # raises the same type for it as for a bad password.
    entry, client = await _connect_with(hass, AuthorizationError(reason="Forbidden"))

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()
    assert client.return_value.close.call_count == 2


async def test_an_unreachable_server_is_retried(hass: HomeAssistant) -> None:
    entry, _ = await _connect_with(hass, requests.ConnectionError("boom"))

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "cannot_connect"


async def test_the_well_known_url_is_tried_after_the_entered_one(
    hass: HomeAssistant,
) -> None:
    entry, client = await _connect_with(
        hass, requests.ConnectionError("boom"), url="https://cloud.example.com"
    )

    tried = [call.args[0] for call in client.call_args_list]
    assert tried == [
        "https://cloud.example.com",
        "https://cloud.example.com/.well-known/caldav",
    ]


@pytest.mark.parametrize(
    ("error", "principal", "tried"),
    [
        (NotFoundError("gone"), "https://cloud.example.com/dav/iven/", True),
        (NotFoundError("gone"), "https://other.example.com/dav/iven/", False),
        (NotFoundError("gone"), "http://cloud.example.com/dav/iven/", False),
        (
            AuthorizationError(reason="Unauthorized"),
            "https://cloud.example.com/dav/iven/",
            False,
        ),
    ],
    ids=["same server", "other host", "without tls", "refused login"],
)
async def test_an_account_entered_by_a_calendar_that_is_gone_connects_by_its_principal(
    hass: HomeAssistant, error: Exception, principal: str, tried: bool
) -> None:
    _, client = await _connect_with(
        hass,
        error,
        url="https://cloud.example.com/dav/iven/temp/",
        **{CONF_PRINCIPAL: principal},
    )

    assert (principal in [call.args[0] for call in client.call_args_list]) is tried


async def test_a_host_that_never_answers_is_not_waited_on_twice(
    hass: HomeAssistant,
) -> None:
    _, client = await _connect_with(
        hass, requests.ConnectTimeout("boom"), url="https://cloud.example.com"
    )

    assert [call.args[0] for call in client.call_args_list] == [
        "https://cloud.example.com"
    ]


async def test_the_session_is_handed_back_when_setup_gives_up(
    hass: HomeAssistant,
) -> None:
    _, client = await _connect_with(hass, requests.ConnectionError("boom"))

    # The test harness runs a Mock handed to async_add_executor_job on the loop.
    assert client.return_value.close.call_count == 2


async def test_an_account_whose_calendars_all_fail_is_not_ready(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)
    calendar = _calendar("Personal")
    calendar.search.side_effect = requests.ConnectionError("boom")
    calendar.objects_by_sync_token.side_effect = requests.ConnectionError("boom")
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [calendar]
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_a_server_answering_with_nonsense_is_retried_not_given_up_on(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="q")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        # A captive portal or a failing proxy answers 207 with html, and caldav
        # comes out of that with a TypeError rather than a network error.
        client.return_value.principal.side_effect = TypeError("NoneType")
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # Home Assistant never retries SETUP_ERROR.
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert client.return_value.close.called


async def test_a_calendar_renamed_on_the_server_stays_selected(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="iven",
        data=ENTRY_DATA,
        options={"calendars": ["/remote.php/dav/Personal"]},
        unique_id="r",
    )
    entry.add_to_hass(hass)
    renamed = _calendar("Personal")
    renamed.name = "Privat"
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [renamed]
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert [item.name for item in entry.runtime_data.calendars] == ["Privat"]


async def test_a_selection_stored_by_name_still_loads_its_calendar(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="iven",
        data=ENTRY_DATA,
        options={"calendars": ["Personal"]},
        unique_id="s",
    )
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [
            _calendar("Personal"),
            _calendar("Work"),
        ]
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert [item.name for item in entry.runtime_data.calendars] == ["Personal"]


async def _setup_with(
    hass: HomeAssistant, calendars: list, options: dict | None = None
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
        client.return_value.principal.return_value.calendars.return_value = calendars
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_an_account_with_no_calendars_still_sets_up(hass: HomeAssistant) -> None:
    entry = await _setup_with(hass, [])

    assert entry.state is ConfigEntryState.LOADED


async def test_setup_looks_up_the_reports_once(hass: HomeAssistant) -> None:
    with patch(
        "custom_components.ha_caldav.fetch_sync_collection", return_value={}
    ) as lookup:
        await _setup_with(hass, [_calendar("Personal")])

    lookup.assert_called_once()


async def test_an_account_with_one_failing_calendar_still_sets_up(
    hass: HomeAssistant,
) -> None:
    broken = _calendar("Broken")
    broken.search.side_effect = requests.ConnectionError("boom")
    broken.objects_by_sync_token.side_effect = requests.ConnectionError("boom")

    entry = await _setup_with(hass, [broken, _calendar("Personal")])

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("event.broken_reminders").state == "unavailable"
    assert hass.states.get("event.personal_reminders").state != "unavailable"


async def test_an_entry_with_an_empty_selection_falls_back_to_every_calendar(
    hass: HomeAssistant,
) -> None:
    await _setup_with(hass, [_calendar("Personal")], options={CONF_CALENDARS: []})

    assert hass.states.get("calendar.personal") is not None


async def test_an_entry_keyed_before_normalization_is_rekeyed(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_URL: "https://Cloud.Example.COM/remote.php/dav/",
            CONF_USERNAME: "iven",
            CONF_PASSWORD: "secret",
            CONF_VERIFY_SSL: True,
        },
        unique_id="https://Cloud.Example.COM/remote.php/dav/#iven",
    )
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry)

    assert entry.unique_id == "https://cloud.example.com/remote.php/dav#iven"


async def _reload_with(hass: HomeAssistant, entry, calendars: list) -> None:
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = calendars
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()


async def test_a_calendar_missing_from_one_answer_keeps_its_entities(
    hass: HomeAssistant,
) -> None:
    personal, work = _calendar("Personal"), _calendar("Work")
    entry = await _setup_with(
        hass,
        [personal, work],
        options={CONF_CALENDARS: ["/remote.php/dav/Personal", "/remote.php/dav/Work"]},
    )
    registry = er.async_get(hass)
    before = {
        e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    assert "calendar.work" in before

    await _reload_with(hass, entry, [personal])

    after = {
        e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    assert after == before


async def test_a_calendar_the_user_unticked_loses_its_entities(
    hass: HomeAssistant,
) -> None:
    personal, work = _calendar("Personal"), _calendar("Work")
    entry = await _setup_with(
        hass,
        [personal, work],
        options={CONF_CALENDARS: ["/remote.php/dav/Personal", "/remote.php/dav/Work"]},
    )
    registry = er.async_get(hass)

    hass.config_entries.async_update_entry(
        entry, options={CONF_CALENDARS: ["/remote.php/dav/Personal"]}
    )
    await _reload_with(hass, entry, [personal, work])

    kept = {
        e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    assert kept == {"calendar.personal", "todo.personal", "event.personal_reminders"}


async def test_the_migration_is_reachable_at_all(hass: HomeAssistant) -> None:
    """Home Assistant runs a migration only when the stored version differs from
    the handler's."""
    from custom_components.ha_caldav.config_flow import HaCaldavConfigFlow

    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id="stale",
        version=HaCaldavConfigFlow.VERSION,
        minor_version=HaCaldavConfigFlow.MINOR_VERSION - 1,
    )
    entry.add_to_hass(hass)

    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = []
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.unique_id == "https://cloud.example.com/remote.php/dav#iven"
    assert entry.minor_version == HaCaldavConfigFlow.MINOR_VERSION


async def test_the_migration_rekeys_entities_off_the_bare_url(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data=ENTRY_DATA, unique_id="stale", minor_version=1
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "calendar",
        DOMAIN,
        f"{entry.entry_id}-http://cloud.example.com/remote.php/dav/Personal/",
        config_entry=entry,
    )

    assert await async_migrate_entry(hass, entry)

    assert registry.async_get(old.entity_id).unique_id == (
        f"{entry.entry_id}-/remote.php/dav/Personal"
    )


async def test_a_password_revoked_before_the_first_poll_asks_for_reauth(
    hass: HomeAssistant,
) -> None:
    calendar = _calendar("Personal")
    calendar.search.side_effect = AuthorizationError(reason="Unauthorized")
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)

    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [calendar]
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert any(
        flow["context"]["source"] == "reauth"
        for flow in hass.config_entries.flow.async_progress()
    )


async def test_the_builtin_conflict_is_found_through_another_spelling(
    hass: HomeAssistant,
) -> None:
    builtin = MockConfigEntry(
        domain="caldav",
        data={
            CONF_URL: "https://cloud.example.com/remote.php/dav",
            CONF_USERNAME: "iven",
            CONF_PASSWORD: "secret",
        },
    )
    builtin.add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="iven",
        data={**ENTRY_DATA, CONF_URL: "https://Cloud.Example.COM/remote.php/dav/"},
        unique_id="x",
    )
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = []
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, f"{ISSUE_BUILTIN_CALDAV}_{entry.entry_id}")


async def test_the_builtin_conflict_is_found_through_another_url_of_the_server(
    hass: HomeAssistant,
) -> None:
    builtin = MockConfigEntry(
        domain="caldav",
        data={
            CONF_URL: "https://cloud.example.com/",
            CONF_USERNAME: "iven",
            CONF_PASSWORD: "secret",
        },
    )
    builtin.add_to_hass(hass)

    entry = await _setup(hass)

    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, f"{ISSUE_BUILTIN_CALDAV}_{entry.entry_id}")


async def test_the_same_user_on_another_server_is_no_conflict(
    hass: HomeAssistant,
) -> None:
    builtin = MockConfigEntry(
        domain="caldav",
        data={
            CONF_URL: "https://dav.example.org/",
            CONF_USERNAME: "iven",
            CONF_PASSWORD: "secret",
        },
    )
    builtin.add_to_hass(hass)

    entry = await _setup(hass)

    issues = ir.async_get(hass)
    assert not issues.async_get_issue(
        DOMAIN, f"{ISSUE_BUILTIN_CALDAV}_{entry.entry_id}"
    )


async def test_a_calendar_the_account_stopped_listing_is_not_pruned(
    hass: HomeAssistant,
) -> None:
    from custom_components.ha_caldav import _async_prune_deselected

    personal, work = _calendar("Personal"), _calendar("Work")
    entry = await _setup_with(
        hass,
        [personal, work],
        options={CONF_CALENDARS: ["/remote.php/dav/Personal", "/remote.php/dav/Work"]},
    )
    registry = er.async_get(hass)
    before = {
        record.entity_id
        for record in er.async_entries_for_config_entry(registry, entry.entry_id)
    }

    _async_prune_deselected(hass, entry, [personal], registry)

    after = {
        record.entity_id
        for record in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    assert after == before


async def test_the_migration_tells_the_two_halves_apart_by_platform(
    hass: HomeAssistant,
) -> None:
    """A collection url may itself end in "-todo"."""
    entry = MockConfigEntry(
        domain=DOMAIN, data=ENTRY_DATA, unique_id="stale", minor_version=1
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    url = "https://cloud.example.com/remote.php/dav/personal?view=-todo"
    calendar = registry.async_get_or_create(
        "calendar", DOMAIN, f"{entry.entry_id}-{url}", config_entry=entry
    )
    todo = registry.async_get_or_create(
        "todo", DOMAIN, f"{entry.entry_id}-{url}-todo", config_entry=entry
    )

    assert await async_migrate_entry(hass, entry)

    kept = f"{entry.entry_id}-/remote.php/dav/personal"
    assert registry.async_get(calendar.entity_id).unique_id == kept
    assert registry.async_get(todo.entity_id).unique_id == f"{kept}-todo"


async def test_the_migration_leaves_a_key_that_is_not_ours_alone(
    hass: HomeAssistant,
) -> None:
    """An entity registered under this entry need not be one of ours."""
    entry = MockConfigEntry(
        domain=DOMAIN, data=ENTRY_DATA, unique_id="stale", minor_version=1
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    foreign = registry.async_get_or_create(
        "calendar", DOMAIN, "something-else-entirely", config_entry=entry
    )

    assert await async_migrate_entry(hass, entry)

    assert registry.async_get(foreign.entity_id).unique_id == "something-else-entirely"


async def test_the_migration_keeps_a_duplicate_visible_rather_than_failing(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data=ENTRY_DATA, unique_id="stale", minor_version=1
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    url = "https://cloud.example.com/remote.php/dav/personal"
    first = registry.async_get_or_create(
        "calendar", DOMAIN, f"{entry.entry_id}-{url}", config_entry=entry
    )
    second = registry.async_get_or_create(
        "calendar", DOMAIN, f"{entry.entry_id}-{url}/", config_entry=entry
    )

    assert await async_migrate_entry(hass, entry)

    normalized = f"{entry.entry_id}-/remote.php/dav/personal"
    assert registry.async_get(first.entity_id).unique_id == normalized
    assert registry.async_get(second.entity_id).unique_id == f"{entry.entry_id}-{url}/"


async def test_the_timeout_option_is_what_a_request_gets(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="iven",
        data=ENTRY_DATA,
        options={CONF_TIMEOUT: 90},
        unique_id="x",
    )
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = []
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert client.call_args.kwargs["timeout"] == 90


async def test_an_account_without_the_option_gets_the_default(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="y")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = []
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert client.call_args.kwargs["timeout"] == 30


async def test_a_server_without_sync_collection_is_not_asked_for_a_token(
    hass: HomeAssistant,
) -> None:
    entry = await _setup(hass, sync_collection=False)
    calendar = entry.principal.return_value.calendars.return_value[0]

    calendar.objects_by_sync_token.assert_not_called()
    assert calendar.search.called


async def test_an_entity_carries_the_calendar_name_alone(hass: HomeAssistant) -> None:
    await _setup(hass)

    assert hass.states.get("calendar.personal").name == "Personal"
    assert hass.states.get("todo.personal").name == "Personal"


def _older_install(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        entry_type=dr.DeviceEntryType.SERVICE,
        name=entry.title,
    )
    er.async_get(hass).async_get_or_create(
        "todo",
        DOMAIN,
        todo_unique_id(entry.entry_id, _calendar("Personal").url),
        suggested_object_id="iven_personal",
        config_entry=entry,
        device_id=device.id,
    )
    return entry


async def _setup_existing(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [
            _calendar("Personal")
        ]
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def test_entities_outlive_the_account_device_of_an_older_version(
    hass: HomeAssistant,
) -> None:
    entry = _older_install(hass)
    devices = dr.async_get(hass)
    [device] = dr.async_entries_for_config_entry(devices, entry.entry_id)
    kitchen = ar.async_get(hass).async_create("Kitchen")
    devices.async_update_device(device.id, area_id=kitchen.id)

    await _setup_existing(hass, entry)

    record = er.async_get(hass).async_get("todo.iven_personal")
    assert record.device_id is None
    assert record.area_id == kitchen.id
    assert devices.async_get(device.id) is None
    assert hass.states.get("todo.iven_personal").name == "Personal"


async def test_an_entity_disabled_with_the_account_device_stays_disabled(
    hass: HomeAssistant,
) -> None:
    # Only a device being enabled again clears a device disabler.
    entry = _older_install(hass)
    devices = dr.async_get(hass)
    [device] = dr.async_entries_for_config_entry(devices, entry.entry_id)
    devices.async_update_device(device.id, disabled_by=dr.DeviceEntryDisabler.USER)
    await hass.async_block_till_done()

    await _setup_existing(hass, entry)

    record = er.async_get(hass).async_get("todo.iven_personal")
    assert record.disabled_by is er.RegistryEntryDisabler.USER


def _home_set(principal: Mock, *granted: str) -> None:
    found: dict[str, dict] = {
        "/remote.php/dav/": {dav.ResourceType.tag: (dav.Collection.tag,)},
        "/remote.php/dav/inbox/": {
            dav.ResourceType.tag: (
                dav.Collection.tag,
                "{urn:ietf:params:xml:ns:caldav}schedule-inbox",
            )
        },
    }
    for calendar in principal.calendars.return_value:
        found[f"{calendar_key(calendar.url)}/"] = {
            dav.DisplayName.tag: Mock(text=calendar.name),
            dav.ResourceType.tag: (dav.Collection.tag, cdav.Calendar.tag),
            CurrentUserPrivilegeSet.tag: None,
        }
    answer = propfind_answer(found)
    for rights in answer.tree.iter(CurrentUserPrivilegeSet.tag):
        for name in granted:
            ET.SubElement(ET.SubElement(rights, "{DAV:}privilege"), name)
    principal.calendar_home_set.get_properties.return_value = answer


@pytest.fixture
def principal():
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        principal = client.return_value.principal.return_value
        principal.calendars.return_value = [_calendar("Personal")]
        _home_set(principal)
        yield principal


async def _setup_on_account(
    hass: HomeAssistant, options: dict | None = None
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="iven",
        data=ENTRY_DATA,
        options=options or {},
        unique_id="x",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _add_shopping(principal: Mock) -> None:
    principal.calendars.return_value = [_calendar("Personal"), _calendar("Shopping")]
    _home_set(principal)


async def _next_poll(hass: HomeAssistant) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=16))
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_a_calendar_added_on_the_server_is_loaded_at_the_next_poll_only(
    hass: HomeAssistant, principal: Mock
) -> None:
    await _setup_on_account(hass)

    _add_shopping(principal)
    await _next_poll(hass)

    assert hass.states.get("todo.shopping") is not None
    listings = principal.calendars.call_count
    await _next_poll(hass)
    assert principal.calendars.call_count == listings


async def test_a_calendar_added_on_the_server_stays_out_of_a_selection(
    hass: HomeAssistant, principal: Mock
) -> None:
    await _setup_on_account(hass, {CONF_CALENDARS: ["/remote.php/dav/Personal"]})

    _add_shopping(principal)
    await _next_poll(hass)

    assert principal.calendars.call_count == 1


async def test_a_failed_first_color_read_does_not_make_every_calendar_new(
    hass: HomeAssistant, principal: Mock
) -> None:
    home = principal.calendar_home_set
    home.get_properties.side_effect = OSError("boom")
    await _setup_on_account(hass)

    home.get_properties.side_effect = None
    await _next_poll(hass)

    assert principal.calendars.call_count == 1


def _rename_on_server(principal: Mock, name: str) -> None:
    principal.calendars.return_value[0].name = name
    _home_set(principal)


@pytest.mark.parametrize(
    "options", [{}, {CONF_CALENDARS: ["/remote.php/dav/Personal"]}]
)
async def test_a_calendar_renamed_on_the_server_is_renamed_at_the_next_poll(
    hass: HomeAssistant, principal: Mock, options: dict
) -> None:
    await _setup_on_account(hass, options)

    _rename_on_server(principal, "Private")
    await _next_poll(hass)

    assert hass.states.get("calendar.personal").name == "Private"
    assert hass.states.get("todo.personal").name == "Private"
    await _next_poll(hass)
    assert principal.calendars.call_count == 2


def _show_alarms(principal: Mock, value: str) -> None:
    _home_set(principal)
    answer = principal.calendar_home_set.get_properties.return_value
    for holder in answer.tree.iter(dav.Prop.tag):
        tag = "{urn:inverse:params:xml:ns:inverse-dav}calendar-show-alarms"
        ET.SubElement(holder, tag).text = value


async def test_reminders_hidden_by_sogo_are_flagged_until_it_shows_them(
    hass: HomeAssistant, principal: Mock
) -> None:
    _show_alarms(principal, "true")
    entry = await _setup_on_account(hass)
    issues = ir.async_get(hass)
    issue_id = f"{ISSUE_HIDDEN_REMINDERS}_{entry.entry_id}"
    assert issues.async_get_issue(DOMAIN, issue_id) is None

    _show_alarms(principal, "false")
    await _next_poll(hass)

    issue = issues.async_get_issue(DOMAIN, issue_id)
    assert issue.translation_placeholders == {
        "account": "iven",
        "calendars": "Personal",
    }
    listings = principal.calendars.call_count

    _show_alarms(principal, "true")
    await _next_poll(hass)

    assert issues.async_get_issue(DOMAIN, issue_id) is None
    assert principal.calendars.call_count == listings + 1


async def test_removing_the_entry_clears_the_issue_about_hidden_reminders(
    hass: HomeAssistant, principal: Mock
) -> None:
    _show_alarms(principal, "false")
    entry = await _setup_on_account(hass)
    issues = ir.async_get(hass)
    issue_id = f"{ISSUE_HIDDEN_REMINDERS}_{entry.entry_id}"
    assert issues.async_get_issue(DOMAIN, issue_id)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert issues.async_get_issue(DOMAIN, issue_id) is None


async def test_a_login_is_trusted_once_the_account_is_loaded(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry = await _setup_on_account(hass)

    assert entry.runtime_data.client.session.trusted


READ, WRITE = "{DAV:}read", "{DAV:}write"


@pytest.mark.parametrize(
    ("before", "after", "features"),
    [((READ,), (READ, WRITE), 7), ((READ, WRITE), (READ,), 0)],
)
async def test_a_share_that_gets_other_rights_follows_at_the_next_poll(
    hass: HomeAssistant, principal: Mock, before: tuple, after: tuple, features: int
) -> None:
    _home_set(principal, *before)
    await _setup_on_account(hass)
    state = hass.states.get("calendar.personal")
    assert state.attributes["supported_features"] == 7 - features

    _home_set(principal, *after)
    await _next_poll(hass)

    state = hass.states.get("calendar.personal")
    assert state.attributes["supported_features"] == features
    await _next_poll(hass)
    assert principal.calendars.call_count == 2


@pytest.mark.parametrize(
    ("options", "told", "features"),
    [({CONF_READ_ONLY: True}, DEFAULT, 0), ({}, {}, 7)],
    ids=["set to read only", "rights not told at startup"],
)
async def test_a_poll_leaves_the_rights_an_entity_has(
    hass: HomeAssistant, principal: Mock, options: dict, told: Any, features: int
) -> None:
    _home_set(principal, READ, WRITE)
    with patch(
        "custom_components.ha_caldav.fetch_capabilities",
        wraps=fetch_capabilities,
        return_value=told,
    ):
        await _setup_on_account(hass, options)
    seen = []

    @callback
    def note(event: Event) -> None:
        if event.data["entity_id"] == "calendar.personal" and event.data["new_state"]:
            seen.append(event.data["new_state"].attributes["supported_features"])

    hass.bus.async_listen(EVENT_STATE_CHANGED, note)
    await _next_poll(hass)

    state = hass.states.get("calendar.personal")
    assert {*seen, state.attributes["supported_features"]} == {features}


def _untick(entry: MockConfigEntry, _principal: Mock) -> dict:
    return {CONF_CALENDARS: [K + "Personal", K + "Work"]}


def _read_only(entry: MockConfigEntry, _principal: Mock) -> dict:
    return {CONF_READ_ONLY: True}


def _one_read_only(entry: MockConfigEntry, _principal: Mock) -> dict:
    return {CONF_CALENDAR_OPTIONS: {K + "Work": {CONF_READ_ONLY: True}}}


def _rights_taken(entry: MockConfigEntry, principal: Mock) -> dict:
    _home_set(principal, READ)
    return dict(entry.options)


def _deleted(entry: MockConfigEntry, principal: Mock) -> dict:
    del principal.calendars.return_value[2]
    _home_set(principal, READ, WRITE)
    return dict(entry.options)


@pytest.mark.parametrize("kinds", [["VEVENT"], ["VEVENT", "VTODO"]], ids=len)
@pytest.mark.parametrize("down", [False, True], ids=["up", "down"])
@pytest.mark.parametrize("targets", [1, 2])
@pytest.mark.parametrize(
    "change", [_untick, _read_only, _one_read_only, _rights_taken, _deleted]
)
async def test_an_automation_on_calendars_goes_on_after_their_account_changed(
    hass: HomeAssistant,
    principal: Mock,
    freezer,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[MockConfigEntry, Mock], dict],
    targets: int,
    down: bool,
    kinds: list[str],
) -> None:
    principal.calendars.return_value = [
        _calendar(name) for name in ("Personal", "Work", "Extra")
    ]
    _home_set(principal, READ, WRITE)
    start = dt_util.utcnow().replace(microsecond=0) + timedelta(hours=2)
    meeting = CalendarEvent(start=start, end=start + timedelta(hours=1), summary="Job")

    async def slow(_self: Any, _hass: Any, low: datetime, high: datetime) -> list:
        await hass.async_add_executor_job(sleep, 0.05)
        return [meeting] if low <= start < high else []

    only_events = Mock(return_value=frozenset({"VEVENT"}))
    monkeypatch.setattr(
        "custom_components.ha_caldav.capability._components", only_events
    )
    monkeypatch.setattr(DomainBlueprints, "async_populate", AsyncMock())
    entry = await _setup_on_account(hass)
    ids = ["calendar.personal", "calendar.work"][:targets]
    trigger = {"trigger": "calendar.event_started", "target": {"entity_id": ids}}
    with patch.object(HaCaldavCalendarEntity, "async_get_events", slow):
        await async_setup_component(
            hass,
            "automation",
            {
                "automation": {
                    "alias": "meetings",
                    "triggers": [trigger],
                    "actions": [{"event": "told"}],
                }
            },
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        told = async_capture_events(hass, "told")
        if down:
            principal.calendars.side_effect = requests.ConnectionError("down")
        hass.config_entries.async_update_entry(entry, options=change(entry, principal))
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        principal.calendars.side_effect = None
        for minutes in (16, 32, 48, 64, 119, 120):
            freezer.move_to(start - timedelta(minutes=120 - minutes))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)
        await hass.services.async_call(
            "automation",
            "turn_off",
            {"entity_id": "automation.meetings"},
            blocking=True,
        )

    assert len(told) == targets


async def test_an_automation_goes_on_when_one_calendar_is_unticked_and_another_deleted(
    hass: HomeAssistant, principal: Mock, freezer, monkeypatch: pytest.MonkeyPatch
) -> None:
    principal.calendars.return_value = [
        _calendar(name) for name in ("Personal", "Work", "Old", "Extra")
    ]
    _home_set(principal, READ, WRITE)
    start = dt_util.utcnow().replace(microsecond=0) + timedelta(minutes=10)
    meeting = CalendarEvent(start=start, end=start + timedelta(hours=1), summary="Job")

    async def read(_self: Any, _hass: Any, low: datetime, high: datetime) -> list:
        return [meeting] if low <= start < high else []

    monkeypatch.setattr(HaCaldavCalendarEntity, "async_get_events", read)
    monkeypatch.setattr(DomainBlueprints, "async_populate", AsyncMock())
    entry = await _setup_on_account(hass)
    trigger = {
        "trigger": "calendar.event_started",
        "target": {"entity_id": "calendar.personal"},
    }
    actions = [{"event": "told"}]
    config = {"alias": "meetings", "triggers": [trigger], "actions": actions}
    await async_setup_component(hass, "automation", {"automation": config})
    await hass.async_block_till_done(wait_background_tasks=True)
    told = async_capture_events(hass, "told")

    _deleted(entry, principal)
    options = _untick(entry, principal)
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.move_to(start)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    off = {"entity_id": "automation.meetings"}
    await hass.services.async_call("automation", "turn_off", off, blocking=True)

    assert len(told) == 1


async def test_every_reload_changes_the_registry_once(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry = await _setup_on_account(hass)
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    updated = async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED)

    for _ in range(2 * len(entities)):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert len(updated) == 2 * len(entities)


async def test_a_reload_leaves_disabled_entities_as_they_were(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry = await _setup_on_account(hass)
    registry = er.async_get(hass)
    for record in er.async_entries_for_config_entry(registry, entry.entry_id):
        registry.async_update_entity(
            record.entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
    updated = async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED)

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert not updated


async def test_a_calendar_ticked_in_place_of_one_of_its_name_takes_over_the_entity_ids(
    hass: HomeAssistant, principal: Mock
) -> None:
    old, new = _calendar("Work"), _calendar("work-2")
    new.name = "Work"
    principal.calendars.return_value = [old, new]
    _home_set(principal)
    entry = await _setup_on_account(hass, {CONF_CALENDARS: [calendar_key(old.url)]})

    hass.config_entries.async_update_entry(
        entry, options={CONF_CALENDARS: [calendar_key(new.url)]}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    records = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert sorted(record.entity_id for record in records) == [
        "calendar.work",
        "event.work_reminders",
        "todo.work",
    ]


async def test_the_poll_asks_for_no_rights_a_server_refused_to_tell(
    hass: HomeAssistant, principal: Mock
) -> None:
    def answer(props: list, **_: object) -> Mock:
        if any(prop.tag == CurrentUserPrivilegeSet.tag for prop in props):
            raise requests.RequestException("403")
        return listed

    listed = principal.calendar_home_set.get_properties.return_value
    principal.calendar_home_set.get_properties.side_effect = answer
    entry = await _setup_on_account(hass)

    assert entry.runtime_data.colors.last_update_success


def _renamed_by_the_server(principal: Mock) -> Mock:
    calendar = principal.calendars.return_value[0]
    calendar.set_properties.side_effect = lambda props: setattr(
        calendar, "name", props[0].value
    )
    return calendar


@pytest.mark.parametrize("entity_id", ["calendar.personal", "todo.personal"])
async def test_a_rename_in_home_assistant_renames_the_calendar_on_the_server(
    hass: HomeAssistant, principal: Mock, entity_id: str
) -> None:
    await _setup_on_account(hass)
    calendar = _renamed_by_the_server(principal)

    er.async_get(hass).async_update_entity(entity_id, name="Private")
    await hass.async_block_till_done()

    calendar.set_properties.assert_called_once()
    assert calendar.set_properties.call_args.args[0][0].value == "Private"
    assert er.async_get(hass).async_get(entity_id).name is None
    assert hass.states.get("calendar.personal").name == "Private"
    assert hass.states.get("todo.personal").name == "Private"


async def test_a_rename_of_a_read_only_calendar_stays_in_home_assistant(
    hass: HomeAssistant, principal: Mock
) -> None:
    await _setup_on_account(hass, {CONF_READ_ONLY: True})
    calendar = _renamed_by_the_server(principal)

    er.async_get(hass).async_update_entity("calendar.personal", name="Private")
    await hass.async_block_till_done()

    calendar.set_properties.assert_not_called()
    assert er.async_get(hass).async_get("calendar.personal").name == "Private"


async def test_a_rename_the_server_refuses_stays_in_home_assistant(
    hass: HomeAssistant, principal: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    await _setup_on_account(hass)
    principal.calendars.return_value[0].set_properties.side_effect = OSError("boom")

    er.async_get(hass).async_update_entity("calendar.personal", name="Private")
    await hass.async_block_till_done()

    assert er.async_get(hass).async_get("calendar.personal").name == "Private"
    assert principal.calendars.call_count == 1
    assert "Could not rename Personal on the server" in caplog.text


async def test_a_name_kept_on_a_read_only_calendar_stays_local_once_it_is_writable(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry = await _setup_on_account(hass, {CONF_READ_ONLY: True})
    calendar = _renamed_by_the_server(principal)
    er.async_get(hass).async_update_entity("calendar.personal", name="Mine only")
    await hass.async_block_till_done()

    hass.config_entries.async_update_entry(entry, options={CONF_READ_ONLY: False})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    calendar.set_properties.assert_not_called()
    assert hass.states.get("calendar.personal").name == "Mine only"


async def test_a_rename_the_server_refused_is_not_tried_again_at_the_next_load(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry = await _setup_on_account(hass)
    calendar = principal.calendars.return_value[0]
    calendar.set_properties.side_effect = OSError("forbidden")
    er.async_get(hass).async_update_entity("calendar.personal", name="Private")
    await hass.async_block_till_done()
    _rename_on_server(principal, "Team")
    calendar = _renamed_by_the_server(principal)
    calendar.set_properties.reset_mock()

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    calendar.set_properties.assert_not_called()
    assert hass.states.get("calendar.personal").name == "Private"


@pytest.mark.parametrize("entity_id", ["calendar.personal", "todo.personal"])
async def test_a_rename_while_the_account_waits_for_its_server_reaches_it_later(
    hass: HomeAssistant, principal: Mock, entity_id: str
) -> None:
    entry = await _setup_on_account(hass)
    calendar = _renamed_by_the_server(principal)
    listed = principal.calendars.return_value
    principal.calendars.side_effect = requests.ConnectionError("down")
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY

    er.async_get(hass).async_update_entity(entity_id, name="Errands")
    await hass.async_block_till_done()
    principal.calendars.side_effect = None
    principal.calendars.return_value = listed
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    calendar.set_properties.assert_called_once()
    assert calendar.set_properties.call_args.args[0][0].value == "Errands"
    assert er.async_get(hass).async_get(entity_id).name is None
    assert hass.states.get("calendar.personal").name == "Errands"
    assert hass.states.get("todo.personal").name == "Errands"


async def test_a_rename_of_a_read_only_calendar_while_unloaded_stays_local(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry = await _setup_on_account(hass, {CONF_READ_ONLY: True})
    calendar = _renamed_by_the_server(principal)
    await hass.config_entries.async_unload(entry.entry_id)

    er.async_get(hass).async_update_entity("calendar.personal", name="Private")
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    calendar.set_properties.assert_not_called()
    assert hass.states.get("calendar.personal").name == "Private"


async def test_a_name_given_before_the_update_is_not_written_to_the_server(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "calendar",
        DOMAIN,
        f"{entry.entry_id}-/remote.php/dav/Personal",
        suggested_object_id="personal",
        config_entry=entry,
    )
    er.async_get(hass).async_update_entity("calendar.personal", name="My calendar")

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    principal.calendars.return_value[0].set_properties.assert_not_called()
    assert hass.states.get("calendar.personal").name == "My calendar"


async def test_a_selection_stored_by_name_survives_a_rename_on_the_server(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry = await _setup_on_account(hass, {CONF_CALENDARS: ["Personal"]})
    assert entry.options[CONF_CALENDARS] == ["/remote.php/dav/Personal"]

    _rename_on_server(principal, "Private")
    await _next_poll(hass)

    assert er.async_get(hass).async_get("calendar.personal") is not None
    assert hass.states.get("calendar.personal").name == "Private"


async def test_a_calendar_deleted_on_the_server_reloads_the_entry(
    hass: HomeAssistant, principal: Mock
) -> None:
    await _setup_on_account(hass)

    principal.calendars.return_value = []
    _home_set(principal)
    await _next_poll(hass)

    assert principal.calendars.call_count == 2


async def test_the_entities_of_a_calendar_deleted_on_the_server_go(
    hass: HomeAssistant, principal: Mock
) -> None:
    """Not on the first miss: a server having a bad minute lists a calendar short."""
    await _setup_on_account(hass)
    registry = er.async_get(hass)

    principal.calendars.return_value = []
    _home_set(principal)
    await _next_poll(hass)
    await _next_poll(hass)
    assert registry.async_get("calendar.personal") is not None

    await _next_poll(hass)
    assert registry.async_get("calendar.personal") is None
    assert registry.async_get("todo.personal") is None
    assert registry.async_get("event.personal_reminders") is None


async def test_a_listed_calendar_with_a_longer_name_does_not_keep_a_deleted_one(
    hass: HomeAssistant, principal: Mock
) -> None:
    longer = _calendar("My_Personal")
    principal.calendars.return_value = [_calendar("Personal"), longer]
    _home_set(principal)
    await _setup_on_account(hass)

    principal.calendars.return_value = [longer]
    _home_set(principal)
    for _ in range(3):
        await _next_poll(hass)

    assert er.async_get(hass).async_get("calendar.personal") is None


async def _setup_then_delete_work(
    hass: HomeAssistant, principal: Mock, options: dict, polls: int = 3
) -> MockConfigEntry:
    principal.calendars.return_value = [_calendar("Personal"), _calendar("Work")]
    _home_set(principal)
    entry = await _setup_on_account(hass, options)
    principal.calendars.return_value = [_calendar("Personal")]
    _home_set(principal)
    for _ in range(polls):
        await _next_poll(hass)
    return entry


async def test_a_calendar_deleted_on_the_server_leaves_the_stored_options(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry = await _setup_then_delete_work(
        hass,
        principal,
        {
            CONF_CALENDARS: ["/remote.php/dav/Personal", "/remote.php/dav/Work"],
            CONF_CALENDAR_OPTIONS: {"/remote.php/dav/Work": {CONF_READ_ONLY: True}},
        },
    )

    assert entry.options[CONF_CALENDARS] == ["/remote.php/dav/Personal"]
    assert entry.options[CONF_CALENDAR_OPTIONS] == {}


async def test_the_only_selected_calendar_deleted_on_the_server_selects_no_other(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry = await _setup_then_delete_work(
        hass, principal, {CONF_CALENDARS: ["/remote.php/dav/Work"]}
    )

    assert entry.options[CONF_CALENDARS] == ["/remote.php/dav/Work"]
    assert er.async_get(hass).async_get("calendar.personal") is None


@pytest.mark.parametrize("polls", [1, 3], ids=["just now", "a while ago"])
async def test_ticking_every_calendar_follows_the_server_after_one_was_deleted(
    hass: HomeAssistant, principal: Mock, polls: int
) -> None:
    entry = await _setup_then_delete_work(
        hass,
        principal,
        {CONF_CALENDARS: ["/remote.php/dav/Personal", "/remote.php/dav/Work"]},
        polls,
    )
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "account"}
    )

    await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_CALENDARS: ["/remote.php/dav/Personal"],
            CONF_SCAN_INTERVAL: 15,
            CONF_DAYS: 7,
            CONF_INCLUDE_ALL_DAY: True,
            CONF_READ_ONLY: False,
        },
    )
    await hass.async_block_till_done()

    assert CONF_CALENDARS not in entry.options


async def test_ticking_every_calendar_keeps_one_whose_home_did_not_answer(
    hass: HomeAssistant, principal: Mock
) -> None:
    """The listing leaves out a calendar of another account while that fails."""
    selected = ["/remote.php/dav/Personal", "/remote.php/dav/anna/Work"]
    principal.calendars.return_value = [_calendar("Personal"), _calendar("anna/Work")]
    entry = await _setup_on_account(hass, {CONF_CALENDARS: selected})
    principal.calendars.return_value = [_calendar("Personal")]
    _home_set(principal)
    await _next_poll(hass)
    assert entry.runtime_data.colors.data

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "account"}
    )
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_CALENDARS: selected[:1]}
    )
    await hass.async_block_till_done()

    assert entry.options[CONF_CALENDARS] == selected


async def test_the_reminder_entity_stays_while_its_calendar_is_listed(
    hass: HomeAssistant, principal: Mock
) -> None:
    await _setup_on_account(hass)

    for _ in range(3):
        await _next_poll(hass)

    assert er.async_get(hass).async_get("event.personal_reminders") is not None


async def test_a_selected_calendar_the_listing_missed_is_loaded_at_the_next_poll(
    hass: HomeAssistant, principal: Mock
) -> None:
    [personal] = principal.calendars.return_value
    principal.calendars.return_value = []
    await _setup_on_account(hass, {CONF_CALENDARS: ["/remote.php/dav/Personal"]})
    assert hass.states.get("calendar.personal") is None

    principal.calendars.return_value = [personal]
    await _next_poll(hass)

    assert hass.states.get("calendar.personal") is not None


async def test_a_calendar_only_the_poll_reports_neither_reloads_nor_goes(
    hass: HomeAssistant, principal: Mock
) -> None:
    """The listing and the poll disagreeing for good must not reload on every poll,
    nor take the entities of a calendar the poll still sees."""
    entry = await _setup_on_account(hass)
    principal.calendars.return_value = []
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        for _ in range(3):
            await _next_poll(hass)

    reload.assert_not_called()
    assert er.async_get(hass).async_get("calendar.personal") is not None


async def test_a_delegation_missed_at_setup_keeps_its_entities(
    hass: HomeAssistant, principal: Mock
) -> None:
    own = principal.calendars.return_value
    home = Mock(url="https://cloud.example.com/remote.php/dav/anna/")
    home.get_properties.return_value = propfind_answer(
        {
            "/remote.php/dav/anna/work/": {
                dav.DisplayName.tag: Mock(text="anna/work"),
                dav.ResourceType.tag: (dav.Collection.tag, cdav.Calendar.tag),
            }
        }
    )
    delegation = Delegation(home, ["mailto:anna@example.com"], "anna")
    listings = [([*own, _calendar("anna/work")], [delegation])]
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch(
            "custom_components.ha_caldav.account_calendars",
            side_effect=lambda _client: listings[-1],
        ),
    ):
        entry = await _setup_on_account(hass)
        assert er.async_get(hass).async_get("calendar.anna_work") is not None

        listings.append((own, None))
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        for _ in range(3):
            await _next_poll(hass)

    assert er.async_get(hass).async_get("calendar.anna_work") is not None


async def test_a_delegation_missed_at_setup_comes_back_once_the_server_answers(
    hass: HomeAssistant, principal: Mock
) -> None:
    own = principal.calendars.return_value
    home = Mock(url="https://cloud.example.com/remote.php/dav/anna/")
    home.get_properties.return_value = propfind_answer(
        {
            "/remote.php/dav/anna/work/": {
                dav.DisplayName.tag: Mock(text="anna/work"),
                dav.ResourceType.tag: (dav.Collection.tag, cdav.Calendar.tag),
            }
        }
    )
    delegation = Delegation(home, ["mailto:anna@example.com"], "anna")
    full = ([*own, _calendar("anna/work")], [delegation])
    listings = [full]
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch(
            "custom_components.ha_caldav.account_calendars",
            side_effect=lambda _client: listings[-1],
        ),
    ):
        entry = await _setup_on_account(hass)
        assert hass.states.get("calendar.anna_work").state != "unavailable"

        listings.append((own, None))
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        listings.append(full)
        for _ in range(5):
            await _next_poll(hass)

    assert hass.states.get("calendar.anna_work").state != "unavailable"


async def test_a_delegation_taken_back_while_the_server_could_not_tell_goes(
    hass: HomeAssistant, principal: Mock
) -> None:
    own = principal.calendars.return_value
    home = Mock(url="https://cloud.example.com/remote.php/dav/anna/")
    _holding(home, "work")
    delegation = Delegation(home, ["mailto:anna@example.com"], "anna")
    listings = [([*own, _calendar("anna/work")], [delegation])]
    listing = Mock(side_effect=lambda _client: listings[-1])
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch("custom_components.ha_caldav.account_calendars", listing),
    ):
        entry = await _setup_on_account(hass)
        listings.append((own, None))
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        listings.append((own, []))
        for _ in range(4):
            await _next_poll(hass)
        before = listing.call_count
        await _next_poll(hass)

    assert er.async_get(hass).async_get("calendar.anna_work") is None
    assert listing.call_count == before


def _holding(home: Mock, *names: str) -> None:
    home.get_properties.return_value = propfind_answer(
        {
            f"/remote.php/dav/anna/{name}/": {
                dav.DisplayName.tag: Mock(text=name),
                dav.ResourceType.tag: (dav.Collection.tag, cdav.Calendar.tag),
            }
            for name in names
        }
    )


def _listings(answers: list) -> Mock:
    return Mock(
        side_effect=lambda _client: answers.pop(0) if len(answers) > 1 else answers[0]
    )


async def test_an_own_calendar_shared_back_since_setup_is_not_listed_at_every_poll(
    hass: HomeAssistant, principal: Mock
) -> None:
    personal, work = principal.calendars.return_value[0], _calendar("anna/work")
    home = Mock(url="https://cloud.example.com/remote.php/dav/anna/")
    _holding(home, "work")
    answers = [
        ([personal, work], [Delegation(home, ["mailto:anna@example.com"], "anna")])
    ]
    listing = _listings(answers)
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch("custom_components.ha_caldav.account_calendars", listing),
    ):
        await _setup_on_account(hass)
        _holding(home, "work", "personal_shared_by_iven")
        later = Delegation(
            home,
            ["mailto:anna@example.com"],
            "anna",
            own=frozenset({"/remote.php/dav/anna/personal_shared_by_iven"}),
        )
        answers[:] = [([personal, work], [later])]
        before = listing.call_count
        with patch.object(hass.config_entries, "async_schedule_reload") as reload:
            for _ in range(4):
                await _next_poll(hass)

    assert listing.call_count - before == 1
    reload.assert_not_called()


async def test_a_server_that_never_tells_its_delegations_does_not_reload_the_account(
    hass: HomeAssistant, principal: Mock
) -> None:
    own, work = principal.calendars.return_value, _calendar("anna/work")
    home = Mock(url="https://cloud.example.com/remote.php/dav/anna/")
    _holding(home, "work")
    answers = [([*own, work], [Delegation(home, [], "anna")])]
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch("custom_components.ha_caldav.account_calendars", _listings(answers)),
    ):
        entry = await _setup_on_account(hass)
        answers[:] = [(own, None)]
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        with patch.object(hass.config_entries, "async_schedule_reload") as reload:
            for _ in range(4):
                await _next_poll(hass)

    reload.assert_not_called()
    assert er.async_get(hass).async_get("calendar.anna_work") is not None


async def test_the_entities_of_a_server_moved_away_from_go(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x", minor_version=2
    )
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "calendar",
        DOMAIN,
        f"{entry.entry_id}-/jane/work",
        suggested_object_id="old_server_work",
        config_entry=entry,
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for _ in range(3):
        await _next_poll(hass)

    assert er.async_get(hass).async_get("calendar.old_server_work") is None


async def test_an_entry_from_a_later_major_version_is_not_migrated(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id="x", version=2)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.MIGRATION_ERROR


async def test_the_migration_itself_refuses_a_later_major_version(
    hass: HomeAssistant,
) -> None:
    """Home Assistant 2026.3 hands such an entry to the migration unchecked."""
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id="x", version=2)
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry) is False
    assert entry.unique_id == "x"


async def test_a_second_spelling_of_one_account_keeps_its_own_key(
    hass: HomeAssistant,
) -> None:
    held = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        unique_id="https://cloud.example.com/remote.php/dav#iven",
        minor_version=2,
    )
    held.add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**ENTRY_DATA, CONF_URL: "https://Cloud.example.com:443/remote.php/dav/"},
        unique_id="https://Cloud.example.com:443/remote.php/dav/#iven",
        minor_version=1,
    )
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry)

    assert entry.unique_id == "https://Cloud.example.com:443/remote.php/dav/#iven"
    assert entry.minor_version == 2


async def test_a_rename_saved_with_a_new_entity_id_reaches_the_server(
    hass: HomeAssistant, principal: Mock
) -> None:
    # Core re-adds the entity instead of reporting the update.
    await _setup_on_account(hass)
    calendar = _renamed_by_the_server(principal)

    er.async_get(hass).async_update_entity(
        "calendar.personal", name="Private", new_entity_id="calendar.private"
    )
    await hass.async_block_till_done()
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    calendar.set_properties.assert_called_once()
    assert calendar.set_properties.call_args.args[0][0].value == "Private"


async def test_a_401_on_the_entered_url_still_tries_the_bootstrap(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)
    listed = Mock()
    listed.calendars.return_value = [_calendar("Personal")]
    refusals = iter([AuthorizationError(reason="Unauthorized")])

    def principal() -> Mock:
        if (refusal := next(refusals, None)) is not None:
            raise refusal
        return listed

    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.side_effect = principal
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED


async def test_a_color_poll_turned_away_asks_for_a_new_password(
    hass: HomeAssistant,
) -> None:
    entry = await _setup(hass)
    colors = entry.runtime_data.colors
    colors.client.principal.side_effect = AuthorizationError(reason="Unauthorized")

    await colors.async_refresh()
    await hass.async_block_till_done()

    assert any(
        flow["context"]["source"] == "reauth"
        for flow in hass.config_entries.flow.async_progress()
    )


async def test_an_entry_left_by_a_later_minor_version_is_not_migrated_back(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data=ENTRY_DATA, unique_id="kept", minor_version=3
    )
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry)

    assert entry.unique_id == "kept"
    assert entry.minor_version == 3


async def test_setup_records_the_principal_an_older_entry_lacks(
    hass: HomeAssistant,
) -> None:
    """The flow tells an account entered by another of its urls apart by it."""
    principal = "https://cloud.example.com/remote.php/dav/principals/users/iven/"
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.url = principal
        client.return_value.principal.return_value.calendars.return_value = []
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.data == {**ENTRY_DATA, CONF_PRINCIPAL: principal}


@pytest.mark.parametrize(
    ("silent", "listings"),
    [
        (["anna"], 0),
        (["anna", None, "anna"], 0),
        (["anna", "carl"], 0),
        (["anna", "anna"], 1),
    ],
    ids=["once", "twice_apart", "one_each", "twice_in_a_row"],
)
async def test_a_delegated_home_reloads_the_entry_only_once_it_stays_silent(
    hass: HomeAssistant, principal: Mock, silent: list[str | None], listings: int
) -> None:
    homes = {}
    for owner in ("anna", "carl"):
        homes[owner] = Mock(url=f"https://cloud.example.com/remote.php/dav/{owner}/")
        homes[owner].get_properties.return_value = propfind_answer(
            {
                f"/remote.php/dav/{owner}/": {
                    dav.ResourceType.tag: (dav.Collection.tag,)
                },
                f"/remote.php/dav/{owner}/work/": {
                    dav.DisplayName.tag: Mock(text=f"{owner}/work"),
                    dav.ResourceType.tag: (dav.Collection.tag, cdav.Calendar.tag),
                },
            }
        )
    listing = (
        [
            *principal.calendars.return_value,
            *(_calendar(f"{owner}/work") for owner in homes),
        ],
        [Delegation(home, [], owner) for owner, home in homes.items()],
    )
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch(
            "custom_components.ha_caldav.account_calendars", return_value=listing
        ) as asked,
    ):
        await _setup_on_account(hass)
        asked.reset_mock()
        for failing in [*silent, None]:
            for owner, home in homes.items():
                home.get_properties.side_effect = (
                    NotFoundError("503") if owner == failing else None
                )
            await _next_poll(hass)

    assert asked.call_count == listings


async def test_a_failed_poll_does_not_count_as_another_miss_of_a_calendar(
    hass: HomeAssistant, principal: Mock
) -> None:
    _add_shopping(principal)
    entry = await _setup_on_account(hass)
    principal.calendars.return_value = [_calendar("Personal")]
    _home_set(principal)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    await _next_poll(hass)
    principal.calendar_home_set.get_properties.side_effect = OSError("down")
    for _ in range(3):
        await _next_poll(hass)

    assert er.async_get(hass).async_get("calendar.shopping") is not None


async def test_a_calendar_sogo_finds_only_as_its_copy_is_loaded_at_the_next_poll(
    hass: HomeAssistant, principal: Mock
) -> None:
    await _setup_on_account(hass)
    own = principal.calendars.return_value
    theirs = _calendar("admin/personal")
    home = Mock(url="https://cloud.example.com/remote.php/dav/admin/")
    home.get_properties.return_value = propfind_answer({})
    copy = _calendar("admin_personal")
    delegation = Delegation(
        home, [], "admin", copies={calendar_key(copy.url): calendar_key(theirs.url)}
    )
    principal.calendars.return_value = [*own, copy]
    _home_set(principal)
    with patch(
        "custom_components.ha_caldav.account_calendars",
        return_value=([*own, theirs], [delegation]),
    ):
        await _next_poll(hass)

    assert hass.states.get("calendar.admin_personal") is not None


async def test_a_delegated_home_that_does_not_answer_keeps_its_calendars(
    hass: HomeAssistant, principal: Mock
) -> None:
    own = principal.calendars.return_value
    home = Mock(url="https://cloud.example.com/remote.php/dav/anna/")
    home.get_properties.return_value = propfind_answer(
        {
            "/remote.php/dav/anna/work/": {
                dav.DisplayName.tag: Mock(text="anna/work"),
                dav.ResourceType.tag: (dav.Collection.tag, cdav.Calendar.tag),
            }
        }
    )
    delegation = Delegation(home, ["mailto:anna@example.com"], "anna")
    listings = [([*own, _calendar("anna/work")], [delegation])]
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch(
            "custom_components.ha_caldav.account_calendars",
            side_effect=lambda _client: listings[-1],
        ),
    ):
        entry = await _setup_on_account(hass)
        listings.append((own, [delegation]))
        home.get_properties.side_effect = NotFoundError("Notes")
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        for _ in range(3):
            await _next_poll(hass)

    assert er.async_get(hass).async_get("calendar.anna_work") is not None


async def test_unloading_an_account_closes_its_connection(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [
            _calendar("Personal")
        ]
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        client.return_value.close.reset_mock()

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    client.return_value.close.assert_called_once()


_KINDS = (("calendar", ""), ("todo", "-todo"), ("event", "-reminder"))


def _sogo_copy(hass: HomeAssistant, freezer, registered: tuple[str, ...]):
    """Return an account whose listing leaves out SOGo's copy, and its entry.

    Registered are the calendars entities exist for, the oldest first.
    """
    personal, copied = _calendar("Personal"), _calendar("admin_personal")
    theirs = _calendar("admin/personal")
    home = Mock(url="https://cloud.example.com/remote.php/dav/admin/")
    home.get_properties.return_value = propfind_answer(
        {
            "/remote.php/dav/admin/personal/": {
                dav.DisplayName.tag: Mock(text="admin/personal"),
                dav.ResourceType.tag: (dav.Collection.tag, cdav.Calendar.tag),
            }
        }
    )
    delegation = Delegation(
        home,
        ["mailto:admin@example.com"],
        "admin",
        copies={calendar_key(copied.url): calendar_key(theirs.url)},
    )
    entry = MockConfigEntry(
        domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x", minor_version=2
    )
    entry.add_to_hass(hass)
    urls = {"copy": copied.url, "original": theirs.url}
    for name in registered:
        for domain, suffix in _KINDS:
            er.async_get(hass).async_get_or_create(
                domain,
                DOMAIN,
                f"{entry.entry_id}-{calendar_key(urls[name])}{suffix}",
                suggested_object_id=name,
                config_entry=entry,
            )
        freezer.tick(timedelta(days=1))
    return entry, ([personal, theirs], [delegation]), theirs


async def test_a_selected_calendar_subscribed_to_again_on_sogo_stays(
    hass: HomeAssistant, principal: Mock
) -> None:
    own = principal.calendars.return_value
    theirs = _calendar("admin/personal")
    copy = _calendar("admin_personal")
    selected = [calendar_key(item.url) for item in (*own, theirs)]
    entry = await _setup_on_account(hass, {CONF_CALENDARS: selected})
    record = er.async_get(hass).async_get_or_create(
        "calendar",
        DOMAIN,
        f"{entry.entry_id}-{calendar_key(theirs.url)}",
        config_entry=entry,
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await _next_poll(hass)

    home = Mock(url="https://cloud.example.com/remote.php/dav/admin/")
    home.get_properties.return_value = propfind_answer({})
    delegation = Delegation(
        home, [], "admin", copies={calendar_key(copy.url): calendar_key(theirs.url)}
    )
    principal.calendars.return_value = [*own, copy]
    _home_set(principal)
    with patch(
        "custom_components.ha_caldav.account_calendars",
        return_value=([*own, theirs], [delegation]),
    ) as listing:
        await _next_poll(hass)
        await _next_poll(hass)

    assert entry.options[CONF_CALENDARS] == selected
    assert hass.states.get(record.entity_id).state != "unavailable"
    assert listing.call_count == 2


@pytest.mark.parametrize(
    ("registered", "disabled", "kept"),
    [
        (("copy", "original"), (), "copy"),
        (("original", "copy"), (), "original"),
        (("copy",), (), "copy"),
        (("copy", "original"), ("copy",), "original"),
        (("original", "copy"), ("original",), "copy"),
        (("copy", "original"), ("copy", "original"), "copy"),
    ],
)
async def test_the_older_entity_of_a_calendar_sogo_lists_twice_survives(
    hass: HomeAssistant,
    principal: Mock,
    freezer,
    registered: tuple[str, ...],
    disabled: tuple[str, ...],
    kept: str,
) -> None:
    """v1.6.2 listed only the original, v1.7.0 and versions before v1.6.2 both."""
    entry, listing, theirs = _sogo_copy(hass, freezer, registered)
    for name in disabled:
        for domain, _ in _KINDS:
            er.async_get(hass).async_update_entity(
                f"{domain}.{name}", disabled_by=er.RegistryEntryDisabler.USER
            )
    _home_set(principal)
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch("custom_components.ha_caldav.account_calendars", return_value=listing),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        for _ in range(3):
            await _next_poll(hass)

    registry = er.async_get(hass)
    key = f"{entry.entry_id}-{calendar_key(theirs.url)}"
    found = {
        record.entity_id: record.unique_id
        for record in er.async_entries_for_config_entry(registry, entry.entry_id)
        if "/admin" in record.unique_id
    }
    assert found == {f"{domain}.{kept}": f"{key}{suffix}" for domain, suffix in _KINDS}


async def test_the_entities_of_sogos_copy_go_with_the_first_setup(
    hass: HomeAssistant, principal: Mock, freezer
) -> None:
    entry, listing, _ = _sogo_copy(hass, freezer, ("original", "copy"))
    _home_set(principal)
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch("custom_components.ha_caldav.account_calendars", return_value=listing),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    assert [registry.async_get(f"{domain}.copy") for domain, _ in _KINDS] == [None] * 3


async def test_an_entity_turned_off_before_sogos_copy_came_stays_off(
    hass: HomeAssistant, principal: Mock, freezer
) -> None:
    """v1.7.0 added an enabled one for the copy beside it."""
    entry, listing, theirs = _sogo_copy(hass, freezer, ("original",))
    registry = er.async_get(hass)
    registry.async_update_entity(
        "todo.original", disabled_by=er.RegistryEntryDisabler.USER
    )
    freezer.tick(timedelta(days=1))
    (copy,) = listing[1][0].copies
    for domain, suffix in _KINDS:
        registry.async_get_or_create(
            domain, DOMAIN, f"{entry.entry_id}-{copy}{suffix}", config_entry=entry
        )
    _home_set(principal)
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch("custom_components.ha_caldav.account_calendars", return_value=listing),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    key = f"{entry.entry_id}-{calendar_key(theirs.url)}"
    assert {
        record.entity_id: record.disabled
        for record in er.async_entries_for_config_entry(registry, entry.entry_id)
        if record.unique_id.startswith(key)
    } == {"calendar.original": False, "todo.original": True, "event.original": False}


@pytest.mark.parametrize("both", [False, True])
async def test_the_options_of_sogos_copy_move_to_the_calendar_it_copies(
    hass: HomeAssistant, both: bool
) -> None:
    """The options the calendar has itself win."""
    own, theirs = _calendar("Personal"), _calendar("admin/personal")
    copy = calendar_key("https://cloud.example.com/remote.php/dav/admin_personal")
    delegation = Delegation(
        Mock(url="https://cloud.example.com/remote.php/dav/admin/"),
        ["mailto:admin@example.com"],
        "admin",
        copies={copy: calendar_key(theirs.url)},
    )
    options = {
        CONF_CALENDARS: [calendar_key(own.url), copy],
        CONF_CALENDAR_OPTIONS: {copy: {CONF_READ_ONLY: not both}},
    }
    if both:
        options[CONF_CALENDARS].append(calendar_key(theirs.url))
        options[CONF_CALENDAR_OPTIONS][calendar_key(theirs.url)] = {
            CONF_READ_ONLY: True
        }
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch(
            "custom_components.ha_caldav.account_calendars",
            return_value=([own, theirs], [delegation]),
        ),
    ):
        entry = await _setup_with(hass, [], options)

    assert entry.options[CONF_CALENDARS] == [
        calendar_key(own.url),
        calendar_key(theirs.url),
    ]
    assert entry.options[CONF_CALENDAR_OPTIONS] == {
        calendar_key(theirs.url): {CONF_READ_ONLY: True}
    }
    assert hass.states.get("calendar.admin_personal") is not None
