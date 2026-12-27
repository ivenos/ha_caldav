import asyncio
import dataclasses
from datetime import UTC, date, datetime
import threading
import time
from unittest.mock import Mock, patch

from caldav.davclient import requests
from caldav.elements import dav
from caldav.lib.error import DAVError, NotFoundError
from conftest import written_through
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntityFeature,
)
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.event import async_track_state_change_event
import pytest
from pytest_homeassistant.common import MockConfigEntry
from test_subtasks import TodoList, _task, _under
import vobject

from custom_components.ha_caldav.api import update_todo
from custom_components.ha_caldav.const import CONF_READ_ONLY, DOMAIN
from custom_components.ha_caldav.errors import Refused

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


async def _setup(hass: HomeAssistant, options: dict | None = None):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="iven",
        data=ENTRY_DATA,
        options=options or {},
        unique_id="x",
    )
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [
            _calendar("Personal")
        ]
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def _entity(hass: HomeAssistant):
    component: EntityComponent = hass.data["entity_components"]["todo"]
    return component.get_entity("todo.personal")


async def test_todo_list_per_calendar_with_full_crud(hass: HomeAssistant) -> None:
    await _setup(hass)

    state = hass.states.get("todo.personal")
    assert state is not None

    features = state.attributes["supported_features"]
    assert features & TodoListEntityFeature.CREATE_TODO_ITEM
    assert features & TodoListEntityFeature.UPDATE_TODO_ITEM
    assert features & TodoListEntityFeature.DELETE_TODO_ITEM
    assert features & TodoListEntityFeature.SET_DUE_DATE_ON_ITEM
    assert features & TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM


async def test_read_only_hides_write_features(hass: HomeAssistant) -> None:
    await _setup(hass, options={CONF_READ_ONLY: True})

    assert hass.states.get("todo.personal").attributes["supported_features"] == 0


async def test_create_forwards_mapped_status(hass: HomeAssistant) -> None:
    await _setup(hass)
    entity = _entity(hass)

    with patch("custom_components.ha_caldav.todo.create_todo") as create:
        await entity.async_create_todo_item(
            TodoItem(summary="Buy milk", status=TodoItemStatus.COMPLETED)
        )

    assert create.call_args.args[1]["summary"] == "Buy milk"
    assert create.call_args.args[1]["status"] == "COMPLETED"


async def test_delete_forwards_every_uid(hass: HomeAssistant) -> None:
    await _setup(hass)
    entity = _entity(hass)

    with patch("custom_components.ha_caldav.todo.delete_todos") as delete:
        await entity.async_delete_todo_items(["uid-1", "uid-2"])

    # On a server refusing the uid filter, a lookup is a whole-collection download.
    delete.assert_called_once()
    assert delete.call_args.args[1] == ["uid-1", "uid-2"]


async def test_server_error_becomes_home_assistant_error(hass: HomeAssistant) -> None:
    await _setup(hass)
    entity = _entity(hass)

    with (
        patch(
            "custom_components.ha_caldav.todo.delete_todos",
            side_effect=DAVError(
                "500 Server Error at 'https://cloud.example.com/dav/iven/personal/'"
            ),
        ),
        pytest.raises(HomeAssistantError) as raised,
    ):
        await entity.async_delete_todo_items(["uid-1"])

    assert "cloud.example.com" not in str(raised.value)


def _dav_todo(body: str) -> Mock:
    from icalendar import Calendar as ICalCalendar

    instance = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
        f"BEGIN:VTODO\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\n{body}\r\n"
        "END:VTODO\r\nEND:VCALENDAR\r\n"
    )
    todo = Mock()
    todo.icalendar_instance = instance
    todo.icalendar_component = next(iter(instance.walk("VTODO")))
    return written_through(todo)


def test_completing_stamps_the_completion_properties() -> None:
    from custom_components.ha_caldav.api import update_todo

    calendar = Mock()
    calendar.search.return_value = []
    todo = _dav_todo("SUMMARY:Buy milk\r\nSTATUS:NEEDS-ACTION")
    with patch("custom_components.ha_caldav.api.object_by_uid", return_value=todo):
        update_todo(calendar, "uid-1", {"summary": "Buy milk", "status": "COMPLETED"})

    component = todo.icalendar_component
    assert str(component["STATUS"]) == "COMPLETED"
    assert int(component["PERCENT-COMPLETE"]) == 100
    assert "COMPLETED" in component


def test_reopening_clears_the_completion_properties() -> None:
    from custom_components.ha_caldav.api import update_todo

    calendar = Mock()
    calendar.search.return_value = []
    todo = _dav_todo(
        "SUMMARY:Buy milk\r\nSTATUS:COMPLETED\r\n"
        "COMPLETED:20260101T120000Z\r\nPERCENT-COMPLETE:100"
    )
    with patch("custom_components.ha_caldav.api.object_by_uid", return_value=todo):
        update_todo(
            calendar, "uid-1", {"summary": "Buy milk", "status": "NEEDS-ACTION"}
        )

    component = todo.icalendar_component
    assert str(component["STATUS"]) == "NEEDS-ACTION"
    assert "COMPLETED" not in component
    assert "PERCENT-COMPLETE" not in component


def test_completion_time_is_read_back_onto_the_item() -> None:
    import vobject

    from custom_components.ha_caldav.coordinator import to_todo

    vtodo = vobject.readOne(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
        "BEGIN:VTODO\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Done\r\n"
        "STATUS:COMPLETED\r\nCOMPLETED:20260101T120000Z\r\n"
        "END:VTODO\r\nEND:VCALENDAR\r\n"
    ).vtodo

    item = to_todo(vtodo)
    assert item.status == TodoItemStatus.COMPLETED
    assert item.completed is not None
    assert item.completed.astimezone(UTC) == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def test_sort_order_puts_unordered_items_last() -> None:
    import vobject

    from custom_components.ha_caldav.coordinator import sort_order

    def vtodo(body: str):
        return vobject.readOne(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
            f"BEGIN:VTODO\r\nUID:x\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:x\r\n"
            f"{body}\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
        ).vtodo

    ordered = sort_order(vtodo("X-APPLE-SORT-ORDER:2"))
    unordered = sort_order(vtodo("LOCATION:here"))

    assert ordered < unordered
    for value in ("nonsense", "nan", "-inf"):
        assert sort_order(vtodo(f"X-APPLE-SORT-ORDER:{value}")) == unordered


def test_unordered_items_keep_the_order_they_were_created_in() -> None:
    import vobject

    from custom_components.ha_caldav.coordinator import sort_order

    def vtodo(uid: str, created: str = ""):
        return vobject.readOne(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
            f"BEGIN:VTODO\r\nUID:{uid}\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:x\r\n"
            f"{created}END:VTODO\r\nEND:VCALENDAR\r\n"
        ).vtodo

    # Radicale lists the item written last at the end.
    listed = [
        vtodo("a", "CREATED:20260102T000000Z\r\n"),
        vtodo("c"),
        vtodo("b"),
        vtodo("z", "CREATED:20260101T000000Z\r\n"),
    ]

    ordered = sorted(listed, key=sort_order)

    assert [str(item.uid.value) for item in ordered] == ["z", "a", "b", "c"]


_CREATED_IN_TURN = {
    uid: f"CREATED:20260101T0{hour}0000Z" for hour, uid in enumerate("abcd")
}


async def test_an_item_dragged_in_nextcloud_tasks_is_listed_where_it_was_dropped(
    hass: HomeAssistant,
) -> None:
    between_a_and_b = 788918400 + 1800
    todos = TodoList(
        *(
            _task(uid, created)
            for uid, created in _CREATED_IN_TURN.items()
            if uid != "d"
        ),
        _task("d", _CREATED_IN_TURN["d"], f"X-APPLE-SORT-ORDER:{between_a_and_b}"),
    )

    await _setup_list(hass, todos)

    assert [item.uid for item in _entity(hass).todo_items] == ["a", "d", "b", "c"]


async def test_a_parent_dragged_below_its_subtask_leaves_it_where_it_was(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(
        _task("a", _CREATED_IN_TURN["a"]),
        _task("b", _CREATED_IN_TURN["b"], "RELATED-TO:a"),
        _task("c", _CREATED_IN_TURN["c"]),
    )
    await _setup_list(hass, todos)
    entity = _entity(hass)

    await entity.async_move_todo_item("a", previous_uid="c")
    await entity.coordinator.async_refresh()

    assert [item.uid for item in entity.todo_items] == ["b", "c", "a"]


async def test_the_first_drag_in_a_list_writes_only_the_item_dragged(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(*(_task(uid, line) for uid, line in _CREATED_IN_TURN.items()))
    await _setup_list(hass, todos)
    entity = _entity(hass)

    await entity.async_move_todo_item("d", previous_uid="a")
    await entity.coordinator.async_refresh()

    assert todos.written() == ["d"]
    assert [item.uid for item in entity.todo_items] == ["a", "d", "b", "c"]


def test_reorder_writes_nothing_when_the_order_already_holds() -> None:
    from custom_components.ha_caldav.api import reorder_todos

    todos = {
        "a": _dav_todo("SUMMARY:a\r\nX-APPLE-SORT-ORDER:0"),
        "b": _dav_todo("SUMMARY:b\r\nX-APPLE-SORT-ORDER:7"),
    }
    for uid, todo in todos.items():
        todo.icalendar_component["UID"] = uid
    calendar = Mock()
    calendar.search.return_value = list(todos.values())

    reorder_todos(calendar, ["a", "b"], "b")

    todos["a"].save.assert_not_called()
    todos["b"].save.assert_not_called()


async def test_an_item_added_after_drags_to_the_end_is_listed_last(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    def created(uid: str, minute: int) -> str:
        return _task(uid, f"CREATED:20260101T12{minute:02}00Z")

    freezer.move_to("2026-01-01 12:04:00+00:00")
    todos = TodoList(created("a", 0), created("b", 1), created("c", 2))
    await _setup_list(hass, todos)
    entity = _entity(hass)
    await entity.async_move_todo_item("a", previous_uid="c")
    await entity.async_move_todo_item("b", previous_uid="a")

    todos.client.stored[f"{todos.url}new.ics"] = (created("new", 5), '"new-1"')
    await entity.coordinator.async_refresh()

    assert [item.uid for item in entity.todo_items] == ["c", "a", "b", "new"]


def test_an_item_written_with_two_sequences_can_still_be_dragged() -> None:
    from custom_components.ha_caldav.api import reorder_todos

    todos = TodoList(
        _task("a", "X-APPLE-SORT-ORDER:0"),
        _task("b", "X-APPLE-SORT-ORDER:1024", "SEQUENCE:1", "SEQUENCE:2"),
    )

    reorder_todos(todos, ["b", "a"], "b")

    held = todos.held()
    assert float(str(held["b"]["X-APPLE-SORT-ORDER"])) < float(
        str(held["a"]["X-APPLE-SORT-ORDER"])
    )


async def test_move_reorders_around_the_previous_item(hass: HomeAssistant) -> None:
    await _setup(hass)
    entity = _entity(hass)
    entity.coordinator.data.todos = [
        TodoItem(uid="a", summary="a"),
        TodoItem(uid="b", summary="b"),
        TodoItem(uid="c", summary="c"),
    ]

    with patch("custom_components.ha_caldav.todo.reorder_todos") as reorder:
        await entity.async_move_todo_item("c", previous_uid="a")

    assert reorder.call_args.args[1] == ["a", "c", "b"]


async def test_move_without_a_previous_item_goes_to_the_front(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)
    entity = _entity(hass)
    entity.coordinator.data.todos = [
        TodoItem(uid="a", summary="a"),
        TodoItem(uid="b", summary="b"),
    ]

    with patch("custom_components.ha_caldav.todo.reorder_todos") as reorder:
        await entity.async_move_todo_item("b")

    assert reorder.call_args.args[1] == ["b", "a"]


async def test_dragging_a_todo_someone_else_organizes_keeps_its_sequence(
    hass: HomeAssistant,
) -> None:
    entry = await _setup(hass)
    entry.runtime_data.address_set = ["mailto:me@example.com"]
    entity = _entity(hass)
    entity.calendar = TodoList(
        _task("a", "X-APPLE-SORT-ORDER:0"),
        _task(
            "b",
            "X-APPLE-SORT-ORDER:1024",
            "ORGANIZER:mailto:boss@example.com",
            "ATTENDEE:mailto:me@example.com",
            "SEQUENCE:3",
        ),
    )
    entity.coordinator.data.todos = [
        TodoItem(uid="a", summary="a"),
        TodoItem(uid="b", summary="b"),
    ]

    await entity.async_move_todo_item("b")

    held = entity.calendar.held()
    assert float(str(held["b"]["X-APPLE-SORT-ORDER"])) < float(
        str(held["a"]["X-APPLE-SORT-ORDER"])
    )
    assert int(held["b"]["SEQUENCE"]) == 3


async def test_moving_an_item_that_is_not_on_the_list_is_refused(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)
    entity = _entity(hass)
    entity.coordinator.data.todos = [
        TodoItem(uid="a", summary="a"),
        TodoItem(uid="b", summary="b"),
    ]

    with pytest.raises(ServiceValidationError) as refusal:
        await entity.async_move_todo_item("nope")

    assert refusal.value.translation_key == "unknown_todo_item"


async def test_moving_behind_an_item_that_is_gone_is_refused(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)
    entity = _entity(hass)
    entity.coordinator.data.todos = [
        TodoItem(uid="a", summary="a"),
        TodoItem(uid="b", summary="b"),
    ]

    with pytest.raises(ServiceValidationError) as refusal:
        await entity.async_move_todo_item("a", previous_uid="deleted")

    assert refusal.value.translation_key == "unknown_todo_item"


async def test_a_move_behind_an_item_deleted_in_the_meantime_writes_nothing(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)
    entity = _entity(hass)
    entity.coordinator.data.todos = [
        TodoItem(uid="a", summary="a"),
        TodoItem(uid="b", summary="b"),
    ]
    write = entity.async_write

    async def after_a_delete(job, *args, **kwargs):
        entity.coordinator.data.todos = [TodoItem(uid="b", summary="b")]
        await write(job, *args, **kwargs)

    with (
        patch.object(entity, "async_write", after_a_delete),
        patch("custom_components.ha_caldav.todo.reorder_todos") as reorder,
    ):
        await entity.async_move_todo_item("b", previous_uid="a")

    reorder.assert_not_called()


async def test_dropping_an_item_where_it_already_is_writes_nothing(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)
    entity = _entity(hass)
    entity.coordinator.data.todos = [
        TodoItem(uid="a", summary="a"),
        TodoItem(uid="b", summary="b"),
    ]

    with patch("custom_components.ha_caldav.todo.reorder_todos") as reorder:
        await entity.async_move_todo_item("b", previous_uid="b")

    reorder.assert_not_called()


async def test_move_is_offered_as_a_feature(hass: HomeAssistant) -> None:
    await _setup(hass)

    features = hass.states.get("todo.personal").attributes["supported_features"]
    assert features & TodoListEntityFeature.MOVE_TODO_ITEM


async def test_the_stored_order_survives_a_poll(hass: HomeAssistant) -> None:
    import vobject

    def resource(summary: str, position: str | None) -> Mock:
        order = f"X-APPLE-SORT-ORDER:{position}\r\n" if position else ""
        item = Mock()
        item.vobject_instance = vobject.readOne(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
            f"BEGIN:VTODO\r\nUID:{summary}\r\nDTSTAMP:20260101T000000Z\r\n"
            f"SUMMARY:{summary}\r\n{order}END:VTODO\r\nEND:VCALENDAR\r\n"
        )
        item.props = {}
        return item

    calendar = _calendar("Personal")
    calendar.search.side_effect = lambda **kwargs: (
        [resource("second", "1"), resource("unsorted", None), resource("first", "0")]
        if kwargs.get("todo")
        else []
    )
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [calendar]
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    summaries = [item.summary for item in _entity(hass).todo_items]
    assert summaries == ["first", "second", "unsorted"]


async def test_updating_an_item_forwards_its_etag_and_clears_it(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)
    entity = _entity(hass)
    entity.coordinator.todo_etags = {"uid-1": '"e"'}

    with patch("custom_components.ha_caldav.todo.update_todo") as update:
        await entity.async_update_todo_item(
            TodoItem(uid="uid-1", summary="Buy milk", status=TodoItemStatus.COMPLETED)
        )

    assert update.call_args.args[1] == "uid-1"
    assert update.call_args.args[2]["status"] == "COMPLETED"
    assert update.call_args.args[3] == '"e"'
    assert entity.coordinator.todo_etags == {}


async def test_deleting_an_item_forwards_its_etag(hass: HomeAssistant) -> None:
    await _setup(hass)
    entity = _entity(hass)
    entity.coordinator.todo_etags = {"uid-1": '"e"'}

    with patch("custom_components.ha_caldav.todo.delete_todos") as delete:
        await entity.async_delete_todo_items(["uid-1"])

    assert delete.call_args.args[2] == {"uid-1": '"e"'}


async def test_the_poll_caches_an_etag_for_every_item(hass: HomeAssistant) -> None:
    calendar = _calendar("Personal")
    import vobject

    resource = Mock()
    resource.vobject_instance = vobject.readOne(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        "BEGIN:VTODO\r\nUID:uid-1\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Buy milk\r\n"
        "END:VTODO\r\nEND:VCALENDAR\r\n"
    )
    resource.props = {dav.GetEtag.tag: '"etag-1"'}
    calendar.search.side_effect = lambda **kwargs: (
        [resource] if kwargs.get("todo") else []
    )

    await _setup_with(hass, calendar)

    assert _entity(hass).coordinator.todo_etags == {"uid-1": '"etag-1"'}


async def _setup_with(hass: HomeAssistant, calendar: Mock):
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [calendar]
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_completing_a_recurring_task_keeps_a_rename_from_the_same_call(
    hass: HomeAssistant,
) -> None:
    from custom_components.ha_caldav.api import update_todo

    todo = _vtodo_resource(
        "UID:uid-1\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Water plants\r\n"
        "DUE;VALUE=DATE:20260710\r\nRRULE:FREQ=WEEKLY\r\n"
    )
    calendar = Mock()
    calendar.search.return_value = []
    calendar.todo_by_uid.return_value = todo

    update_todo(
        calendar,
        "uid-1",
        {"summary": "Water the plants", "status": "COMPLETED", "due": None},
    )

    assert str(todo.icalendar_component["SUMMARY"]) == "Water the plants"
    assert todo.icalendar_component["DUE"].dt.isoformat() == "2026-07-17"


def test_ticking_off_an_untitled_item_writes_no_summary() -> None:
    from custom_components.ha_caldav.api import update_todo
    from custom_components.ha_caldav.todo import _item_data

    todo = _vtodo_resource("UID:u1\r\nDTSTAMP:20260101T000000Z\r\n")
    calendar = Mock()
    calendar.search.return_value = []
    calendar.todo_by_uid.return_value = todo

    update_todo(
        calendar,
        "u1",
        _item_data(TodoItem(uid="u1", summary="", status=TodoItemStatus.COMPLETED)),
    )

    assert "SUMMARY" not in todo.icalendar_component
    assert str(todo.icalendar_component["STATUS"]) == "COMPLETED"


def _vtodo_resource(body: str) -> Mock:
    """Return a caldav-like resource carrying both shapes, as a real one does."""
    from icalendar import Calendar as ICalCalendar

    document = ICalCalendar.from_ical(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
        f"BEGIN:VTODO\r\n{body}END:VTODO\r\nEND:VCALENDAR\r\n"
    )
    todo = Mock()
    todo.icalendar_instance = document
    todo.icalendar_component = next(iter(document.walk("VTODO")))
    return written_through(todo)


async def test_a_new_item_carries_its_due_date_and_description(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)

    with patch("custom_components.ha_caldav.todo.create_todo") as create:
        await hass.services.async_call(
            "todo",
            "add_item",
            {
                "entity_id": "todo.personal",
                "item": "Buy milk",
                "due_date": "2026-07-10",
                "description": "Two liters",
            },
            blocking=True,
        )

    data = create.call_args.args[1]
    assert data["summary"] == "Buy milk"
    assert data["due"] == date(2026, 7, 10)
    assert data["description"] == "Two liters"


async def test_deleting_an_item_clears_its_etag_after_the_write(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)
    entity = _entity(hass)
    entity.coordinator.todo_etags = {"uid-1": '"e"'}

    with patch("custom_components.ha_caldav.todo.delete_todos"):
        await entity.async_delete_todo_items(["uid-1"])

    assert "uid-1" not in entity.coordinator.todo_etags


async def test_renaming_an_item_does_not_reopen_it(hass: HomeAssistant) -> None:
    await _setup(hass)
    entity = _entity(hass)

    with patch("custom_components.ha_caldav.todo.update_todo") as update:
        await entity.async_update_todo_item(TodoItem(uid="uid-1", summary="Renamed"))

    assert "status" not in update.call_args.args[2]


async def test_a_reorder_clears_the_etags_of_everything_it_writes(
    hass: HomeAssistant,
) -> None:
    """The refresh behind a write is debounced by ten seconds."""
    await _setup(hass)
    entity = _entity(hass)
    entity.coordinator.data.todos = [
        TodoItem(uid="a", summary="A"),
        TodoItem(uid="b", summary="B"),
        TodoItem(uid="c", summary="C"),
    ]
    entity.coordinator.todo_etags = {"a": '"e1"', "b": '"e2"', "c": '"e3"'}

    with patch("custom_components.ha_caldav.todo.reorder_todos"):
        await entity.async_move_todo_item("c", previous_uid=None)

    assert entity.coordinator.todo_etags == {}


async def test_the_etag_a_write_invalidates_is_dropped_under_the_lock(
    hass: HomeAssistant,
) -> None:
    import threading

    await _setup(hass)
    entity = _entity(hass)
    entity.coordinator.todo_etags = {"uid-1": '"e"'}
    held: list[bool] = []

    class Recording:
        def __init__(self) -> None:
            self._lock = threading.Lock()

        def __enter__(self):
            held.append(True)
            return self._lock.__enter__()

        def __exit__(self, *args):
            return self._lock.__exit__(*args)

    entity.coordinator.etag_lock = Recording()

    with patch("custom_components.ha_caldav.todo.update_todo"):
        await entity.async_update_todo_item(
            TodoItem(uid="uid-1", summary="Buy milk", status=TodoItemStatus.COMPLETED)
        )

    assert held, "the cache was edited without holding the lock a poll merges under"
    assert "uid-1" not in entity.coordinator.todo_etags


async def test_an_update_right_after_another_merges_into_what_that_one_wrote(
    hass: HomeAssistant,
) -> None:
    server = {"summary": "Milk", "due": None, "version": 0}

    def search(**kwargs):
        if not kwargs.get("todo"):
            return []
        due = f"DUE;VALUE=DATE:{server['due']:%Y%m%d}\n" if server["due"] else ""
        item = Mock()
        item.props = {}
        item.vobject_instance = vobject.readOne(
            "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//t//EN\nBEGIN:VTODO\n"
            f"UID:uid-1\nDTSTAMP:20260101T000000Z\nSUMMARY:{server['summary']}\n"
            f"{due}STATUS:NEEDS-ACTION\nEND:VTODO\nEND:VCALENDAR\n"
        )
        return [item]

    def update(calendar, uid, data, expected_etag=None, as_shown=True, **_):
        if not as_shown:
            data = {"summary": server["summary"], "due": server["due"], **data}
        server.update(
            summary=data["summary"], due=data.get("due"), version=server["version"] + 1
        )
        time.sleep(0.01)

    await _setup(hass)
    calendar = _entity(hass).calendar
    calendar.search.side_effect = search
    calendar.objects_by_sync_token.side_effect = lambda token: Mock(
        sync_token=str(server["version"])
    )
    await _entity(hass).coordinator.async_refresh()

    with patch("custom_components.ha_caldav.todo.update_todo", update):
        for change in (
            {"description": "Two litres"},
            {"due_date": "2026-10-01"},
            {"rename": "Oat milk"},
        ):
            await hass.services.async_call(
                "todo",
                "update_item",
                {"entity_id": "todo.personal", "item": "uid-1", **change},
                blocking=True,
            )

    assert server["summary"] == "Oat milk"
    assert server["due"] == date(2026, 10, 1)


async def test_two_quick_edits_of_one_item_do_not_conflict_with_each_other(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)
    entity = _entity(hass)
    entity.coordinator.todo_etags = {"uid-1": '"e1"'}
    expected: list = []

    def update(calendar, uid, data, expected_etag=None, as_shown=True, **_):
        expected.append(expected_etag)
        time.sleep(0.05)

    with patch("custom_components.ha_caldav.todo.update_todo", update):
        await asyncio.gather(
            entity.async_update_todo_item(TodoItem(uid="uid-1", summary="Milk")),
            entity.async_update_todo_item(TodoItem(uid="uid-1", summary="Oat milk")),
        )

    assert expected == ['"e1"', None]


@pytest.mark.parametrize(
    "failure", [Refused("etag_conflict"), NotFoundError("gone on the server")]
)
async def test_an_edit_the_server_has_moved_past_reads_the_list_again(
    hass: HomeAssistant, failure: Exception
) -> None:
    """The list would otherwise keep offering the item as it was, and every retry
    fail the same way until the next poll."""
    await _setup(hass)
    entity = _entity(hass)
    refreshes = []

    async def refresh() -> None:
        refreshes.append(True)

    with (
        patch("custom_components.ha_caldav.todo.update_todo", side_effect=failure),
        patch.object(entity.coordinator, "async_refresh", refresh),
        pytest.raises(HomeAssistantError),
    ):
        await entity.async_update_todo_item(TodoItem(uid="uid-1", summary="Milk"))

    assert refreshes


async def test_a_failed_write_reads_the_list_again(
    hass: HomeAssistant,
) -> None:
    await _setup(hass)
    entity = _entity(hass)
    refreshes = []

    async def refresh() -> None:
        refreshes.append(True)

    with (
        patch(
            "custom_components.ha_caldav.todo.update_todo", side_effect=DAVError("500")
        ),
        patch.object(entity.coordinator, "async_refresh", refresh),
        pytest.raises(HomeAssistantError),
    ):
        await entity.async_update_todo_item(TodoItem(uid="uid-1", summary="Milk"))

    assert refreshes


async def _setup_list(hass: HomeAssistant, todos: TodoList) -> None:
    calendar = _calendar("Personal")
    calendar.search.side_effect = todos.search
    calendar.objects_by_sync_token.side_effect = Exception("no sync")
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [calendar]
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


def _created(second: int) -> str:
    return f"CREATED:20260101T1000{second:02}Z"


async def test_a_subtask_without_a_position_is_listed_right_under_its_parent(
    hass: HomeAssistant,
) -> None:
    await _setup_list(
        hass,
        TodoList(
            _task("pinned", "RELATED-TO:shop", "X-APPLE-SORT-ORDER:0"),
            _task("errands", _created(0)),
            _task("shop", _created(1)),
            _task("milk", "RELATED-TO:shop", _created(1)),
            _task("orphan", "RELATED-TO:elsewhere", _created(2)),
            _task("bread", "RELATED-TO:shop", _created(3)),
            _task("oat", "RELATED-TO:milk", _created(5)),
            _task("loop-a", "RELATED-TO:loop-b", _created(6)),
            _task("loop-b", "RELATED-TO:loop-a", _created(7)),
        ),
    )

    found = await hass.services.async_call(
        DOMAIN,
        "search_todos",
        {"entity_id": "todo.personal"},
        blocking=True,
        return_response=True,
    )

    order = [
        "pinned",
        "errands",
        "shop",
        "milk",
        "oat",
        "bread",
        "orphan",
        "loop-a",
        "loop-b",
    ]
    assert [item.uid for item in _entity(hass).todo_items] == order
    assert [todo["uid"] for todo in found["todo.personal"]["todos"]] == order


async def test_a_drag_lands_where_dropped_in_the_list_with_subtasks_under_parents(
    hass: HomeAssistant,
) -> None:
    await _setup_list(
        hass,
        TodoList(
            _task("shop", _created(0)),
            _task("laundry", _created(1)),
            _task("milk", "RELATED-TO:shop", _created(2)),
            _task("dishes", _created(3)),
        ),
    )
    entity = _entity(hass)

    await entity.async_move_todo_item("dishes", previous_uid="milk")
    await entity.coordinator.async_refresh()

    assert [item.uid for item in entity.todo_items] == [
        "shop",
        "milk",
        "dishes",
        "laundry",
    ]


async def _setup_slow_list(hass: HomeAssistant, todos: TodoList) -> None:
    calendar = _calendar("Personal")
    calendar.search.side_effect = todos.search
    calendar.todo_by_uid.side_effect = todos.todo_by_uid
    calendar.objects_by_sync_token.side_effect = Exception("no sync")
    entry = MockConfigEntry(domain=DOMAIN, title="iven", data=ENTRY_DATA, unique_id="x")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_caldav.caldav.DAVClient") as client:
        client.return_value.principal.return_value.calendars.return_value = [calendar]
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    put = todos.client.put

    def slow_put(*args, **kwargs):
        time.sleep(0.1)
        return put(*args, **kwargs)

    todos.client.put = slow_put


async def _update_at_once(hass: HomeAssistant, *changes: dict) -> None:
    await asyncio.gather(
        *(
            hass.services.async_call(
                "todo",
                "update_item",
                {"entity_id": "todo.personal", **change},
                blocking=True,
            )
            for change in changes
        )
    )


def _slow_lookups(todos: TodoList) -> None:
    search = todos.search

    def slow_search(**kwargs):
        time.sleep(0.05)
        return search(**kwargs)

    todos.search = slow_search


async def _tick_at_once(hass: HomeAssistant, *calls: tuple[str, str]) -> None:
    await asyncio.gather(
        *(
            hass.services.async_call(
                *service.split("."),
                {"entity_id": "todo.personal", "item": item, "status": "completed"},
                blocking=True,
            )
            for service, item in calls
        ),
        return_exceptions=True,
    )


async def test_an_item_not_listed_yet_clears_what_the_call_left_out(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("shop"))
    await _setup_slow_list(hass, todos)
    todos.client.stored[f"{todos.url}milk.ics"] = (
        _task("milk", "DESCRIPTION:2 l"),
        '"milk-1"',
    )

    await _entity(hass).async_update_todo_item(
        TodoItem(uid="milk", summary="Oat milk", status=TodoItemStatus.NEEDS_ACTION)
    )

    assert "DESCRIPTION" not in todos.held()["milk"]


async def test_a_rename_queued_behind_a_tick_off_keeps_what_the_tick_off_closed(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("shop"), _task("milk", "RELATED-TO:shop"))
    await _setup_slow_list(hass, todos)

    await _update_at_once(
        hass,
        {"item": "shop", "status": "completed"},
        {"item": "milk", "rename": "Oat milk"},
    )

    assert str(todos.held()["milk"]["SUMMARY"]) == "Oat milk"
    assert todos.statuses() == {"shop": "COMPLETED", "milk": "COMPLETED"}


async def test_a_due_date_queued_behind_a_rename_keeps_the_new_name(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("milk"))
    await _setup_slow_list(hass, todos)

    await _update_at_once(
        hass,
        {"item": "milk", "rename": "Oat milk"},
        {"item": "milk", "due_date": "2026-12-24"},
    )

    held = todos.held()["milk"]
    assert str(held["SUMMARY"]) == "Oat milk"
    assert held["DUE"].dt == date(2026, 12, 24)


async def test_an_update_that_changes_nothing_writes_nothing(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("milk", "SEQUENCE:4"))
    await _setup_slow_list(hass, todos)

    await hass.services.async_call(
        "todo",
        "update_item",
        {"entity_id": "todo.personal", "item": "milk", "status": "needs_action"},
        blocking=True,
    )

    assert todos.client.puts == []


async def test_clearing_the_description_and_due_of_a_listed_item_clears_them(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("milk", "DESCRIPTION:2 l", "DUE;VALUE=DATE:20261224"))
    await _setup_slow_list(hass, todos)

    await hass.services.async_call(
        "todo",
        "update_item",
        {
            "entity_id": "todo.personal",
            "item": "milk",
            "description": None,
            "due_date": None,
        },
        blocking=True,
    )

    held = todos.held()["milk"]
    assert "DESCRIPTION" not in held
    assert "DUE" not in held


_WEEKLY = ("DUE;VALUE=DATE:20261110", "RRULE:FREQ=WEEKLY")


@pytest.mark.parametrize("order", [("shop", "milk"), ("milk", "shop")])
async def test_ticking_a_parent_and_its_repeating_subtask_at_once_ticks_once(
    hass: HomeAssistant, order: tuple[str, str]
) -> None:
    todos = TodoList(_task("shop"), _under("milk", "shop", *_WEEKLY))
    await _setup_slow_list(hass, todos)
    ticks = [{"item": uid, "status": "completed"} for uid in order]

    await _update_at_once(hass, *ticks)

    assert todos.statuses()["shop"] == "COMPLETED"
    assert todos.held()["milk"]["DUE"].dt == date(2026, 11, 17)


@pytest.mark.parametrize("anchor", ["DUE", "DTSTART"])
async def test_two_tick_offs_at_once_complete_one_occurrence_and_a_later_the_next(
    hass: HomeAssistant, anchor: str
) -> None:
    todos = TodoList(
        _task("milk", f"{anchor};VALUE=DATE:20261110", "RRULE:FREQ=WEEKLY")
    )
    await _setup_slow_list(hass, todos)
    tick = {"item": "milk", "status": "completed"}

    await _update_at_once(hass, tick, tick)
    at_once = todos.held()["milk"][anchor].dt
    await _update_at_once(hass, tick)

    assert (at_once, todos.held()["milk"][anchor].dt) == (
        date(2026, 11, 17),
        date(2026, 11, 24),
    )


@pytest.mark.parametrize("service", ["todo.update_item", "ha_caldav.update_todo"])
async def test_an_occurrence_ticked_off_on_the_phone_since_the_poll_is_ticked_once(
    hass: HomeAssistant, service: str
) -> None:
    todos = TodoList(_task("shop"), _under("milk", "shop", *_WEEKLY))
    await _setup_slow_list(hass, todos)
    update_todo(todos, "milk", {"status": "COMPLETED"}, as_shown=False)

    await hass.services.async_call(
        *service.split("."),
        {
            "entity_id": "todo.personal",
            "item": "shop" if service == "todo.update_item" else "milk",
            "status": "completed",
        },
        blocking=True,
    )

    assert todos.held()["milk"]["DUE"].dt == date(2026, 11, 17)


async def test_an_item_ticked_off_on_the_phone_can_be_ticked_off_in_the_list(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("milk", *_WEEKLY))
    await _setup_slow_list(hass, todos)
    update_todo(todos, "milk", {"status": "COMPLETED"}, as_shown=False)

    await _update_at_once(hass, {"item": "milk", "status": "completed"})

    assert todos.held()["milk"]["DUE"].dt == date(2026, 11, 17)


@pytest.mark.parametrize("item", ["shop", "milk"])
async def test_a_series_without_due_ticked_off_on_the_phone_is_ticked_once(
    hass: HomeAssistant, item: str
) -> None:
    weekly = ("DTSTART;VALUE=DATE:20261110", "RRULE:FREQ=WEEKLY")
    todos = TodoList(_task("shop"), _under("milk", "shop", *weekly))
    await _setup_slow_list(hass, todos)
    update_todo(todos, "milk", {"status": "COMPLETED"}, as_shown=False)

    await _tick_at_once(hass, ("ha_caldav.update_todo", item))

    assert todos.held()["milk"]["DTSTART"].dt == date(2026, 11, 17)


@pytest.mark.parametrize("second", ["todo.update_item", "ha_caldav.update_todo"])
async def test_two_quick_ticks_after_one_on_the_phone_tick_nothing_more(
    hass: HomeAssistant, second: str
) -> None:
    todos = TodoList(_task("milk", *_WEEKLY))
    _slow_lookups(todos)
    await _setup_slow_list(hass, todos)
    update_todo(todos, "milk", {"status": "COMPLETED"}, as_shown=False)

    await _tick_at_once(hass, ("todo.update_item", "milk"), (second, "milk"))

    assert todos.held()["milk"]["DUE"].dt == date(2026, 11, 17)


async def test_two_quick_ticks_of_a_parent_changed_on_the_phone_spare_its_subtask(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("shop"), _under("milk", "shop", *_WEEKLY))
    _slow_lookups(todos)
    await _setup_slow_list(hass, todos)
    update_todo(todos, "milk", {"status": "COMPLETED"}, as_shown=False)
    update_todo(todos, "shop", {"summary": "Groceries"}, as_shown=False)

    await _tick_at_once(
        hass, ("todo.update_item", "shop"), ("todo.update_item", "shop")
    )

    assert todos.held()["milk"]["DUE"].dt == date(2026, 11, 17)


@pytest.mark.parametrize("second", ["todo.update_item", "ha_caldav.update_todo"])
async def test_a_tick_queued_behind_another_item_spares_one_ticked_on_the_phone(
    hass: HomeAssistant, second: str
) -> None:
    todos = TodoList(_task("bread"), _task("eggs", *_WEEKLY))
    await _setup_slow_list(hass, todos)
    update_todo(todos, "eggs", {"status": "COMPLETED"}, as_shown=False)

    await _tick_at_once(hass, ("todo.update_item", "bread"), (second, "eggs"))

    assert todos.statuses()["bread"] == "COMPLETED"
    assert todos.held()["eggs"]["DUE"].dt == date(2026, 11, 17)


@pytest.mark.parametrize("first", ["due change", "rename"])
async def test_an_earlier_edit_of_an_item_spares_one_ticked_on_the_phone(
    hass: HomeAssistant, first: str
) -> None:
    todos = TodoList(_task("bread"), _task("eggs", *_WEEKLY))
    await _setup_slow_list(hass, todos)
    entity = _entity(hass)
    phone = {"status": "COMPLETED"}
    if first == "due change":
        await _update_at_once(hass, {"item": "eggs", "due_date": "2026-11-12"})
        update_todo(todos, "eggs", phone, as_shown=False)
        await _tick_at_once(
            hass, ("todo.update_item", "bread"), ("todo.update_item", "eggs")
        )
    else:
        update_todo(todos, "eggs", phone, as_shown=False)
        await asyncio.gather(
            entity.async_update_full_item("eggs", {"summary": "Free-range eggs"}),
            entity.async_update_full_item("eggs", phone),
        )

    due = date(2026, 11, 19 if first == "due change" else 17)
    assert todos.held()["eggs"]["DUE"].dt == due


@pytest.mark.parametrize(
    ("change", "after"),
    [
        ({"start": date(2026, 11, 12)}, date(2026, 11, 19)),
        ({"rrule": "FREQ=WEEKLY;BYDAY=WE"}, date(2026, 11, 18)),
    ],
    ids=["start", "rule"],
)
async def test_a_tick_queued_behind_a_change_of_the_dates_completes_the_new_one(
    hass: HomeAssistant, change: dict, after: date
) -> None:
    todos = TodoList(_task("milk", "DTSTART;VALUE=DATE:20261110", "RRULE:FREQ=WEEKLY"))
    await _setup_slow_list(hass, todos)
    entity = _entity(hass)

    await asyncio.gather(
        entity.async_update_full_item("milk", change),
        entity.async_update_full_item("milk", {"status": "COMPLETED"}),
    )

    assert todos.held()["milk"]["DTSTART"].dt == after


async def test_a_parent_ticked_behind_another_item_spares_its_repeating_subtask(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("bread"), _task("shop"), _under("eggs", "shop", *_WEEKLY))
    await _setup_slow_list(hass, todos)
    update_todo(todos, "eggs", {"status": "COMPLETED"}, as_shown=False)

    await _tick_at_once(
        hass, ("todo.update_item", "bread"), ("todo.update_item", "shop")
    )

    assert todos.held()["eggs"]["DUE"].dt == date(2026, 11, 17)


@pytest.mark.parametrize("service", ["todo.update_item", "ha_caldav.update_todo"])
async def test_a_tick_while_the_list_is_read_again_spares_one_ticked_on_the_phone(
    hass: HomeAssistant, service: str
) -> None:
    todos = TodoList(_task("bread"), _task("eggs", *_WEEKLY))
    await _setup_slow_list(hass, todos)
    entity = _entity(hass)
    state, read, release = _gate_polls(entity, todos)
    update_todo(todos, "eggs", {"status": "COMPLETED"}, as_shown=False)
    refresh = entity.coordinator.async_refresh

    async def gated_refresh() -> None:
        state["armed"] = True
        await refresh()

    entity.coordinator.async_refresh = gated_refresh
    rename = hass.async_create_task(
        _update_at_once(hass, {"item": "bread", "rename": "Rye"})
    )
    await hass.async_add_executor_job(read.wait, 5)
    entity.coordinator.async_refresh = refresh
    shown = {item.uid: item.due for item in entity.todo_items}["eggs"]
    tick = hass.async_create_task(_tick_at_once(hass, (service, "eggs")))
    await asyncio.sleep(0.05)
    release.set()
    await asyncio.gather(rename, tick)

    assert shown == date(2026, 11, 10)
    assert todos.held()["eggs"]["DUE"].dt == date(2026, 11, 17)


def _lose_first_answer(todos: TodoList) -> None:
    put = todos.client.put

    def lossy_put(*args, **kwargs):
        todos.client.put = put
        put(*args, **kwargs)
        raise requests.exceptions.ReadTimeout("no answer")

    todos.client.put = lossy_put


@pytest.mark.parametrize("item", ["shop", "milk"])
@pytest.mark.parametrize("service", ["todo.update_item", "ha_caldav.update_todo"])
async def test_a_second_tick_behind_one_whose_answer_got_lost_ticks_nothing_more(
    hass: HomeAssistant, service: str, item: str
) -> None:
    todos = TodoList(_task("shop"), _under("milk", "shop", *_WEEKLY))
    await _setup_slow_list(hass, todos)
    _lose_first_answer(todos)

    await _tick_at_once(hass, (service, item), (service, item))

    assert todos.held()["milk"]["DUE"].dt == date(2026, 11, 17)


async def test_a_series_without_due_ticked_once_then_again_moves_on_twice(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("milk", "DTSTART;VALUE=DATE:20261110", "RRULE:FREQ=WEEKLY"))
    await _setup_slow_list(hass, todos)
    tick = {"item": "milk", "status": "completed"}

    await _update_at_once(hass, tick)
    await _update_at_once(hass, tick)

    assert todos.held()["milk"]["DTSTART"].dt == date(2026, 11, 24)


async def test_tick_offs_queued_behind_a_due_change_complete_the_moved_occurrence(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("milk", *_WEEKLY))
    await _setup_slow_list(hass, todos)
    tick = {"item": "milk", "status": "completed"}

    await _update_at_once(hass, {"item": "milk", "due_date": "2026-11-12"}, tick, tick)

    assert todos.held()["milk"]["DUE"].dt == date(2026, 11, 19)


async def test_a_tick_off_by_action_and_one_in_the_list_at_once_tick_once(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("milk", *_WEEKLY))
    await _setup_slow_list(hass, todos)

    await asyncio.gather(
        _entity(hass).async_update_full_item("milk", {"status": "COMPLETED"}),
        _update_at_once(hass, {"item": "milk", "status": "completed"}),
    )

    assert todos.held()["milk"]["DUE"].dt == date(2026, 11, 17)


def _hold_first_put(
    todos: TodoList, landed: bool = False
) -> tuple[threading.Event, threading.Event]:
    put = todos.client.put
    held = threading.Event()
    release = threading.Event()
    calls = []

    def holding_put(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1 and not landed:
            held.set()
            release.wait(5)
        result = put(*args, **kwargs)
        if len(calls) == 1 and landed:
            held.set()
            release.wait(5)
        return result

    todos.client.put = holding_put
    return held, release


def _tick_in_list(hass: HomeAssistant) -> asyncio.Task:
    return hass.async_create_task(
        _update_at_once(hass, {"item": "milk", "status": "completed"})
    )


async def test_a_tick_off_by_action_queued_behind_one_in_the_list_ticks_once(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("milk", *_WEEKLY))
    await _setup_slow_list(hass, todos)
    held, release = _hold_first_put(todos)

    in_list = _tick_in_list(hass)
    await hass.async_add_executor_job(held.wait, 5)
    by_action = hass.async_create_task(
        hass.services.async_call(
            DOMAIN,
            "update_todo",
            {"entity_id": "todo.personal", "item": "milk", "status": "completed"},
            blocking=True,
        )
    )
    await asyncio.sleep(0.05)
    release.set()
    await asyncio.gather(in_list, by_action)

    assert todos.held()["milk"]["DUE"].dt == date(2026, 11, 17)


@pytest.mark.parametrize(
    ("landed", "due"),
    [(False, date(2026, 11, 17)), (True, date(2026, 11, 24))],
    ids=["before_the_first_landed", "after_the_first_landed"],
)
async def test_a_tick_off_from_a_poll_during_another_completes_what_the_poll_read(
    hass: HomeAssistant, landed: bool, due: date
) -> None:
    todos = TodoList(_task("milk", *_WEEKLY))
    await _setup_slow_list(hass, todos)
    held, release = _hold_first_put(todos, landed)

    first = _tick_in_list(hass)
    await hass.async_add_executor_job(held.wait, 5)
    await _entity(hass).coordinator.async_refresh()
    second = _tick_in_list(hass)
    await asyncio.sleep(0.05)
    release.set()
    await asyncio.gather(first, second)

    assert todos.held()["milk"]["DUE"].dt == due


def _gate_polls(
    entity, todos: TodoList
) -> tuple[dict[str, bool], threading.Event, threading.Event]:
    search = entity.coordinator.calendar.search
    state = {"armed": False, "failing": False}
    read = threading.Event()
    release = threading.Event()

    def gated(**kwargs):
        if kwargs.get("todo") and "props" in kwargs:
            if state["failing"]:
                raise OSError("poll failed")
            if state["armed"]:
                state["armed"] = False
                found = todos.search(**kwargs)
                read.set()
                release.wait(5)
                return found
        return todos.search(**kwargs)

    search.side_effect = gated
    return state, read, release


async def test_a_poll_read_before_the_write_landed_and_kept_after_it_spares_a_tick(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("milk", *_WEEKLY))
    await _setup_slow_list(hass, todos)
    entity = _entity(hass)
    coordinator = entity.coordinator
    state, read, release_poll = _gate_polls(entity, todos)
    held, release_put = _hold_first_put(todos)

    first = _tick_in_list(hass)
    await hass.async_add_executor_job(held.wait, 5)
    state["armed"] = True
    poll = hass.async_create_task(coordinator.async_refresh())
    await hass.async_add_executor_job(read.wait, 5)
    notify = coordinator.async_update_listeners
    shown, second = [], []

    def tick_on_the_poll_result():
        notify()
        if state.pop("fire", False):
            shown.append(entity.todo_items[0])
            second.append(
                hass.async_create_task(
                    entity.async_update_todo_item(
                        dataclasses.replace(shown[0], status=TodoItemStatus.COMPLETED)
                    )
                )
            )

    coordinator.async_update_listeners = tick_on_the_poll_result
    release_put.set()
    while coordinator.epoch == 0:
        await asyncio.sleep(0.01)
    state["fire"] = True
    release_poll.set()
    await poll
    await asyncio.gather(first, *second)

    assert shown[0].due == date(2026, 11, 10)
    assert todos.held()["milk"]["DUE"].dt == date(2026, 11, 17)


async def test_a_tick_from_a_list_a_failed_refresh_left_stale_ticks_once(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("milk", *_WEEKLY))
    await _setup_slow_list(hass, todos)
    entity = _entity(hass)
    state, _, _ = _gate_polls(entity, todos)
    put = todos.client.put

    def failing_after(*args, **kwargs):
        result = put(*args, **kwargs)
        state["failing"] = True
        return result

    todos.client.put = failing_after
    await _update_at_once(hass, {"item": "milk", "status": "completed"})
    assert entity.todo_items[0].due == date(2026, 11, 10)

    await _update_at_once(hass, {"item": "milk", "status": "completed"})

    assert todos.held()["milk"]["DUE"].dt == date(2026, 11, 17)


async def test_a_series_without_due_moves_on_from_a_list_showing_its_next_start(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("milk", "DTSTART;VALUE=DATE:20261110", "RRULE:FREQ=WEEKLY"))
    await _setup_slow_list(hass, todos)
    held, release = _hold_first_put(todos, landed=True)

    first = _tick_in_list(hass)
    await hass.async_add_executor_job(held.wait, 5)
    await _entity(hass).coordinator.async_refresh()
    second = _tick_in_list(hass)
    await asyncio.sleep(0.05)
    release.set()
    await asyncio.gather(first, second)

    assert todos.held()["milk"]["DTSTART"].dt == date(2026, 11, 24)


async def test_a_tick_from_the_list_refreshed_after_a_due_change_ticks_once(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("milk", "DUE;VALUE=DATE:20261110", "RRULE:FREQ=WEEKLY"))
    await _setup_slow_list(hass, todos)
    put = todos.client.put
    calls = []
    held, release = threading.Event(), threading.Event()

    def holding_put(*args, **kwargs):
        calls.append(args)
        if len(calls) == 2:
            held.set()
            release.wait(5)
        return put(*args, **kwargs)

    todos.client.put = holding_put
    first = hass.async_create_task(
        _update_at_once(
            hass,
            {"item": "milk", "due_date": "2026-11-12"},
            {"item": "milk", "status": "completed"},
        )
    )
    await hass.async_add_executor_job(held.wait, 5)
    shown = _entity(hass).todo_items[0].due
    third = hass.async_create_task(
        _update_at_once(hass, {"item": "milk", "status": "completed"})
    )
    await asyncio.sleep(0.05)
    release.set()
    await asyncio.gather(first, third)

    assert shown == date(2026, 11, 12)
    assert todos.held()["milk"]["DUE"].dt == date(2026, 11, 19)


async def test_a_series_moved_back_to_a_date_ticked_before_ticks_off_again(
    hass: HomeAssistant,
) -> None:
    todos = TodoList(_task("milk", "DUE;VALUE=DATE:20261110", "RRULE:FREQ=WEEKLY"))
    await _setup_slow_list(hass, todos)

    await _update_at_once(hass, {"item": "milk", "status": "completed"})
    await _update_at_once(hass, {"item": "milk", "due_date": "2026-11-10"})
    await _update_at_once(hass, {"item": "milk", "status": "completed"})

    assert str(todos.held()["milk"]["DUE"].dt) == "2026-11-17"


@pytest.mark.parametrize("service", ["todo.update_item", "ha_caldav.update_todo"])
async def test_a_tick_shows_repeating_items_completed_before_their_next_dates(
    hass: HomeAssistant, service: str
) -> None:
    todos = TodoList(
        _task("shop", *_WEEKLY),
        _under("milk", "shop", *_WEEKLY),
        _under("eggs", "shop", *_WEEKLY),
        _task("call", *_WEEKLY),
    )
    await _setup_slow_list(hass, todos)
    shown: list[dict[str, str]] = []
    counts: list[str] = []

    @callback
    def listen(items) -> None:
        items = [each if isinstance(each, dict) else vars(each) for each in items]
        shown.append({each["uid"]: str(each["status"]) for each in items})

    @callback
    def count(event) -> None:
        counts.append(event.data["new_state"].state)

    _entity(hass).async_subscribe_updates(listen)
    async_track_state_change_event(hass, "todo.personal", count)

    await _tick_at_once(hass, (service, "shop"))

    open_, done = "needs_action", "completed"
    assert shown[0] == {"shop": done, "milk": done, "eggs": done, "call": open_}
    assert set(shown[-1].values()) == {open_}
    assert not set(counts) & {"0", "1"}
