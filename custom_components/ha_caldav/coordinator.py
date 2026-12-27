"""Data update coordinator for the CalDAV integration."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from hashlib import sha256
import logging
from math import inf, isfinite
import threading
from typing import Any

import caldav
from caldav.elements import dav
from caldav.lib.error import ReportError
from homeassistant.components.calendar import CalendarEvent
from homeassistant.components.todo import TodoItem, TodoItemStatus
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
import homeassistant.util.dt as dt_util
from icalendar import Calendar as ICalCalendar
import recurring_ical_events

from .api import done_dates, first_slot, series_vtodo
from .capability import Capability
from .color import Collection, fetch_collections
from .connection import UNFILTERED, calendar_key, display_name
from .const import DOMAIN, SORT_ORDER_EPOCH
from .errors import rejected
from .extras import (
    alarm_moments,
    as_datetime,
    check_expandable,
    exact_due,
    own_reply,
    read_extras,
    shifted,
    to_utc,
)
from .task import SETTLED, counted_in, names_slot, parent_of

try:
    from homeassistant.components.calendar import CalendarEventStatus
except ImportError:
    # Older Home Assistant has no status on an event.
    CalendarEventStatus = None

_LOGGER = logging.getLogger(__name__)

# How many polls a half may serve its previous result before its entity goes
# unavailable, and how long a sync token is trusted without a read behind it.
_MAX_KEPT_POLLS = 3
_MAX_AGE = timedelta(hours=1)

# Windows a calendar keeps, the polled one among them. Core reads a view the panel
# or a card shows again after each poll writes the state.
_VIEWS = 8

_REMINDER_HORIZON = timedelta(days=35)
# How long after its event a reminder is still looked for.
_REMINDER_LAG = timedelta(days=7)
_MOVED_ON = timedelta(days=35)

# Without a zone in the query (RFC 4791 9.9) a server places dates and floating
# times in one of its own, and UTC offsets reach 14 hours either way.
FLOATING_MARGIN = timedelta(hours=14)


# CalDAV knows four states, Home Assistant two; canceled folds onto completed.
TODO_STATUS = {
    "NEEDS-ACTION": TodoItemStatus.NEEDS_ACTION,
    "IN-PROCESS": TodoItemStatus.NEEDS_ACTION,
    "COMPLETED": TodoItemStatus.COMPLETED,
    "CANCELLED": TodoItemStatus.COMPLETED,
}
TODO_STATUS_INV = {
    TodoItemStatus.NEEDS_ACTION: "NEEDS-ACTION",
    TodoItemStatus.COMPLETED: "COMPLETED",
}


@dataclass
class CalendarSnapshot:
    """One poll's worth of state for a single calendar."""

    next_event: CalendarEvent | None = None
    extras: dict[str, Any] = field(default_factory=dict)
    todos: list[TodoItem] = field(default_factory=list)
    todos_epoch: int = 0
    todo_slots: dict[str, Any] = field(default_factory=dict)
    todo_etags: dict[str, str] = field(default_factory=dict)


@dataclass
class ManagedCalendar:
    """A calendar on the account together with what the server allows on it."""

    calendar: caldav.Calendar
    capability: Capability
    coordinator: HaCaldavCoordinator
    read_only: bool
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    addresses: list[str] | None = None

    @property
    def name(self) -> str:
        """Return the display name, falling back for a nameless collection."""
        return display_name(self.calendar)

    @property
    def writable(self) -> bool:
        """Return whether writes are both permitted here and wanted."""
        return self.capability.writable and not self.read_only


@dataclass
class HaCaldavRuntimeData:
    """Everything the platforms and services share for one account."""

    client: caldav.DAVClient
    colors: HaCaldavColorCoordinator
    calendars: list[ManagedCalendar]
    address_set: list[str]
    scheduling: bool = True
    delegations: list[Any] = field(default_factory=list)


type HaCaldavConfigEntry = ConfigEntry[HaCaldavRuntimeData]


@dataclass(frozen=True)
class Reminder:
    """One alarm and the moment it comes due, with what its event carries."""

    at: datetime
    key: tuple[Any, ...]
    data: dict[str, Any]


@dataclass
class _WindowRead:
    """One read of the event window, before any of it is kept."""

    events: list[Any]
    etags: dict[str, str]
    rules: dict[str, str | None]
    epoch: int = 0
    reminders: list[Reminder] = field(default_factory=list)


@dataclass(frozen=True)
class _Parsed:
    """What one object came to in one window."""

    series: tuple[str, str | None] | None
    events: list[Any]
    reminders: list[Reminder]


@dataclass
class _TodoRead:
    """One read of the to-do list, before any of it is kept."""

    items: list[TodoItem]
    etags: dict[str, str]
    epoch: int = 0
    reminders: list[Reminder] = field(default_factory=list)
    slots: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class _ParsedTodo:
    """What one object came to on the to-do list."""

    entry: tuple[Any, str | None, str | None, TodoItem]
    slot: Any
    reminders: list[Reminder]


@dataclass
class _Half:
    """One component type of the collection, as the poll tracks it.

    A failed read keeps serving the last result for a few polls. Dead is a
    half with nothing left to serve, and its entity goes unavailable; the poll
    itself fails only once every half is dead.
    """

    supported: bool
    cached: Any = None
    misses: int = 0
    dead: bool = False
    reported: bool = False
    error: Exception | None = None


SUFFIXES = {Platform.TODO: "-todo", Platform.EVENT: "-reminder"}


def registered_key(entry_id: str, unique_id: str, domain: str) -> str | None:
    """Return the calendar part of an entity's unique id, or None if it is not ours.

    The suffix comes from the registry domain: a collection url may itself end
    in "-todo".
    """
    prefix = f"{entry_id}-"
    if not unique_id.startswith(prefix):
        return None
    return unique_id.removeprefix(prefix).removesuffix(SUFFIXES.get(domain, ""))


def calendar_unique_id(entry_id: str, url: object) -> str:
    """Return the unique id of a calendar entity.

    Through calendar_key, so the scheme, host and port the reconfigure step
    changes are not part of it. Changing the shape needs a migration.
    """
    return f"{entry_id}-{calendar_key(url)}"


def todo_unique_id(entry_id: str, url: object) -> str:
    """Return the unique id of a to-do list entity."""
    return f"{calendar_unique_id(entry_id, url)}-todo"


def reminder_unique_id(entry_id: str, url: object) -> str:
    """Return the unique id of a reminder entity."""
    return f"{calendar_unique_id(entry_id, url)}-reminder"


class HaCaldavCoordinator(DataUpdateCoordinator[CalendarSnapshot]):
    """Fetch the events and to-do items of a single calendar.

    Both live in one collection under one sync token, so one poll serves the
    calendar entity and the to-do list alike.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: HaCaldavConfigEntry,
        calendar: caldav.Calendar,
        capability: Capability,
        days: int,
        include_all_day: bool,
        scan_interval: timedelta,
        sync_collection: bool = True,
        busy_only: bool = False,
        addresses: list[str] | None = None,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=display_name(calendar),
            update_interval=scan_interval,
            config_entry=entry,
        )
        self.calendar = calendar
        self.capability = capability
        self.days = days
        self.include_all_day = include_all_day
        self.busy_only = busy_only
        self.addresses = addresses or []
        self.etags: dict[str, str] = {}
        # The poll and a panel read both merge into the etag caches, from the
        # executor.
        self.etag_lock = threading.Lock()
        # Moved by every write that invalidates an etag, so a read that started
        # before the write can be told from one that started after it.
        self._etag_epoch = 0
        self._todos_epoch = 0
        self._epoch_read = 0
        self._todo_slots: dict[str, Any] = {}
        self._listed_etags: dict[str, str] = {}
        self.rrules: dict[str, str] = {}
        self._views: dict[tuple[Any, ...], dict[bytes, _Parsed]] = {}
        self._view_lock = threading.Lock()
        self._todos: dict[tuple[bytes, Any], _ParsedTodo | None] = {}
        self.todo_etags: dict[str, str] = {}
        self.sync_collection = sync_collection
        self._sync_token: str | None = None
        self._window: tuple[datetime, datetime] | None = None
        self._etags_missed = False
        self._fetched_at: datetime | None = None
        self._moved_on: tuple[Any, CalendarEvent | None, dict[str, Any]] | None = None
        self.reminders: dict[str, list[Reminder]] = {"events": [], "todos": []}
        self.halves = {
            "events": _Half(capability.supports_events),
            "todos": _Half(capability.supports_todos),
        }

    @property
    def poll_health(self) -> dict[str, Any]:
        """Return how far behind each half of this collection is."""
        halves = {name: half for name, half in self.halves.items() if half.supported}
        fetched = self._fetched_at
        return {
            "last_full_read": fetched.isoformat() if fetched else None,
            "kept_polls": {name: half.misses for name, half in halves.items()},
            "dead": {name: half.dead for name, half in halves.items()},
        }

    def upcoming(self) -> tuple[CalendarEvent | None, dict[str, Any]]:
        """Return the upcoming event and its extras, moving on once one has ended.

        The state is written again when an event ends, which may be long
        before the next poll.
        """
        if (data := self.data) is None:
            return None, {}
        now = dt_util.now()
        if data.next_event is None or now < data.next_event.end_datetime_local:
            return data.next_event, data.extras
        held = self._moved_on
        if (
            held is None
            or held[0] is not data
            or (held[1] is not None and now >= held[1].end_datetime_local)
        ):
            found = self._next_event()
            held = (
                (data, None, {})
                if found is None
                else (
                    data,
                    found[1],
                    read_extras(found[0]),
                )
            )
            self._moved_on = held
        return held[1], held[2]

    async def async_get_events(
        self, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Return all events between two dates.

        A calendar of nothing but journal entries shows those carrying a date.
        """
        if not self.capability.shows_calendar:
            return []
        read = (
            self._searched_events
            if self.capability.supports_events
            else self._dated_journals
        )
        return await self.hass.async_add_executor_job(read, start_date, end_date)

    def _dated_journals(
        self, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        found = self.calendar.search(
            journal=True,
            **widened(start_date, end_date),
            **UNFILTERED,
        )
        entries = (master_of(item, "vjournal") for item in found)
        return [
            event
            for entry in entries
            if entry is not None
            and _shown(entry)
            and within(entry, start_date, end_date)
            and (event := to_event(entry)) is not None
        ]

    def _searched_events(
        self, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Return the events of one window. Blocking, the vobject parse included."""
        window = self._read_window(start_date, end_date)
        self._keep_rules(window.rules)
        self._merge_etags(window.etags, window.epoch)
        return window.events

    @property
    def epoch(self) -> int:
        """Return the count of writes that made etags stale so far."""
        return self._etag_epoch

    def forget_etags(self, name: str, keys: tuple[str, ...]) -> None:
        """Drop the etags a write has just made stale, and move the epoch.

        The cache is named because a poll replaces the dict rather than
        emptying it.
        """
        with self.etag_lock:
            cache = getattr(self, name)
            for key in keys:
                cache.pop(key, None)
            self._etag_epoch += 1

    def _rule_for(self, vevent: Any) -> str | None:
        uid = getattr(vevent, "uid", None)
        return self.rrules.get(str(uid.value)) if uid is not None else None

    async def _async_update_data(self) -> CalendarSnapshot:
        """Return the next upcoming event and the to-do items.

        UpdateFailed so a failure is logged once; a rejected password reauths.
        """
        try:
            return await self._async_snapshot()
        except Exception as err:
            if rejected(err):
                _LOGGER.debug("Authorization failed for %s: %s", self.name, err)
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                ) from err
            # caldav asserts its way out of a response it does not expect.
            raise self._failure(err) from err

    def _failure(self, err: Exception) -> UpdateFailed:
        """Return the poll failure to log, without the collection url."""
        _LOGGER.debug("Could not read %s: %s", self.name, err)
        return UpdateFailed(f"Could not read {self.name}: {type(err).__name__}")

    async def _async_snapshot(self) -> CalendarSnapshot:
        """Refresh what the window needs and map it onto a snapshot.

        A sync-collection REPORT (RFC 6578) gates the fetch. The token is
        committed only after a complete fetch that brought its etags.
        """
        start = dt_util.start_of_local_day()
        end = start + timedelta(days=self.days)
        epoch = self._etag_epoch
        # A server may hand back the same token forever. Baikal does so with one
        # it has not reached yet, after its database came back from a backup.
        aged = (
            self._fetched_at is None or dt_util.utcnow() - self._fetched_at >= _MAX_AGE
        )
        if aged:
            self._sync_token = None
        changed, token = await self.hass.async_add_executor_job(self._sync_changed)
        # SOGo's token counts seconds, so a write in the second of the last read
        # leaves it as it was.
        stale = (
            changed
            or epoch != self._epoch_read
            or any(
                half.cached is None or half.error is not None
                for half in self.halves.values()
            )
        )
        moved = self._window != (start, end)
        self._etags_missed = False
        if (stale or moved or aged) and await self._async_fetch(start, end):
            self._fetched_at = dt_util.utcnow()
            self._epoch_read = epoch
            if not self._etags_missed:
                self._window = (start, end)
                self._sync_token = token
        upcoming = self._next_event()
        return CalendarSnapshot(
            next_event=upcoming[1] if upcoming is not None else None,
            extras=read_extras(upcoming[0]) if upcoming is not None else {},
            todos=list(self.halves["todos"].cached or []),
            todos_epoch=self._todos_epoch,
            todo_slots=self._todo_slots,
            todo_etags=self._listed_etags,
        )

    async def _async_fetch(self, start: datetime, end: datetime) -> bool:
        """Refresh both halves; a half that failed keeps its last result.

        Each half commits its data and etags together before the other one
        can fail. The poll fails only once every half is dead, and reauths
        only when a 401 is all that is left to explain the failure.
        """
        events, todos = self.halves["events"], self.halves["todos"]
        window = await self._async_read(
            events,
            partial(self._read_window, start, end, max(end, start + _REMINDER_HORIZON)),
            _WindowRead(events=[], etags={}, rules={}, epoch=self._etag_epoch),
        )
        if window is not None:
            self._commit_window(window)
        read = await self._async_read(
            todos,
            self._fetch_todos,
            _TodoRead(items=[], etags={}, epoch=self._etag_epoch),
        )
        if read is not None:
            self._commit_todos(read)
        failed = [half for half in self.halves.values() if half.error is not None]
        if failed and len(failed) == self._halves:
            refused = [half.error for half in failed if rejected(half.error)]
            if refused and all(half.dead or rejected(half.error) for half in failed):
                raise refused[0]
            if all(half.dead for half in failed):
                raise failed[0].error
        for kind, half in self.halves.items():
            if half.dead and not half.reported:
                _LOGGER.warning(
                    "Could not read the %s of %s: %s",
                    kind,
                    self.name,
                    type(half.error).__name__,
                )
            half.reported = half.dead
        return not failed

    @property
    def _halves(self) -> int:
        return sum(half.supported for half in self.halves.values())

    async def _async_read(self, half: _Half, job: Any, empty: Any) -> Any | None:
        """Run one half's read; None when it failed, with the half updated.

        An unsupported half reads as empty rather than skipped, or its side of
        the snapshot would count as never fetched on every poll.
        """
        half.error = None
        if not half.supported:
            return empty
        try:
            result = await self.hass.async_add_executor_job(job)
        except Exception as err:  # noqa: BLE001
            half.error = err
            if half.cached is None or half.misses >= _MAX_KEPT_POLLS:
                half.dead = True
                return None
            half.misses += 1
            half.dead = False
            _LOGGER.debug("Keeping the previous result for %s: %s", self.name, err)
            return None
        half.misses = 0
        half.dead = False
        return result

    def _commit_window(self, window: _WindowRead) -> None:
        self.halves["events"].cached = window.events
        self.reminders["events"] = window.reminders
        self._keep_rules(window.rules)
        # Committing the token without the etags would freeze every etag here.
        if not self._merge_etags(window.etags, window.epoch):
            self._etags_missed = True

    def _commit_todos(self, read: _TodoRead) -> None:
        self.halves["todos"].cached = read.items
        self._todos_epoch = read.epoch
        self._todo_slots = read.slots
        self._listed_etags = dict(read.etags)
        self.reminders["todos"] = read.reminders
        with self.etag_lock:
            if read.epoch != self._etag_epoch:
                self._etags_missed = True
            else:
                self.todo_etags = read.etags

    def _read_window(
        self, start: datetime, end: datetime, reminding: datetime | None = None
    ) -> _WindowRead:
        """Read one window without keeping any of it. Blocking.

        The rules map every uid the server returned, to None where it has none,
        so a series that stopped recurring can be told apart from one this
        window never saw.
        They are read first, as the expansion strips RRULE from every
        occurrence. Up to reminding, the alarms are read as well, and only an
        object carrying one is expanded past the end, to the last occurrence
        whose alarms come due within a day of it, and before the start by as
        long as its alarms follow it. A view alone is mapped.
        Either takes over what its last read of the same window made of every
        object that comes back unchanged.
        """
        epoch = self._etag_epoch
        reach = max(end, reminding or end)
        since = start - _REMINDER_LAG if reminding else start
        items = search_events(self.calendar, since, reach, props=[dav.GetEtag()])
        etags: dict[str, str] = {}
        rules: dict[str, str | None] = {}
        events: list[Any] = []
        reminders: list[Reminder] = []
        # recurring-ical-events sets a floating time against the wall clock of
        # the window.
        zone = dt_util.get_default_time_zone()
        view = (start.isoformat(), end.isoformat(), reminding is None, zone)
        with self._view_lock:
            known = self._views.get(view, {})
        seen: dict[bytes, _Parsed] = {}
        for item in items:
            digest = sha256(str(item.data).encode()).digest()
            if (read := known.get(digest)) is None:
                series = _series(item)
                ahead = _alarm_reach(item, end, reach) if reminding else None
                back = max(since, start - _alarm_lag(item)) if ahead else start
                # RFC 5545 makes DTSTART optional once the object carries a METHOD.
                found = [
                    vevent
                    for vevent in occurrences(
                        item,
                        back - FLOATING_MARGIN,
                        (ahead or end) + FLOATING_MARGIN,
                    )
                    if _shown(vevent) and self._counted(vevent)
                ]
                shown = [vevent for vevent in found if within(vevent, start, end)]
                if reminding is None:
                    rule = series[1] if series is not None else None
                    mapped = (to_event(vevent, rule) for vevent in shown)
                    shown = [event for event in mapped if event is not None]
                alarmed = [
                    each for each in found if ahead and within(each, back, ahead)
                ]
                read = _Parsed(series, shown, event_reminders(alarmed))
            seen[digest] = read
            if read.series is not None:
                uid, rules[uid] = read.series
                if isinstance(etag := item.props.get(dav.GetEtag.tag), str):
                    etags[uid] = etag
            events.extend(read.events)
            reminders.extend(read.reminders)
        self._keep_view(view, seen)
        return _WindowRead(
            events=events,
            etags=etags,
            rules=rules,
            epoch=epoch,
            reminders=reminders,
        )

    def _keep_view(self, view: tuple[Any, ...], seen: dict[bytes, _Parsed]) -> None:
        """Keep what a view read in place of its last read, the oldest view going.

        The polled window starts anew every day, and only its latest read is kept.
        """
        with self._view_lock:
            self._views.pop(view, None)
            if not view[2]:
                self._views = {key: kept for key, kept in self._views.items() if key[2]}
            self._views[view] = seen
            if len(self._views) > _VIEWS:
                del self._views[next(iter(self._views))]

    def _counted(self, vevent: Any) -> bool:
        if not self.busy_only:
            return True
        transparency = str(get_attr_value(vevent, "transp") or "").upper()
        return transparency != "TRANSPARENT" and own_reply(
            vevent, self.addresses
        ) not in ("DECLINED", "DELEGATED")

    def _keep_rules(self, rules: dict[str, str | None]) -> None:
        """Record the rules of a window, forgetting the series that lost theirs."""
        outside = {uid: rule for uid, rule in self.rrules.items() if uid not in rules}
        found = {uid: rule for uid, rule in rules.items() if rule is not None}
        self.rrules = found | outside

    def _merge_etags(self, etags: dict[str, str], epoch: int) -> bool:
        """Take in the etags of a freshly read window, unless a write beat it.

        Merged: a panel window need not overlap the polled one.
        """
        with self.etag_lock:
            if epoch != self._etag_epoch:
                return False
            self.etags = self.etags | etags
            return True

    def _next_event(self) -> tuple[Any, CalendarEvent] | None:
        # The server is not required to return results in any order.
        for vevent in sorted(self.halves["events"].cached or [], key=sort_key):
            try:
                over = is_over(vevent)
            except UNMAPPABLE as err:
                _LOGGER.debug("Skipping an event that cannot be placed: %s", err)
                continue
            if over or not (self.include_all_day or not is_all_day(vevent)):
                continue
            if (event := to_event(vevent, self._rule_for(vevent))) is not None:
                return vevent, event
        return None

    def _fetch_todos(self) -> _TodoRead:
        """Return every to-do item, completed ones included, in sort-order."""
        epoch = self._etag_epoch
        results = self.calendar.search(
            todo=True, include_completed=True, props=[dav.GetEtag()]
        )
        found = []
        etags: dict[str, str] = {}
        reminders: list[Reminder] = []
        slots: dict[str, Any] = {}
        zone = dt_util.get_default_time_zone()
        seen: dict[tuple[bytes, Any], _ParsedTodo | None] = {}
        for resource in results:
            key = (sha256(str(resource.data).encode()).digest(), zone)
            read = self._todos[key] if key in self._todos else _parsed_todo(resource)
            seen[key] = read
            if read is None:
                continue
            found.append(read.entry)
            uid = read.entry[1]
            slots[uid] = read.slot
            reminders.extend(read.reminders)
            etag = resource.props.get(dav.GetEtag.tag)
            if isinstance(etag, str) and uid:
                etags[uid] = etag
        self._todos = seen
        return _TodoRead(
            items=list_order(found),
            etags=etags,
            epoch=epoch,
            reminders=reminders,
            slots=slots,
        )

    def _sync_changed(self) -> tuple[bool, str | None]:
        """Return (changed, token) since the last poll (RFC 6578), uncommitted.

        A calendar without the report, and any failure, means a full refresh.
        """
        if not self.sync_collection:
            return True, None
        try:
            collection = _sync_report(self.calendar, self._sync_token)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("sync-collection failed, refreshing in full: %s", err)
            # Dropped: a restored server 403s forever on a token it lost.
            return True, None
        if isinstance(listed := getattr(collection, "objects", None), list) and listed:
            return True, collection.sync_token
        return collection.sync_token != self._sync_token, collection.sync_token


def search_events(
    calendar: caldav.Calendar,
    start: datetime | None,
    end: datetime | None,
    **query: Any,
) -> list[Any]:
    """Return the event objects a server finds in a window, some around it too."""
    if start is not None:
        # Nextcloud ends a series at its rule, also with its last date moved past it.
        start -= _MOVED_ON
    find = partial(calendar.search, event=True, **query, **UNFILTERED)
    try:
        return find(**widened(start, end))
    except ReportError as err:
        # sabre refuses the whole search over one series past 3500 occurrences.
        if "MaxInstancesExceeded" not in str(err):
            raise
        return find()


def _parsed_todo(resource: Any) -> _ParsedTodo | None:
    """Return what the list shows of an object, None where it shows nothing."""
    if (master := master_of(resource, "vtodo")) is None:
        return None
    vtodo = shown_occurrence(resource, master)
    if (item := to_todo(vtodo)) is None:
        return None
    try:
        order = sort_order(master)
        alarms = todo_reminders(vtodo, item)
    except UNMAPPABLE as err:
        _LOGGER.debug("Skipping a to-do that cannot be placed: %s", err)
        return None
    entry = (order, item.uid, parent_of(master), item)
    return _ParsedTodo(entry, get_attr_value(vtodo, "dtstart"), alarms)


def _sync_report(calendar: caldav.Calendar, token: str | None) -> Any:
    """Run the sync-collection REPORT, failing rather than reading everything.

    caldav 3 answers a failed REPORT with the whole collection and a token it
    made up, and then never asks the server again.
    """
    if callable(getattr(type(calendar), "get_objects_by_sync_token", None)):
        return calendar.get_objects_by_sync_token(token, disable_fallback=True)
    return calendar.objects_by_sync_token(token)


class HaCaldavColorCoordinator(DataUpdateCoordinator[dict[str, Collection]]):
    """Track the color, name and rights each calendar carries on the server."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: HaCaldavConfigEntry,
        client: caldav.DAVClient,
        scan_interval: timedelta,
        delegations: list[Any] | None = None,
        rights: bool = False,
        sogo: bool = False,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name="CalDAV colors",
            update_interval=scan_interval,
            config_entry=entry,
        )
        self.client = client
        self.delegations = delegations or []
        self.rights = rights
        self.sogo = sogo

    async def _async_update_data(self) -> dict[str, Collection]:
        """Return the color, name and rights of every calendar on the account.

        A failure keeps the previous result; an empty one means the server
        reports no colors and clears them.
        """
        try:
            return await self.hass.async_add_executor_job(
                fetch_collections,
                self.client,
                self.delegations,
                self.rights,
                self.sogo,
            )
        except Exception as err:
            if rejected(err):
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                ) from err
            # A caldav error carries the url it was reading.
            _LOGGER.debug("Could not read calendar colors: %s", err)
            raise UpdateFailed(
                f"Could not read calendar colors: {type(err).__name__}"
            ) from err


def sort_order(vtodo: Any) -> tuple[float, int, float, str]:
    """Return the sort key of a to-do: its position, and 1 where that isn't its own.

    One without a position takes the one of its creation, as in Nextcloud Tasks
    and Tasks.org, or goes last.
    """
    created = get_attr_value(vtodo, "created")
    since = to_utc(created).timestamp() if isinstance(created, date) else inf
    uid = str(get_attr_value(vtodo, "uid") or "")
    # vobject lowercases property names and turns dashes into underscores.
    value = get_attr_value(vtodo, "x_apple_sort_order")
    try:
        position = float(value)
    except TypeError, ValueError:
        position = inf
    # nan compares false against everything, and the write path refuses it too.
    if not isfinite(position):
        return (since - SORT_ORDER_EPOCH, 1, since, uid)
    return (position, 0, since, uid)


def list_order[T](entries: list[tuple[Any, str | None, str | None, T]]) -> list[T]:
    """Return the values of (sort_order key, uid, parent uid, value) in list order.

    A subtask without a position of its own follows its parent, after the
    subtasks listed there and theirs, but goes ahead of its own subtasks that have
    one. One whose parent is not on the list, or that is its own ancestor, stays
    where its sort key puts it.
    """
    ordered = sorted(entries, key=lambda entry: entry[0])
    listed = {uid for _, uid, _, _ in ordered}
    above = {uid: parent for _, uid, parent, _ in ordered if parent in listed}
    parents = {
        uid: above[uid] for key, uid, _, _ in ordered if key[1] == 1 and uid in above
    }
    tops = []
    below: dict[str | None, list[Any]] = {}
    for entry in ordered:
        uid = entry[1]
        if uid in parents and not _in_cycle(uid, parents):
            below.setdefault(parents[uid], []).append(entry)
        else:
            tops.append(entry)
    shown: list[T] = []
    opened: list[str | None] = []

    def close(uid: str | None) -> None:
        pending = below.pop(uid, [])[::-1]
        while pending:
            _, uid, _, value = pending.pop()
            shown.append(value)
            pending.extend(reversed(below.pop(uid, [])))

    def unshown(uid: str | None) -> Any:
        entries = below.get(parents.get(uid), [])
        return next((entry for entry in entries if entry[1] == uid), None)

    for _, uid, _, value in tops:
        ancestors = _ancestors(uid, above)
        while opened and opened[-1] not in ancestors:
            close(opened.pop())
        between: list[Any] = []
        up = above.get(uid)
        while held := unshown(up):
            between.append(held)
            up = parents[up]
        if up in opened:
            for held in reversed(between):
                below[held[2]].remove(held)
                shown.append(held[3])
                opened.append(held[1])
        shown.append(value)
        opened.append(uid)
    while opened:
        close(opened.pop())
    return shown


def _ancestors(uid: str | None, parents: dict[str | None, str | None]) -> set[Any]:
    found: set[Any] = set()
    while uid in parents and parents[uid] not in found:
        uid = parents[uid]
        found.add(uid)
    return found


def _in_cycle(uid: str | None, parents: dict[str | None, str | None]) -> bool:
    return uid in _ancestors(uid, parents)


def shown_occurrence(item: Any, master: Any) -> Any:
    """Return the override of a recurring to-do's current occurrence, or the master.

    Thunderbird stores a change to this occurrence only under a RECURRENCE-ID
    naming it; the current one starts at the master's DTSTART, or at its DUE
    without one. Where the series excludes its own start, as Thunderbird
    deletes an occurrence, or that one was completed there, the next one left
    is the current one.
    """
    anchor = get_attr_value(master, "dtstart")
    if not isinstance(anchor, date):
        anchor = get_attr_value(master, "due")
    current = None if _settled(master) else _next_slot(item, master, anchor)
    for component in components_of(item, "vtodo"):
        if component is not master and names_slot(
            get_attr_value(component, "recurrence_id"), current or anchor
        ):
            return component
    if current is None:
        return master
    try:
        return _moved_on(master, anchor, current)
    except ArithmeticError as err:
        _LOGGER.debug("Showing a series from its start as it is: %s", err)
        return master


_SLOT_LINES = frozenset(
    {"uid", "dtstamp", "recurrence-id", "status", "dtstart", "due", "rrule", "exdate"}
)


def _next_slot(item: Any, master: Any, anchor: date | None) -> datetime | None:
    """Return the occurrence a series is on when that is not its start, else None.

    Read as the write path reads it, which rolls the series there first.
    """
    if anchor is None or not hasattr(master, "rrule"):
        return None
    try:
        copy = deepcopy(item.vobject_instance)
        for component in copy.contents.get("vtodo", []):
            for name in set(component.contents) - _SLOT_LINES:
                del component.contents[name]
        document = ICalCalendar.from_ical(copy.serialize())
        return first_slot(series_vtodo(document), done_dates(document))
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Showing a series from its start as it is: %s", err)
        return None


def _moved_on(master: Any, anchor: date, slot: datetime) -> Any:
    """Return a copy of the master on the occurrence given, as the list shows it."""
    moved = deepcopy(master)
    anchor = counted_in(anchor)
    start = as_datetime(anchor)
    if start.tzinfo is not None and slot.tzinfo is not None:
        slot = slot.astimezone(start.tzinfo)
    delta = slot.replace(tzinfo=None) - start.replace(tzinfo=None)
    zone = anchor.tzinfo if isinstance(anchor, datetime) else None
    for name in ("dtstart", "due"):
        if (line := getattr(moved, name, None)) is not None:
            line.value = shifted(line.value, delta, zone)
    if hasattr(moved, "dtstart") and hasattr(moved, "due"):
        start, due = master.dtstart.value, master.due.value
        if (kept := exact_due(start, due, moved.dtstart.value)) is not None:
            moved.due.value = kept
    return moved


def _settled(vtodo: Any) -> bool:
    return str(get_attr_value(vtodo, "status") or "").upper() in SETTLED


def to_todo(vtodo: Any) -> TodoItem | None:
    """Map a vobject VTODO onto a Home Assistant to-do item.

    None without a uid, which core needs, and for a date beyond what a
    datetime holds once a zone offset reaches it. RFC 5545 3.6.2 leaves
    SUMMARY optional, and one without has an empty title.
    """
    uid = get_attr_value(vtodo, "uid")
    if uid is None:
        return None
    summary = get_attr_value(vtodo, "summary") or ""
    try:
        due: date | datetime | None = None
        if (value := get_attr_value(vtodo, "due")) is not None:
            due = dt_util.as_local(value) if isinstance(value, datetime) else value
        completed: datetime | None = None
        if isinstance(value := get_attr_value(vtodo, "completed"), datetime):
            completed = dt_util.as_local(value)
    except UNMAPPABLE as err:
        _LOGGER.debug("Skipping a to-do that cannot be mapped: %s", err)
        return None
    return TodoItem(
        uid=uid,
        summary=summary,
        status=TODO_STATUS.get(
            str(get_attr_value(vtodo, "status") or "").upper(),
            TodoItemStatus.NEEDS_ACTION,
        ),
        due=due,
        description=get_attr_value(vtodo, "description"),
        completed=completed,
    )


def event_reminders(vevents: list[Any]) -> list[Reminder]:
    """Return the alarms of the occurrences in a window.

    An alarm at a fixed time sits on every occurrence of its series and is
    due once, for the one it falls into or else the nearest.
    """
    found: dict[tuple[Any, ...], Reminder] = {}
    away: dict[tuple[Any, ...], timedelta] = {}
    for vevent in vevents:
        try:
            end = get_end_date(vevent)
            moments = alarm_moments(vevent, vevent.dtstart.value, end)
            event = to_event(vevent) if moments else None
            first, last = to_utc(vevent.dtstart.value), to_utc(end)
        except UNMAPPABLE as err:
            _LOGGER.debug("Skipping the alarms of an event: %s", err)
            continue
        if event is None:
            continue
        data = {
            "uid": event.uid,
            "recurrence_id": event.recurrence_id,
            "summary": event.summary,
            "start": event.start.isoformat(),
            "end": event.end.isoformat(),
            "description": event.description,
            "location": event.location,
        }
        for key, (at, alarm) in zip(
            _alarm_keys(event.uid, moments), moments, strict=True
        ):
            if "at" not in alarm:
                key = (*key, event.recurrence_id)
            else:
                distance = max(first - at, at - last)
                if key in found and distance > away[key]:
                    continue
                away[key] = distance
            found[key] = Reminder(at, key, {**data, "alarm": alarm})
    return list(found.values())


def todo_reminders(vtodo: Any, item: TodoItem) -> list[Reminder]:
    """Return the alarms of a to-do that is still open."""
    if item.status is not TodoItemStatus.NEEDS_ACTION:
        return []
    try:
        start = get_attr_value(vtodo, "dtstart")
        moments = alarm_moments(vtodo, start, get_attr_value(vtodo, "due"))
    except UNMAPPABLE as err:
        _LOGGER.debug("Skipping the alarms of a to-do: %s", err)
        return []
    data = {
        "uid": item.uid,
        "summary": item.summary,
        "start": to_local(start).isoformat() if start is not None else None,
        "due": item.due.isoformat() if item.due is not None else None,
        "description": item.description,
    }
    return [
        Reminder(at, key, {**data, "alarm": alarm})
        for key, (at, alarm) in zip(
            _alarm_keys(item.uid, moments), moments, strict=True
        )
    ]


def _alarm_keys(uid: Any, moments: list[tuple[datetime, Any]]) -> list[tuple[Any, ...]]:
    """Return a key per alarm that stays when another alarm is added or removed."""
    seen: dict[tuple[datetime, bool], int] = {}
    keys = []
    for at, alarm in moments:
        kind = (at, "at" in alarm)
        keys.append((uid, *kind, seen.get(kind, 0)))
        seen[kind] = seen.get(kind, 0) + 1
    return keys


def get_attr_value(obj: Any, attribute: str) -> Any | None:
    """Return the value of a vobject attribute or None if absent."""
    if (value := getattr(obj, attribute, None)) is not None:
        return value.value
    return None


def get_end_date(vevent: Any) -> datetime | date:
    """Return the end date derived from dtend, duration or the start's type.

    RFC 5545 3.6.1: without either property, a timed event ends at its start
    and an all-day one lasts the day.
    """
    start = vevent.dtstart.value
    if hasattr(vevent, "dtend"):
        end = vevent.dtend.value
    elif hasattr(vevent, "duration"):
        end = start + vevent.duration.value
    elif isinstance(start, datetime):
        end = start
    else:
        end = start + timedelta(days=1)
    if not isinstance(end, datetime) and end == start:
        end += timedelta(days=1)
    return _spanning(start, end)


def _spanning(start: datetime | date, end: datetime | date) -> datetime | date:
    """Return an end the expansion turned around, put back the way it was meant.

    RFC 5545 3.3.5 resolves a start in a DST gap with the offset from before
    the gap, so the start gains an hour the end does not and the two instants
    come back reversed while the wall clock is still right. Two datetimes in
    the same zone object compare and add by wall clock, hence the explicit UTC.
    """
    if not (isinstance(start, datetime) and isinstance(end, datetime)):
        return end
    if start.tzinfo is None or end.tzinfo is None:
        return end
    if end.astimezone(UTC) >= start.astimezone(UTC):
        return end
    if start.utcoffset() == end.utcoffset():
        # Nothing was resolved across a gap; the object is simply malformed.
        return end
    length = max(end.replace(tzinfo=None) - start.replace(tzinfo=None), _NOTHING)
    return (start.astimezone(UTC) + length).astimezone(end.tzinfo)


_NOTHING = timedelta(0)


def to_local(value: datetime | date) -> datetime | date:
    """Return datetimes as local time and leave dates unchanged."""
    if isinstance(value, datetime):
        return dt_util.as_local(value)
    return value


# ArithmeticError for the OverflowError a date near the year 9999 raises once a
# zone offset is added to it.
UNMAPPABLE = (
    HomeAssistantError,
    ArithmeticError,
    AttributeError,
    TypeError,
    ValueError,
)


def _shown(component: Any) -> bool:
    """Return whether a calendar entity lists the component.

    Core's CalendarEventStatus has no value for a canceled event, which a
    calendar entity leaves out.
    """
    status = str(get_attr_value(component, "status") or "").upper()
    return status != "CANCELLED"


def widened(start: datetime | None, end: datetime | None) -> dict[str, datetime]:
    """Return the window to ask a server for, whose answer within() narrows."""
    window = {}
    if start is not None:
        window["start"] = start - FLOATING_MARGIN
    if end is not None:
        window["end"] = end + FLOATING_MARGIN
    return window


def within(component: Any, start: datetime | None, end: datetime | None) -> bool:
    """Return whether an occurrence overlaps a window, as RFC 4791 9.9 has it.

    Dates and floating times count in Home Assistant's zone.
    """
    try:
        first = to_utc(component.dtstart.value)
        last = to_utc(get_end_date(component))
    except UNMAPPABLE as err:
        _LOGGER.debug("Skipping an event that cannot be placed: %s", err)
        return False
    return _overlapping(first, last, start, end)


def _overlapping(
    first: datetime, last: datetime, start: datetime | None, end: datetime | None
) -> bool:
    return (end is None or first < end) and (
        start is None or last > start or start <= first == last
    )


def sort_key(vevent: Any) -> datetime:
    """Return the start as an aware datetime so mixed types sort together."""
    start = vevent.dtstart.value
    if not isinstance(start, datetime):
        start = datetime.combine(start, time.min)
    if start.tzinfo is None:
        start = start.replace(tzinfo=dt_util.get_default_time_zone())
    return start


def is_all_day(vevent: Any) -> bool:
    """Return whether the event covers a whole day."""
    return not isinstance(vevent.dtstart.value, datetime)


def is_over(vevent: Any) -> bool:
    """Return whether the event has already ended."""
    end = to_local(get_end_date(vevent))
    if isinstance(end, datetime):
        return dt_util.now() >= end
    return dt_util.now().date() >= end


def components_of(item: Any, name: str) -> list[Any]:
    """Return every named component of a search result, empty if unreadable.

    An expanded object carries one per occurrence.
    """
    try:
        return list(item.vobject_instance.contents.get(name, []))
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Skipping a calendar object that cannot be read: %s", err)
        return []


def master_of(item: Any, name: str = "vevent") -> Any | None:
    """Return the series master of a search result, or its only component.

    RFC 5545 leaves the component order open, so a detached occurrence may
    come first.
    """
    found = components_of(item, name)
    for component in found:
        if not hasattr(component, "recurrence_id"):
            return component
    return found[0] if found else None


_RECURRING = ("RRULE", "RDATE", "EXDATE", "EXRULE")


def _vevents(item: Any) -> list[Any]:
    """Return the VEVENTs of a search result as icalendar reads them."""
    try:
        return list(item.icalendar_instance.walk("VEVENT"))
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("icalendar cannot read an object: %s", err)
        return []


def _alarm_reach(item: Any, end: datetime, reach: datetime) -> datetime | None:
    """Return how far ahead an object's alarms can come due by the window's end."""
    triggers = _triggers(item)
    if not triggers:
        return None
    lead = timedelta(0)
    for trigger in triggers:
        if not isinstance(trigger, timedelta):
            return reach
        lead = max(lead, -trigger)
    return min(reach, end + lead + timedelta(days=1))


def _alarm_lag(item: Any) -> timedelta:
    """Return how long after its event the last alarm of an object comes due."""
    triggers = _triggers(item)
    if not all(isinstance(each, timedelta) for each in triggers):
        return _REMINDER_LAG
    return max([timedelta(0), *triggers])


def _triggers(item: Any) -> list[Any]:
    return [
        getattr(alarm.get("TRIGGER"), "dt", None)
        for vevent in _vevents(item)
        for alarm in vevent.walk("VALARM")
    ]


def _first(value: Any) -> Any:
    """Return one value where a repeated property left icalendar holding a list."""
    return value[0] if isinstance(value, list) and value else value


def _series(item: Any) -> tuple[str, str | None] | None:
    """Return the uid and the rule of an object, None without a uid."""
    vevents = _vevents(item)
    masters = [vevent for vevent in vevents if "RECURRENCE-ID" not in vevent] or vevents
    if not masters or (uid := masters[0].get("UID")) is None:
        return None
    rule = _first(masters[0].get("RRULE"))
    return str(_first(uid)), None if rule is None else rule.to_ical().decode("utf-8")


def occurrences(item: Any, start: datetime, end: datetime) -> list[Any]:
    """Return the VEVENTs of an object in a window, a series expanded on its own.

    caldav's expansion covers a whole search, so one series it cannot expand
    would take every other event of the window with it. The occurrences come
    without the VTIMEZONEs, and vobject reads a TZID it never saw as floating.
    """
    if _recurs(item):
        try:
            series = _expansion(item)
            instance = item.icalendar_instance
            zones = [
                part for part in instance.subcomponents if part.name == "VTIMEZONE"
            ]
            instance.subcomponents = [*zones, *series.between(start, end)]
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Skipping a series that cannot be expanded: %s", err)
            return []
    return components_of(item, "vevent")


def _recurs(item: Any) -> bool:
    return any(key in vevent for vevent in _vevents(item) for key in _RECURRING)


def _expansion(item: Any) -> Any:
    """Return the occurrences of a series to query, refusing an endless walk."""
    for vevent in _vevents(item):
        rules = vevent.get("RRULE")
        if rules is not None and "RECURRENCE-ID" not in vevent:
            for rule in rules if isinstance(rules, list) else [rules]:
                check_expandable(rule, vevent["DTSTART"].dt)
    return recurring_ical_events.of(item.icalendar_instance, components=["VEVENT"])


def occurs_within(item: Any, start: datetime | None, end: datetime | None) -> bool:
    """Return whether an object has an occurrence in a window open on either side.

    A series that cannot be expanded is taken at the server's word.
    """
    if not _recurs(item):
        return any(within(each, start, end) for each in components_of(item, "vevent"))
    try:
        series = _expansion(item)
        for each in (
            series.all() if start is None else series.after(start - FLOATING_MARGIN)
        ):
            first, last = to_utc(each.start), to_utc(each.end)
            if _overlapping(first, last, start, None):
                return _overlapping(first, last, start, end)
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Cannot expand a series: %s", err)
        return True
    return False


def _status(vevent: Any) -> dict[str, Any]:
    """Return the status of an event where core has a field and a value for it."""
    if CalendarEventStatus is None:
        return {}
    try:
        value = str(get_attr_value(vevent, "status") or "").lower()
        return {"status": CalendarEventStatus(value)}
    except ValueError:
        return {}


def to_event(vevent: Any, rrule: str | None = None) -> CalendarEvent | None:
    """Map a vobject VEVENT onto a Home Assistant calendar event.

    The rule is passed in because expanding a series strips RRULE from every
    occurrence. None for an object core refuses, such as an end before its start.
    """
    try:
        return CalendarEvent(
            rrule=rrule,
            summary=get_attr_value(vevent, "summary") or "",
            start=to_local(vevent.dtstart.value),
            end=to_local(get_end_date(vevent)),
            location=get_attr_value(vevent, "location"),
            description=get_attr_value(vevent, "description"),
            uid=get_attr_value(vevent, "uid"),
            recurrence_id=(
                str(value)
                if (value := get_attr_value(vevent, "recurrence_id")) is not None
                else None
            ),
            **_status(vevent),
        )
    except UNMAPPABLE as err:
        if rrule is not None:
            # Core refuses rules its own editor cannot offer, FREQ=HOURLY among
            # them; the rule only decides what the recurrence editor opens with.
            _LOGGER.debug("Keeping an event whose rule was refused: %s", err)
            return to_event(vevent)
        _LOGGER.debug("Skipping an event that cannot be mapped: %s", err)
        return None
