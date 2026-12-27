"""Closing, reopening, deleting and moving a to-do reaches the to-dos around it,
the way Nextcloud Tasks has it."""

from datetime import date, timedelta
from typing import Any

import caldav
from caldav.elements import dav
from caldav.lib.error import NotFoundError, PutError
from caldav.lib.url import URL
from conftest import RecordingClient
from icalendar import Calendar as ICalCalendar
import pytest
import vobject

from custom_components.ha_caldav.api import (
    create_todo,
    delete_todos,
    move_todo,
    update_todo,
)
from custom_components.ha_caldav.errors import Refused
from custom_components.ha_caldav.task import parent_uid


def _task(uid: str, *lines: str) -> str:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VTODO\r\n"
        f"UID:{uid}\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:{uid}\r\n"
        + "".join(f"{line}\r\n" for line in lines)
        + "END:VTODO\r\nEND:VCALENDAR\r\n"
    )


def _under(uid: str, parent: str, *lines: str) -> str:
    return _task(uid, f"RELATED-TO:{parent}", *lines)


def _vtodo(body: str) -> Any:
    return next(iter(ICalCalendar.from_ical(body).walk("VTODO")))


class TodoList:
    """A to-do list held by a RecordingClient, read back the way caldav reads one."""

    def __init__(
        self, *bodies: str, client: RecordingClient | None = None, name: str = "cal"
    ) -> None:
        self.client = client or RecordingClient()
        self.url = URL(f"https://dav.test/{name}/")
        self.searches = 0
        for body in bodies:
            uid = str(_vtodo(body)["UID"])
            self.client.stored[f"{self.url}{uid}.ics"] = (body, f'"{uid}-1"')

    def search(self, **kwargs) -> list[caldav.Todo]:
        self.searches += 1
        if not kwargs.get("todo"):
            return []
        found = []
        for url, (body, etag) in self.client.stored.items():
            if url.startswith(str(self.url)):
                item = caldav.Todo(client=self.client, data=body, url=url, parent=self)
                item.props[dav.GetEtag.tag] = etag
                found.append(item)
        return found

    def todo_by_uid(self, uid: str) -> caldav.Todo:
        for item in self.search(todo=True):
            if str(_vtodo(str(item.data))["UID"]) == uid:
                self.searches -= 1
                return item
        raise NotFoundError(uid)

    def event_by_uid(self, uid: str) -> caldav.Event:
        raise NotFoundError(uid)

    def held(self) -> dict[str, Any]:
        """Return the to-do stored under every uid."""
        return {
            str(vtodo["UID"]): vtodo
            for url, (body, _) in self.client.stored.items()
            if url.startswith(str(self.url))
            for vtodo in [_vtodo(body)]
        }

    def statuses(self) -> dict[str, str]:
        return {
            uid: str(vtodo.get("STATUS", "NEEDS-ACTION"))
            for uid, vtodo in self.held().items()
        }

    def written(self) -> list[str]:
        """Return the uids in the order they were written."""
        return [str(_vtodo(body)["UID"]) for _, body in self.client.puts]


def _complete(todos: TodoList, uid: str) -> None:
    update_todo(todos, uid, {"summary": uid, "status": "COMPLETED"})


def test_completing_a_parent_completes_its_open_subtasks_the_deepest_first() -> None:
    todos = TodoList(
        _task("shop"), _under("milk", "shop"), _under("oat", "milk"), _task("other")
    )

    _complete(todos, "shop")

    assert todos.written() == ["oat", "milk", "shop"]
    assert todos.statuses() == {
        "shop": "COMPLETED",
        "milk": "COMPLETED",
        "oat": "COMPLETED",
        "other": "NEEDS-ACTION",
    }
    assert "COMPLETED" in todos.held()["oat"]


def test_what_is_below_a_subtask_closed_already_is_left_as_it_is() -> None:
    todos = TodoList(
        _task("shop"), _under("milk", "shop", "STATUS:CANCELLED"), _under("oat", "milk")
    )

    _complete(todos, "shop")

    assert todos.written() == ["shop"]
    assert todos.statuses()["milk"] == "CANCELLED"
    assert todos.statuses()["oat"] == "NEEDS-ACTION"


def test_canceling_a_parent_cancels_its_open_subtasks() -> None:
    todos = TodoList(_task("shop"), _under("milk", "shop", "STATUS:IN-PROCESS"))

    update_todo(todos, "shop", {"status": "CANCELLED"}, as_shown=False)

    assert todos.statuses() == {"shop": "CANCELLED", "milk": "CANCELLED"}


def test_a_recurring_subtask_moves_on_to_its_next_date() -> None:
    todos = TodoList(
        _task("shop"),
        _under("milk", "shop", "DUE;VALUE=DATE:20260710", "RRULE:FREQ=WEEKLY"),
    )

    _complete(todos, "shop")

    milk = todos.held()["milk"]
    assert milk["DUE"].dt.isoformat() == "2026-07-17"
    assert str(milk["STATUS"]) == "NEEDS-ACTION"


def test_a_recurring_parent_closes_its_subtasks_and_moves_on() -> None:
    todos = TodoList(
        _task("shop", "DUE;VALUE=DATE:20260710", "RRULE:FREQ=WEEKLY"),
        _under("milk", "shop"),
    )

    _complete(todos, "shop")

    assert todos.statuses() == {"shop": "NEEDS-ACTION", "milk": "COMPLETED"}
    assert todos.held()["shop"]["DUE"].dt.isoformat() == "2026-07-17"


def test_a_tick_names_every_repeating_item_it_moved_on() -> None:
    todos = TodoList(
        _task("shop", "DUE;VALUE=DATE:20260710", "RRULE:FREQ=WEEKLY"),
        _under("milk", "shop", "DUE;VALUE=DATE:20260710", "RRULE:FREQ=WEEKLY"),
        _under("eggs", "shop"),
    )
    moved: set[str] = set()

    update_todo(todos, "shop", {"status": "COMPLETED"}, as_shown=False, moved_on=moved)

    assert moved == {"shop", "milk"}


def test_a_parent_tick_leaves_a_subtask_whose_occurrence_was_done_already() -> None:
    todos = TodoList(
        _task("shop"),
        _under("milk", "shop", "DUE;VALUE=DATE:20260717", "RRULE:FREQ=WEEKLY"),
        _under("oat", "milk"),
    )

    update_todo(todos, "shop", {"status": "COMPLETED"}, as_shown=False, spared={"milk"})

    assert todos.statuses() == {
        "shop": "COMPLETED",
        "milk": "NEEDS-ACTION",
        "oat": "NEEDS-ACTION",
    }
    assert todos.held()["milk"]["DUE"].dt.isoformat() == "2026-07-17"


def test_canceling_an_item_whose_occurrence_was_done_already_cancels_it() -> None:
    todos = TodoList(_task("milk", "DUE;VALUE=DATE:20260717", "RRULE:FREQ=WEEKLY"))

    update_todo(todos, "milk", {"status": "CANCELLED"}, as_shown=False, spared={"milk"})

    assert todos.statuses() == {"milk": "CANCELLED"}


@pytest.mark.parametrize("uid", ["shop", "milk"])
def test_an_occurrence_ticked_off_on_the_phone_since_the_poll_is_not_done_twice(
    uid: str,
) -> None:
    todos = TodoList(
        _task("shop"),
        _under("milk", "shop", "DUE;VALUE=DATE:20260717", "RRULE:FREQ=WEEKLY"),
    )
    listed = {"shop": ('"shop-1"', None), "milk": ('"milk-0"', date(2026, 7, 10))}

    update_todo(todos, uid, {"status": "COMPLETED"}, as_shown=False, listed=listed)

    assert todos.held()["milk"]["DUE"].dt == date(2026, 7, 17)


def test_a_repeating_to_do_only_renamed_on_the_phone_is_still_ticked_off() -> None:
    todos = TodoList(_task("milk", "DUE;VALUE=DATE:20260717", "RRULE:FREQ=WEEKLY"))
    listed = {"milk": ('"milk-0"', date(2026, 7, 17))}

    update_todo(todos, "milk", {"status": "COMPLETED"}, as_shown=False, listed=listed)

    assert todos.held()["milk"]["DUE"].dt == date(2026, 7, 24)


def test_a_tick_of_an_occurrence_done_already_writes_only_the_rest() -> None:
    todos = TodoList(_task("milk", "DUE;VALUE=DATE:20260717", "RRULE:FREQ=WEEKLY"))

    update_todo(todos, "milk", {"status": "COMPLETED"}, as_shown=False, spared={"milk"})
    update_todo(
        todos,
        "milk",
        {"status": "COMPLETED", "summary": "Oat milk"},
        as_shown=False,
        spared={"milk"},
    )

    milk = todos.held()["milk"]
    assert len(todos.client.puts) == 1
    assert (str(milk["SUMMARY"]), milk["DUE"].dt.isoformat()) == (
        "Oat milk",
        "2026-07-17",
    )


def test_a_parent_stays_open_when_a_subtask_could_not_be_closed() -> None:
    todos = TodoList(_task("shop"), _under("milk", "shop"))
    todos.client.fail_from = 0

    with pytest.raises(PutError):
        _complete(todos, "shop")

    assert todos.written() == ["milk"]
    assert todos.statuses() == {"shop": "NEEDS-ACTION", "milk": "NEEDS-ACTION"}


def test_a_subtask_is_written_over_the_version_the_list_was_read_at() -> None:
    todos = TodoList(_task("shop"), _under("milk", "shop"))

    _complete(todos, "shop")

    assert [headers.get("If-Match") for headers in todos.client.put_headers] == [
        '"milk-1"',
        '"shop-1"',
    ]


def test_reopening_a_subtask_reopens_the_closed_parents_above_it() -> None:
    done = ("STATUS:COMPLETED", "COMPLETED:20260101T120000Z", "PERCENT-COMPLETE:100")
    todos = TodoList(
        _task("trip"),
        _under("shop", "trip", *done),
        _under("milk", "shop", *done),
        _under("oat", "milk", *done),
    )

    update_todo(todos, "oat", {"summary": "oat", "status": "NEEDS-ACTION"})

    assert todos.written() == ["shop", "milk", "oat"]
    assert set(todos.statuses().values()) == {"NEEDS-ACTION"}
    assert "COMPLETED" not in todos.held()["shop"]


def test_reopening_stops_at_the_first_parent_that_is_open() -> None:
    done = ("STATUS:COMPLETED", "COMPLETED:20260101T120000Z")
    todos = TodoList(
        _task("trip", *done), _under("shop", "trip"), _under("milk", "shop", *done)
    )

    update_todo(todos, "milk", {"summary": "milk", "status": "NEEDS-ACTION"})

    assert todos.written() == ["milk"]
    assert todos.statuses()["trip"] == "COMPLETED"


def test_an_edit_that_changes_no_state_reads_the_item_alone() -> None:
    todos = TodoList(_task("shop"), _under("milk", "shop"))

    update_todo(todos, "shop", {"summary": "Groceries", "status": "NEEDS-ACTION"})

    assert todos.searches == 0
    assert todos.written() == ["shop"]


def test_an_edit_leaves_the_parent_of_a_subtask_alone() -> None:
    todos = TodoList(_task("shop"), _under("milk", "shop"))

    update_todo(todos, "milk", {"summary": "Oat milk", "status": "NEEDS-ACTION"})

    assert parent_uid(todos.held()["milk"]) == "shop"


def test_an_edit_naming_the_parent_it_already_has_leaves_its_state_alone() -> None:
    todos = TodoList(_task("shop", "STATUS:COMPLETED"), _under("milk", "shop"))

    update_todo(
        todos, "milk", {"summary": "Oat milk", "parent_uid": "shop"}, as_shown=False
    )

    assert todos.statuses() == {"shop": "COMPLETED", "milk": "NEEDS-ACTION"}


def test_a_todo_put_under_a_completed_parent_is_completed_with_it() -> None:
    todos = TodoList(
        _task("shop", "STATUS:COMPLETED"), _task("milk"), _under("oat", "milk")
    )

    update_todo(todos, "milk", {"parent_uid": "shop"}, as_shown=False)

    assert parent_uid(todos.held()["milk"]) == "shop"
    assert todos.statuses() == {
        "shop": "COMPLETED",
        "milk": "COMPLETED",
        "oat": "COMPLETED",
    }


def test_a_todo_put_under_a_canceled_parent_keeps_its_state() -> None:
    todos = TodoList(_task("shop", "STATUS:CANCELLED"), _task("milk"))

    update_todo(todos, "milk", {"parent_uid": "shop"}, as_shown=False)

    assert parent_uid(todos.held()["milk"]) == "shop"
    assert todos.statuses() == {"shop": "CANCELLED", "milk": "NEEDS-ACTION"}


def test_a_todo_put_under_an_open_parent_keeps_its_state() -> None:
    todos = TodoList(_task("shop"), _task("milk"))

    update_todo(todos, "milk", {"parent_uid": "shop"}, as_shown=False)

    assert parent_uid(todos.held()["milk"]) == "shop"
    assert todos.written() == ["milk"]


@pytest.mark.parametrize("parent", ["shop", "milk", "oat"])
def test_a_todo_cannot_be_put_under_itself_or_what_is_below_it(parent: str) -> None:
    todos = TodoList(_task("shop"), _under("milk", "shop"), _under("oat", "milk"))

    with pytest.raises(Refused, match="parent_cycle"):
        update_todo(todos, "shop", {"parent_uid": parent}, as_shown=False)

    assert todos.written() == []


def test_a_parent_that_is_not_on_the_list_is_refused() -> None:
    todos = TodoList(_task("milk"))

    with pytest.raises(Refused, match="parent_not_found"):
        update_todo(todos, "milk", {"parent_uid": "shop"}, as_shown=False)
    with pytest.raises(Refused, match="parent_not_found"):
        create_todo(todos, {"summary": "Eggs", "parent_uid": "shop"}, as_shown=False)

    assert todos.written() == []


def test_a_subtask_taken_from_its_parent_is_a_top_level_item() -> None:
    todos = TodoList(_task("shop"), _under("milk", "shop"))

    update_todo(todos, "milk", {"parent_uid": None}, as_shown=False)

    assert parent_uid(todos.held()["milk"]) is None


def test_a_new_subtask_is_stored_under_its_parent() -> None:
    todos = TodoList(_task("shop"))

    create_todo(todos, {"summary": "Milk", "parent_uid": "shop"}, as_shown=False)

    created = next(
        vtodo for vtodo in todos.held().values() if str(vtodo["SUMMARY"]) == "Milk"
    )
    assert parent_uid(created) == "shop"
    assert todos.statuses()["shop"] == "NEEDS-ACTION"


def test_a_new_open_subtask_reopens_a_completed_parent() -> None:
    todos = TodoList(_task("shop", "STATUS:COMPLETED", "COMPLETED:20260101T120000Z"))

    create_todo(todos, {"summary": "Milk", "parent_uid": "shop"}, as_shown=False)

    assert todos.statuses()["shop"] == "NEEDS-ACTION"
    assert todos.written()[0] == "shop"


def test_a_new_subtask_that_is_done_leaves_a_completed_parent_closed() -> None:
    todos = TodoList(_task("shop", "STATUS:COMPLETED"))

    create_todo(
        todos,
        {"summary": "Milk", "parent_uid": "shop", "status": "COMPLETED"},
        as_shown=False,
    )

    assert todos.statuses()["shop"] == "COMPLETED"


def test_deleting_a_parent_deletes_its_subtasks_ahead_of_it() -> None:
    todos = TodoList(
        _task("shop"), _under("milk", "shop"), _under("oat", "milk"), _task("other")
    )

    delete_todos(todos, ["shop"], {})

    assert [url.rsplit("/", 1)[1] for url in todos.client.deletes] == [
        "oat.ics",
        "milk.ics",
        "shop.ics",
    ]
    assert set(todos.held()) == {"other"}


def test_a_repeating_to_do_put_earlier_on_the_phone_is_still_ticked_off() -> None:
    todos = TodoList(_task("milk", "DUE;VALUE=DATE:20260716", "RRULE:FREQ=WEEKLY"))
    listed = {"milk": ('"milk-0"', date(2026, 7, 17))}

    update_todo(todos, "milk", {"status": "COMPLETED"}, as_shown=False, listed=listed)

    assert todos.held()["milk"]["DUE"].dt == date(2026, 7, 23)


def test_clearing_a_completed_parent_keeps_the_repeating_subtask_that_moved_on() -> (
    None
):
    todos = TodoList(
        _task("shop"),
        _under("milk", "shop", "DUE;VALUE=DATE:20260710", "RRULE:FREQ=WEEKLY"),
        _under("oat", "milk", "STATUS:COMPLETED"),
        _under("eggs", "shop"),
    )
    _complete(todos, "shop")

    delete_todos(todos, ["shop"], {})

    assert set(todos.held()) == {"milk", "oat"}
    assert todos.statuses()["milk"] == "NEEDS-ACTION"


def test_a_subtask_named_beside_its_parent_is_deleted_once() -> None:
    todos = TodoList(_task("shop"), _under("milk", "shop"))

    delete_todos(todos, ["shop", "milk"], {})

    assert len(todos.client.deletes) == 2
    assert todos.held() == {}


def test_a_subtask_that_changed_on_the_server_keeps_its_parent_from_being_deleted() -> (
    None
):
    todos = TodoList(_task("shop"), _under("milk", "shop"))

    with pytest.raises(Refused, match="etag_conflict"):
        delete_todos(todos, ["shop"], {"shop": '"shop-1"', "milk": '"stale"'})

    assert todos.client.deletes == []


def test_a_cycle_another_client_stored_is_deleted_as_a_whole() -> None:
    todos = TodoList(_under("a", "b"), _under("b", "a"))

    delete_todos(todos, ["a"], {})

    assert todos.held() == {}


def test_deleting_an_item_that_is_gone_names_it() -> None:
    todos = TodoList(_task("shop"))

    with pytest.raises(NotFoundError, match="milk"):
        delete_todos(todos, ["shop", "milk"], {})

    assert todos.client.deletes == []


def _two_lists(*bodies: str) -> tuple[TodoList, TodoList]:
    source = TodoList(*bodies)
    return source, TodoList(client=source.client, name="other")


def test_a_move_takes_the_subtasks_along_and_leaves_the_parent_behind() -> None:
    source, target = _two_lists(
        _task("trip"), _under("shop", "trip"), _under("milk", "shop")
    )

    move_todo(source, target, "shop", keep_original=False)

    assert set(source.held()) == {"trip"}
    moved = target.held()
    assert set(moved) == {"shop", "milk"}
    assert parent_uid(moved["shop"]) is None
    assert parent_uid(moved["milk"]) == "shop"


def test_a_move_tells_no_one() -> None:
    source, target = _two_lists(_task("shop"), _under("milk", "shop"))

    move_todo(source, target, "shop", keep_original=False)

    headers = [*source.client.put_headers, *source.client.delete_headers]
    assert {item.get("Schedule-Reply") for item in headers} == {"F"}


def test_a_copy_tells_no_one() -> None:
    source, target = _two_lists(_task("shop"), _under("milk", "shop"))

    move_todo(source, target, "shop", keep_original=True)

    headers = source.client.put_headers
    assert {item.get("Schedule-Reply") for item in headers} == {"F"}


def test_a_copy_leaves_the_originals_where_they_are() -> None:
    source, target = _two_lists(_task("shop"), _under("milk", "shop"))

    move_todo(source, target, "shop", keep_original=True)

    assert set(source.held()) == {"shop", "milk"}
    assert set(target.held()) == {"shop", "milk"}
    assert source.client.deletes == []


def test_a_move_onto_a_list_that_holds_one_of_the_uids_writes_nothing() -> None:
    source, target = _two_lists(_task("shop"), _under("milk", "shop"))
    target.client.stored[f"{target.url}milk.ics"] = (_task("milk"), '"1"')

    with pytest.raises(Refused, match="uid_clash"):
        move_todo(source, target, "shop", keep_original=False)

    assert source.client.puts == []
    assert set(source.held()) == {"shop", "milk"}


def test_a_move_that_cannot_write_every_copy_takes_them_all_back() -> None:
    source, target = _two_lists(_task("shop"), _under("milk", "shop"))
    source.client.fail_from = 1

    with pytest.raises(PutError):
        move_todo(source, target, "shop", keep_original=False)

    assert target.held() == {}
    assert set(source.held()) == {"shop", "milk"}


def test_a_copy_that_cannot_write_every_item_takes_them_back_quietly() -> None:
    source, target = _two_lists(_task("shop"), _under("milk", "shop"))
    source.client.fail_from = 1

    with pytest.raises(PutError):
        move_todo(source, target, "shop", keep_original=True)

    assert target.held() == {}
    assert source.client.delete_headers
    assert {item.get("Schedule-Reply") for item in source.client.delete_headers} == {
        "F"
    }


def test_a_subtask_edited_elsewhere_during_a_move_stays_with_its_edit() -> None:
    source, target = _two_lists(_task("shop"), _under("milk", "shop"))
    put = source.client.put
    edited = _under("milk", "shop", "DESCRIPTION:2 l")

    def edited_meanwhile(*args, **kwargs):
        source.client.stored[f"{source.url}milk.ics"] = (edited, '"milk-2"')
        return put(*args, **kwargs)

    source.client.put = edited_meanwhile

    with pytest.raises(Refused, match="etag_conflict"):
        move_todo(source, target, "shop", keep_original=False)

    assert set(source.held()) == {"shop", "milk"}
    assert "DESCRIPTION" in source.held()["milk"]
    assert target.held() == {}


def test_moving_an_item_that_is_gone_is_reported() -> None:
    source, target = _two_lists(_task("shop"))

    with pytest.raises(NotFoundError):
        move_todo(source, target, "milk", keep_original=False)


def test_reopening_an_item_in_a_stored_cycle_reopens_the_other_one() -> None:
    todos = TodoList(
        _under("x", "y", "STATUS:COMPLETED"), _under("y", "x", "STATUS:COMPLETED")
    )

    update_todo(todos, "y", {"summary": "y", "status": "NEEDS-ACTION"})

    assert todos.statuses() == {"x": "NEEDS-ACTION", "y": "NEEDS-ACTION"}


def test_reopening_an_item_listed_as_its_own_parent_works() -> None:
    todos = TodoList(_under("s", "s", "STATUS:COMPLETED"))

    update_todo(todos, "s", {"summary": "s", "status": "NEEDS-ACTION"})

    assert todos.statuses() == {"s": "NEEDS-ACTION"}


def test_reopening_a_subtask_again_after_a_failure_reopens_every_parent() -> None:
    done = ("STATUS:COMPLETED", "COMPLETED:20260101T120000Z", "PERCENT-COMPLETE:100")
    todos = TodoList(
        _under("shop", "trip", *done),
        _task("trip", *done),
        _under("milk", "shop", *done),
    )
    todos.client.fail_from = 1

    with pytest.raises(PutError):
        update_todo(todos, "milk", {"summary": "milk", "status": "NEEDS-ACTION"})
    todos.client.fail_from = None
    update_todo(todos, "milk", {"summary": "milk", "status": "NEEDS-ACTION"})

    assert todos.statuses() == dict.fromkeys(("shop", "trip", "milk"), "NEEDS-ACTION")


def test_reopening_a_subtask_whose_parent_is_gone_reopens_it_alone() -> None:
    todos = TodoList(_under("milk", "deleted", "STATUS:COMPLETED"))

    update_todo(todos, "milk", {"status": "NEEDS-ACTION"}, as_shown=False)

    assert todos.statuses() == {"milk": "NEEDS-ACTION"}


def test_a_move_whose_delete_went_through_before_the_timeout_keeps_the_copy() -> None:
    source, target = _two_lists(_task("shop"))
    request = source.client.request

    def timed_out(url, method="GET", *args, **kwargs):
        answer = request(url, method, *args, **kwargs)
        if method == "DELETE":
            raise TimeoutError
        return answer

    source.client.request = timed_out

    with pytest.raises(TimeoutError):
        move_todo(source, target, "shop", keep_original=False)

    assert source.held() == {}
    assert set(target.held()) == {"shop"}


def test_a_new_subtask_is_listed_after_the_siblings_already_sorted() -> None:
    todos = TodoList(
        _task("party", "X-APPLE-SORT-ORDER:0"),
        _under("cake", "party", "X-APPLE-SORT-ORDER:10"),
        _under("candles", "cake", "CREATED:20260101T100000Z"),
        _under("drinks", "party", "X-APPLE-SORT-ORDER:20"),
        _under("music", "party", "CREATED:20260101T110000Z"),
        _task("trash", "X-APPLE-SORT-ORDER:30"),
        _under("guests", "party", "X-APPLE-SORT-ORDER:40"),
    )

    assert _listed(todos) == [
        *("party", "cake", "candles", "drinks", "music", "trash", "guests")
    ]


@pytest.mark.parametrize("first", [["kitchen"], []])
def test_a_repeating_subtask_goes_no_further_than_its_parent(first: list[str]) -> None:
    weekly = ("RRULE:FREQ=WEEKLY", "DUE;VALUE=DATE:20260103")
    todos = TodoList(_task("cleaning", *weekly), _under("kitchen", "cleaning", *weekly))

    for uid in [*first, "cleaning"]:
        _complete(todos, uid)

    assert {item["DUE"].dt for item in todos.held().values()} == {date(2026, 1, 10)}


@pytest.mark.parametrize("early", [True, False], ids=["ticked before", "open"])
@pytest.mark.parametrize(
    ("parent", "subtask"),
    [
        (
            "RRULE:FREQ=WEEKLY\nDUE;TZID=America/Los_Angeles:20260105T180000",
            "RRULE:FREQ=WEEKLY\nDUE;TZID=America/Los_Angeles:20260105T090000",
        ),
        (
            "RRULE:FREQ=WEEKLY\nDUE;TZID=America/Los_Angeles:20260105T180000",
            "RRULE:FREQ=WEEKLY\nDUE;VALUE=DATE:20260105",
        ),
        (
            "RRULE:FREQ=WEEKLY\nDUE;VALUE=DATE:20260105",
            "RRULE:FREQ=WEEKLY\nDUE;TZID=America/Los_Angeles:20260105T090000",
        ),
        (
            "RRULE:FREQ=WEEKLY\nDUE;VALUE=DATE:20260105",
            "RRULE:FREQ=WEEKLY\nDUE;VALUE=DATE:20260102",
        ),
        (
            "RRULE:FREQ=WEEKLY\nDUE;VALUE=DATE:20260105",
            "RRULE:FREQ=WEEKLY\nDUE;VALUE=DATE:20260106",
        ),
        (
            "RRULE:FREQ=WEEKLY\nDUE;VALUE=DATE:20260105",
            "RRULE:FREQ=DAILY\nDUE;VALUE=DATE:20260105",
        ),
        (
            "RRULE:FREQ=WEEKLY\nDUE;VALUE=DATE:20260105",
            "RRULE:FREQ=WEEKLY;COUNT=2\nDUE;VALUE=DATE:20260104",
        ),
        (
            "RRULE:FREQ=DAILY\nDUE;TZID=America/Los_Angeles:20260105T200000",
            "RRULE:FREQ=DAILY\nDUE;TZID=America/Los_Angeles:20260105T070000",
        ),
        (
            "RRULE:FREQ=WEEKLY\nDTSTART;VALUE=DATE:20260105",
            "RRULE:FREQ=WEEKLY\nDTSTART;VALUE=DATE:20260103",
        ),
        (
            "RRULE:FREQ=DAILY\nDUE:20260106T020000Z",
            "RRULE:FREQ=DAILY\nDUE;VALUE=DATE:20260105",
        ),
        (
            "RRULE:FREQ=WEEKLY\nDUE;VALUE=DATE:20260105",
            "RRULE:FREQ=WEEKLY;COUNT=1\nDUE;VALUE=DATE:20260106",
        ),
    ],
    ids=[
        "earlier hour",
        "whole day under a time",
        "time under a whole day",
        "days before",
        "day after",
        "daily under weekly",
        "last date",
        "daily",
        "start only",
        "daily in UTC",
        "nothing left",
    ],
)
def test_a_repeating_subtask_moves_on_once_whichever_is_ticked_off_first(
    parent: str, subtask: str, early: bool
) -> None:
    todos = TodoList(
        _task("cleaning", *parent.split("\n")),
        _under("kitchen", "cleaning", *subtask.split("\n")),
    )
    alone = TodoList(_task("kitchen", *subtask.split("\n")))
    update_todo(alone, "kitchen", {"status": "COMPLETED"}, as_shown=False)

    for uid in ["kitchen", "cleaning"] if early else ["cleaning"]:
        update_todo(todos, uid, {"status": "COMPLETED"}, as_shown=False)

    held, once = todos.held()["kitchen"], alone.held()["kitchen"]
    key = "DUE" if "DUE" in once else "DTSTART"
    assert (held[key].dt, held["STATUS"]) == (once[key].dt, once["STATUS"])


@pytest.mark.parametrize(
    ("parent", "subtask"),
    [
        ("RRULE:FREQ=MONTHLY", "RRULE:FREQ=WEEKLY"),
        ("RRULE:FREQ=MONTHLY;BYDAY=-1FR", "RRULE:FREQ=WEEKLY;INTERVAL=2"),
        ("RRULE:FREQ=WEEKLY;INTERVAL=2", "RRULE:FREQ=WEEKLY"),
        ("RRULE:FREQ=WEEKLY", "RRULE:FREQ=DAILY;INTERVAL=3"),
        ("RRULE:FREQ=WEEKLY", "RRULE:FREQ=WEEKLY;BYDAY=TU,SA"),
        ("RRULE:FREQ=WEEKLY", "RRULE:FREQ=WEEKLY;BYDAY=FR,SA"),
    ],
)
def test_a_subtask_repeating_more_often_than_its_parent_misses_no_date(
    parent: str, subtask: str
) -> None:
    todos = TodoList(
        _task("report", parent, "DUE;VALUE=DATE:20260130"),
        _under("hours", "report", subtask, "DUE;VALUE=DATE:20260106"),
    )
    alone = TodoList(_task("hours", subtask, "DUE;VALUE=DATE:20260106"))
    shown: dict[str, list[date]] = {"together": [], "alone": []}

    for day in (date(2026, 1, 6) + timedelta(days=n) for n in range(365)):
        for name, held in (("together", todos), ("alone", alone)):
            while held.held()["hours"]["DUE"].dt <= day:
                shown[name].append(held.held()["hours"]["DUE"].dt)
                _complete(held, "hours")
        if todos.held()["report"]["DUE"].dt <= day:
            _complete(todos, "report")

    assert shown["together"] == shown["alone"]


@pytest.mark.parametrize("end", ["COUNT=4", "UNTIL=20260203"])
def test_the_last_date_of_a_subtask_repeating_more_often_stays(end: str) -> None:
    todos = TodoList(
        _task("report", "RRULE:FREQ=MONTHLY", "DUE;VALUE=DATE:20260130"),
        _under(
            "hours", "report", f"RRULE:FREQ=WEEKLY;{end}", "DUE;VALUE=DATE:20260113"
        ),
    )
    for _ in range(3):
        _complete(todos, "hours")

    _complete(todos, "report")

    held = todos.held()["hours"]
    assert (held["DUE"].dt, held["STATUS"]) == (date(2026, 2, 3), "NEEDS-ACTION")


@pytest.mark.parametrize(
    ("due", "left_at"),
    [("20260106", date(2026, 1, 13)), ("20260107", date(2026, 1, 7))],
)
def test_a_weekly_subtask_stays_from_the_middle_of_the_week_of_its_parent_on(
    due: str, left_at: date
) -> None:
    todos = TodoList(
        _task("cleaning", "RRULE:FREQ=WEEKLY", "DUE;VALUE=DATE:20260103"),
        _under("kitchen", "cleaning", "RRULE:FREQ=WEEKLY", f"DUE;VALUE=DATE:{due}"),
    )

    _complete(todos, "cleaning")

    assert todos.held()["kitchen"]["DUE"].dt == left_at


def test_a_monthly_subtask_due_soon_after_its_parent_is_done_with_it() -> None:
    todos = TodoList(
        _task("bills", "RRULE:FREQ=MONTHLY;BYDAY=-1FR", "DUE;VALUE=DATE:20260424"),
        _under("filing", "bills", "RRULE:FREQ=MONTHLY", "DUE;VALUE=DATE:20260428"),
    )

    _complete(todos, "bills")

    assert todos.held()["bills"]["DUE"].dt == date(2026, 5, 29)
    assert todos.held()["filing"]["DUE"].dt == date(2026, 5, 28)


@pytest.mark.parametrize(
    ("due", "left_at"),
    [("20260110", date(2026, 1, 10)), ("20260109", date(2026, 2, 9))],
)
def test_a_monthly_subtask_stays_from_the_next_date_of_its_weekly_parent_on(
    due: str, left_at: date
) -> None:
    todos = TodoList(
        _task("cleaning", "RRULE:FREQ=WEEKLY", "DUE;VALUE=DATE:20260103"),
        _under("filter", "cleaning", "RRULE:FREQ=MONTHLY", f"DUE;VALUE=DATE:{due}"),
    )

    _complete(todos, "cleaning")

    assert todos.held()["filter"]["DUE"].dt == left_at


def test_a_repeating_subtask_due_after_the_next_date_of_its_parent_stays() -> None:
    todos = TodoList(
        _task("cleaning", "RRULE:FREQ=WEEKLY", "DUE;VALUE=DATE:20260103"),
        _under("filter", "cleaning", "RRULE:FREQ=MONTHLY", "DUE;VALUE=DATE:20260113"),
    )

    _complete(todos, "cleaning")

    assert todos.held()["filter"]["DUE"].dt == date(2026, 1, 13)


def test_a_subtask_once_the_same_day_moves_on_once_after_its_parent_was_put_off() -> (
    None
):
    weekly = ("RRULE:FREQ=WEEKLY", "DUE;VALUE=DATE:20260103")
    todos = TodoList(_task("cleaning", *weekly), _under("kitchen", "cleaning", *weekly))
    update_todo(todos, "cleaning", {"due": date(2026, 1, 4)}, as_shown=False)

    for _ in range(2):
        for uid in ("kitchen", "cleaning"):
            _complete(todos, uid)

    assert todos.held()["kitchen"]["DUE"].dt == date(2026, 1, 17)


def test_a_subtask_due_after_the_next_date_of_its_parent_is_closed_with_it() -> None:
    todos = TodoList(
        _task("cleaning", "RRULE:FREQ=WEEKLY", "DUE;VALUE=DATE:20260103"),
        _under("soap", "cleaning", "DUE;VALUE=DATE:20260120"),
    )

    _complete(todos, "cleaning")

    assert todos.held()["soap"]["STATUS"] == "COMPLETED"


def test_a_repeating_subtask_moves_on_with_a_parent_that_does_not_repeat() -> None:
    due = "DUE;VALUE=DATE:20260103"
    todos = TodoList(
        _task("party", due), _under("plants", "party", "RRULE:FREQ=WEEKLY", due)
    )

    update_todo(todos, "party", {"status": "COMPLETED"}, as_shown=False)

    assert todos.held()["plants"]["DUE"].dt == date(2026, 1, 10)


def test_a_subtask_sorted_above_its_first_parent_stays_there() -> None:
    todos = TodoList(
        _task("trip", "CREATED:20260102T100000Z"),
        _under("pack", "trip", "CREATED:20260102T110000Z"),
        _under("shoes", "pack", "X-APPLE-SORT-ORDER:0"),
    )

    assert _listed(todos) == ["shoes", "trip", "pack"]


def test_a_sorted_subtask_is_listed_below_its_unsorted_parents() -> None:
    todos = TodoList(
        _task("trip", "CREATED:20260101T100000Z"),
        _under("pack", "trip", "CREATED:20260101T110000Z"),
        _under("clothes", "pack", "CREATED:20260101T120000Z"),
        _under("socks", "clothes", "CREATED:20260101T130000Z"),
        _under("shoes", "clothes", "X-APPLE-SORT-ORDER:788968900"),
        _task("bread", "CREATED:20260102T100000Z"),
    )

    assert _listed(todos) == ["trip", "pack", "clothes", "shoes", "socks", "bread"]


def test_a_sorted_subtask_leaves_the_siblings_of_its_parent_listed() -> None:
    todos = TodoList(
        _task("trip", "CREATED:20260101T100000Z"),
        _under("pack", "trip", "CREATED:20260101T110000Z"),
        _under("book", "trip", "CREATED:20260101T120000Z"),
        _under("shoes", "pack", "X-APPLE-SORT-ORDER:788968900"),
        _task("bread", "CREATED:20260102T100000Z"),
    )

    assert _listed(todos) == ["trip", "pack", "shoes", "book", "bread"]


def test_items_stored_under_each_other_are_all_listed() -> None:
    todos = TodoList(
        _under("a", "b", "X-APPLE-SORT-ORDER:0"),
        _under("b", "a", "X-APPLE-SORT-ORDER:10"),
        _under("c", "a", "CREATED:20260101T100000Z"),
    )

    assert _listed(todos) == ["a", "b", "c"]


def test_items_on_one_number_do_not_make_a_drag_write_the_list() -> None:
    from custom_components.ha_caldav.api import reorder_todos

    todos = TodoList(
        *(_task(f"i{n}", f"X-APPLE-SORT-ORDER:{n // 2 * 1024}") for n in range(8))
    )
    wanted = ["i0", "i1", "i4", "i2", "i3", "i5", "i6", "i7"]

    reorder_todos(todos, wanted, "i4")

    assert _listed(todos) == wanted
    assert len(todos.client.puts) == 1


def _listed(todos: TodoList) -> list[str]:
    """Return the uids in the order the list shows them."""
    from custom_components.ha_caldav.coordinator import list_order, sort_order
    from custom_components.ha_caldav.task import parent_of

    rows = []
    for item in todos.search(todo=True):
        vtodo = vobject.readOne(str(item.data)).vtodo
        rows.append(
            (sort_order(vtodo), vtodo.uid.value, parent_of(vtodo), vtodo.uid.value)
        )
    return list_order(rows)


@pytest.mark.parametrize(
    ("gap", "target", "writes"),
    [(1024, 0, 3), (1024, 5, 3), (1024, 9, 3), (1024, 11, 3), (1, 5, 11)],
    ids=["to the top", "between", "beside them", "to the end", "without room"],
)
def test_a_drag_numbers_only_the_item_and_the_subtasks_without_a_number(
    gap: int, target: int, writes: int
) -> None:
    from custom_components.ha_caldav.api import reorder_todos

    todos = TodoList(
        *(_task(f"i{n}", f"X-APPLE-SORT-ORDER:{n * gap}") for n in range(10)),
        _under("one", "i7", "CREATED:20261225T100000Z"),
        _under("two", "i7", "CREATED:20261225T110000Z"),
    )
    wanted = [uid for uid in _listed(todos) if uid != "i2"]
    assert wanted[wanted.index("i7") + 1 :][:2] == ["one", "two"]
    wanted.insert(target, "i2")

    reorder_todos(todos, wanted, "i2")

    assert _listed(todos) == wanted
    assert len(todos.client.puts) == writes
