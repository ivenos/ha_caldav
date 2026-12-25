"""Calendar platform for the CalDAV integration."""

from __future__ import annotations

from datetime import UTC, date, datetime
from functools import partial
import re
from typing import Any

from homeassistant.components.calendar import (
    DOMAIN as CALENDAR_DOMAIN,
    CalendarEntity,
    CalendarEntityFeature,
    CalendarEvent,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import create_event
from .connection import calendar_key
from .const import EVENT_ATTRIBUTES, RANGE_THIS_AND_FUTURE
from .coordinator import (
    HaCaldavConfigEntry,
    HaCaldavRuntimeData,
    ManagedCalendar,
    calendar_unique_id,
)
from .entity import PRIVATE, HaCaldavEntity
from .errors import as_reported
from .recurrence import delete_event, update_event

# Home Assistant owns the visible color under its own domain; this records the
# one taken from the server.
COLOR_STATE = PRIVATE

PARALLEL_UPDATES = 0

# ha-recurrence-rule-editor.ts writes a timed UNTIL as local time without a zone.
_LOCAL_UNTIL = re.compile(r"(?<=UNTIL=)\d{8}T\d{6}(?=;|$)")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HaCaldavConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up one calendar entity per calendar that holds events."""
    data = entry.runtime_data
    async_add_entities(
        HaCaldavCalendarEntity(data, managed, entry)
        for managed in data.calendars
        if managed.capability.shows_calendar
    )


class HaCaldavCalendarEntity(HaCaldavEntity, CalendarEntity):
    """A CalDAV calendar with full create, update and delete support."""

    _half = "events"
    _unrecorded_attributes = frozenset(EVENT_ATTRIBUTES)

    def __init__(
        self,
        data: HaCaldavRuntimeData,
        managed: ManagedCalendar,
        entry: HaCaldavConfigEntry,
    ) -> None:
        """Initialize the calendar entity."""
        super().__init__(managed)
        self.runtime_data = data
        self.colors = data.colors
        self._attr_supported_features = self._features(managed.writable)
        self._color_key = calendar_key(managed.calendar.url)
        self._attr_initial_color = self._server_color()
        self._written_color: str | None = None
        self._picked = False
        self._attr_unique_id = calendar_unique_id(entry.entry_id, managed.calendar.url)

    def _features(self, writable: bool) -> CalendarEntityFeature:
        if not writable or not self.managed.capability.supports_events:
            return CalendarEntityFeature(0)
        return (
            CalendarEntityFeature.CREATE_EVENT
            | CalendarEntityFeature.UPDATE_EVENT
            | CalendarEntityFeature.DELETE_EVENT
        )

    def get_initial_entity_options(self) -> er.EntityOptionsType | None:
        """Give a newly registered entity the server color, recorded as ours.

        Core calls this on registration only.
        """
        options = dict(super().get_initial_entity_options() or {})
        options[COLOR_STATE] = {"color": self.initial_color, "override": False}
        return options

    async def async_added_to_hass(self) -> None:
        """Start following the color this calendar carries on the server."""
        # Before the base class subscribes to registry updates.
        if entry := self.registry_entry:
            self._written_color = entry.options.get(CALENDAR_DOMAIN, {}).get("color")
        await super().async_added_to_hass()
        self.async_on_remove(self.colors.async_add_listener(self._async_sync_color))
        self.async_on_remove(self.colors.async_add_listener(self._async_note_rights))
        self._async_sync_color()

    @callback
    def async_registry_entry_updated(self) -> None:
        """Note a color the user picked the moment they pick it."""
        super().async_registry_entry_updated()
        if (entry := self.registry_entry) is None:
            return
        if entry.options.get(CALENDAR_DOMAIN, {}).get("color") == self._written_color:
            return
        self._picked = True
        state = entry.options.get(COLOR_STATE)
        if state is not None and not state.get("override"):
            er.async_get(self.hass).async_update_entity_options(
                self.entity_id, COLOR_STATE, {**state, "override": True}
            )

    @callback
    def _async_note_rights(self) -> None:
        """Take over changed rights before the account reloads for them.

        Core's calendar triggers stop for good when the registry changes while
        an entity is being added, as it would with the new features.
        """
        found = (self.colors.data or {}).get(self._color_key)
        writable = self.managed.capability.writable
        if found is not None and found.writable is not None:
            writable = found.writable
        features = self._features(writable and not self.managed.read_only)
        if features != self.supported_features:
            self._attr_supported_features = features
            self.async_write_ha_state()

    @callback
    def _async_sync_color(self) -> None:
        """Carry a server-side color over to the entity setting.

        Clearing one counts as a choice. A calendar the server did not report
        on is left alone.
        """
        if (entry := self.registry_entry) is None or self.colors.data is None:
            return
        if self._color_key not in self.colors.data:
            return
        state = entry.options.get(COLOR_STATE)
        current = entry.options.get(CALENDAR_DOMAIN, {}).get("color")
        server = self._server_color()
        if state is None:
            # Registered by a version that did not track colors yet.
            override = current is not None
        else:
            override = state.get("override") or current != state.get("color")
        override = override or self._picked

        registry = er.async_get(self.hass)
        if override:
            if state is not None and state.get("override"):
                return
        elif state is not None and server == state.get("color"):
            return
        else:
            options = dict(entry.options.get(CALENDAR_DOMAIN, {}))
            if server is None:
                options.pop("color", None)
            else:
                options["color"] = server
            # Before the write, which calls back into the watcher above.
            self._written_color = server
            registry.async_update_entity_options(
                self.entity_id, CALENDAR_DOMAIN, options or None
            )
        self.registry_entry = registry.async_update_entity_options(
            self.entity_id,
            COLOR_STATE,
            {**(state or {}), "color": server, "override": override},
        )

    def _server_color(self) -> str | None:
        collection = (self.colors.data or {}).get(self._color_key)
        return None if collection is None else collection.color

    @callback
    def async_follow_server_color(self) -> None:
        """Adopt the server color again after we ourselves wrote one."""
        self._picked = False
        if (entry := self.registry_entry) is None:
            return
        current = entry.options.get(CALENDAR_DOMAIN, {}).get("color")
        self._written_color = current
        if (state := entry.options.get(COLOR_STATE)) is not None:
            er.async_get(self.hass).async_update_entity_options(
                self.entity_id,
                COLOR_STATE,
                {**state, "color": current, "override": False},
            )

    @property
    def event(self) -> CalendarEvent | None:
        """Return the next upcoming event."""
        return self.coordinator.upcoming()[0]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the properties of the upcoming event HA has no field for."""
        return dict(self.coordinator.upcoming()[1])

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Return events in a date range.

        Anything but a HomeAssistantError leaves the panel waiting forever and
        has the REST view answer a traceback.
        """
        try:
            return await self.coordinator.async_get_events(start_date, end_date)
        except Exception as err:
            raise as_reported(err, "read") from err

    async def async_create_event(self, **kwargs: Any) -> None:
        """Create a new event."""
        await self.async_write(
            partial(create_event, self.calendar, _item_data(kwargs)), "create"
        )

    @property
    def _own_address(self) -> str | None:
        """Return the account's own calendar user address, if the server has one.

        Written as ORGANIZER whenever attendees are set: RFC 5546 3 requires
        it, and sabre/dav answers 500 on deleting an object without one.
        """
        return self.addresses[0] if self.addresses else None

    async def async_create_full_event(self, data: dict[str, Any]) -> None:
        """Create an event including the properties only a service can set."""
        await self.async_write(
            partial(create_event, self.calendar, data, self._own_address), "create"
        )

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Update a series, a single occurrence, or an occurrence onwards.

        Leaving out a rule the editor showed is choosing "Does not repeat".
        """
        data = _item_data(event)
        if "rrule" not in data and _accepted(self.coordinator.rrules.get(uid)):
            data["rrule"] = ""
        await self.async_update_full_event(
            uid, data, recurrence_id, recurrence_range, as_shown=True
        )

    async def async_update_full_event(
        self,
        uid: str,
        data: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
        *,
        as_shown: bool = False,
    ) -> None:
        """Update an event from an already-mapped field set.

        Only an edit of what the editor showed is held to the version last read.
        """
        await self.async_write(
            lambda: update_event(
                self.calendar,
                uid,
                data,
                recurrence_id,
                recurrence_range == RANGE_THIS_AND_FUTURE,
                expected_etag=self.coordinator.etags.get(uid) if as_shown else None,
                own_address=self._own_address,
                addresses=self.addresses,
                from_editor=as_shown,
            ),
            "update",
            forget=("etags", (uid,)),
        )

    async def async_delete_event(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
        *,
        as_shown: bool = True,
    ) -> None:
        """Delete a series, a single occurrence, or an occurrence onwards."""
        await self.async_write(
            lambda: delete_event(
                self.calendar,
                uid,
                recurrence_id,
                recurrence_range == RANGE_THIS_AND_FUTURE,
                expected_etag=self.coordinator.etags.get(uid) if as_shown else None,
                addresses=self.addresses,
            ),
            "delete",
            forget=("etags", (uid,)),
        )


def _accepted(rule: str | None) -> bool:
    """Return whether core takes a rule, which is whether its editor showed it."""
    if rule is None:
        return False
    try:
        CalendarEvent(
            summary="",
            start=date(2000, 1, 1),
            end=date(2000, 1, 2),
            rrule=rule,
        )
    except HomeAssistantError:
        return False
    return True


def _item_data(fields: dict[str, Any]) -> dict[str, Any]:
    """Map the platform's event fields, naming every one of them.

    Core sends the whole event, so an absent field was cleared. What an
    absent rrule means is up to the caller.
    """
    data: dict[str, Any] = {
        "summary": fields["summary"],
        "dtstart": fields["dtstart"],
        "dtend": fields["dtend"],
        "description": fields.get("description") or None,
        "location": fields.get("location") or None,
    }
    if rrule := fields.get("rrule"):
        data["rrule"] = _LOCAL_UNTIL.sub(_until_in_utc, rrule)
    return data


def _until_in_utc(found: re.Match[str]) -> str:
    until = datetime.strptime(found[0], "%Y%m%dT%H%M%S")
    local = until.replace(tzinfo=dt_util.get_default_time_zone())
    return f"{local.astimezone(UTC):%Y%m%dT%H%M%SZ}"
