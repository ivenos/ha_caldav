from datetime import timedelta
from typing import Any
from unittest.mock import Mock, patch

from caldav.davclient import requests
from caldav.elements import cdav, dav
from caldav.lib.error import AuthorizationError, NotFoundError
from conftest import propfind_answer
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_TIMEOUT,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.ha_caldav import async_migrate_entry, async_noted_copies
from custom_components.ha_caldav.capability import Delegation
from custom_components.ha_caldav.config_flow import _options_on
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
)
from custom_components.ha_caldav.coordinator import todo_unique_id
from custom_components.ha_caldav.entity import PRIVATE, noted_copies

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


@pytest.mark.parametrize("server", [True, False])
async def test_a_calendar_missing_from_the_answer_follows_the_server(
    hass: HomeAssistant, server: bool
) -> None:
    _, board, _ = await _setup_with_a_board(
        hass, {"return_value": {"/remote.php/dav/Personal": server}}
    )

    assert board.objects_by_sync_token.called is server


async def test_an_answer_without_any_listed_calendar_keeps_the_sync_report(
    hass: HomeAssistant,
) -> None:
    _, board, personal = await _setup_with_a_board(
        hass, {"return_value": {"/remote.php/dav": False}}
    )

    board.objects_by_sync_token.assert_called()
    personal.objects_by_sync_token.assert_called()


async def test_collections_that_are_not_listed_calendars_do_not_count(
    hass: HomeAssistant,
) -> None:
    _, board, personal = await _setup_with_a_board(
        hass,
        {
            "return_value": {
                "/remote.php/dav": True,
                "/remote.php/dav/inbox": True,
                "/remote.php/dav/Board": False,
            }
        },
    )

    board.objects_by_sync_token.assert_not_called()
    personal.objects_by_sync_token.assert_not_called()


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


async def test_a_delegated_calendar_missing_from_the_answer_follows_the_server(
    hass: HomeAssistant,
) -> None:
    _, board, _ = await _setup_with_a_delegation(
        hass, {"return_value": {"/remote.php/dav/Personal": True}}
    )

    board.objects_by_sync_token.assert_called()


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


async def _connect_with(hass: HomeAssistant, error, url: str | None = None):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="iven",
        data={**ENTRY_DATA, **({CONF_URL: url} if url else {})},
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


def _home_set(principal: Mock) -> None:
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
        }
    principal.calendar_home_set.get_properties.return_value = propfind_answer(found)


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


async def _setup_then_delete_work(
    hass: HomeAssistant, principal: Mock, options: dict
) -> MockConfigEntry:
    principal.calendars.return_value = [_calendar("Personal"), _calendar("Work")]
    _home_set(principal)
    entry = await _setup_on_account(hass, options)
    principal.calendars.return_value = [_calendar("Personal")]
    _home_set(principal)
    for _ in range(3):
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


async def test_ticking_every_calendar_follows_the_server_after_one_was_deleted(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry = await _setup_then_delete_work(
        hass,
        principal,
        {CONF_CALENDARS: ["/remote.php/dav/Personal", "/remote.php/dav/Work"]},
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


@pytest.mark.parametrize("new", ["own_calendar_shared_back", "copy"])
async def test_a_copy_or_own_calendar_new_since_setup_is_not_listed_at_every_poll(
    hass: HomeAssistant, principal: Mock, new: str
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
        if new == "copy":
            share = _calendar("work_shared_by_anna")
            principal.calendars.return_value = [personal, share]
            _home_set(principal)
            later = Delegation(
                home,
                ["mailto:anna@example.com"],
                "anna",
                copies={calendar_key(share.url): calendar_key(work.url)},
            )
        else:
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


async def test_a_delegated_home_the_listing_misses_keeps_its_copies_out_of_the_poll(
    hass: HomeAssistant, principal: Mock
) -> None:
    personal = principal.calendars.return_value[0]
    share, work = _calendar("work_shared_by_anna"), _calendar("anna/work")
    principal.calendars.return_value = [personal, share]
    _home_set(principal)
    home = Mock(url="https://cloud.example.com/remote.php/dav/anna/")
    _holding(home, "work")
    copies = {calendar_key(share.url): calendar_key(work.url)}
    answers = [
        (
            [personal, work],
            [Delegation(home, ["mailto:anna@example.com"], "anna", copies)],
        )
    ]
    listing = _listings(answers)
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch("custom_components.ha_caldav.account_calendars", listing),
    ):
        await _setup_on_account(hass)
        _holding(home, "work", "personal_shared_by_iven")
        missed = (
            [personal, share],
            [Delegation(home, ["mailto:anna@example.com"], "anna", listed=False)],
        )
        own = frozenset({"/remote.php/dav/anna/personal_shared_by_iven"})
        read = Delegation(home, ["mailto:anna@example.com"], "anna", copies, own)
        answers[:] = [missed, missed, ([personal, work], [read])]
        before = listing.call_count
        with patch.object(hass.config_entries, "async_schedule_reload") as reload:
            for _ in range(5):
                await _next_poll(hass)

    reload.assert_not_called()
    assert listing.call_count - before == 3


@pytest.mark.parametrize("older", ["delegated", "share"])
async def test_the_older_entity_follows_a_share_kept_in_place_of_a_delegated_calendar(
    hass: HomeAssistant, principal: Mock, older: str
) -> None:
    personal, share = _calendar("Personal"), _calendar("team_shared_by_admin")
    principal.calendars.return_value = [personal, share]
    _home_set(principal)
    theirs = _calendar("admin/team")
    delegation = Delegation(
        Mock(url="https://cloud.example.com/remote.php/dav/admin/"),
        ["mailto:admin@example.com"],
        "admin",
        copies={calendar_key(theirs.url): calendar_key(share.url)},
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="iven",
        data=ENTRY_DATA,
        unique_id="x",
        minor_version=2,
        options={CONF_CALENDAR_OPTIONS: {calendar_key(theirs.url): {CONF_DAYS: 3}}},
    )
    entry.add_to_hass(hass)
    first, second = (theirs, share) if older == "delegated" else (share, theirs)
    for calendar, object_id in ((first, "team"), (second, "team_2")):
        er.async_get(hass).async_get_or_create(
            "calendar",
            DOMAIN,
            f"{entry.entry_id}-{calendar_key(calendar.url)}",
            suggested_object_id=object_id,
            config_entry=entry,
        )
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch(
            "custom_components.ha_caldav.account_calendars",
            return_value=([personal, share], [delegation]),
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    assert registry.async_get("calendar.team").unique_id == (
        f"{entry.entry_id}-{calendar_key(share.url)}"
    )
    assert registry.async_get("calendar.team_2") is None
    assert entry.options[CONF_CALENDAR_OPTIONS] == {
        calendar_key(share.url): {CONF_DAYS: 3}
    }


async def test_the_entity_of_a_share_from_the_delegator_survives_the_upgrade(
    hass: HomeAssistant, principal: Mock
) -> None:
    personal, copied = _calendar("Personal"), _calendar("personal_shared_by_admin")
    principal.calendars.return_value = [personal, copied]
    _home_set(principal)
    theirs = _calendar("admin/personal")
    home = Mock(url="https://cloud.example.com/remote.php/dav/admin/")
    home.get_properties.return_value = propfind_answer(
        {
            "/remote.php/dav/admin/personal/": {
                dav.DisplayName.tag: Mock(text="personal"),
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
    er.async_get(hass).async_get_or_create(
        "calendar",
        DOMAIN,
        f"{entry.entry_id}-{calendar_key(copied.url)}",
        suggested_object_id="used_in_automations",
        config_entry=entry,
    )
    er.async_get(hass).async_get_or_create(
        "calendar",
        DOMAIN,
        f"{entry.entry_id}-{calendar_key(theirs.url)}",
        suggested_object_id="used_in_automations_2",
        config_entry=entry,
    )
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch(
            "custom_components.ha_caldav.account_calendars",
            return_value=([personal, theirs], [delegation]),
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        for _ in range(3):
            await _next_poll(hass)

    registry = er.async_get(hass)
    assert registry.async_get("calendar.used_in_automations").unique_id == (
        f"{entry.entry_id}-{calendar_key(theirs.url)}"
    )
    assert registry.async_get("calendar.used_in_automations_2") is None


def _delegated_home(owner: str, *names: str) -> Mock:
    home = Mock(url=f"https://cloud.example.com/remote.php/dav/{owner}/")
    home.get_properties.return_value = propfind_answer(
        {
            f"/remote.php/dav/{owner}/{name}/": {
                dav.DisplayName.tag: Mock(text=name),
                dav.ResourceType.tag: (dav.Collection.tag, cdav.Calendar.tag),
            }
            for name in names
        }
    )
    return home


async def _load_listing(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    calendars: list,
    delegations: list | None,
) -> None:
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch(
            "custom_components.ha_caldav.account_calendars",
            return_value=(calendars, delegations),
        ),
    ):
        if entry.state is ConfigEntryState.NOT_LOADED:
            await hass.config_entries.async_setup(entry.entry_id)
        else:
            await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        for _ in range(3):
            await _next_poll(hass)


def _team(principal: Mock):
    personal, share = _calendar("Personal"), _calendar("team_shared_by_admin")
    principal.calendars.return_value = [personal, share]
    _home_set(principal)
    entry = MockConfigEntry(
        domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x", minor_version=2
    )
    return entry, personal, share, _calendar("admin/team")


def _keys(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, str]:
    return {
        record.entity_id: record.unique_id.removeprefix(f"{entry.entry_id}-")
        for record in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }


@pytest.mark.parametrize("taken_back", ["share", "delegation"])
async def test_a_calendar_listed_once_keeps_its_entities_once_the_way_listed_is_gone(
    hass: HomeAssistant, principal: Mock, taken_back: str
) -> None:
    entry, personal, share, theirs = _team(principal)
    kept, left = (share, theirs) if taken_back == "share" else (theirs, share)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry,
        options={
            CONF_CALENDARS: [calendar_key(personal.url), calendar_key(kept.url)],
            CONF_CALENDAR_OPTIONS: {calendar_key(kept.url): {CONF_DAYS: 3}},
        },
    )
    home = _delegated_home("admin", "team")
    await _load_listing(
        hass,
        entry,
        [personal, kept],
        [
            Delegation(
                home,
                [],
                "admin",
                copies={calendar_key(left.url): calendar_key(kept.url)},
            )
        ],
    )
    before = _keys(hass, entry)
    assert len(before) == 6
    registry = er.async_get(hass)
    [calendar] = [
        entity_id for entity_id, key in before.items() if key == calendar_key(kept.url)
    ]
    area = ar.async_get(hass).async_create("Office")
    registry.async_update_entity(calendar, area_id=area.id)

    if taken_back == "share":
        principal.calendars.return_value = [personal]
        _home_set(principal)
        await _load_listing(
            hass, entry, [personal, theirs], [Delegation(home, [], "admin")]
        )
    else:
        await _load_listing(hass, entry, [personal, share], [])

    assert _keys(hass, entry) == {
        entity_id: key.replace(calendar_key(kept.url), calendar_key(left.url))
        for entity_id, key in before.items()
    }
    assert registry.async_get(calendar).area_id == area.id
    assert hass.states.get(calendar).state != "unavailable"
    assert entry.options == {
        CONF_CALENDARS: [calendar_key(personal.url), calendar_key(left.url)],
        CONF_CALENDAR_OPTIONS: {calendar_key(left.url): {CONF_DAYS: 3}},
    }


async def test_a_calendar_listed_once_follows_its_copy_kept_for_another_delegation(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs = _team(principal)
    entry.add_to_hass(hass)
    copy = calendar_key(share.url)
    await _load_listing(
        hass,
        entry,
        [personal, theirs],
        [
            Delegation(
                _delegated_home("admin", "team"),
                [],
                "admin",
                copies={copy: calendar_key(theirs.url)},
            )
        ],
    )
    bobs = _calendar("bob/team")
    before = _keys(hass, entry)

    await _load_listing(
        hass,
        entry,
        [personal, bobs],
        [
            Delegation(
                _delegated_home("bob", "team"),
                [],
                "bob",
                copies={copy: calendar_key(bobs.url)},
            )
        ],
    )

    assert _keys(hass, entry) == {
        entity_id: key.replace(calendar_key(theirs.url), calendar_key(bobs.url))
        for entity_id, key in before.items()
    }


async def test_a_calendar_listed_once_stays_put_while_the_delegations_are_unknown(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs = _team(principal)
    entry.add_to_hass(hass)
    await _load_listing(
        hass,
        entry,
        [personal, theirs],
        [
            Delegation(
                _delegated_home("admin", "team"),
                [],
                "admin",
                copies={calendar_key(share.url): calendar_key(theirs.url)},
            )
        ],
    )

    await _load_listing(hass, entry, [personal, share], None)
    assert _keys(hass, entry)["calendar.admin_team"] == calendar_key(theirs.url)

    await _load_listing(hass, entry, [personal, share], [])
    assert _keys(hass, entry)["calendar.admin_team"] == calendar_key(share.url)
    assert "calendar.team_shared_by_admin" not in _keys(hass, entry)


async def test_a_selected_calendar_moved_while_its_home_was_down_comes_back_with_it(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs = _team(principal)
    entry.add_to_hass(hass)
    selected = [calendar_key(personal.url), calendar_key(theirs.url)]
    hass.config_entries.async_update_entry(entry, options={CONF_CALENDARS: selected})
    home = _delegated_home("admin", "team")
    both = (
        [personal, theirs],
        [
            Delegation(
                home,
                [],
                "admin",
                copies={calendar_key(share.url): calendar_key(theirs.url)},
            )
        ],
    )
    await _load_listing(hass, entry, *both)
    before = _keys(hass, entry)
    home.get_properties.side_effect = OSError
    await _load_listing(hass, entry, [personal, share], [Delegation(home, [], "admin")])
    assert _keys(hass, entry)["calendar.admin_team"] == calendar_key(share.url)

    home.get_properties.side_effect = None
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch("custom_components.ha_caldav.account_calendars", return_value=both),
    ):
        for _ in range(2):
            await _next_poll(hass)

    assert _keys(hass, entry) == before
    assert entry.options == {CONF_CALENDARS: selected}


async def test_a_calendar_moved_while_its_home_was_down_twice_comes_back_with_it(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs = _team(principal)
    entry.add_to_hass(hass)
    selected = [calendar_key(personal.url), calendar_key(theirs.url)]
    hass.config_entries.async_update_entry(entry, options={CONF_CALENDARS: selected})
    home = _delegated_home("admin", "team")
    both = (
        [personal, theirs],
        [
            Delegation(
                home,
                [],
                "admin",
                copies={calendar_key(share.url): calendar_key(theirs.url)},
            )
        ],
    )
    await _load_listing(hass, entry, *both)
    before = _keys(hass, entry)
    home.get_properties.side_effect = OSError
    down = [Delegation(home, [], "admin", listed=False)]
    for _ in range(2):
        await _load_listing(hass, entry, [personal, share], down)
        assert _keys(hass, entry)["calendar.admin_team"] == calendar_key(share.url)

    home.get_properties.side_effect = None
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch("custom_components.ha_caldav.account_calendars", return_value=both),
    ):
        for _ in range(2):
            await _next_poll(hass)

    assert _keys(hass, entry) == before
    assert entry.options == {CONF_CALENDARS: selected}


async def test_a_calendar_moved_while_its_home_was_down_keeps_its_delegated_name(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs = _team(principal)
    share.name, theirs.name = "Team", "Team (admin)"
    entry.add_to_hass(hass)
    home = _delegated_home("admin", "team")
    copies = {calendar_key(share.url): calendar_key(theirs.url)}
    await _load_listing(
        hass, entry, [personal, theirs], [Delegation(home, [], "admin", copies=copies)]
    )
    named = {
        entity_id: hass.states.get(entity_id).name
        for entity_id, key in _keys(hass, entry).items()
        if key.startswith(calendar_key(theirs.url))
    }
    assert "calendar.team_admin" in named
    home.get_properties.side_effect = OSError
    down = [Delegation(home, [], "admin", listed=False)]

    for _ in range(2):
        await _load_listing(hass, entry, [personal, share], down)
        assert _keys(hass, entry)["calendar.team_admin"] == calendar_key(share.url)
        assert {
            entity_id: hass.states.get(entity_id).name for entity_id in named
        } == named

    home.get_properties.side_effect = None
    await _load_listing(
        hass, entry, [personal, share, theirs], [Delegation(home, [], "admin")]
    )
    assert _keys(hass, entry)["calendar.team_admin"] == calendar_key(share.url)
    assert hass.states.get("calendar.team_admin").name == "Team"


async def test_a_calendar_moved_onto_another_delegation_goes_by_the_name_from_there(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, _, theirs = _team(principal)
    bobs = _calendar("bob/team")
    theirs.name, bobs.name = "Team (admin)", "Team (bob)"
    entry.add_to_hass(hass)
    admins, bob = _delegated_home("admin", "team"), _delegated_home("bob", "team")
    copies = {calendar_key(bobs.url): calendar_key(theirs.url)}
    await _load_listing(
        hass,
        entry,
        [personal, theirs],
        [Delegation(admins, [], "admin"), Delegation(bob, [], "bob", copies=copies)],
    )
    admins.get_properties.side_effect = OSError

    await _load_listing(
        hass,
        entry,
        [personal, bobs],
        [Delegation(admins, [], "admin", listed=False), Delegation(bob, [], "bob")],
    )

    assert _keys(hass, entry)["calendar.team_admin"] == calendar_key(bobs.url)
    assert hass.states.get("calendar.team_admin").name == "Team (bob)"


async def test_noting_the_copies_keeps_the_color_and_name_the_entity_tracks(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs = _team(principal)
    entry.add_to_hass(hass)
    home = _delegated_home("admin", "team")
    await _load_listing(
        hass, entry, [personal, theirs], [Delegation(home, [], "admin")]
    )
    registry = er.async_get(hass)
    tracked = registry.async_get("calendar.admin_team").options[PRIVATE]
    assert tracked == {"color": None, "override": False, "name": None}

    await _load_listing(
        hass,
        entry,
        [personal, theirs],
        [
            Delegation(
                home,
                [],
                "admin",
                copies={calendar_key(share.url): calendar_key(theirs.url)},
            )
        ],
    )

    assert registry.async_get("calendar.admin_team").options[PRIVATE] == {
        **tracked,
        "copies": [calendar_key(share.url)],
    }


@pytest.mark.parametrize("taken_back", ["share", "delegation"])
async def test_the_noted_copies_go_once_the_calendar_is_reached_one_way(
    hass: HomeAssistant, principal: Mock, taken_back: str
) -> None:
    entry, personal, share, theirs = _team(principal)
    entry.add_to_hass(hass)
    home = _delegated_home("admin", "team")
    await _load_listing(
        hass,
        entry,
        [personal, theirs],
        [
            Delegation(
                home,
                [],
                "admin",
                copies={calendar_key(share.url): calendar_key(theirs.url)},
            )
        ],
    )
    registry = er.async_get(hass)
    assert noted_copies(registry.async_get("calendar.admin_team")) == [
        calendar_key(share.url)
    ]

    if taken_back == "share":
        principal.calendars.return_value = [personal]
        _home_set(principal)
        await _load_listing(
            hass, entry, [personal, theirs], [Delegation(home, [], "admin")]
        )
    else:
        await _load_listing(hass, entry, [personal, share], [])

    assert noted_copies(registry.async_get("calendar.admin_team")) == []


async def test_a_name_given_while_unloaded_stays_local_when_its_calendar_moves(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs = _team(principal)
    entry.add_to_hass(hass)
    await _load_listing(
        hass,
        entry,
        [personal, theirs],
        [
            Delegation(
                _delegated_home("admin", "team"),
                [],
                "admin",
                copies={calendar_key(share.url): calendar_key(theirs.url)},
            )
        ],
    )
    await hass.config_entries.async_unload(entry.entry_id)
    er.async_get(hass).async_update_entity("calendar.admin_team", name="Mine")

    await _load_listing(hass, entry, [personal, share], [])

    share.set_properties.assert_not_called()
    theirs.set_properties.assert_not_called()
    assert er.async_get(hass).async_get("calendar.admin_team").name == "Mine"
    assert hass.states.get("calendar.admin_team").name == "Mine"


async def test_a_name_given_to_a_copy_while_unloaded_is_not_written_to_the_original(
    hass: HomeAssistant, principal: Mock
) -> None:
    personal, copied = _calendar("Personal"), _calendar("personal_shared_by_admin")
    principal.calendars.return_value = [personal, copied]
    _home_set(principal)
    theirs = _calendar("admin/personal")
    home = _delegated_home("admin", "personal")
    entry = MockConfigEntry(
        domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x", minor_version=2
    )
    entry.add_to_hass(hass)
    await _load_listing(
        hass, entry, [personal, copied], [Delegation(home, [], "admin")]
    )
    await hass.config_entries.async_unload(entry.entry_id)
    er.async_get(hass).async_update_entity(
        "calendar.personal_shared_by_admin", name="Mine"
    )

    await _load_listing(
        hass,
        entry,
        [personal, theirs],
        [
            Delegation(
                home,
                [],
                "admin",
                copies={calendar_key(copied.url): calendar_key(theirs.url)},
            )
        ],
    )

    theirs.set_properties.assert_not_called()
    assert _keys(hass, entry)["calendar.personal_shared_by_admin"] == calendar_key(
        theirs.url
    )
    assert hass.states.get("calendar.personal_shared_by_admin").name == "Mine"


async def test_a_copy_registered_in_the_same_instant_counts_as_the_older(
    hass: HomeAssistant, principal: Mock, freezer
) -> None:
    entry, personal, share, theirs = _team(principal)
    entry.add_to_hass(hass)
    for calendar, object_id in ((share, "team"), (theirs, "team_2")):
        er.async_get(hass).async_get_or_create(
            "calendar",
            DOMAIN,
            f"{entry.entry_id}-{calendar_key(calendar.url)}",
            suggested_object_id=object_id,
            config_entry=entry,
        )

    await _load_listing(
        hass,
        entry,
        [personal, share],
        [
            Delegation(
                _delegated_home("admin", "team"),
                [],
                "admin",
                copies={calendar_key(theirs.url): calendar_key(share.url)},
            )
        ],
    )

    assert _keys(hass, entry)["calendar.team_2"] == calendar_key(share.url)
    assert "calendar.team" not in _keys(hass, entry)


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


async def test_the_options_of_a_share_from_the_delegator_move_to_its_calendar(
    hass: HomeAssistant,
) -> None:
    own, theirs = _calendar("Personal"), _calendar("admin/personal")
    copy = calendar_key(
        "https://cloud.example.com/remote.php/dav/personal_shared_by_admin"
    )
    delegation = Delegation(
        Mock(url="https://cloud.example.com/remote.php/dav/admin/"),
        ["mailto:admin@example.com"],
        "admin",
        copies={copy: calendar_key(theirs.url)},
    )
    options = {
        CONF_CALENDARS: [calendar_key(own.url), copy],
        CONF_CALENDAR_OPTIONS: {copy: {CONF_READ_ONLY: True}},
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


async def test_a_share_listed_once_without_delegations_keeps_the_migrated_entity(
    hass: HomeAssistant, principal: Mock
) -> None:
    personal, copied = _calendar("Personal"), _calendar("personal_shared_by_admin")
    principal.calendars.return_value = [personal, copied]
    _home_set(principal)
    theirs = _calendar("admin/personal")
    home = Mock(url="https://cloud.example.com/remote.php/dav/admin/")
    home.get_properties.return_value = propfind_answer(
        {
            "/remote.php/dav/admin/personal/": {
                dav.DisplayName.tag: Mock(text="personal"),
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
    er.async_get(hass).async_get_or_create(
        "calendar",
        DOMAIN,
        f"{entry.entry_id}-{calendar_key(copied.url)}",
        suggested_object_id="used_in_automations",
        config_entry=entry,
    )
    full = ([personal, theirs], [delegation])
    listings = [full]
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch(
            "custom_components.ha_caldav.account_calendars",
            side_effect=lambda _client: listings[-1],
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        listings.append(([personal, copied], None))
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        listings.append(full)
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        for _ in range(3):
            await _next_poll(hass)

    kept = er.async_get(hass).async_get("calendar.used_in_automations")
    assert kept is not None
    assert kept.unique_id == f"{entry.entry_id}-{calendar_key(theirs.url)}"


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


async def test_a_copy_noted_in_a_home_that_did_not_answer_stays_noted(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs = _team(principal)
    entry.add_to_hass(hass)
    home = _delegated_home("admin", "team")
    await _load_listing(
        hass,
        entry,
        [personal, share],
        [
            Delegation(
                home,
                [],
                "admin",
                copies={calendar_key(theirs.url): calendar_key(share.url)},
            )
        ],
    )
    before = _keys(hass, entry)
    home.get_properties.side_effect = OSError
    await _load_listing(hass, entry, [personal, share], [Delegation(home, [], "admin")])
    home.get_properties.side_effect = None

    principal.calendars.return_value = [personal]
    _home_set(principal)
    await _load_listing(
        hass, entry, [personal, theirs], [Delegation(home, [], "admin")]
    )

    assert _keys(hass, entry) == {
        entity_id: key.replace(calendar_key(share.url), calendar_key(theirs.url))
        for entity_id, key in before.items()
    }


async def test_a_selected_calendar_moves_onto_its_copy_once_the_copy_answers(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs = _team(principal)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry,
        options={CONF_CALENDARS: [calendar_key(personal.url), calendar_key(share.url)]},
    )
    home = _delegated_home("admin", "team")
    await _load_listing(
        hass,
        entry,
        [personal, share],
        [
            Delegation(
                home,
                [],
                "admin",
                copies={calendar_key(theirs.url): calendar_key(share.url)},
            )
        ],
    )
    before = _keys(hass, entry)
    home.get_properties.side_effect = OSError
    principal.calendars.return_value = [personal]
    _home_set(principal)
    await hass.config_entries.async_unload(entry.entry_id)
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch(
            "custom_components.ha_caldav.account_calendars",
            return_value=([personal], [Delegation(home, [], "admin")]),
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        for _ in range(3):
            await _next_poll(hass)
    home.get_properties.side_effect = None
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch(
            "custom_components.ha_caldav.account_calendars",
            return_value=([personal, theirs], [Delegation(home, [], "admin")]),
        ),
    ):
        for _ in range(4):
            await _next_poll(hass)
    assert _keys(hass, entry) == {
        entity_id: key.replace(calendar_key(share.url), calendar_key(theirs.url))
        for entity_id, key in before.items()
    }


async def test_a_selected_calendar_taken_back_while_its_copy_fails_once_moves_onto_it(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs = _team(principal)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry,
        options={CONF_CALENDARS: [calendar_key(personal.url), calendar_key(share.url)]},
    )
    home = _delegated_home("admin", "team")
    await _load_listing(
        hass,
        entry,
        [personal, share],
        [
            Delegation(
                home,
                [],
                "admin",
                copies={calendar_key(theirs.url): calendar_key(share.url)},
            )
        ],
    )
    before = _keys(hass, entry)
    home.get_properties.side_effect = OSError
    principal.calendars.return_value = [personal]
    _home_set(principal)
    await hass.config_entries.async_unload(entry.entry_id)
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch(
            "custom_components.ha_caldav.account_calendars",
            return_value=([personal], [Delegation(home, [], "admin")]),
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    home.get_properties.side_effect = None
    answer = home.get_properties.return_value
    home.get_properties.return_value = _delegated_home(
        "admin", "other"
    ).get_properties.return_value
    with (
        patch("custom_components.ha_caldav.fetch_capabilities", return_value={}),
        patch(
            "custom_components.ha_caldav.account_calendars",
            return_value=([personal, theirs], [Delegation(home, [], "admin")]),
        ),
    ):
        await _next_poll(hass)
        home.get_properties.return_value = answer
        for _ in range(3):
            await _next_poll(hass)
    assert _keys(hass, entry) == {
        entity_id: key.replace(calendar_key(share.url), calendar_key(theirs.url))
        for entity_id, key in before.items()
    }


async def test_a_calendar_taken_back_goes_when_its_noted_copy_is_gone_too(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs = _team(principal)
    entry.add_to_hass(hass)
    home = _delegated_home("admin", "team")
    await _load_listing(
        hass,
        entry,
        [personal, share],
        [
            Delegation(
                home,
                [],
                "admin",
                copies={calendar_key(theirs.url): calendar_key(share.url)},
            )
        ],
    )
    home.get_properties.return_value = _delegated_home(
        "admin", "other"
    ).get_properties.return_value
    principal.calendars.return_value = [personal]
    _home_set(principal)

    await _load_listing(hass, entry, [personal], [Delegation(home, [], "admin")])

    assert calendar_key(share.url) not in "".join(_keys(hass, entry).values())


async def _share_kept_for_a_delegated_copy(
    hass: HomeAssistant, principal: Mock, options: Any = None
) -> tuple[MockConfigEntry, Mock, Mock, Mock, Mock]:
    entry, personal, share, theirs = _team(principal)
    entry.add_to_hass(hass)
    if options is not None:
        hass.config_entries.async_update_entry(entry, options=options(personal, share))
    home = _delegated_home("admin", "team")
    await _load_listing(
        hass,
        entry,
        [personal, share],
        [
            Delegation(
                home,
                [],
                "admin",
                copies={calendar_key(theirs.url): calendar_key(share.url)},
            )
        ],
    )
    return entry, personal, share, theirs, home


@pytest.mark.parametrize("delegation_first", [True, False])
async def test_a_kept_calendar_goes_once_the_share_and_the_delegation_are_taken_back(
    hass: HomeAssistant, principal: Mock, delegation_first: bool
) -> None:
    entry, personal, share, _, _ = await _share_kept_for_a_delegated_copy(
        hass, principal
    )
    if delegation_first:
        await _load_listing(hass, entry, [personal, share], [])
        assert calendar_key(share.url) in "".join(_keys(hass, entry).values())
    principal.calendars.return_value = [personal]
    _home_set(principal)

    await _load_listing(hass, entry, [personal], [])

    assert calendar_key(share.url) not in "".join(_keys(hass, entry).values())


async def test_a_reconfigure_while_the_delegated_home_is_down_keeps_the_moved_calendar(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs, home = await _share_kept_for_a_delegated_copy(
        hass,
        principal,
        lambda personal, share: {
            CONF_CALENDARS: [calendar_key(personal.url), calendar_key(share.url)],
            CONF_CALENDAR_OPTIONS: {calendar_key(share.url): {CONF_READ_ONLY: True}},
        },
    )
    before = _keys(hass, entry)
    home.get_properties.side_effect = OSError
    principal.calendars.return_value = [personal]
    _home_set(principal)
    down = [Delegation(home, [], "admin", listed=False)]
    hass.config_entries.async_update_entry(
        entry,
        options=_options_on(
            entry.options, ([personal], down), async_noted_copies(hass, entry)
        ),
    )
    await _load_listing(hass, entry, [personal], down)
    home.get_properties.side_effect = None
    await _load_listing(hass, entry, [personal, theirs], down)

    assert _keys(hass, entry) == {
        entity_id: key.replace(calendar_key(share.url), calendar_key(theirs.url))
        for entity_id, key in before.items()
    }
    assert entry.options[CONF_CALENDAR_OPTIONS] == {
        calendar_key(theirs.url): {CONF_READ_ONLY: True}
    }


async def test_a_home_the_listing_missed_keeps_the_notes_though_the_poll_reads_it(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs, home = await _share_kept_for_a_delegated_copy(
        hass,
        principal,
        lambda personal, share: {
            CONF_CALENDARS: [calendar_key(personal.url), calendar_key(share.url)]
        },
    )
    before = _keys(hass, entry)
    await _load_listing(
        hass, entry, [personal, share], [Delegation(home, [], "admin", listed=False)]
    )
    principal.calendars.return_value = [personal]
    _home_set(principal)

    await _load_listing(
        hass, entry, [personal, theirs], [Delegation(home, [], "admin")]
    )

    assert _keys(hass, entry) == {
        entity_id: key.replace(calendar_key(share.url), calendar_key(theirs.url))
        for entity_id, key in before.items()
    }


async def test_a_share_taken_back_stays_while_the_delegations_are_unknown(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs, _ = await _share_kept_for_a_delegated_copy(
        hass, principal
    )
    before = _keys(hass, entry)
    assert calendar_key(share.url) in "".join(before.values())
    principal.calendars.return_value = [personal]
    _home_set(principal)

    await _load_listing(hass, entry, [personal], None)

    assert _keys(hass, entry) == before


async def test_a_share_taken_back_while_a_home_delegated_again_is_down_stays(
    hass: HomeAssistant, principal: Mock
) -> None:
    entry, personal, share, theirs, home = await _share_kept_for_a_delegated_copy(
        hass, principal
    )
    before = _keys(hass, entry)
    await _load_listing(hass, entry, [personal, share], [])
    assert async_noted_copies(hass, entry) == {}
    again = [
        Delegation(
            home,
            [],
            "admin",
            copies={calendar_key(theirs.url): calendar_key(share.url)},
        )
    ]
    await _load_listing(hass, entry, [personal, share], again)
    assert async_noted_copies(hass, entry)
    home.get_properties.side_effect = OSError
    principal.calendars.return_value = [personal]
    _home_set(principal)

    await _load_listing(
        hass, entry, [personal], [Delegation(home, [], "admin", listed=False)]
    )
    await _load_listing(
        hass, entry, [personal], [Delegation(home, [], "admin", listed=False)]
    )

    assert _keys(hass, entry) == before
    home.get_properties.side_effect = None
    await _load_listing(
        hass, entry, [personal, theirs], [Delegation(home, [], "admin")]
    )
    assert _keys(hass, entry) == {
        e: k.replace(calendar_key(share.url), calendar_key(theirs.url))
        for e, k in before.items()
    }
