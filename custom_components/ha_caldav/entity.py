"""The entity bases the platforms share."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_point_in_utc_time
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import set_calendar_name
from .const import DOMAIN, EVENT_REMINDER
from .coordinator import HaCaldavCoordinator, HaCaldavRuntimeData, ManagedCalendar
from .errors import Refused, as_reported

_LOGGER = logging.getLogger(__name__)

_LATE = timedelta(minutes=15)

PRIVATE = f"{DOMAIN}.private"
_SYNCED_NAME = "name"
_COPIES = "copies"


class RemindingEntity(CoordinatorEntity[HaCaldavCoordinator]):
    """An entity that tells when the alarms in its halves come due."""

    _attr_has_entity_name = True
    _halves: tuple[str, ...] = ()
    _reminding_since: datetime | None = None
    _next_reminder: CALLBACK_TYPE | None = None

    def __init__(self, managed: ManagedCalendar) -> None:
        """Initialize the entity."""
        super().__init__(managed.coordinator)
        self.managed = managed
        self.calendar = managed.calendar
        self._reminded: dict[tuple[object, ...], tuple[object, ...]] = {}

    async def async_added_to_hass(self) -> None:
        """Start telling of the alarms that come due from now on."""
        await super().async_added_to_hass()
        self._reminding_since = self._reminding_since or dt_util.utcnow()
        self.async_on_remove(self._async_stop_reminding)
        self._async_remind()

    @callback
    def _handle_coordinator_update(self) -> None:
        super()._handle_coordinator_update()
        self._async_remind()

    @callback
    def _async_stop_reminding(self) -> None:
        if self._next_reminder is not None:
            self._next_reminder()
            self._next_reminder = None

    @callback
    def _async_remind(self, _now: datetime | None = None) -> None:
        """Fire the reminders that came due and wake up for the next one.

        One found late still fires, as long as it came due within the last
        poll interval and after this entity started.
        """
        self._async_stop_reminding()
        now = dt_util.utcnow()
        earliest = now - (self.coordinator.update_interval or _LATE)
        if self._reminding_since is not None:
            earliest = max(earliest, self._reminding_since)
        upcoming: datetime | None = None
        reminders = [
            (half, reminder)
            for half in self._halves
            for reminder in self.coordinator.reminders[half]
        ]
        known = {(half, *reminder.key) for half, reminder in reminders}
        # A series split, here or in another app, goes on under a new uid.
        gone = {mark for key, mark in self._reminded.items() if key not in known}
        for half, reminder in reminders:
            key = (half, *reminder.key)
            if reminder.at > now:
                upcoming = min(upcoming or reminder.at, reminder.at)
            elif reminder.at > earliest and key not in self._reminded:
                mark = (half, reminder.at, reminder.data.get("start"))
                self._reminded[key] = mark
                if mark not in gone:
                    self._async_fire(half, reminder.data)
        self._reminded = {
            key: mark for key, mark in self._reminded.items() if key in known
        }
        if upcoming is not None:
            self._next_reminder = async_track_point_in_utc_time(
                self.hass, self._async_remind, upcoming
            )

    @callback
    def _async_fire(self, half: str, data: dict[str, Any]) -> None:
        raise NotImplementedError


class HaCaldavEntity(RemindingEntity):
    """One entity for one half of a calendar."""

    _half: str
    runtime_data: HaCaldavRuntimeData
    _name_in_registry: str | None = None
    _name_noted = False

    @property
    def addresses(self) -> list[str]:
        """Return the calendar user addresses of whoever owns this calendar."""
        if self.managed.addresses is not None:
            return self.managed.addresses
        return self.runtime_data.address_set

    @property
    def available(self) -> bool:
        """Whether this entity's own half of the collection is being read."""
        return super().available and not self.coordinator.halves[self._half].dead

    def __init__(self, managed: ManagedCalendar) -> None:
        """Initialize the entity."""
        super().__init__(managed)
        self._halves = (self._half,)
        self._attr_name = managed.name

    async def async_added_to_hass(self) -> None:
        """Note the name last in step with the server, to tell a rename from it.

        A rename made while the entity was not added goes to the server now.
        Core re-adds the same entity when its entity_id changes, and a name
        saved along with it arrives that way instead of as an update. It is
        checked once added: a reload while core is still adding it leaves a copy.
        """
        if not self._name_noted and (entry := self.registry_entry):
            self._name_in_registry = self._synced_name(entry)
        self._name_noted = True
        await super().async_added_to_hass()
        self.async_on_remove(async_call_later(self.hass, 0, self._async_recheck_name))

    @callback
    def _synced_name(self, entry: er.RegistryEntry) -> str | None:
        """Return the registry name not to carry over to the server.

        That is the one last in step with it, or one kept in Home Assistant.

        An entity registered by an earlier version keeps the name it has: it
        may have been meant to stay in Home Assistant.
        """
        private = entry.options.get(PRIVATE, {})
        if _SYNCED_NAME in private:
            return private[_SYNCED_NAME]
        self._name_in_registry = entry.name
        self._note_synced_name(entry.name)
        return entry.name

    @callback
    def _note_synced_name(self, name: str | None) -> None:
        if (entry := self.registry_entry) is None:
            return
        private = entry.options.get(PRIVATE, {})
        if _SYNCED_NAME in private and private[_SYNCED_NAME] == name:
            return
        self.registry_entry = er.async_get(self.hass).async_update_entity_options(
            self.entity_id, PRIVATE, {**private, _SYNCED_NAME: name}
        )

    @callback
    def _async_fire(self, half: str, data: dict[str, Any]) -> None:
        self.hass.bus.async_fire(EVENT_REMINDER, {"entity_id": self.entity_id, **data})

    @callback
    def _async_recheck_name(self, _now: datetime) -> None:
        self.async_registry_entry_updated()

    @callback
    def async_registry_entry_updated(self) -> None:
        """Carry a name given in Home Assistant over to the server."""
        entry = self.registry_entry
        if entry is None or entry.name == self._name_in_registry:
            return
        self._name_in_registry = entry.name
        if entry.name is None or not self.managed.writable:
            self._note_synced_name(entry.name)
        else:
            self.coordinator.config_entry.async_create_task(
                self.hass, self._async_rename(entry.name)
            )

    async def _async_rename(self, name: str) -> None:
        """Rename the calendar on the server, then take the name from there."""
        renamed = name != self.managed.name
        if renamed:
            try:
                await self.hass.async_add_executor_job(
                    set_calendar_name, self.calendar, name
                )
            except Exception as err:  # noqa: BLE001
                # Nobody to raise to: the rename came in through the registry.
                _LOGGER.warning(
                    "Could not rename %s on the server, so %s stays local: %s",
                    self.managed.name,
                    name,
                    type(err).__name__,
                )
                self._note_synced_name(name)
                return
        er.async_get(self.hass).async_update_entity(self.entity_id, name=None)
        if renamed:
            self.hass.config_entries.async_schedule_reload(
                self.coordinator.config_entry.entry_id
            )

    async def async_write(
        self,
        job: Callable[[], object],
        action: str,
        forget: tuple[str, tuple[str, ...]] | None = None,
    ) -> None:
        """Run a write in the executor, one per collection at a time, then refresh.

        The job and the refresh behind it both run under the lock, so what a
        job reads off the coordinator is past every earlier write. Core merges
        an update into the item it holds, which a debounced refresh leaves stale.
        """
        async with self.managed.write_lock:
            try:
                await self.hass.async_add_executor_job(job)
            except Exception as err:
                # An answer that never came may still have left the write behind.
                if not isinstance(err, Refused) or err.key == "etag_conflict":
                    self.coordinator.forget_etags("etags", ())
                    await self.coordinator.async_refresh()
                # caldav asserts on an unexpected response and raises TypeError
                # on html; as_reported names only the type.
                raise as_reported(err, action) from err
            self.coordinator.forget_etags(*(forget or ("etags", ())))
            await self.coordinator.async_refresh()


def noted_copies(record: er.RegistryEntry) -> list[str]:
    """Return the keys the listing left out for an entity's calendar, as noted."""
    return list(record.options.get(PRIVATE, {}).get(_COPIES, ()))


@callback
def async_note_copies(
    registry: er.EntityRegistry, entity_id: str, copies: list[str]
) -> None:
    """Note the keys the listing leaves out for an entity's calendar."""
    record = registry.async_get(entity_id)
    if record is None or noted_copies(record) == copies:
        return
    private = {
        key: value
        for key, value in record.options.get(PRIVATE, {}).items()
        if key != _COPIES
    }
    if copies:
        private[_COPIES] = copies
    registry.async_update_entity_options(entity_id, PRIVATE, private)


@callback
def async_move_entity(
    registry: er.EntityRegistry, entity_id: str, unique_id: str
) -> None:
    """Move an entity onto another key of its calendar.

    A name given while it was not added stays in Home Assistant: it was meant
    for the calendar it leaves.
    """
    if (record := registry.async_get(entity_id)) is None:
        return
    private = record.options.get(PRIVATE, {})
    if private.get(_SYNCED_NAME, record.name) != record.name:
        registry.async_update_entity_options(
            entity_id, PRIVATE, {**private, _SYNCED_NAME: record.name}
        )
    registry.async_update_entity(entity_id, new_unique_id=unique_id)
