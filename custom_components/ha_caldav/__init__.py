"""The CalDAV integration with full event management."""

from __future__ import annotations

import asyncio
from itertools import chain
import logging
from urllib.parse import urlparse

import caldav
from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntry,
    ConfigEntryChange,
)
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME, Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.typing import ConfigType

from .capability import (
    Delegation,
    account_calendars,
    capability_for,
    fetch_address_set,
    fetch_capabilities,
    fetch_sync_collection,
    supports_scheduling,
)
from .connection import (
    UNREACHABLE,
    account_key,
    build_client,
    calendar_key,
    connection_kwargs,
    display_name,
    on_sogo,
    size_pool,
    stored_principal,
    url_candidates,
)
from .const import (
    CONF_BUSY_ONLY,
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
from .coordinator import (
    SUFFIXES,
    HaCaldavColorCoordinator,
    HaCaldavConfigEntry,
    HaCaldavCoordinator,
    HaCaldavRuntimeData,
    ManagedCalendar,
    calendar_unique_id,
    registered_key,
    reminder_unique_id,
    todo_unique_id,
)
from .errors import rejected
from .options import calendar_settings, poll_interval, request_timeout
from .patches import apply as apply_patches
from .services import async_register_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.CALENDAR, Platform.TODO, Platform.EVENT]
_SETUP = f"{DOMAIN}.setup"

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the account-level services, which outlive any single entry."""
    apply_patches()
    async_register_services(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: HaCaldavConfigEntry) -> bool:
    """Normalize the account key of an entry, and the keys of its entities.

    Home Assistant runs this whenever the stored MINOR_VERSION differs from
    the handler's, a higher one left by a downgrade included, so the number
    has to move with every change of key shape.
    """
    if entry.version > 1:
        return False
    if entry.minor_version >= 2:
        return True
    _LOGGER.debug("Migrating %s to the normalized keys", entry.title)
    _async_migrate_entity_keys(hass, entry)
    unique_id = account_key(entry.data[CONF_URL], entry.data[CONF_USERNAME])
    held = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, unique_id)
    if held is not None and held.entry_id != entry.entry_id:
        _LOGGER.warning("%s is set up twice, as %s too", entry.title, held.title)
        unique_id = entry.unique_id
    hass.config_entries.async_update_entry(entry, unique_id=unique_id, minor_version=2)
    return True


@callback
def _async_migrate_entity_keys(hass: HomeAssistant, entry: HaCaldavConfigEntry) -> None:
    """Re-key the entities of an entry onto the normalized calendar key."""
    registry = er.async_get(hass)
    for record in er.async_entries_for_config_entry(registry, entry.entry_id):
        wanted = _normalized_unique_id(entry.entry_id, record.unique_id, record.domain)
        if wanted is None or wanted == record.unique_id:
            continue
        try:
            registry.async_update_entity(record.entity_id, new_unique_id=wanted)
        except ValueError:
            # Two urls that only differed in what the normalization drops.
            _LOGGER.warning(
                "Leaving %s under its old key; %s is already taken",
                record.entity_id,
                wanted,
            )


def _normalized_unique_id(entry_id: str, unique_id: str, domain: str) -> str | None:
    """Return a unique id rebuilt on the calendar key, or None if it is not ours."""
    if (key := registered_key(entry_id, unique_id, domain)) is None:
        return None
    return f"{entry_id}-{calendar_key(key)}{SUFFIXES.get(domain, '')}"


async def async_setup_entry(hass: HomeAssistant, entry: HaCaldavConfigEntry) -> bool:
    """Set up the CalDAV account from a config entry."""
    client, calendars, told = await _async_connect(hass, entry)
    delegations = told or []
    _async_key_by_url(hass, entry, calendars)
    _async_follow_copies(hass, entry, delegations)
    await _async_remember_principal(hass, entry, client)

    async def close_client() -> None:
        # Tearing down pooled sockets blocks.
        await hass.async_add_executor_job(client.close)

    # First, so a setup that gives up part way still hands the session back.
    entry.async_on_unload(close_client)

    try:
        capabilities = await hass.async_add_executor_job(
            fetch_capabilities, client, delegations
        )
    except Exception as err:  # noqa: BLE001
        # Every calendar then keeps the permissive default.
        _LOGGER.debug("Could not read calendar capabilities: %s", err)
        capabilities = {}
    address_set = await hass.async_add_executor_job(fetch_address_set, client)
    scheduling = await hass.async_add_executor_job(supports_scheduling, client)
    try:
        reports = await hass.async_add_executor_job(
            fetch_sync_collection, client, delegations
        )
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Could not read the supported reports: %s", err)
        reports = {}

    scan_interval = poll_interval(entry)
    selected = entry.options.get(CONF_CALENDARS)

    # caldav gives up on the whole answer when a server refuses one property.
    colors = HaCaldavColorCoordinator(
        hass,
        entry,
        client,
        scan_interval,
        delegations,
        rights=bool(capabilities),
        sogo=any(on_sogo(calendar) for calendar in calendars),
    )
    await colors.async_refresh()

    managed: list[ManagedCalendar] = []
    for calendar in calendars:
        if selected and not _is_selected(calendar, selected):
            continue
        capability = capability_for(capabilities, calendar)
        settings = calendar_settings(entry, calendar)
        owner = _owner_addresses(calendar, delegations)
        managed.append(
            ManagedCalendar(
                calendar=calendar,
                capability=capability,
                coordinator=HaCaldavCoordinator(
                    hass,
                    entry,
                    calendar,
                    capability,
                    settings[CONF_DAYS],
                    settings[CONF_INCLUDE_ALL_DAY],
                    scan_interval,
                    reports.get(calendar_key(calendar.url), True),
                    settings[CONF_BUSY_ONLY],
                    address_set if owner is None else owner,
                ),
                read_only=settings[CONF_READ_ONLY],
                addresses=owner,
            )
        )

    # One broken calendar must not stop the others; they retry on their own.
    await asyncio.gather(
        *(item.coordinator.async_refresh() for item in managed),
    )
    if managed and not any(item.coordinator.last_update_success for item in managed):
        for item in managed:
            if isinstance(item.coordinator.last_exception, ConfigEntryAuthFailed):
                raise item.coordinator.last_exception
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="no_calendar_read"
        )

    entry.runtime_data = HaCaldavRuntimeData(
        client=client,
        colors=colors,
        calendars=managed,
        address_set=address_set,
        scheduling=scheduling,
        delegations=delegations,
    )
    _async_drop_account_device(hass, entry)
    _async_prune_entities(hass, entry, managed, calendars)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_wake_triggers(hass, entry)
    entry.async_on_unload(
        _async_follow_the_server(
            hass,
            entry,
            client,
            colors,
            {calendar_key(calendar.url) for calendar in calendars},
            {calendar_key(item.calendar.url) for item in managed},
            None
            if told is None
            else {calendar_key(delegation.home.url) for delegation in told},
        )
    )
    _async_check_builtin_conflict(hass, entry)
    _async_check_hidden_reminders(hass, entry)
    entry.async_on_unload(
        colors.async_add_listener(lambda: _async_check_hidden_reminders(hass, entry))
    )

    @callback
    def builtin_changed(change: ConfigEntryChange, other: ConfigEntry) -> None:
        if other.domain == "caldav":
            _async_check_builtin_conflict(hass, entry)

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, builtin_changed)
    )
    client.session.trusted = True
    return True


def _owner_addresses(
    calendar: caldav.Calendar, delegations: list[Delegation]
) -> list[str] | None:
    """Return the addresses of the account a delegated calendar belongs to."""
    key = calendar_key(calendar.url)
    for delegation in delegations:
        if key.startswith(calendar_key(delegation.home.url) + "/"):
            return delegation.addresses
    return None


async def _async_connect(
    hass: HomeAssistant, entry: HaCaldavConfigEntry
) -> tuple[caldav.DAVClient, list[caldav.Calendar], list[Delegation] | None]:
    """Connect and list the calendars, trying the RFC 6764 bootstrap url too."""
    kwargs = connection_kwargs(entry.data, request_timeout(entry))
    last_error: Exception | None = None
    refused: Exception | None = None
    # Driven from the executor: reaching the bootstrap url asks the server.
    candidates = chain(
        url_candidates(entry.data[CONF_URL], kwargs),
        # Servers block an address after a few refused logins.
        (url for url in stored_principal(entry.data) if refused is None),
    )
    while url := await hass.async_add_executor_job(next, candidates, None):
        # In the executor: a niquests session imports its resolver on creation.
        client = await hass.async_add_executor_job(
            build_client,
            url,
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
            kwargs,
        )
        try:
            calendars, delegations = await hass.async_add_executor_job(
                account_calendars, client
            )
        except Exception as err:  # noqa: BLE001
            # A captive portal answers 207 with html, which is a TypeError in caldav.
            await hass.async_add_executor_job(client.close)
            last_error = err
            # The bootstrap may sit behind another auth realm, as the flow allows.
            if rejected(err):
                refused = err
            if isinstance(err, UNREACHABLE):
                break
            continue
        size_pool(client, len(calendars))
        return client, calendars, delegations
    if refused is not None:
        _LOGGER.debug("Authorization failed: %s", refused)
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from refused
    # caldav puts the whole response body into its error text.
    _LOGGER.debug("Cannot connect to CalDAV server: %s", last_error)
    raise ConfigEntryNotReady(
        translation_domain=DOMAIN,
        translation_key="cannot_connect",
        translation_placeholders={"error": type(last_error).__name__},
    )


async def _async_remember_principal(
    hass: HomeAssistant, entry: HaCaldavConfigEntry, client: caldav.DAVClient
) -> None:
    """Store the principal url the flow tells this account apart by.

    An entry set up by an earlier version does not have it yet.
    """
    principal = await hass.async_add_executor_job(_principal_url, client)
    if entry.data.get(CONF_PRINCIPAL) != principal:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_PRINCIPAL: principal}
        )


def _principal_url(client: caldav.DAVClient) -> str:
    return str(client.principal().url)


@callback
def _async_key_by_url(
    hass: HomeAssistant, entry: HaCaldavConfigEntry, calendars: list[caldav.Calendar]
) -> None:
    """Rewrite a selection kept by display name onto the calendars' urls.

    Entries written before v1.2.0 selected by name, which a rename breaks. A
    name no calendar carries right now stays as it is.
    """
    keys = {calendar_key(calendar.url) for calendar in calendars}
    shown: dict[str, list[str]] = {}
    for calendar in calendars:
        shown.setdefault(display_name(calendar), []).append(calendar_key(calendar.url))
    options = dict(entry.options)
    if selected := options.get(CONF_CALENDARS):
        rewritten: list[str] = []
        for item in selected:
            for key in [item] if item in keys else shown.get(item, [item]):
                if key not in rewritten:
                    rewritten.append(key)
        options[CONF_CALENDARS] = rewritten
    if options != entry.options:
        _LOGGER.debug("Keying the calendars of %s by url", entry.title)
        hass.config_entries.async_update_entry(entry, options=options)


@callback
def _async_follow_copies(
    hass: HomeAssistant, entry: HaCaldavConfigEntry, delegations: list[Delegation]
) -> None:
    """Move the entities and options of SOGo's copies onto the calendars copied.

    v1.7.0 and versions before v1.6.2 listed both.
    """
    moved = {
        copy: theirs
        for delegation in delegations
        for copy, theirs in delegation.copies.items()
    }
    if not moved:
        return
    registry = er.async_get(hass)
    for record in er.async_entries_for_config_entry(registry, entry.entry_id):
        key = registered_key(entry.entry_id, record.unique_id, record.domain)
        if key not in moved:
            continue
        wanted = f"{entry.entry_id}-{moved[key]}{SUFFIXES.get(record.domain, '')}"
        if held := registry.async_get_entity_id(record.domain, DOMAIN, wanted):
            # v1.6.2 listed only the calendar copied, v1.7.0 added its copy anew.
            if _outlasts(registry.entities[held], record):
                registry.async_remove(record.entity_id)
                continue
            registry.async_remove(held)
        registry.async_update_entity(record.entity_id, new_unique_id=wanted)
    options = dict(entry.options)
    if selected := options.get(CONF_CALENDARS):
        options[CONF_CALENDARS] = list(
            dict.fromkeys(moved.get(key, key) for key in selected)
        )
    if isinstance(per_calendar := options.get(CONF_CALENDAR_OPTIONS), dict):
        options[CONF_CALENDAR_OPTIONS] = {
            **{
                moved[key]: value for key, value in per_calendar.items() if key in moved
            },
            **{key: value for key, value in per_calendar.items() if key not in moved},
        }
    if options != entry.options:
        _LOGGER.debug("Moving the options of SOGo's copies of %s", entry.title)
        hass.config_entries.async_update_entry(entry, options=options)


def _outlasts(entity: er.RegistryEntry, other: er.RegistryEntry) -> bool:
    """Return whether an entity stays in place of another one of its calendar.

    The older one stays, unless it was turned off while there were two.
    """
    older, newer = sorted((entity, other), key=lambda item: item.created_at)
    turned_off = older.disabled and older.modified_at > newer.created_at
    return entity is (newer if turned_off and not newer.disabled else older)


def _is_selected(calendar: caldav.Calendar, selected: list[str]) -> bool:
    """Return whether this calendar is one the entry was told to load.

    Entries written before v1.2.0 selected by display name rather than url.
    """
    return calendar_key(calendar.url) in selected or display_name(calendar) in selected


@callback
def _async_drop_account_device(hass: HomeAssistant, entry: HaCaldavConfigEntry) -> None:
    """Remove the account device earlier versions put every entity under.

    Removing a device removes its entities too, so they are moved off it first.
    """
    devices = dr.async_get(hass)
    registry = er.async_get(hass)
    for device in dr.async_entries_for_config_entry(devices, entry.entry_id):
        if (DOMAIN, entry.entry_id) not in device.identifiers:
            continue
        for record in er.async_entries_for_device(
            registry, device.id, include_disabled_entities=True
        ):
            disabled_by = record.disabled_by
            if disabled_by is er.RegistryEntryDisabler.DEVICE:
                disabled_by = er.RegistryEntryDisabler.USER
            registry.async_update_entity(
                record.entity_id,
                device_id=None,
                area_id=record.area_id or device.area_id,
                disabled_by=disabled_by,
            )
        devices.async_remove_device(device.id)


_GONE_POLLS = 2


@callback
def _async_follow_the_server(
    hass: HomeAssistant,
    entry: HaCaldavConfigEntry,
    client: caldav.DAVClient,
    colors: HaCaldavColorCoordinator,
    listed: set[str],
    loaded: set[str],
    delegated: set[str] | None,
) -> CALLBACK_TYPE:
    """Keep the entry in step with the calendars the color poll finds.

    It reloads once a loaded calendar is renamed, gone or may be written no
    longer or again, once SOGo hides its reminders or shows them again, and
    once the poll finds a calendar the entry should load that the listing left
    out. The entities of a calendar missing from _GONE_POLLS polls in a row go,
    and a calendar counts as gone with its home once that misses as many. The
    delegated homes are None when the server could not tell them; until it
    does, the listing is asked again for a calendar of a home the poll skips.
    """
    selected = entry.options.get(CONF_CALENDARS)
    previous = answer = colors.data
    silent: dict[str, int] = {}
    missing = dict.fromkeys(_unlisted_keys(hass, entry, listed), 0)

    @callback
    def check() -> None:
        nonlocal previous, answer
        if (found := colors.data) is None or found is answer:
            return
        answer = found
        # The poll reads every child of the home set, the inbox and outbox too;
        # one whose kind went unsaid counts as there but not as new.
        calendars = {key for key, item in found.items() if item.calendar is not False}
        for home in {key.rpartition("/")[0] for key in loaded}:
            silent[home] = 0 if home in found else silent.get(home, 0) + 1
        skipped = {
            key
            for key in loaded
            if silent[key.rpartition("/")[0]] not in (0, _GONE_POLLS)
        }
        changed = previous is not None and any(
            key in previous
            and (
                key not in calendars
                or found[key].name != previous[key].name
                or found[key].writable != previous[key].writable
                or found[key].silenced != previous[key].silenced
            )
            for key in loaded - skipped
        )
        kept = {key: item for key, item in (previous or {}).items() if key in skipped}
        previous = {**found, **kept}
        if changed:
            _LOGGER.debug("Reloading %s for a change on the server", entry.title)
            hass.config_entries.async_schedule_reload(entry.entry_id)
            return
        unread = {key for key in missing if key.rpartition("/")[0] not in found}
        wanted = {
            key
            for key, item in found.items()
            if item.calendar and key not in listed and (not selected or key in selected)
        }
        # SOGo ends the name of its copy on that of the calendar copied.
        again = {
            gone: {
                key
                for key, item in found.items()
                if item.calendar
                and key not in listed
                and key.endswith(f"_{gone.rpartition('/')[2]}")
            }
            for gone in missing
        }
        wanted = wanted.union(*again.values())
        if delegated is None:
            wanted |= unread
        if wanted:
            entry.async_create_task(
                hass,
                _async_reload_once_listed(
                    hass, entry, client, colors, wanted, delegated is not None
                ),
            )
        for key in missing:
            if key in calendars or again[key]:
                missing[key] = 0
            # A delegated home that did not answer this poll may still hold it.
            elif key not in unread or (
                delegated is not None and key.rpartition("/")[0] not in delegated
            ):
                missing[key] += 1
        if gone := {key for key, polls in missing.items() if polls >= _GONE_POLLS}:
            _async_forget_calendars(hass, entry, gone)
            for key in gone:
                del missing[key]

    return colors.async_add_listener(check)


async def _async_reload_once_listed(
    hass: HomeAssistant,
    entry: HaCaldavConfigEntry,
    client: caldav.DAVClient,
    colors: HaCaldavColorCoordinator,
    wanted: set[str],
    told: bool,
) -> None:
    """Reload once the calendar listing has one of these calendars too.

    It also reloads once the server tells the delegations it could not tell
    before.

    Asked again rather than trusted: two answers that keep disagreeing would
    otherwise reload the entry on every poll. Without a reload the color poll
    takes the delegations of this listing.
    """
    try:
        calendars, delegations = await hass.async_add_executor_job(
            account_calendars, client
        )
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Could not list the calendars again: %s", err)
        return
    found = {calendar_key(calendar.url) for calendar in calendars}
    # The poll finds SOGo's copy of a new calendar, the listing the calendar itself.
    copies = {copy for item in delegations or [] for copy in item.copies}
    if wanted & (found | copies) or (delegations is not None and not told):
        _LOGGER.debug("Reloading %s for a calendar it did not list", entry.title)
        hass.config_entries.async_schedule_reload(entry.entry_id)
    elif delegations is not None:
        colors.delegations = delegations


@callback
def _unlisted_keys(
    hass: HomeAssistant, entry: HaCaldavConfigEntry, listed: set[str]
) -> set[str]:
    """Return the calendars the entry has entities for but the listing left out."""
    registry = er.async_get(hass)
    return {
        key
        for record in er.async_entries_for_config_entry(registry, entry.entry_id)
        if (key := registered_key(entry.entry_id, record.unique_id, record.domain))
        is not None
        and key not in listed
    }


@callback
def _async_forget_calendars(
    hass: HomeAssistant, entry: HaCaldavConfigEntry, keys: set[str]
) -> None:
    """Remove the entities of calendars gone from the server."""
    registry = er.async_get(hass)
    for record in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registered_key(entry.entry_id, record.unique_id, record.domain) in keys:
            _LOGGER.debug("Removing %s; its calendar is gone", record.entity_id)
            registry.async_remove(record.entity_id)
    options = dict(entry.options)
    if rest := [key for key in options.get(CONF_CALENDARS) or [] if key not in keys]:
        options[CONF_CALENDARS] = rest
    if isinstance(per_calendar := options.get(CONF_CALENDAR_OPTIONS), dict):
        options[CONF_CALENDAR_OPTIONS] = {
            key: value for key, value in per_calendar.items() if key not in keys
        }
    if options != entry.options:
        hass.config_entries.async_update_entry(entry, options=options)


@callback
def _async_prune_entities(
    hass: HomeAssistant,
    entry: HaCaldavConfigEntry,
    managed: list[ManagedCalendar],
    listed: list[caldav.Calendar],
) -> None:
    """Drop entities for a component the calendar turns out not to carry."""
    registry = er.async_get(hass)
    for item in managed:
        url = item.calendar.url
        for domain, unique_id, supported in (
            (
                Platform.CALENDAR,
                calendar_unique_id(entry.entry_id, url),
                item.capability.shows_calendar,
            ),
            (
                Platform.TODO,
                todo_unique_id(entry.entry_id, url),
                item.capability.supports_todos,
            ),
            (
                Platform.EVENT,
                reminder_unique_id(entry.entry_id, url),
                item.capability.supports_events or item.capability.supports_todos,
            ),
        ):
            if supported:
                continue
            if entity_id := registry.async_get_entity_id(domain, DOMAIN, unique_id):
                _LOGGER.debug(
                    "Removing %s; the calendar does not hold those", entity_id
                )
                registry.async_remove(entity_id)
    _async_prune_deselected(hass, entry, listed, registry)


@callback
def _async_wake_triggers(hass: HomeAssistant, entry: HaCaldavConfigEntry) -> None:
    """Change the registry once every entity is there.

    Core's calendar triggers read their calendars anew after each change of the
    registry, and stop until the next one when a calendar is away then.
    """
    registry = er.async_get(hass)
    for record in er.async_entries_for_config_entry(registry, entry.entry_id):
        if not record.disabled:
            turned = not record.options.get(_SETUP, {}).get("turned")
            registry.async_update_entity_options(
                record.entity_id, _SETUP, {"turned": turned}
            )
            return


@callback
def _async_prune_deselected(
    hass: HomeAssistant,
    entry: HaCaldavConfigEntry,
    listed: list[caldav.Calendar],
    registry: er.EntityRegistry,
) -> None:
    """Drop the entities of a calendar the user took out of the selection.

    Decided against what the account listed, not what was loaded: a calendar
    missing from one listing is a server having a bad minute, and removing an
    entity takes its history and everything pointing at it.
    """
    selected = entry.options.get(CONF_CALENDARS)
    if not selected:
        return
    deselected = {
        pair
        for calendar in listed
        if not _is_selected(calendar, selected)
        for pair in (
            (Platform.CALENDAR, calendar_unique_id(entry.entry_id, calendar.url)),
            (Platform.TODO, todo_unique_id(entry.entry_id, calendar.url)),
            (Platform.EVENT, reminder_unique_id(entry.entry_id, calendar.url)),
        )
    }
    for record in er.async_entries_for_config_entry(registry, entry.entry_id):
        if (record.domain, record.unique_id) in deselected:
            _LOGGER.debug(
                "Removing %s; its calendar is no longer selected", record.entity_id
            )
            registry.async_remove(record.entity_id)


@callback
def _async_check_builtin_conflict(
    hass: HomeAssistant, entry: HaCaldavConfigEntry
) -> None:
    """Warn when the built-in caldav integration serves the same account.

    The same user on the same host is the same account, whichever of its urls
    either integration was given.
    """
    host = _host(entry.data[CONF_URL])
    clash = bool(host) and any(
        _host(str(other.data.get(CONF_URL, ""))) == host
        and other.data.get(CONF_USERNAME) == entry.data[CONF_USERNAME]
        for other in hass.config_entries.async_entries("caldav")
    )
    issue_id = f"{ISSUE_BUILTIN_CALDAV}_{entry.entry_id}"
    if not clash:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_BUILTIN_CALDAV,
        translation_placeholders={"account": entry.title},
    )


@callback
def _async_check_hidden_reminders(
    hass: HomeAssistant, entry: HaCaldavConfigEntry
) -> None:
    """Warn while SOGo leaves the reminders out of a calendar."""
    data = entry.runtime_data
    if (found := data.colors.data) is None:
        return
    names = [
        item.name
        for item in data.calendars
        if (held := found.get(calendar_key(item.calendar.url))) and held.silenced
    ]
    issue_id = f"{ISSUE_HIDDEN_REMINDERS}_{entry.entry_id}"
    if not names:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_HIDDEN_REMINDERS,
        translation_placeholders={
            "account": entry.title,
            "calendars": ", ".join(sorted(names)),
        },
    )


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


async def async_unload_entry(hass: HomeAssistant, entry: HaCaldavConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: HaCaldavConfigEntry) -> None:
    """Drop the issues raised for this entry.

    Not on unload: that would drop the record of a dismissal on every reload.
    """
    for issue in (ISSUE_BUILTIN_CALDAV, ISSUE_HIDDEN_REMINDERS):
        ir.async_delete_issue(hass, DOMAIN, f"{issue}_{entry.entry_id}")
