"""To-do items with subtasks, repeats and moves, used through a real Home Assistant."""

from caldav.collection import Calendar
from caldav.elements.ical import CalendarColor
import pytest

from tests.e2e.harness import HomeAssistant, Radicale, ServiceError, wait_for

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(900)]

IMPORTED = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//e2e//EN\r\n"
    "BEGIN:VTODO\r\nUID:imported-1\r\nDTSTAMP:20270101T000000Z\r\n"
    "SUMMARY:Imported\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
)


def _todos(hass: HomeAssistant, entity_id: str) -> dict[str, dict]:
    response = hass.call("ha_caldav.search_todos", {"entity_id": entity_id}, True)
    return {todo["summary"]: todo for todo in response[entity_id]["todos"]}


def _parents(hass: HomeAssistant, entity_id: str) -> dict[str, str | None]:
    """Each item's summary with the summary of the item it is a subtask of."""
    todos = _todos(hass, entity_id)
    names = {todo["uid"]: summary for summary, todo in todos.items()}
    return {
        summary: names.get(todo.get("parent_uid")) for summary, todo in todos.items()
    }


def _statuses(hass: HomeAssistant, entity_id: str) -> dict[str, str]:
    return {
        summary: todo["status"] for summary, todo in _todos(hass, entity_id).items()
    }


def _create(hass: HomeAssistant, item: str, **fields) -> None:
    hass.call(
        "ha_caldav.create_todo", {"entity_id": "todo.iven", "item": item, **fields}
    )


def _groceries(hass: HomeAssistant) -> None:
    """Groceries with Milk under it and Oat milk under Milk."""
    _create(hass, "Groceries")
    _create(
        hass,
        "Milk",
        parent="Groceries",
        due_date="2027-03-10",
        priority=1,
        categories=["dairy"],
    )
    _create(
        hass,
        "Oat milk",
        parent="Milk",
        due_datetime="2027-03-10 18:00:00",
        alarms=[15],
        location="Corner shop",
    )


def _on_server(radicale: Radicale, name: str) -> Calendar:
    """The calendar of the account with this display name."""
    return next(
        calendar
        for calendar in radicale.client().principal().calendars()
        if calendar.get_display_name() == name
    )


def _summaries(calendar: Calendar) -> set[str]:
    """The summaries of the to-do items stored on the server."""
    return {str(todo.icalendar_component["SUMMARY"]) for todo in calendar.todos()}


def test_subtasks_named_by_their_parent_complete_and_reopen_together(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("iven", "Iven")
    hass.add_entry()
    _groceries(hass)

    assert _parents(hass, "todo.iven") == {
        "Groceries": None,
        "Milk": "Groceries",
        "Oat milk": "Milk",
    }
    oat_milk = _todos(hass, "todo.iven")["Oat milk"]
    assert oat_milk["due"].startswith("2027-03-10T18:00:00")
    assert oat_milk["location"] == "Corner shop"
    assert oat_milk["alarms"][0]["minutes_before"] == 15
    items = hass.call(
        "todo.get_items",
        {"entity_id": "todo.iven", "status": ["needs_action", "completed"]},
        True,
    )["todo.iven"]["items"]
    assert {item["summary"] for item in items} == {"Groceries", "Milk", "Oat milk"}

    hass.call(
        "todo.update_item",
        {"entity_id": "todo.iven", "item": "Groceries", "status": "completed"},
    )
    assert _statuses(hass, "todo.iven") == dict.fromkeys(
        ("Groceries", "Milk", "Oat milk"), "completed"
    )

    hass.call(
        "todo.update_item",
        {"entity_id": "todo.iven", "item": "Oat milk", "status": "needs_action"},
    )
    assert _statuses(hass, "todo.iven") == dict.fromkeys(
        ("Groceries", "Milk", "Oat milk"), "needs_action"
    )

    with pytest.raises(ServiceError, match="no to-do item Nowhere on this list"):
        _create(hass, "Eggs", parent="Nowhere")
    with pytest.raises(ServiceError, match="cannot be a subtask of itself"):
        hass.call(
            "ha_caldav.update_todo",
            {"entity_id": "todo.iven", "item": "Groceries", "parent": "Oat milk"},
        )
    with pytest.raises(ServiceError, match=r"at least one of \W*rename"):
        hass.call("ha_caldav.update_todo", {"entity_id": "todo.iven", "item": "Milk"})
    assert "Eggs" not in _todos(hass, "todo.iven")
    assert _parents(hass, "todo.iven")["Groceries"] is None

    hass.call(
        "ha_caldav.update_todo",
        {
            "entity_id": "todo.iven",
            "item": "Milk",
            "parent": "",
            "status": "cancelled",
            "rename": "Cow milk",
            "due_date": None,
        },
    )
    todos = _todos(hass, "todo.iven")
    assert "Milk" not in todos
    assert todos["Cow milk"]["status"] == "cancelled"
    assert todos["Cow milk"].get("parent_uid") is None
    assert todos["Cow milk"].get("due") is None
    assert todos["Cow milk"]["categories"] == ["dairy"]
    assert _parents(hass, "todo.iven")["Oat milk"] == "Cow milk"
    assert todos["Groceries"]["status"] == "needs_action"
    assert hass.problems("Nowhere", "subtask of itself") == []


def test_a_repeating_to_do_moves_on_to_its_next_date_when_completed(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("iven", "Iven")
    hass.add_entry()
    _create(hass, "Groceries")
    with pytest.raises(ServiceError, match="repeating to-do needs a start or a due"):
        hass.call(
            "ha_caldav.update_todo",
            {"entity_id": "todo.iven", "item": "Groceries", "rrule": "FREQ=DAILY"},
        )
    assert "rrule" not in _todos(hass, "todo.iven")["Groceries"]

    _create(
        hass,
        "Laundry",
        status="in_process",
        percent_complete=40,
        start_date="2027-03-01",
        due_date="2027-03-08",
        rrule="FREQ=WEEKLY",
    )
    hass.call(
        "todo.update_item",
        {"entity_id": "todo.iven", "item": "Laundry", "status": "completed"},
    )

    laundry = _todos(hass, "todo.iven")["Laundry"]
    assert laundry["status"] == "needs_action"
    assert laundry["start"] == "2027-03-08"
    assert laundry["due"] == "2027-03-15"
    assert laundry["rrule"] == "FREQ=WEEKLY"
    assert not laundry.get("percent_complete")
    assert hass.state("todo.iven")["state"] == "2"
    assert hass.problems("repeating to-do needs") == []


SET_ELSEWHERE = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//e2e//EN\r\n"
    "BEGIN:VTODO\r\nUID:{name}\r\nDTSTAMP:20270101T000000Z\r\nSUMMARY:{name}\r\n"
    "DUE;VALUE=DATE:20270308\r\nRRULE:FREQ=DAILY\r\n{line}\r\n"
    "END:VTODO\r\nEND:VCALENDAR\r\n"
)


def test_a_repeating_to_do_whose_dates_another_app_set_is_renamed_but_not_moved(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    calendar = radicale.make_calendar("iven", "Iven")
    calendar.add_todo(
        SET_ELSEWHERE.format(name="Bins", line="RDATE;VALUE=DATE:20270310")
    )
    calendar.add_todo(
        SET_ELSEWHERE.format(
            name="Plants", line="EXRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=WE"
        )
    )
    hass.add_entry()
    names = {"Bins": "Take out bins", "Plants": "Water plants"}
    refusals = ("dates another app added", "exclusion rule from another app")

    for (item, name), refusal in zip(names.items(), refusals, strict=True):
        hass.call(
            "todo.update_item",
            {"entity_id": "todo.iven", "item": item, "rename": name},
        )
        for change in ({"status": "completed"}, {"due_date": "2027-03-15"}):
            with pytest.raises(ServiceError, match=refusal):
                hass.call(
                    "todo.update_item",
                    {"entity_id": "todo.iven", "item": name, **change},
                )

    stored = {
        str(vtodo["SUMMARY"]): (
            str(vtodo["DUE"].dt),
            "RDATE" in vtodo,
            "EXRULE" in vtodo,
        )
        for vtodo in (todo.icalendar_component for todo in calendar.todos())
    }
    assert stored == {
        "Take out bins": ("2027-03-08", True, False),
        "Water plants": ("2027-03-08", False, True),
    }
    assert hass.problems(*refusals) == []


WATERING = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//e2e//EN\r\n"
    "BEGIN:VTODO\r\nUID:watering\r\nDTSTAMP:20270101T000000Z\r\n"
    "SUMMARY:Water plants\r\nDUE;VALUE=DATE:20270308\r\nRRULE:FREQ=WEEKLY\r\n"
    "END:VTODO\r\n"
    "BEGIN:VTODO\r\nUID:watering\r\nDTSTAMP:20270101T000000Z\r\n"
    "RECURRENCE-ID;VALUE=DATE:20270315\r\nSUMMARY:Water plants and repot\r\n"
    "DUE;VALUE=DATE:20270315\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
)


def test_an_occurrence_changed_elsewhere_keeps_its_change_once_the_series_gets_a_time(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    hass.set_time_zone("Europe/Berlin")
    radicale.make_calendar("iven", "Iven").add_todo(WATERING)
    hass.add_entry()

    hass.call(
        "todo.update_item",
        {
            "entity_id": "todo.iven",
            "item": "Water plants",
            "due_datetime": "2027-03-08 10:00:00",
        },
    )
    hass.call(
        "todo.update_item",
        {"entity_id": "todo.iven", "item": "Water plants", "status": "completed"},
    )

    listed = hass.ws_result({"type": "todo/item/list", "entity_id": "todo.iven"})
    assert [(item["summary"], item["due"]) for item in listed["items"]] == [
        ("Water plants and repot", "2027-03-15T10:00:00+01:00")
    ]
    assert hass.problems() == []


PAPERS = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//e2e//EN\r\n"
    "BEGIN:VTODO\r\nUID:papers\r\nDTSTAMP:20270101T000000Z\r\nSUMMARY:Papers\r\n"
    "DTSTART;VALUE=DATE:20271213\r\nDUE;VALUE=DATE:20271214\r\n"
    "RRULE:FREQ=WEEKLY;COUNT=8\r\nEXDATE;VALUE=DATE:20271220\r\n"
    "END:VTODO\r\nEND:VCALENDAR\r\n"
)


def test_a_due_time_given_in_the_dialog_beside_a_whole_day_start_is_kept(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    hass.set_time_zone("Europe/Berlin")
    radicale.make_calendar("iven", "Iven").add_todo(PAPERS)
    hass.add_entry()

    hass.call(
        "todo.update_item",
        {
            "entity_id": "todo.iven",
            "item": "Papers",
            "due_datetime": "2027-12-14 10:00:00",
        },
    )
    hass.call(
        "todo.update_item",
        {"entity_id": "todo.iven", "item": "Papers", "status": "completed"},
    )

    listed = hass.ws_result({"type": "todo/item/list", "entity_id": "todo.iven"})
    assert [(item["summary"], item["due"]) for item in listed["items"]] == [
        ("Papers", "2027-12-28T10:00:00+01:00")
    ]
    assert hass.problems() == []


def test_a_rename_right_after_a_new_due_date_keeps_both(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("iven", "Iven")
    hass.add_entry()

    hass.call("todo.add_item", {"entity_id": "todo.iven", "item": "Milk"})
    for change in (
        {"description": "Two litres"},
        {"due_date": "2027-10-01"},
        {"rename": "Oat milk"},
    ):
        hass.call(
            "todo.update_item", {"entity_id": "todo.iven", "item": "Milk", **change}
        )

    listed = hass.call("todo.get_items", {"entity_id": "todo.iven"}, response=True)
    assert [
        (item["summary"], item.get("due"), item.get("description"))
        for item in listed["todo.iven"]["items"]
    ] == [("Oat milk", "2027-10-01", "Two litres")]
    assert hass.problems() == []


def test_a_to_do_moves_with_its_subtasks_to_a_list_without_events(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("iven", "Iven")
    entry = hass.add_entry()
    hass.call(
        "ha_caldav.create_calendar",
        {"config_entry_id": entry, "name": "Tasks", "components": ["vtodo"]},
    )
    wait_for(lambda: hass.state("todo.tasks"), 60, what="todo.tasks")
    assert "calendar.tasks" not in hass.entities()
    _groceries(hass)

    hass.call(
        "ha_caldav.move_todo",
        {"entity_id": "todo.iven", "item": "Milk", "target_entity_id": "todo.tasks"},
    )
    assert _parents(hass, "todo.iven") == {"Groceries": None}
    assert _parents(hass, "todo.tasks") == {"Milk": None, "Oat milk": "Milk"}
    tasks = _on_server(radicale, "Tasks")
    assert _summaries(tasks) == {"Milk", "Oat milk"}
    assert _summaries(radicale.calendar("iven")) == {"Groceries"}

    exported = hass.call("ha_caldav.export_ics", {"entity_id": "todo.tasks"}, True)
    assert list(exported) == ["todo.tasks"]
    ics = exported["todo.tasks"]["ics"]
    assert ics.count("BEGIN:VTODO") == 2
    assert ics.count("RELATED-TO") == 1

    hass.call(
        "ha_caldav.set_calendar_color", {"entity_id": "todo.tasks", "color": "#00679e"}
    )
    assert tasks.get_property(CalendarColor()).lower().startswith("#00679e")

    hass.call("ha_caldav.import_ics", {"entity_id": "todo.tasks", "ics": IMPORTED})
    assert _summaries(tasks) == {"Milk", "Oat milk", "Imported"}

    both = hass.call(
        "ha_caldav.export_ics", {"entity_id": ["calendar.iven", "todo.iven"]}, True
    )
    assert len(both) == 1
    (collection,) = both.values()
    assert collection["ics"].count("BEGIN:VTODO") == 1
    assert "SUMMARY:Groceries" in collection["ics"]

    hass.call("todo.remove_item", {"entity_id": "todo.tasks", "item": "Milk"})
    assert list(_todos(hass, "todo.tasks")) == ["Imported"]
    assert _summaries(tasks) == {"Imported"}
    assert hass.problems() == []
