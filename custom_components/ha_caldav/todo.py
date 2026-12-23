"""To-do platform for the CalDAV integration."""

from __future__ import annotations

from functools import partial
from typing import Any

from homeassistant.components.todo import (
    TodoItem,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import create_todo, delete_todos, reorder_todos, update_todo
from .const import DOMAIN
from .coordinator import (
    TODO_STATUS_INV,
    HaCaldavConfigEntry,
    ManagedCalendar,
    todo_unique_id,
)
from .entity import HaCaldavEntity

# The lock in HaCaldavEntity.async_write serializes the writes to a collection.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HaCaldavConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up one to-do list per calendar that holds to-do items."""
    async_add_entities(
        HaCaldavTodoListEntity(managed, entry)
        for managed in entry.runtime_data.calendars
        if managed.capability.supports_todos
    )


class HaCaldavTodoListEntity(HaCaldavEntity, TodoListEntity):
    """The VTODO items of a CalDAV calendar."""

    _half = "todos"

    def __init__(
        self,
        managed: ManagedCalendar,
        entry: HaCaldavConfigEntry,
    ) -> None:
        """Initialize the to-do list entity."""
        super().__init__(managed)
        self.runtime_data = entry.runtime_data
        self._attr_supported_features = (
            TodoListEntityFeature.CREATE_TODO_ITEM
            | TodoListEntityFeature.UPDATE_TODO_ITEM
            | TodoListEntityFeature.DELETE_TODO_ITEM
            | TodoListEntityFeature.MOVE_TODO_ITEM
            | TodoListEntityFeature.SET_DUE_DATE_ON_ITEM
            | TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM
            | TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM
            if managed.writable
            else TodoListEntityFeature(0)
        )
        self._attr_unique_id = todo_unique_id(entry.entry_id, managed.calendar.url)
        self._moved_past: dict[str, tuple[int, tuple[tuple[Any, Any], ...]]] = {}

    @property
    def todo_items(self) -> list[TodoItem] | None:
        """Return the to-do items."""
        return self.coordinator.data.todos if self.coordinator.data else None

    @property
    def _own_address(self) -> str | None:
        return self.addresses[0] if self.addresses else None

    def _listing(self) -> tuple[int, dict[str, tuple[Any, Any]]]:
        if (data := self.coordinator.data) is None:
            return 0, {}
        return data.todos_epoch, {
            each.uid: (each.due, data.todo_slots.get(each.uid))
            for each in data.todos
            if each.uid
        }

    def every_etag(self) -> tuple[str, tuple[str, ...]]:
        """Return what a write that reaches subtasks and parents makes stale."""
        return ("todo_etags", tuple(self.coordinator.todo_etags))

    async def async_create_todo_item(self, item: TodoItem) -> None:
        """Add an item to the list."""
        await self.async_write(
            partial(
                create_todo,
                self.calendar,
                _item_data(item),
                addresses=self.addresses,
            ),
            "create",
        )

    async def async_create_full_item(self, data: dict[str, Any]) -> None:
        """Add an item including the properties only an action can set."""
        await self.async_write(
            partial(
                create_todo,
                self.calendar,
                data,
                self._own_address,
                False,
                self.addresses,
            ),
            "create",
            forget=self.every_etag(),
        )

    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Update an item on the list.

        Core merges a call into the item as listed when the call came, so only
        what differs from that is written: a call queued behind another keeps it.
        """
        data = _item_data(item)
        held = next(
            (each for each in self.todo_items or [] if each.uid == item.uid), None
        )
        listing = self._listing()
        if held is not None:
            before = _item_data(held)
            data = {
                key: data.get(key)
                for key in dict.fromkeys([*data, *before])
                if data.get(key) != before.get(key)
            }
            if not data:
                return
        await self.async_write(
            lambda: self._update(
                item.uid,
                data,
                listing,
                self.coordinator.todo_etags.get(item.uid or ""),
                as_shown=held is None,
            ),
            "update",
            forget=self.every_etag(),
        )

    async def async_update_full_item(self, uid: str, data: dict[str, Any]) -> None:
        """Update an item from an already-mapped field set.

        Only an edit of what the list showed is held to the version last read.
        """
        listing = self._listing()
        await self.async_write(
            lambda: self._update(uid, data, listing, None, self._own_address),
            "update",
            forget=self.every_etag(),
        )

    def _update(
        self,
        uid: str,
        data: dict[str, Any],
        listing: tuple[int, dict[str, tuple[Any, Any]]],
        expected_etag: str | None,
        own_address: str | None = None,
        as_shown: bool = False,
    ) -> None:
        """Run update_todo under the write lock, from the listing the caller saw.

        A tick from a listing read before a write moved on the occurrence it
        shows would otherwise complete the next one too.
        """
        epoch, seen = listing
        listed = self._listing()[1]
        spared = {
            each
            for each, (written, past) in self._moved_past.items()
            if (shown := seen.get(each)) is not None
            and epoch <= written
            and shown in past
        }
        moved: set[str] = set()
        try:
            update_todo(
                self.calendar,
                uid,
                data,
                expected_etag,
                own_address=own_address,
                as_shown=as_shown,
                addresses=self.addresses,
                spared=spared,
                moved_on=moved,
                listed={
                    each: (self.coordinator.todo_etags.get(each), due)
                    for each, (due, _) in seen.items()
                },
            )
        finally:
            for each in moved:
                self._moved_past[each] = (
                    self.coordinator.epoch,
                    tuple(
                        shown
                        for shown in (listed.get(each), seen.get(each))
                        if shown is not None
                    ),
                )

    async def async_delete_todo_items(self, uids: list[str]) -> None:
        """Delete items from the list, their subtasks with them."""
        await self.async_write(
            lambda: delete_todos(
                self.calendar, uids, dict(self.coordinator.todo_etags)
            ),
            "delete",
            forget=self.every_etag(),
        )

    async def async_move_todo_item(
        self, uid: str, previous_uid: str | None = None
    ) -> None:
        """Move an item behind another one, or to the front of the list."""
        order = self._order()
        for wanted in (uid, previous_uid):
            if wanted is not None and wanted not in order:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="unknown_todo_item",
                    translation_placeholders={"uid": wanted},
                )
        if previous_uid == uid:
            return

        def reorder() -> None:
            wanted = [item for item in self._order() if item != uid]
            if previous_uid is not None and previous_uid not in wanted:
                return
            place = 0 if previous_uid is None else wanted.index(previous_uid) + 1
            wanted.insert(place, uid)
            reorder_todos(self.calendar, wanted, uid)

        # A renumbering rewrites every item.
        await self.async_write(reorder, "reorder", forget=("todo_etags", tuple(order)))

    def _order(self) -> list[str]:
        items = self.coordinator.data.todos if self.coordinator.data else []
        return [item.uid for item in items if item.uid]


def _item_data(item: TodoItem) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if item.summary:
        data["summary"] = item.summary
    if item.status:
        data["status"] = TODO_STATUS_INV.get(item.status, "NEEDS-ACTION")
    if item.due:
        data["due"] = item.due
    if item.description:
        data["description"] = item.description
    return data
