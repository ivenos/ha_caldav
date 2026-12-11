"""Fixtures that start the containers of an end-to-end test and remove them."""

from collections.abc import Iterator
import secrets

import pytest

from tests.e2e.harness import (
    HomeAssistant,
    Radicale,
    container_logs,
    docker,
    enable_sockets,
)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    """Keep each phase's report on the test, so a fixture can tell a failure."""
    report = yield
    setattr(item, f"report_{report.when}", report)
    return report


@pytest.fixture(autouse=True)
def sockets():
    """Open the sockets the containers are reached on."""
    enable_sockets()
    return


@pytest.fixture
def prefix(request) -> Iterator[str]:
    """A name for this test's containers and network, removed afterwards."""
    name = f"ha-caldav-e2e-{secrets.token_hex(3)}"
    docker("network", "create", name)
    yield name
    containers = docker("ps", "-aq", "--filter", f"name=^{name}-").split()
    call = getattr(request.node, "report_call", None)
    if call is not None and call.failed:
        for container in containers:
            print(f"--- {container} ---")
            print("\n".join(container_logs(container).splitlines()[-80:]))
    if containers:
        docker("rm", "-fv", *containers, check=False)
    docker("network", "rm", name, check=False)


@pytest.fixture
def radicale(prefix) -> Radicale:
    """Radicale with an empty account jane."""
    return Radicale(prefix, prefix)


@pytest.fixture
def home_assistant(prefix, radicale) -> HomeAssistant:
    """Home Assistant onboarded with the code under test, no account set up yet."""
    return HomeAssistant(prefix, prefix)
