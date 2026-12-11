"""Journal entries and the refusals of a plain server, through a real Home Assistant."""

import pytest

from tests.e2e.harness import HomeAssistant, ServiceError, wait_for

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(900)]


def _journals(hass: HomeAssistant, entity_id: str, **query) -> list[dict]:
    response = hass.call(
        "ha_caldav.search_journals", {"entity_id": entity_id, **query}, True
    )
    return response[entity_id]["journals"]


def test_journal_entries_are_kept_on_a_calendar_of_their_own(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("iven", "Iven")
    entry = hass.add_entry()
    hass.call(
        "ha_caldav.create_calendar",
        {"config_entry_id": entry, "name": "Diary", "components": ["vjournal"]},
    )
    diary = wait_for(lambda: hass.state("calendar.diary"), 60, what="calendar.diary")
    assert diary["attributes"]["supported_features"] == 0
    assert not [e for e in hass.entities() if "diary" in e and e != "calendar.diary"]

    hass.call(
        "ha_caldav.create_journal",
        {
            "entity_id": "calendar.diary",
            "summary": "Monday",
            "description": "Rain all day",
            "start_date": "2027-03-01",
            "categories": ["weather"],
        },
    )
    hass.call(
        "ha_caldav.create_journal",
        {"entity_id": "calendar.diary", "summary": "Shopping list ideas"},
    )
    entries = {e["summary"]: e for e in _journals(hass, "calendar.diary")}
    assert set(entries) == {"Monday", "Shopping list ideas"}
    assert entries["Monday"]["start"] == "2027-03-01"
    assert entries["Monday"]["categories"] == ["weather"]
    (rain,) = _journals(hass, "calendar.diary", text="rain", field="description")
    assert rain["summary"] == "Monday"

    hass.call(
        "ha_caldav.update_journal",
        {
            "entity_id": "calendar.diary",
            "uid": rain["uid"],
            "description": "Sun after all",
            "status": "final",
        },
    )
    (monday,) = _journals(hass, "calendar.diary", text="Monday")
    assert monday["description"] == "Sun after all"
    assert monday["status"] == "FINAL"
    shown = hass.get(
        "/api/calendars/calendar.diary"
        "?start=2027-02-28T00:00:00Z&end=2027-03-07T00:00:00Z"
    )
    assert [(e["summary"], e["start"], e["end"]) for e in shown] == [
        ("Monday", {"date": "2027-03-01"}, {"date": "2027-03-02"})
    ]
    assert shown[0]["description"] == "Sun after all"

    hass.call(
        "ha_caldav.delete_journal", {"entity_id": "calendar.diary", "uid": rain["uid"]}
    )
    assert [e["summary"] for e in _journals(hass, "calendar.diary")] == [
        "Shopping list ideas"
    ]
    diary_on_server = next(
        c
        for c in radicale.client().principal().calendars()
        if c.get_display_name() == "Diary"
    )
    assert len(diary_on_server.journals()) == 1

    with pytest.raises(ServiceError, match="Iven does not hold journal entries"):
        hass.call(
            "ha_caldav.create_journal",
            {"entity_id": "calendar.iven", "summary": "On the events calendar"},
        )
    assert radicale.calendar("iven").journals() == []
    assert hass.problems("does not hold journal entries") == []


def test_scheduling_and_sharing_are_refused_on_a_server_without_them(
    home_assistant, radicale
) -> None:
    hass = home_assistant
    radicale.make_calendar("iven", "Iven")
    hass.add_entry()
    calendar = {"entity_id": "calendar.iven"}
    month = {"start": "2027-03-01 00:00:00", "end": "2027-03-31 00:00:00"}

    with pytest.raises(ServiceError, match="invitations cannot be answered"):
        hass.call("ha_caldav.get_invitations", calendar, True)
    with pytest.raises(ServiceError, match="cannot tell when other people are busy"):
        hass.call(
            "ha_caldav.get_free_busy",
            {**calendar, **month, "attendees": ["ann@example.com"]},
            True,
        )
    with pytest.raises(ServiceError, match="no calendar sharing"):
        hass.call("ha_caldav.get_calendar_shares", calendar, True)
    with pytest.raises(ServiceError, match="no calendar sharing"):
        hass.call("ha_caldav.share_calendar", {**calendar, "user": "ann"})

    own = hass.call("ha_caldav.get_free_busy", {**calendar, **month}, True)
    assert "calendar.iven" in own
    assert (
        hass.problems(
            "invitations cannot be answered",
            "cannot tell when other people are busy",
            "no calendar sharing",
        )
        == []
    )
