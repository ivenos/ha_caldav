"""Calendars that come and go on the server, seen by a real Home Assistant."""

import pytest

from tests.e2e.harness import wait_for

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(900)]


def test_a_calendar_added_on_the_server_appears_and_a_deleted_one_goes(
    home_assistant, radicale
) -> None:
    radicale.make_calendar("work", "Work", ("VEVENT",))
    entry = home_assistant.add_entry()
    assert "calendar.work" in home_assistant.entities()

    result = home_assistant.set_options(entry, "account", {"scan_interval": 1})
    assert result["type"] == "create_entry", result
    wait_for(lambda: home_assistant.entry_state(entry) == "loaded", what="reload")

    radicale.make_calendar("shopping", "Shopping", ("VTODO",))
    wait_for(lambda: "todo.shopping" in home_assistant.entities(), 150, 3, "list")
    shopping = home_assistant.state("todo.shopping")
    assert shopping["attributes"]["friendly_name"] == "Shopping"

    radicale.calendar("work").delete()
    wait_for(lambda: "calendar.work" not in home_assistant.entities(), 300, 5, "gone")
    assert home_assistant.state("calendar.work") is None
    assert home_assistant.problems() == []
