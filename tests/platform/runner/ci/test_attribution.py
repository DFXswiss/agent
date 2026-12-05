"""The controller's configuration, the checks of `.agent/ci.json` and the chain pull request -> task -> workgroup
(spec 16 section 18.1, decisions D-12 and D-13)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci.area import Owner
from agent_runner.ci.attribution import Attribution, Refusal, attribute
from agent_runner.ci.definition import MAX_BYTES, MAX_CHECKS, Check, DefinitionError
from agent_runner.ci.definition import parse as parse_checks
from agent_runner.ci.repos import ConfigError, load, parse, repo_name

from .kit import PR_OWNER, REPO, config, config_data, write_config

# -- configuration ---------------------------------------------------------------------------------------------------


def test_the_configuration_is_read(tmp_path: Path) -> None:
    loaded = load(write_config(tmp_path / "ci.json", poll_seconds=30, task_url="https://agent.test/tasks/{task_id}"))
    assert loaded.client_id == "Iv23-test"
    assert loaded.api_url == "https://api.github.test"
    assert (loaded.socket, loaded.spool) == (Path("/nonexistent/ci.sock"), Path("/nonexistent/spool"))
    assert loaded.poll_seconds == 30
    assert loaded.link("t1") == "https://agent.test/tasks/t1"
    assert loaded.repository("EXAMPLE-ORG/Example-Repo") is loaded.repositories[0]
    assert loaded.repository("example-org/other") is None
    assert loaded.repositories[0].owner == "example-org"
    defaults = parse({k: v for k, v in config_data().items() if k != "api_url"})
    assert defaults.api_url == "https://api.github.com"
    assert defaults.poll_seconds == 60
    assert defaults.link("t1") is None
    same_org = parse(config_data(repositories=[_repo(), _repo(repo="Example-Org/second")]))
    assert same_org.organisations == ["example-org"]
    assert same_org.ready
    local = parse(config_data(api_url="http://127.0.0.1:8080/"))
    assert local.api_url == "http://127.0.0.1:8080"


def test_before_the_setup_the_controller_is_not_ready() -> None:
    entry = {k: v for k, v in _repo().items() if k != "installation_id"}
    found = parse(config_data(app={"key_file": "/k"}, repositories=[entry]))
    assert found.client_id is None
    assert found.repositories[0].installation_id is None
    assert not found.ready


def _repo(**changes: Any) -> dict[str, Any]:
    entry = dict(config_data()["repositories"][0])
    entry.update(changes)
    return entry


@pytest.mark.parametrize(
    ("data", "pointer"),
    [
        ([], ""),
        (config_data(app=None), "/app"),
        (config_data(api_url="ftp://x"), "/api_url"),
        (config_data(api_url=5), "/api_url"),
        (config_data(poll_seconds=5), "/poll_seconds"),
        (config_data(poll_seconds=True), "/poll_seconds"),
        (config_data(task_url="http://plain"), "/task_url"),
        (config_data(task_url=5), "/task_url"),
        (config_data(socket="relative.sock"), "/socket"),
        (config_data(spool=""), "/spool"),
        (config_data(repositories=[]), "/repositories"),
        (config_data(repositories=[5]), "/repositories/0"),
        (config_data(repositories=[_repo(installation_id=0)]), "/repositories/0/installation_id"),
        (config_data(repositories=[_repo(installation_id=True)]), "/repositories/0/installation_id"),
        (config_data(repositories=[_repo(size="huge")]), "/repositories/0/size"),
        (config_data(repositories=[_repo(repo="no-slash")]), "/repositories/0/repo"),
        (config_data(repositories=[_repo(repo="o/..")]), "/repositories/0/repo"),
        (config_data(repositories=[_repo(repo="")]), "/repositories/0/repo"),
        (config_data(repositories=[_repo(task_id="not-a-uuid")]), "/repositories/0/task_id"),
        (config_data(repositories=[_repo(), _repo(repo=REPO.upper())]), "/repositories/1/repo"),
        (config_data(app={"client_id": "bad id", "key_file": "/k"}), "/app/client_id"),
    ],
)
def test_a_configuration_that_does_not_fit_is_refused(data: Any, pointer: str) -> None:
    with pytest.raises(ConfigError) as refused:
        parse(data)
    assert refused.value.pointer == pointer


def test_an_unreadable_configuration_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load(tmp_path / "missing.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    with pytest.raises(ConfigError):
        load(broken)


def test_repository_names() -> None:
    assert repo_name("Example-Org/repo.name_1") == "Example-Org/repo.name_1"
    for bad in (5, "no-slash", "o/..", "o/.", "bad owner/x", "o/bad name"):
        assert repo_name(bad) is None


# -- the checks of a repository --------------------------------------------------------------------------------------


def _document(*checks: Any, **extra: Any) -> bytes:
    return json.dumps({"checks": list(checks), **extra}).encode()


def test_the_checks_are_read_with_their_defaults() -> None:
    found = parse_checks(
        _document(
            {"name": "lint", "command": "make lint"},
            {"name": "unit", "command": "pytest", "size": "large", "timeout_seconds": 7200, "cwd": "service/api"},
        ),
        default_size="xlarge",
    )
    assert found == (
        Check("lint", "make lint", "xlarge", 3600, "."),
        Check("unit", "pytest", "large", 7200, "service/api"),
    )
    assert found[0].context == "agent/lint"
    assert parse_checks(_document({"name": "a", "command": "x"}))[0].size == "standard"


@pytest.mark.parametrize(
    ("raw", "pointer"),
    [
        (b"{", ""),
        (b" " * (MAX_BYTES + 1), ""),
        (b"[]", "/checks"),
        (_document(), "/checks"),
        (json.dumps({"checks": "x"}).encode(), "/checks"),
        (_document(*({"name": f"c{n}", "command": "x"} for n in range(MAX_CHECKS + 1))), "/checks"),
        (_document("x"), "/checks/0"),
        (_document({"name": "a", "command": "x", "runs-on": "ubuntu"}), "/checks/0"),
        (_document({"name": "Bad", "command": "x"}), "/checks/0/name"),
        (_document({"name": 5, "command": "x"}), "/checks/0/name"),
        (_document({"name": "a", "command": ""}), "/checks/0/command"),
        (_document({"name": "a", "command": "a\x00b"}), "/checks/0/command"),
        (_document({"name": "a", "command": "x" * 4097}), "/checks/0/command"),
        (_document({"name": "a", "command": "x", "size": "huge"}), "/checks/0/size"),
        (_document({"name": "a", "command": "x", "timeout_seconds": 59}), "/checks/0/timeout_seconds"),
        (_document({"name": "a", "command": "x", "timeout_seconds": True}), "/checks/0/timeout_seconds"),
        (_document({"name": "a", "command": "x", "cwd": "/abs"}), "/checks/0/cwd"),
        (_document({"name": "a", "command": "x", "cwd": "a/../b"}), "/checks/0/cwd"),
        (_document({"name": "a", "command": "x", "cwd": 5}), "/checks/0/cwd"),
        (_document({"name": "a", "command": "x"}, {"name": "a", "command": "y"}), "/checks/1/name"),
    ],
)
def test_a_definition_that_does_not_fit_is_refused(raw: bytes, pointer: str) -> None:
    with pytest.raises(DefinitionError) as refused:
        parse_checks(raw)
    assert refused.value.pointer == pointer
    assert str(refused.value) == f".agent/ci.json invalid at {pointer or '/'}"


# -- attribution -----------------------------------------------------------------------------------------------------


class Pulls:
    def __init__(self, known: dict[int, Owner]) -> None:
        self.known = known
        self.asked: list[tuple[str, int]] = []

    async def find(self, repo: str, number: int) -> Owner | None:
        self.asked.append((repo, number))
        return self.known.get(number)


def test_a_pull_request_belongs_to_the_task_of_the_session_that_created_it() -> None:
    pulls = Pulls({7: PR_OWNER})
    assert asyncio.run(attribute(REPO.upper(), 7, config(), pulls)) == Attribution(PR_OWNER, 7)
    assert pulls.asked == [(REPO, 7)]


def test_a_pull_request_a_person_opened_is_not_checked() -> None:
    assert asyncio.run(attribute(REPO, 7, config(), Pulls({}))) == Refusal("pull_request_not_from_agent")


def test_a_repository_that_is_not_served_is_not_checked() -> None:
    pulls = Pulls({7: PR_OWNER})
    assert asyncio.run(attribute("example-org/other", 7, config(), pulls)) == Refusal("repository_not_served")
    assert pulls.asked == []
