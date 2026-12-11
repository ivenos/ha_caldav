"""Invitations, busy times and Deck boards from a real Nextcloud in Home Assistant."""

import base64
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
import json
import os
import secrets
import urllib.request

from caldav.collection import Calendar
from caldav.davclient import DAVClient
import pytest

from tests.e2e.harness import (
    HomeAssistant,
    container_logs,
    docker,
    enable_sockets,
    published,
    wait_for,
)

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(900)]

NEXTCLOUD_IMAGE = os.environ.get("NEXTCLOUD_IMAGE", "nextcloud:35-apache")
PASSWORD = "TestPass!2026"
INSIDE = "http://nc.example.com/"


class Nextcloud:
    """Nextcloud on a network of its own, joined to each test's as nc.example.com."""

    def __init__(self, name: str) -> None:
        self.name = name
        docker("network", "create", name)
        docker(
            "run", "-d", "--name", name, "--network", name, "-p", "127.0.0.1::80",
            "-e", "SQLITE_DATABASE=nextcloud", "-e", "NEXTCLOUD_ADMIN_USER=admin",
            "-e", f"NEXTCLOUD_ADMIN_PASSWORD={PASSWORD}",
            "-e", "NEXTCLOUD_TRUSTED_DOMAINS=nc.example.com", NEXTCLOUD_IMAGE,
        )  # fmt: skip
        wait_for(self._installed, 600, 5, "Nextcloud to install")

    @property
    def url(self) -> str:
        """The address on the host, looked up each time since Docker can move it."""
        return published(self.name, 80)

    def _installed(self) -> bool:
        with urllib.request.urlopen(self.url + "/status.php", timeout=10) as response:
            return json.loads(response.read())["installed"]

    def occ(self, *args: str) -> str:
        """Run an occ command."""
        return docker(
            "exec", "-u", "www-data", "-e", f"OC_PASS={PASSWORD}", self.name,
            "php", "occ", *args,
        )  # fmt: skip

    def add_user(self, name: str) -> str:
        """Add an account with an email address and its default calendar."""
        self.occ("user:add", "--password-from-env", name)
        self.occ("user:setting", name, "settings", "email", f"{name}@example.com")
        self.client(name).principal().calendars()
        return name

    def client(self, user: str) -> DAVClient:
        """A caldav client on the host, for what another app writes to the server."""
        return DAVClient(
            url=f"{self.url}/remote.php/dav/",
            username=user,
            password=PASSWORD,
            require_tls=False,
        )

    def calendar(self, user: str, slug: str = "personal") -> Calendar:
        """A calendar of an account by its slug."""
        return self.client(user).calendar(
            url=f"{self.url}/remote.php/dav/calendars/{user}/{slug}/"
        )

    def deck(self, user: str, path: str, body: dict) -> dict:
        """Create something in Deck through its REST API."""
        login = base64.b64encode(f"{user}:{PASSWORD}".encode()).decode()
        request = urllib.request.Request(
            f"{self.url}/index.php/apps/deck/api/v1.0/{path}",
            data=json.dumps(body).encode(),
            method="POST",
            headers={
                "Authorization": f"Basic {login}",
                "OCS-APIRequest": "true",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read())

    def deck_reports(self, user: str) -> int:
        """How many REPORT requests reached the Deck boards of an account."""
        path = f'"REPORT /remote.php/dav/calendars/{user}/app-generated--deck'
        return container_logs(self.name).count(path)

    def errors(self, user: str) -> list[str]:
        """The errors Nextcloud logged for requests of an account."""
        log = docker(
            "exec", self.name, "cat", "/var/www/html/data/nextcloud.log", check=False
        )
        entries = [json.loads(line) for line in log.splitlines() if line.strip()]
        return [
            entry["message"]
            for entry in entries
            if entry.get("user") == user and entry["level"] >= 3
        ]


@pytest.fixture(scope="module")
def nextcloud_server() -> Iterator[Nextcloud]:
    """One Nextcloud for the module, since it takes minutes to install."""
    enable_sockets()
    name = f"ha-caldav-e2e-nextcloud-{secrets.token_hex(3)}"
    try:
        yield Nextcloud(name)
    finally:
        docker("rm", "-fv", name, check=False)
        docker("network", "rm", name, check=False)


@pytest.fixture
def nextcloud(nextcloud_server, prefix) -> Iterator[Nextcloud]:
    """The shared Nextcloud, reachable as nc.example.com in this test's network."""
    docker(
        "network", "connect", "--alias", "nc.example.com", prefix,
        nextcloud_server.name,
    )  # fmt: skip
    yield nextcloud_server
    docker("network", "disconnect", "-f", prefix, nextcloud_server.name, check=False)


@pytest.fixture
def home_assistant(prefix, nextcloud) -> HomeAssistant:
    """Home Assistant onboarded with the code under test, no account set up yet."""
    return HomeAssistant(prefix, prefix)


def _accounts(nextcloud: Nextcloud, prefix: str) -> tuple[str, str]:
    suffix = prefix.rsplit("-", 1)[1]
    return nextcloud.add_user(f"jane-{suffix}"), nextcloud.add_user(f"bob-{suffix}")


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y%m%dT%H%M%SZ")


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _event(uid: str, start: datetime, end: datetime, *lines: str) -> str:
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//ha_caldav//e2e//EN",
            "BEGIN:VEVENT",
            f"UID:{uid}",
            "DTSTAMP:20260101T000000Z",
            f"DTSTART:{_stamp(start)}",
            f"DTEND:{_stamp(end)}",
            f"SUMMARY:{uid}",
            *lines,
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )


def _invite(nextcloud: Nextcloud, organizer: str, attendee: str, uid: str) -> None:
    now = _now()
    nextcloud.calendar(organizer).add_event(
        _event(
            uid,
            now - timedelta(minutes=30),
            now + timedelta(minutes=30),
            f"ORGANIZER:mailto:{organizer}@example.com",
            f"ATTENDEE;PARTSTAT=ACCEPTED;ROLE=CHAIR:mailto:{organizer}@example.com",
            f"ATTENDEE;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:{attendee}@example.com",
        )
    )


def _attendee(event, user: str):
    attendees = event.get("ATTENDEE", [])
    for attendee in attendees if isinstance(attendees, list) else [attendees]:
        if str(attendee).lower() == f"mailto:{user}@example.com":
            return attendee
    raise AssertionError(f"{user} is not invited to {event['UID']}")


def _answer(calendar: Calendar, uid: str, user: str) -> str:
    """The answer an attendee gave, as stored in one copy of the event."""
    event = calendar.get_event_by_uid(uid).icalendar_component
    return _attendee(event, user).params["PARTSTAT"]


def _invitations(hass: HomeAssistant) -> list[str]:
    response = hass.call(
        "ha_caldav.get_invitations", {"entity_id": "calendar.personal"}, True
    )
    return [event["summary"] for event in response["calendar.personal"]["invitations"]]


def _panel(hass: HomeAssistant) -> list[str]:
    """What the calendar panel shows from an hour ago to a day ahead."""
    now = _now()
    start, end = _iso(now - timedelta(hours=1)), _iso(now + timedelta(days=1))
    events = hass.get(f"/api/calendars/calendar.personal?start={start}&end={end}")
    return sorted(event["summary"] for event in events)


def _set_busy_only(hass: HomeAssistant, entry: str) -> dict:
    """Turn on busy only for the calendar Personal in the per-calendar form."""
    flow = hass.post("/api/config/config_entries/options/flow", {"handler": entry})
    path = f"/api/config/config_entries/options/flow/{flow['flow_id']}"
    pick = hass.post(path, {"next_step_id": "pick"})
    key = next(
        key
        for key, label in pick["data_schema"][0]["options"]
        if label.startswith("Personal")
    )
    form = hass.post(path, {"calendar": key})
    assert "busy_only" in [field["name"] for field in form["data_schema"]]
    return hass.post(path, {"busy_only": True, "reset": False})


def _reminded(hass: HomeAssistant, since: datetime) -> list[str]:
    """The summaries the reminder entity of Personal fired since a moment."""
    history = hass.get(
        f"/api/history/period/{_iso(since)}"
        "?filter_entity_id=event.personal_reminders&significant_changes_only=0"
    )
    fired = {
        (state["state"], state["attributes"]["summary"])
        for states in history
        for state in states
        if "summary" in state["attributes"]
    }
    return [summary for _, summary in sorted(fired)]


def _poll(hass: HomeAssistant, nextcloud: Nextcloud, user: str, boards: list) -> None:
    polled = nextcloud.deck_reports(user)
    hass.call("homeassistant.update_entity", {"entity_id": boards})
    wait_for(lambda: nextcloud.deck_reports(user) > polled, what="a poll")


def test_an_invitation_from_another_account_can_be_declined(
    home_assistant, nextcloud, prefix
) -> None:
    jane, bob = _accounts(nextcloud, prefix)
    _invite(nextcloud, bob, jane, "Review")
    home_assistant.add_entry(INSIDE, jane, PASSWORD)
    assert _invitations(home_assistant) == ["Review"]

    home_assistant.call(
        "ha_caldav.respond_to_invitation",
        {"entity_id": "calendar.personal", "uid": "Review", "response": "decline"},
    )
    assert _answer(nextcloud.calendar(jane), "Review", jane) == "DECLINED"
    assert _answer(nextcloud.calendar(bob), "Review", jane) == "DECLINED"
    assert _invitations(home_assistant) == []
    assert home_assistant.problems() == []


def test_busy_only_leaves_free_and_declined_events_out(
    home_assistant, nextcloud, prefix
) -> None:
    jane, bob = _accounts(nextcloud, prefix)
    _invite(nextcloud, bob, jane, "Review")
    review = nextcloud.calendar(jane).get_event_by_uid("Review")
    _attendee(review.icalendar_component, jane).params["PARTSTAT"] = "DECLINED"
    review.save(increase_seqno=False)
    now = _now()
    nextcloud.calendar(jane).add_event(
        _event(
            "Free",
            now - timedelta(minutes=30),
            now + timedelta(minutes=30),
            "TRANSP:TRANSPARENT",
        )
    )
    entry = home_assistant.add_entry(INSIDE, jane, PASSWORD)
    assert home_assistant.state("calendar.personal")["state"] == "on"
    assert _panel(home_assistant) == ["Free", "Review"]

    assert _set_busy_only(home_assistant, entry)["type"] == "create_entry"
    wait_for(lambda: home_assistant.entry_state(entry) == "loaded", what="reload")
    since = _now()
    start = since + timedelta(minutes=3)
    for uid, alarm, *free in (
        ("FreeSoon", "-PT2M15S", "TRANSP:TRANSPARENT"),
        ("Soon", "-PT2M"),
    ):
        nextcloud.calendar(jane).add_event(
            _event(
                uid,
                start,
                start + timedelta(minutes=30),
                *free,
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                f"DESCRIPTION:{uid}",
                f"TRIGGER:{alarm}",
                "END:VALARM",
            )
        )
    home_assistant.call(
        "homeassistant.update_entity", {"entity_id": "calendar.personal"}
    )
    wait_for(lambda: "Soon" in _panel(home_assistant), what="Soon in the panel")
    assert _panel(home_assistant) == ["Soon"]
    personal = home_assistant.state("calendar.personal")
    assert personal["state"] == "off"
    assert personal["attributes"]["message"] == "Soon"

    wait_for(lambda: _reminded(home_assistant, since), 180, 5, "the reminder")
    assert _reminded(home_assistant, since) == ["Soon"]
    assert home_assistant.problems() == []


def test_deck_boards_are_polled_without_errors_on_either_side(
    home_assistant, nextcloud, prefix
) -> None:
    nextcloud.occ("app:install", "deck")
    user = nextcloud.add_user(f"deck-{prefix.rsplit('-', 1)[1]}")
    for title in ("Alpha", "Beta"):
        board = nextcloud.deck(user, "boards", {"title": title, "color": "0082c9"})
        stack = nextcloud.deck(
            user, f"boards/{board['id']}/stacks", {"title": "To do", "order": 0}
        )
        nextcloud.deck(
            user,
            f"boards/{board['id']}/stacks/{stack['id']}/cards",
            {"title": f"Card of {title}", "type": "plain", "order": 0},
        )
    home_assistant.add_entry(INSIDE, user, PASSWORD)
    boards = [
        name for name in home_assistant.entities() if name.startswith("todo.deck_")
    ]
    assert {"todo.deck_alpha", "todo.deck_beta"} <= set(boards)

    for _ in range(3):
        _poll(home_assistant, nextcloud, user, boards)
    items = home_assistant.call(
        "todo.get_items", {"entity_id": "todo.deck_alpha"}, True
    )["todo.deck_alpha"]["items"]
    assert "Card of Alpha" in [item["summary"] for item in items]
    assert nextcloud.errors(user) == []
    assert home_assistant.problems() == []
