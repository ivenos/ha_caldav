"""A real Home Assistant and a real Radicale in Docker, for the end-to-end tests."""

from collections.abc import Callable
import json
import os
from pathlib import Path
import subprocess
import time
from typing import Any
import urllib.error
import urllib.request

from caldav.collection import Calendar
from caldav.davclient import DAVClient
import pytest_socket

ROOT = Path(__file__).resolve().parents[2]
RADICALE_IMAGE = os.environ.get("RADICALE_IMAGE", "tomsquest/docker-radicale:latest")
CLIENT_ID = "http://ha.example.com:8123/"
USERNAME = "jane"
PASSWORD = "secret"

WEBSOCKET = """
import asyncio, json, sys
import aiohttp

async def main(token, commands):
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect("http://127.0.0.1:8123/api/websocket") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": token})
            assert (await ws.receive_json())["type"] == "auth_ok"
            out = []
            for number, command in enumerate(commands, 1):
                await ws.send_json({"id": number, **command})
                while True:
                    message = await ws.receive_json()
                    if message.get("id") == number and message["type"] == "result":
                        break
                out.append(message)
            print(json.dumps(out))

asyncio.run(main(sys.argv[1], json.loads(sys.stdin.readline())))
"""


def pinned_image() -> str:
    """The Home Assistant image that matches the pin in requirements_test.txt."""
    for line in (ROOT / "requirements_test.txt").read_text().splitlines():
        if line.startswith("pytest-homeassistant=="):
            return "ghcr.io/home-assistant/home-assistant:" + line.split("==")[1]
    raise RuntimeError("no pytest-homeassistant pin in requirements_test.txt")


CODE = Path(os.environ.get("E2E_CODE", ROOT / "custom_components"))


class ServiceError(Exception):
    """An action that Home Assistant refused, with the message it gave."""


def enable_sockets() -> None:
    """The Home Assistant test plugin blocks sockets before every test."""
    pytest_socket.enable_socket()
    pytest_socket.socket_allow_hosts(["127.0.0.1", "::1"], allow_unix_socket=True)


def docker(*args: str, stdin: str | None = None, check: bool = True) -> str:
    """Run a docker command and return its output."""
    result = subprocess.run(
        ["docker", *args], input=stdin, capture_output=True, text=True, check=False
    )
    if check and result.returncode:
        raise RuntimeError(f"docker {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def container_logs(name: str) -> str:
    """Everything a container wrote, both streams."""
    result = subprocess.run(
        ["docker", "logs", name], capture_output=True, text=True, check=False
    )
    return result.stdout + result.stderr


def published(name: str, port: int) -> str:
    """The host address a container port is published on."""
    return "http://" + docker("port", name, f"{port}/tcp").splitlines()[0]


def wait_for(
    check: Callable[[], Any], timeout: float = 60, step: float = 1, what: str = ""
) -> Any:
    """Poll until check returns something truthy and return it."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            if result := check():
                return result
        except OSError, RuntimeError, ServiceError, KeyError, ValueError:
            pass
        if time.monotonic() > deadline:
            raise TimeoutError(f"gave up after {timeout}s waiting for {what or check}")
        time.sleep(step)


class Radicale:
    """Radicale that takes any login, reached as dav.example.com inside the network."""

    inside = "http://dav.example.com:5232/"

    def __init__(self, prefix: str, network: str, image: str = RADICALE_IMAGE) -> None:
        self.name = f"{prefix}-dav"
        docker(
            "run", "-d", "--name", self.name, "--network", network,
            "--network-alias", "dav.example.com", "-p", "127.0.0.1::5232", image,
        )  # fmt: skip
        self.url = published(self.name, 5232) + "/"
        wait_for(lambda: urllib.request.urlopen(self.url, timeout=5), what="Radicale")

    def client(self, username: str = USERNAME) -> DAVClient:
        """A caldav client on the host, for what another app writes to the server."""
        return DAVClient(
            url=self.url, username=username, password=PASSWORD, require_tls=False
        )

    def make_calendar(
        self, slug: str, name: str, components: tuple[str, ...] = ("VEVENT", "VTODO")
    ) -> Calendar:
        """Create a calendar the way another app would."""
        return (
            self.client()
            .principal()
            .make_calendar(
                name=name, cal_id=slug, supported_calendar_component_set=components
            )
        )

    def calendar(self, slug: str) -> Calendar:
        """A calendar of the account by its slug."""
        return self.client().calendar(url=f"{self.url}{USERNAME}/{slug}/")

    def logs(self) -> str:
        """Everything Radicale logged."""
        return container_logs(self.name)


class HomeAssistant:
    """A Home Assistant container, onboarded, with the code under test installed."""

    def __init__(
        self, prefix: str, network: str, image: str = "", code: Path = CODE
    ) -> None:
        self.name = f"{prefix}-ha"
        image = image or os.environ.get("HA_IMAGE") or pinned_image()
        docker(
            "create", "--name", self.name, "--security-opt", "label=disable",
            "--network", network, "-p", "127.0.0.1::8123", image,
        )  # fmt: skip
        self.install(code)
        docker("start", self.name)
        self.url = published(self.name, 8123)
        self.token = ""
        wait_for(lambda: self._open("GET", "/api/onboarding"), 180, 2, "onboarding")
        self._onboard()

    def install(self, code: Path) -> None:
        """Copy a custom_components folder holding ha_caldav into the container."""
        docker("cp", f"{code}/.", f"{self.name}:/config/custom_components/")

    def _open(self, method: str, path: str, body: Any = None, form: bool = False):
        data = None
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if body is not None:
            data = body.encode() if form else json.dumps(body).encode()
            if not form:
                headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.url + path, data=data, method=method, headers=headers
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}

    def _onboard(self) -> None:
        code = self._open(
            "POST",
            "/api/onboarding/users",
            {
                "client_id": CLIENT_ID,
                "name": "Jane",
                "username": USERNAME,
                "password": PASSWORD,
                "language": "en",
            },
        )["auth_code"]
        self.token = self._open(
            "POST",
            "/auth/token",
            f"grant_type=authorization_code&code={code}&client_id={CLIENT_ID}",
            form=True,
        )["access_token"]
        self._open("POST", "/api/onboarding/core_config", {})
        self._open("POST", "/api/onboarding/analytics", {})
        self._open(
            "POST",
            "/api/onboarding/integration",
            {"client_id": CLIENT_ID, "redirect_uri": CLIENT_ID},
        )

    def get(self, path: str) -> Any:
        """GET from the REST API."""
        return self._open("GET", path)

    def post(self, path: str, body: Any = None) -> Any:
        """POST to the REST API."""
        return self._open("POST", path, {} if body is None else body)

    def ws(self, *commands: dict) -> list[dict]:
        """Send websocket commands and return the result messages, in order."""
        out = docker(
            "exec", "-i", self.name, "python3", "-c", WEBSOCKET, self.token,
            stdin=json.dumps(list(commands)) + "\n",
        )  # fmt: skip
        return json.loads(out)

    def ws_result(self, command: dict) -> Any:
        """Send one websocket command and return its result, raising on an error."""
        message = self.ws(command)[0]
        if not message["success"]:
            raise ServiceError(message["error"]["message"])
        return message["result"]

    def call(self, action: str, data: dict | None = None, response: bool = False):
        """Run an action as an automation would, raising ServiceError if refused."""
        domain, service = action.split(".")
        command = {
            "type": "call_service",
            "domain": domain,
            "service": service,
            "service_data": data or {},
        }
        if response:
            command["return_response"] = True
        result = self.ws_result(command)
        return result.get("response") if response else None

    def template(self, text: str) -> str:
        """Render a template."""
        request = urllib.request.Request(
            self.url + "/api/template",
            data=json.dumps({"template": text}).encode(),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read().decode()

    def state(self, entity_id: str) -> dict | None:
        """The state object of an entity, or None if there is none."""
        try:
            return self.get(f"/api/states/{entity_id}")
        except urllib.error.HTTPError as err:
            if err.code == 404:
                return None
            raise

    def entities(self, domain: str = "ha_caldav") -> list[str]:
        """The entities an integration has in the registry."""
        entries = self.ws_result({"type": "config/entity_registry/list"})
        return sorted(e["entity_id"] for e in entries if e["platform"] == domain)

    def set_time_zone(self, time_zone: str) -> None:
        """Set the time zone of Home Assistant."""
        self.ws_result({"type": "config/core/update", "time_zone": time_zone})

    def add_entry(
        self,
        url: str = Radicale.inside,
        username: str = USERNAME,
        password: str = PASSWORD,
        handler: str = "ha_caldav",
    ) -> str:
        """Set up an account and wait until it is loaded, returning its entry id."""
        flow = self.post("/api/config/config_entries/flow", {"handler": handler})
        result = self.post(
            f"/api/config/config_entries/flow/{flow['flow_id']}",
            {
                "url": url,
                "username": username,
                "password": password,
                "verify_ssl": True,
            },
        )
        assert result["type"] == "create_entry", result
        entry_id = result["result"]["entry_id"]
        wait_for(lambda: self.entry_state(entry_id) == "loaded", 120, what="entry")
        return entry_id

    def entry_state(self, entry_id: str) -> str:
        """The state of a config entry, such as loaded or setup_retry."""
        for entry in self.get("/api/config/config_entries/entry"):
            if entry["entry_id"] == entry_id:
                return entry["state"]
        return "missing"

    def set_options(self, entry_id: str, step: str, data: dict) -> dict:
        """Go through one step of the options menu and return the result."""
        flow = self.post(
            "/api/config/config_entries/options/flow", {"handler": entry_id}
        )
        path = f"/api/config/config_entries/options/flow/{flow['flow_id']}"
        self.post(path, {"next_step_id": step})
        return self.post(path, data)

    def wait_until_up(self) -> None:
        """Wait until the API answers again after a start or restart."""
        wait_for(lambda: self.get("/api/config"), 180, 2, "Home Assistant")

    def restart(self, code: Path | None = None) -> None:
        """Restart the container, with other code installed first if given."""
        docker("stop", "--timeout", "60", self.name)
        if code is not None:
            self.install(code)
        docker("start", self.name)
        self.url = published(self.name, 8123)
        self.wait_until_up()

    def logs(self) -> str:
        """Everything Home Assistant logged."""
        return container_logs(self.name)

    def problems(self, *refused: str) -> list[str]:
        """Log lines with an error or a traceback, but for the refusals named."""
        return [
            line
            for line in self.logs().splitlines()
            if ("ERROR" in line or "Traceback" in line)
            and "custom integration" not in line
            and not ("websocket_api" in line and any(text in line for text in refused))
        ]
