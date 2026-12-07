import asyncio
from datetime import UTC, date, datetime
import time
from unittest.mock import Mock, patch

from caldav.lib.error import DAVError, NotFoundError
from conftest import written_through
from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntityFeature,
)
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_component import EntityComponent
import pytest
from pytest_homeassistant.common import MockConfigEntry
from test_subtasks import TodoList, _task
import vobject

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
    unparseable = sort_order(vtodo("X-APPLE-SORT-ORDER:nonsense"))

    assert ordered < unordered
    assert unparseable == unordered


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

    reorder_todos(calendar, ["a", "b"])

    todos["a"].save.assert_not_called()
    todos["b"].save.assert_not_called()


def test_an_item_written_with_two_sequences_can_still_be_dragged() -> None:
    from custom_components.ha_caldav.api import reorder_todos

    todos = TodoList(
        _task("a", "X-APPLE-SORT-ORDER:0"),
        _task("b", "X-APPLE-SORT-ORDER:1024", "SEQUENCE:1", "SEQUENCE:2"),
    )

    reorder_todos(todos, ["b", "a"])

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
    from caldav.elements import dav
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

    def update(calendar, uid, data, expected_etag=None, addresses=None, as_shown=True):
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

    def update(calendar, uid, data, expected_etag=None, addresses=None, as_shown=True):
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
