"""Config and options flow for the CalDAV integration."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from itertools import chain
import logging
import os
from typing import Any
from urllib.parse import urlparse

import caldav
from caldav.davclient import requests
from caldav.elements import cdav
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_TIMEOUT,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import entity_registry as er
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
import voluptuous as vol

from .capability import Delegation, account_calendars
from .connection import (
    UNREACHABLE,
    account_key,
    build_client,
    calendar_key,
    connection_kwargs,
    display_name,
    distinctive,
    principal_key,
    stored_principal,
    url_candidates,
    without_userinfo,
)
from .const import (
    CONF_BUSY_ONLY,
    CONF_CA_BUNDLE,
    CONF_CALENDAR_OPTIONS,
    CONF_CALENDARS,
    CONF_CLIENT_CERT,
    CONF_CLIENT_KEY,
    CONF_DAYS,
    CONF_INCLUDE_ALL_DAY,
    CONF_PRINCIPAL,
    CONF_READ_ONLY,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TIMEOUT,
    DOMAIN,
)
from .coordinator import registered_key
from .errors import NETWORK_ERRORS, rejected, without_tls
from .options import account_settings, request_timeout

_LOGGER = logging.getLogger(__name__)

CONF_RESET = "reset"
CONF_CALENDAR = "calendar"
CONF_CERTIFICATES = "certificates"

CERTIFICATE_PATHS = (CONF_CA_BUNDLE, CONF_CLIENT_CERT, CONF_CLIENT_KEY)

CERTIFICATES_SECTION = section(
    vol.Schema(
        {
            vol.Optional(CONF_CA_BUNDLE, default=""): cv.string,
            vol.Optional(CONF_CLIENT_CERT, default=""): cv.string,
            vol.Optional(CONF_CLIENT_KEY, default=""): cv.string,
        }
    ),
    {"collapsed": True},
)

DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_URL): cv.string,
        vol.Required(CONF_USERNAME): cv.string,
        vol.Optional(CONF_PASSWORD, default=""): cv.string,
        vol.Optional(CONF_VERIFY_SSL, default=True): cv.boolean,
        vol.Optional(CONF_CERTIFICATES): CERTIFICATES_SECTION,
    }
)

# The account stays put on reconfigure, and a password left empty stays too.
RECONFIGURE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_URL): cv.string,
        vol.Optional(CONF_PASSWORD, default=""): cv.string,
        vol.Optional(CONF_VERIFY_SSL, default=True): cv.boolean,
        vol.Optional(CONF_CERTIFICATES): CERTIFICATES_SECTION,
    }
)

REAUTH_SCHEMA = vol.Schema({vol.Optional(CONF_PASSWORD, default=""): cv.string})


class HaCaldavConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the account setup."""

    VERSION = 1
    # Moves with every change of key shape; see async_migrate_entry.
    MINOR_VERSION = 2

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for connection details and validate them."""
        errors: dict[str, str] = {}
        schema = DATA_SCHEMA
        if user_input is not None:
            cleaned = _cleaned(user_input)
            error, url, principal = await self.hass.async_add_executor_job(
                _test_connection, cleaned
            )
            if error is None:
                # The url that answered, so a bootstrapped account matches itself.
                await self.async_set_unique_id(account_key(url, cleaned[CONF_USERNAME]))
                self._abort_if_unique_id_configured()
                if self._held_elsewhere(principal, url, cleaned[CONF_USERNAME]):
                    return self.async_abort(reason="already_configured")
                return self.async_create_entry(
                    title=_title(url, cleaned[CONF_USERNAME]),
                    data={**cleaned, CONF_URL: url, CONF_PRINCIPAL: principal},
                )
            errors["base"] = error
            schema = self.add_suggested_values_to_schema(schema, _suggested(cleaned))
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the server url, the password or the TLS settings of an account.

        The account itself is fixed: the entry is keyed on it. A move to a new
        server often comes with a new password, which reauth would test against
        the old url.
        """
        errors: dict[str, str] = {}
        entry = self._get_reconfigure_entry()
        suggested: Mapping[str, Any] = entry.data
        if user_input is not None:
            cleaned = {
                **_cleaned(user_input),
                CONF_USERNAME: entry.data[CONF_USERNAME],
            }
            if not cleaned.get(CONF_PASSWORD):
                cleaned[CONF_PASSWORD] = entry.data[CONF_PASSWORD]
            tested = cleaned
            if cleaned[CONF_URL] == entry.data[CONF_URL]:
                tested = {**cleaned, CONF_PRINCIPAL: entry.data.get(CONF_PRINCIPAL)}
            error, url, principal = await self.hass.async_add_executor_job(
                _test_connection, tested, request_timeout(entry)
            )
            if error is None:
                unique_id = account_key(url, cleaned[CONF_USERNAME])
                await self.async_set_unique_id(unique_id)
                if self._held_elsewhere(
                    principal, url, cleaned[CONF_USERNAME], entry.entry_id
                ) or any(
                    other.unique_id == unique_id and other.entry_id != entry.entry_id
                    for other in self._async_current_entries()
                ):
                    return self.async_abort(reason="already_configured")
                title = entry.title
                if title == _title(entry.data[CONF_URL], cleaned[CONF_USERNAME]):
                    title = _title(url, cleaned[CONF_USERNAME])
                listing = await self.hass.async_add_executor_job(
                    _listing, {**cleaned, CONF_URL: url}, request_timeout(entry)
                )
                # A full replacement, so a cleared certificate path is gone.
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=unique_id,
                    title=title,
                    data={**cleaned, CONF_URL: url, CONF_PRINCIPAL: principal},
                    options=_options_on(entry.options, listing),
                )
            errors["base"] = error
            suggested = cleaned
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                RECONFIGURE_SCHEMA, _suggested(suggested)
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication after the credentials stopped working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new password and verify it."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            error, _, _ = await self.hass.async_add_executor_job(
                _test_connection, {**entry.data, **user_input}, request_timeout(entry)
            )
            if error is None:
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            errors=errors,
            description_placeholders={CONF_USERNAME: entry.data[CONF_USERNAME]},
        )

    def _held_elsewhere(
        self, principal: str, url: str, username: str, entry_id: str | None = None
    ) -> bool:
        """Return whether another entry holds the account of this principal url.

        Entered as its calendar home or a calendar url, an account answers
        under another url but with the same principal.
        """
        key = principal_key(principal)
        # caldav takes the url itself for the principal when the server names none.
        named = key != principal_key(url)
        return any(
            (held := other.data.get(CONF_PRINCIPAL))
            and principal_key(held) == key
            and (named or other.data.get(CONF_USERNAME) == username)
            and other.entry_id != entry_id
            for other in self._async_current_entries()
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> HaCaldavOptionsFlow:
        """Return the options flow."""
        return HaCaldavOptionsFlow()


class HaCaldavOptionsFlow(OptionsFlowWithReload):
    """Handle the entity options."""

    def __init__(self) -> None:
        """Initialize the options flow."""
        self._calendar: str | None = None
        self._choices: dict[str, str] | None = None
        self._copies: set[str] = set()
        self._complete = True

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the account-wide settings and the per-calendar overrides."""
        # The per-calendar step can only offer what this entry loaded.
        if not self._managed():
            return await self.async_step_account()
        return self.async_show_menu(step_id="init", menu_options=["account", "pick"])

    async def async_step_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage which calendars are used and how the next event is picked."""
        errors: dict[str, str] = {}
        options = self.config_entry.options
        account = account_settings(self.config_entry)
        choices = await self._async_calendar_choices()
        if user_input is not None:
            # Here rather than in the schema: a voluptuous message reaches the
            # form untranslated.
            if CONF_CALENDARS in user_input and not user_input[CONF_CALENDARS]:
                errors[CONF_CALENDARS] = "no_calendars"
            else:
                return self.async_create_entry(
                    data=_account_options(
                        options,
                        choices,
                        user_input,
                        self._known(),
                        self._gone,
                        self._complete,
                    )
                )

        fields: dict[Any, Any] = {}
        if choices:
            fields[
                vol.Optional(CONF_CALENDARS, default=_selected_keys(options, choices))
            ] = SelectSelector(
                SelectSelectorConfig(
                    options=[
                        SelectOptionDict(value=key, label=label)
                        for key, label in _sorted(_labels(choices)).items()
                    ],
                    multiple=True,
                    mode=SelectSelectorMode.LIST,
                )
            )
        fields[
            vol.Optional(
                CONF_SCAN_INTERVAL,
                default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            )
        ] = _number(1, 1440, "min")
        fields[
            vol.Optional(CONF_TIMEOUT, default=request_timeout(self.config_entry))
        ] = _number(5, 120, "s")
        fields.update(_calendar_fields(account))

        return self.async_show_form(
            step_id="account", data_schema=vol.Schema(fields), errors=errors
        )

    async def async_step_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the calendar whose settings should differ from the account's."""
        if user_input is not None:
            self._calendar = user_input[CONF_CALENDAR]
            return await self.async_step_calendar()
        return self.async_show_form(
            step_id="pick",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CALENDAR): vol.In(
                        _sorted(
                            _labels(
                                {
                                    calendar_key(item.calendar.url): item.name
                                    for item in self._managed()
                                }
                            )
                        )
                    )
                }
            ),
        )

    async def async_step_calendar(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Override the account settings for one calendar."""
        # Keyed on the url, so a rename on the server keeps the settings.
        key = self._calendar or ""
        managed = next(
            (
                item
                for item in self._managed()
                if calendar_key(item.calendar.url) == key
            ),
            None,
        )
        name = managed.name if managed is not None else key
        overrides = dict(self.config_entry.options.get(CONF_CALENDAR_OPTIONS, {}))
        account = account_settings(self.config_entry)
        if user_input is not None:
            reset = user_input.pop(CONF_RESET, False)
            overrides.pop(key, None)
            if not reset:
                changed = {
                    field: value
                    for field, value in user_input.items()
                    if account.get(field) != value
                }
                if changed:
                    overrides[key] = changed
            return self.async_create_entry(
                data={
                    **self.config_entry.options,
                    CONF_CALENDAR_OPTIONS: overrides,
                }
            )

        current = overrides.get(key, {})
        events = managed is None or managed.capability.supports_events
        return self.async_show_form(
            step_id="calendar",
            description_placeholders={"calendar": name},
            data_schema=vol.Schema(
                {
                    **_calendar_fields({**account, **current}, events),
                    vol.Optional(CONF_RESET, default=False): cv.boolean,
                }
            ),
        )

    def _known(self) -> list[str]:
        """Return the calendars loaded or with entities, as one left out at setup."""
        registry = er.async_get(self.hass)
        entry_id = self.config_entry.entry_id
        keys = [
            registered_key(entry_id, record.unique_id, record.domain)
            for record in er.async_entries_for_config_entry(registry, entry_id)
        ]
        loaded = [calendar_key(item.calendar.url) for item in self._managed()]
        return [
            key
            for key in dict.fromkeys([*loaded, *keys])
            if key is not None and key not in self._copies
        ]

    def _gone(self, key: str) -> bool:
        """Return whether the last color poll read the calendar's home without it."""
        data = getattr(self.config_entry, "runtime_data", None)
        found = data.colors.data if data is not None else None
        return bool(found) and key.rpartition("/")[0] in found and key not in found

    def _managed(self) -> list[Any]:
        data = getattr(self.config_entry, "runtime_data", None)
        return list(data.calendars) if data is not None else []

    async def _async_calendar_choices(self) -> dict[str, str]:
        """Return key -> name for every calendar, empty if unreachable.

        The full list, so a deselected calendar can be selected again.
        """
        if self._choices is not None:
            return self._choices
        data = getattr(self.config_entry, "runtime_data", None)
        if data is None:
            return {}
        try:
            (
                self._choices,
                self._copies,
                self._complete,
            ) = await self.hass.async_add_executor_job(_calendar_choices, data.client)
        except Exception as err:  # noqa: BLE001
            # As broad as the setup path: the options have to stay reachable
            # while the server misbehaves.
            _LOGGER.debug("Could not list calendars: %s", err)
            self._choices = {}
        return self._choices


def _number(low: int, high: int, unit: str) -> NumberSelector:
    """Return a number field in whole steps, with its bounds shown in the form."""
    return NumberSelector(
        NumberSelectorConfig(
            min=low,
            max=high,
            step=1,
            mode=NumberSelectorMode.BOX,
            unit_of_measurement=unit,
        )
    )


def _calendar_fields(values: Mapping[str, Any], events: bool = True) -> dict[Any, Any]:
    """Return the fields a single calendar can override, filled in with these.

    Without events, only read-only has anything to act on.
    """
    read_only = {
        vol.Optional(CONF_READ_ONLY, default=values[CONF_READ_ONLY]): cv.boolean
    }
    if not events:
        return read_only
    return {
        vol.Optional(CONF_DAYS, default=values[CONF_DAYS]): _number(1, 365, "d"),
        vol.Optional(
            CONF_INCLUDE_ALL_DAY, default=values[CONF_INCLUDE_ALL_DAY]
        ): cv.boolean,
        vol.Optional(CONF_BUSY_ONLY, default=values[CONF_BUSY_ONLY]): cv.boolean,
        **read_only,
    }


def _selected_keys(options: Mapping[str, Any], choices: dict[str, str]) -> list[str]:
    """Return the stored selection as keys, defaulting to every calendar.

    Entries written before v1.2.0 selected by display name, and v1.1.0 could
    store an empty selection, which reads as every calendar too.
    """
    stored = options.get(CONF_CALENDARS)
    if not stored:
        return list(choices)
    return [key for key, name in choices.items() if key in stored or name in stored]


def _account_options(
    options: Mapping[str, Any],
    choices: dict[str, str],
    user_input: Mapping[str, Any],
    known: list[str],
    gone: Callable[[str], bool],
    complete: bool,
) -> dict[str, Any]:
    """Return the options to store after the account step.

    The calendars field is absent while the server is unreachable. A calendar
    the server left out of this one listing must not read as deselected, and
    ticking every calendar that isn't gone goes back to following the server.
    A selection left as it was shown stays when the listing wasn't complete.
    """
    merged = {**options, **user_input}
    submitted = user_input.get(CONF_CALENDARS)
    if submitted is None:
        return merged
    names = set(choices.values())
    stored = options.get(CONF_CALENDARS)
    unlisted = [
        item
        for item in stored or known
        if item not in choices
        and item not in names
        and (item in known or "/" not in item)
    ]
    untouched = set(submitted) == set(_selected_keys(options, choices))
    held = stored and (
        not all(gone(item) for item in unlisted) or (untouched and not complete)
    )
    if set(submitted) >= set(choices) and not held:
        del merged[CONF_CALENDARS]
    else:
        merged[CONF_CALENDARS] = [*submitted, *unlisted]
    return merged


def _title(url: str, username: str) -> str:
    """Return the entry title, telling one username on two servers apart."""
    host = urlparse(url).hostname or url
    return f"{username}@{host}"


def _suggested(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return stored data in the shape of the form, paths under their section.

    The password stays out: a suggested value reaches the frontend as text.
    """
    suggested = {
        key: value
        for key, value in data.items()
        if key not in (*CERTIFICATE_PATHS, CONF_PASSWORD)
    }
    suggested[CONF_CERTIFICATES] = {
        key: data[key] for key in CERTIFICATE_PATHS if key in data
    }
    return suggested


def _cleaned(user_input: Mapping[str, Any]) -> dict[str, Any]:
    """Return the input as it should be stored.

    The section is flattened, text is trimmed and blank paths go; an empty
    password is a legitimate value.
    """
    flat = {key: value for key, value in user_input.items() if key != CONF_CERTIFICATES}
    flat.update(user_input.get(CONF_CERTIFICATES) or {})
    cleaned: dict[str, Any] = {}
    for key, value in flat.items():
        if isinstance(value, str) and key != CONF_PASSWORD:
            value = value.strip()
        if value == "" and key in CERTIFICATE_PATHS:
            continue
        cleaned[key] = value
    if CONF_URL in cleaned:
        cleaned[CONF_URL] = without_userinfo(cleaned[CONF_URL])
    return cleaned


def _calendar_choices(
    client: caldav.DAVClient,
) -> tuple[dict[str, str], set[str], bool]:
    """Return key -> display name for every calendar, and the keys of SOGo's copies.

    Last, whether the server listed every delegated calendar too.
    """
    calendars, delegations = account_calendars(client)
    choices = {
        calendar_key(calendar.url): display_name(calendar) for calendar in calendars
    }
    copies = {copy for item in delegations or [] for copy in item.copies}
    return choices, copies, _all_listed(delegations)


def _all_listed(delegations: list[Delegation] | None) -> bool:
    return delegations is not None and all(item.listed for item in delegations)


def _listing(
    user_input: Mapping[str, Any], timeout: float
) -> list[caldav.Calendar] | None:
    """Return every calendar an account reaches, None if it cannot tell. Blocking."""
    client = build_client(
        user_input[CONF_URL],
        user_input[CONF_USERNAME],
        user_input[CONF_PASSWORD],
        connection_kwargs(user_input, timeout),
    )
    try:
        calendars, delegations = account_calendars(client)
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Could not list the calendars: %s", err)
        return None
    finally:
        client.close()
    if not _all_listed(delegations):
        return None
    return calendars


def _options_on(
    options: Mapping[str, Any], calendars: list[caldav.Calendar] | None
) -> dict[str, Any]:
    """Return the options without the calendars the account does not hold.

    A selection with nothing left falls back to every calendar.
    """
    kept = dict(options)
    if calendars is None:
        return kept
    held = {calendar_key(calendar.url) for calendar in calendars}
    names = {display_name(calendar) for calendar in calendars}

    if selected := options.get(CONF_CALENDARS):
        if rest := [item for item in selected if item in held or item in names]:
            kept[CONF_CALENDARS] = rest
        else:
            del kept[CONF_CALENDARS]
    if isinstance(per_calendar := options.get(CONF_CALENDAR_OPTIONS), dict):
        kept[CONF_CALENDAR_OPTIONS] = {
            key: value for key, value in per_calendar.items() if key in held
        }
    return kept


def _labels(names: Mapping[str, str]) -> dict[str, str]:
    """Return url key -> label, a shared name told apart by its path.

    A shared calendar keeps its owner's name, so two can share one.
    """
    counts = Counter(names.values())
    return {
        key: name if counts[name] == 1 else f"{name} ({distinctive(key, names)})"
        for key, name in names.items()
    }


def _sorted(labels: dict[str, str]) -> dict[str, str]:
    return dict(sorted(labels.items(), key=lambda pair: pair[1]))


def _is_http_url(url: str) -> bool:
    """Return whether a url, a bare host name included, is one to connect to."""
    try:
        parsed = urlparse(url if "://" in url else f"https://{url}")
        port = parsed.port
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.hostname) and port != 0


def _test_connection(
    user_input: Mapping[str, Any], timeout: float = DEFAULT_TIMEOUT
) -> tuple[str | None, str, str]:
    """Return (error key or None, the url that worked, its principal). Blocking."""
    entered = user_input[CONF_URL]
    if not _is_http_url(entered):
        return "invalid_url", entered, ""
    if any(
        (path := user_input.get(key)) and not os.path.isfile(path)
        for key in CERTIFICATE_PATHS
    ):
        return "certificate_not_found", entered, ""
    kwargs = connection_kwargs(user_input, timeout)
    error: str | None = None
    unexpected: Exception | None = None
    candidates = chain(
        url_candidates(entered, kwargs),
        (url for url in stored_principal(user_input) if error != "invalid_auth"),
    )
    for url in candidates:
        candidate_error = "cannot_connect"
        unreachable = False
        client = build_client(
            url, user_input[CONF_USERNAME], user_input[CONF_PASSWORD], kwargs
        )
        try:
            principal = client.principal()
            home = principal.get_property(cdav.CalendarHomeSet())
        except requests.exceptions.SSLError as err:
            _LOGGER.debug("CalDAV TLS error: %s", err)
            candidate_error = "no_tls" if without_tls(err) else "certificate_failed"
        except NETWORK_ERRORS as err:
            if rejected(err):
                # Remembered, not returned: a bare host may sit behind another
                # auth realm while the bootstrap candidate works.
                candidate_error = "invalid_auth"
            unreachable = isinstance(err, UNREACHABLE)
            _LOGGER.debug("CalDAV connection error: %s", err)
        except Exception as err:
            _LOGGER.debug("Unexpected answer from %s", url, exc_info=True)
            unexpected = err
            candidate_error = "unknown"
        else:
            if home:
                return None, client.session.moved_to or url, str(principal.url)
            # caldav takes any url for the principal once nothing names one.
            _LOGGER.debug("No calendar home at %s", url)
            candidate_error = "no_caldav"
        finally:
            client.close()
        if client.session.throttled:
            error = "too_many_attempts"
            break
        if candidate_error == "cannot_connect" and client.session.no_caldav:
            candidate_error = "no_caldav"
        # Rejected credentials outrank a candidate that would not answer.
        if error is None or (
            error != "invalid_auth"
            and {error, candidate_error} != {"no_caldav", "cannot_connect"}
        ):
            error = candidate_error
        if unreachable:
            break
    if error == "unknown":
        _LOGGER.error(
            "Unexpected error connecting to the CalDAV server", exc_info=unexpected
        )
    return error or "cannot_connect", entered, ""
