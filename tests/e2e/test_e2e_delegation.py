"""A calendar shared with the account and delegated to it, from a real Baikal."""

import os
from pathlib import Path
import urllib.request

from caldav.davclient import DAVClient
import pytest

from tests.e2e.harness import PASSWORD, HomeAssistant, docker, published, wait_for

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(900)]

BAIKAL_IMAGE = os.environ.get("BAIKAL_IMAGE", "ckulka/baikal:latest")
FRONT = "http://front.example.com:5232/"
HOME = "/dav.php/calendars/admin/"

SEED = """<?php
$root = "/var/www/baikal";
require "$root/Core/Distrib.php";
$password = getenv("BAIKAL_PASSWORD");
$file = "$root/Specific/db/db.sqlite";
@mkdir(dirname($file), 0770, true);
@unlink($file);
$db = new PDO("sqlite:$file");
$db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
$schema = "$root/Core/Resources/Db/SQLite/db.sql";
foreach (explode(";", file_get_contents($schema)) as $query) {
    if (trim($query) !== "") {
        $db->exec($query);
    }
}
foreach (["admin", "other"] as $account) {
    $db->prepare("INSERT INTO users (username, digesta1) VALUES (?, ?)")
        ->execute([$account, md5("$account:BaikalDAV:$password")]);
    foreach (["", "/calendar-proxy-read", "/calendar-proxy-write"] as $suffix) {
        $db->prepare("INSERT INTO principals (uri, displayname) VALUES (?, ?)")
            ->execute(["principals/$account$suffix", $suffix === "" ? $account : null]);
    }
}
file_put_contents("$root/config/baikal.yaml", implode("\\n", [
    "system:",
    "    configured_version: '" . BAIKAL_VERSION . "'",
    "    timezone: UTC",
    "    card_enabled: true",
    "    cal_enabled: true",
    "    dav_auth_type: Digest",
    "    admin_passwordhash: " . hash("sha256", "admin:BaikalDAV:$password"),
    "    auth_realm: BaikalDAV",
    "    base_uri: ''",
    "database:",
    "    backend: sqlite",
    "    sqlite_file: $file",
    "",
]));
$owner = stat("$root/html");
foreach ([$file, dirname($file), "$root/config/baikal.yaml"] as $path) {
    chown($path, $owner["uid"]);
    chgrp($path, $owner["gid"]);
}
"""

SHARE = """<?xml version="1.0" encoding="utf-8"?>
<d:share-resource xmlns:d="DAV:"><d:sharee>
<d:href>principals/other</d:href><d:share-access><d:read-write/></d:share-access>
</d:sharee></d:share-resource>"""

DELEGATE = """<?xml version="1.0" encoding="utf-8"?>
<d:propertyupdate xmlns:d="DAV:"><d:set><d:prop><d:group-member-set>
<d:href>/dav.php/principals/other/</d:href>
</d:group-member-set></d:prop></d:set></d:propertyupdate>"""


class Baikal:
    """Baikal with the accounts admin and other, reached through a proxy."""

    def __init__(self, prefix: str) -> None:
        self.name = f"{prefix}-baikal"
        docker(
            "run", "-d", "--name", self.name, "--network", prefix,
            "--network-alias", "dav.example.com", "-p", "127.0.0.1::80", BAIKAL_IMAGE,
        )  # fmt: skip
        root = published(self.name, 80) + "/"
        wait_for(lambda: urllib.request.urlopen(root, timeout=5), what="Baikal")
        self.url = root + "dav.php/"
        docker(
            "exec", "-i", "-e", f"BAIKAL_PASSWORD={PASSWORD}", self.name, "php",
            stdin=SEED,
        )  # fmt: skip
        self.proxy = f"{prefix}-proxy"
        docker(
            "create", "--name", self.proxy, "--network", prefix,
            "--network-alias", "front.example.com", "python:3.14-slim",
            "python3", "-u", "/proxy.py", "baikal", "down",
        )  # fmt: skip
        proxies = Path(__file__).with_name("proxies.py")
        docker("cp", str(proxies), f"{self.proxy}:/proxy.py")
        docker("start", self.proxy)

    def client(self, username: str) -> DAVClient:
        """A caldav client on the host, for what another app writes to the server."""
        return DAVClient(url=self.url, username=username, password=PASSWORD)

    def down(self, path: str | None) -> None:
        """Answer every request below a path with 503, or none for None."""
        script = "rm -f /down" if path is None else f"echo {path} > /down"
        docker("exec", self.proxy, "sh", "-c", script)


def _keys(hass: HomeAssistant, entry: str) -> dict[str, str]:
    entries = hass.ws_result({"type": "config/entity_registry/list"})
    return {
        item["entity_id"]: item["unique_id"].removeprefix(f"{entry}-")
        for item in entries
        if item["platform"] == "ha_caldav" and item["entity_id"].startswith("calendar.")
    }


def _selected(hass: HomeAssistant, entry: str) -> list[str]:
    flow = hass.post("/api/config/config_entries/options/flow", {"handler": entry})
    path = f"/api/config/config_entries/options/flow/{flow['flow_id']}"
    form = hass.post(path, {"next_step_id": "account"})
    return next(f["default"] for f in form["data_schema"] if f["name"] == "calendars")


def _restarted(hass: HomeAssistant, entry: str) -> None:
    hass.restart()
    wait_for(lambda: hass.entry_state(entry) == "loaded", 120, 2, "entry")


def test_a_selected_calendar_keeps_its_name_away_from_its_home_and_goes_back_to_it(
    prefix,
) -> None:
    baikal = Baikal(prefix)
    admin, other = baikal.client("admin"), baikal.client("other")
    team = admin.principal().make_calendar(name="Team", cal_id="team")
    admin.request(
        str(team.url),
        "POST",
        SHARE,
        {"Content-Type": "application/davsharing+xml; charset=utf-8"},
    )
    admin.proppatch(f"{baikal.url}principals/admin/calendar-proxy-write/", DELEGATE)
    for slug in ("personal", "spare"):
        other.principal().make_calendar(name=slug.title(), cal_id=slug)
    hass = HomeAssistant(prefix, prefix)
    probe = f"import urllib.request; urllib.request.urlopen({FRONT!r}, timeout=5)"
    wait_for(lambda: docker("exec", hass.name, "python3", "-c", probe) == "", 30)
    entry = hass.add_entry(url=f"{FRONT}dav.php/", username="other")
    delegated = f"{HOME}team"
    [entity] = [e for e, key in _keys(hass, entry).items() if key == delegated]
    selected = [delegated, "/dav.php/calendars/other/personal"]
    result = hass.set_options(
        entry, "account", {"calendars": selected, "scan_interval": 1}
    )
    assert result["type"] == "create_entry", result
    wait_for(lambda: hass.entry_state(entry) == "loaded", what="reload")
    assert hass.state(entity)["attributes"]["friendly_name"] == "Team (admin)"

    baikal.down(HOME)
    for _ in range(2):
        _restarted(hass, entry)
        share = _keys(hass, entry)[entity]
        assert share.startswith("/dav.php/calendars/other/"), share
        assert hass.state(entity)["state"] != "unavailable"
        assert hass.state(entity)["attributes"]["friendly_name"] == "Team (admin)"
    baikal.down(None)

    wait_for(
        lambda: _keys(hass, entry)[entity] == delegated, 240, 5, "the delegated way"
    )
    wait_for(lambda: hass.entry_state(entry) == "loaded", what="reload")
    assert sorted(_selected(hass, entry)) == sorted(selected)
    assert hass.state(entity)["state"] != "unavailable"
