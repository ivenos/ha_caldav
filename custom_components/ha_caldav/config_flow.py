"""Config and options flow for the CalDAV integration."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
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

from . import async_noted_copies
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
            error, url, principal = await self.hass.async_add_executor_job(
                _test_connection, cleaned, request_timeout(entry)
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
                    options=_options_on(
                        entry.options, listing, async_noted_copies(self.hass, entry)
                    ),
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
                    data=_account_options(options, choices, user_input)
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
            self._choices = await self.hass.async_add_executor_job(
                _calendar_choices, data.client
            )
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
    options: Mapping[str, Any], choices: dict[str, str], user_input: Mapping[str, Any]
) -> dict[str, Any]:
    """Return the options to store after the account step.

    The calendars field is absent while the server is unreachable. A calendar
    the server left out of this one listing must not read as deselected, and
    ticking every calendar goes back to following the server.
    """
    merged = {**options, **user_input}
    submitted = user_input.get(CONF_CALENDARS)
    if submitted is None:
        return merged
    names = set(choices.values())
    unlisted = [
        item
        for item in options.get(CONF_CALENDARS) or []
        if item not in choices and item not in names
    ]
    if set(submitted) >= set(choices) and not unlisted:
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


def _calendar_choices(client: caldav.DAVClient) -> dict[str, str]:
    """Return key -> display name for every calendar on the account."""
    return {
        calendar_key(calendar.url): display_name(calendar)
        for calendar in account_calendars(client)[0]
    }


def _listing(
    user_input: Mapping[str, Any], timeout: float
) -> tuple[list[caldav.Calendar], list[Delegation]] | None:
    """Return the calendars and delegations of an account, None if it cannot tell.

    Blocking.
    """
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
    return None if delegations is None else (calendars, delegations)


def _options_on(
    options: Mapping[str, Any],
    listing: tuple[list[caldav.Calendar], list[Delegation]] | None,
    noted: Mapping[str, list[str]],
) -> dict[str, Any]:
    """Return the options without the calendars the account does not hold.

    A selection with nothing left falls back to every calendar. A delegated
    home that did not answer may still hold what it is not listed with, and
    setup moves what a calendar left out for its copy holds, and what a
    calendar no longer listed holds onto a copy its entities note.
    """
    kept = dict(options)
    if listing is None:
        return kept
    calendars, delegations = listing
    unlisted = tuple(
        f"{calendar_key(item.home.url)}/" for item in delegations if not item.listed
    )
    held = {calendar_key(calendar.url) for calendar in calendars}
    held.update(key for item in delegations for key in item.copies)
    names = {display_name(calendar) for calendar in calendars}

    def there(key: str) -> bool:
        return key in held or key.startswith(unlisted)

    def kept_or_noted(key: str) -> bool:
        return there(key) or any(there(copy) for copy in noted.get(key, ()))

    if selected := options.get(CONF_CALENDARS):
        if rest := [item for item in selected if kept_or_noted(item) or item in names]:
            kept[CONF_CALENDARS] = rest
        else:
            del kept[CONF_CALENDARS]
    if isinstance(per_calendar := options.get(CONF_CALENDAR_OPTIONS), dict):
        kept[CONF_CALENDAR_OPTIONS] = {
            key: value for key, value in per_calendar.items() if kept_or_noted(key)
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
    error = "cannot_connect"
    unexpected: Exception | None = None
    for url in url_candidates(entered, kwargs):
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
        finally:
            client.close()
        if client.session.throttled:
            error = "too_many_attempts"
            break
        # Rejected credentials outrank a candidate that would not answer.
        if error != "invalid_auth":
            error = candidate_error
        if unreachable:
            break
    if error == "unknown":
        _LOGGER.error(
            "Unexpected error connecting to the CalDAV server", exc_info=unexpected
        )
    return error, entered, ""
