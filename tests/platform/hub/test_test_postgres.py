"""The superuser connection of the hub's test PostgreSQL (`AGENT_HUB_TEST_POSTGRES`): the hub test server
(`scripts/hub_test_server.py`) and the fixtures of `tests/platform/hub/conftest.py` refuse a missing variable with a
hint to the runbook that sets it up, refuse a socket host and return the parameters of a TCP connection string."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from tests.platform.hub import conftest as hub_conftest

REPO_ROOT = Path(__file__).resolve().parents[3]
RUNBOOK = "docs/platform/runbooks/local-development-and-tests.md"
TCP = "postgresql://postgres:postgres@127.0.0.1:55432/postgres"


def script(name: str) -> ModuleType:
    """A module of `scripts/` (no package), registered under its name like `test_volume_cache.script`."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_the_runbook_of_the_hint_exists() -> None:
    assert (REPO_ROOT / RUNBOOK).is_file()


@pytest.mark.parametrize("environ", [{}, {"AGENT_HUB_TEST_POSTGRES": ""}])
def test_the_hub_test_server_names_the_runbook_without_the_variable(environ: dict[str, str]) -> None:
    with pytest.raises(SystemExit) as refused:
        script("hub_test_server").admin_params(environ)
    assert str(refused.value) == f"AGENT_HUB_TEST_POSTGRES is not set ({RUNBOOK})"


def test_the_hub_test_server_refuses_a_socket_host() -> None:
    with pytest.raises(SystemExit) as refused:
        script("hub_test_server").admin_params({"AGENT_HUB_TEST_POSTGRES": "host=/tmp dbname=postgres"})
    assert str(refused.value) == "AGENT_HUB_TEST_POSTGRES must name a TCP host"


def test_the_hub_test_server_returns_the_parameters_of_a_tcp_host() -> None:
    params = script("hub_test_server").admin_params({"AGENT_HUB_TEST_POSTGRES": TCP})
    assert params == {
        "user": "postgres",
        "password": "postgres",
        "host": "127.0.0.1",
        "port": "55432",
        "dbname": "postgres",
    }


def test_the_hub_fixtures_name_the_runbook_without_the_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_HUB_TEST_POSTGRES", raising=False)
    with pytest.raises(pytest.fail.Exception) as failed:
        hub_conftest.admin_params()
    assert str(failed.value) == (
        "AGENT_HUB_TEST_POSTGRES is not set: the hub tests need the connection string of a superuser on a "
        f"throwaway local PostgreSQL 16 or later ({RUNBOOK})"
    )


def test_the_hub_fixtures_refuse_a_socket_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_HUB_TEST_POSTGRES", "host=/tmp dbname=postgres")
    with pytest.raises(pytest.fail.Exception) as failed:
        hub_conftest.admin_params()
    assert str(failed.value) == "AGENT_HUB_TEST_POSTGRES must name a TCP host"


def test_the_hub_fixtures_return_the_parameters_of_a_tcp_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_HUB_TEST_POSTGRES", TCP)
    assert hub_conftest.admin_params()["host"] == "127.0.0.1"
