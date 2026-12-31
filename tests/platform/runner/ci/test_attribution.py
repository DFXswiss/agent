"""The controller's configuration, the checks of `.agent/ci.json` and the chain pull request -> task -> workgroup
(spec 16 section 18.1, decisions D-12 and D-13)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from agent_hub.sessions import run_lifetime
from agent_runner import vm_size
from agent_runner.ci.area import Owner
from agent_runner.ci.attribution import Attribution, Refusal, attribute, release_attribution
from agent_runner.ci.definition import (
    MAX_BYTES,
    MAX_CHECKS,
    TIMEOUT_MAX,
    Check,
    DefinitionError,
    deprecated,
    stamped,
)
from agent_runner.ci.definition import parse as parse_checks
from agent_runner.ci.repos import ConfigError, branch_name, load, parse, repo_name

from .kit import FIXED, PR_OWNER, REPO, SIZES, config, config_data, write_config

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
        (config_data(repositories=[_repo(repo="no-slash")]), "/repositories/0/repo"),
        (config_data(repositories=[_repo(repo="o/..")]), "/repositories/0/repo"),
        (config_data(repositories=[_repo(repo="")]), "/repositories/0/repo"),
        (config_data(repositories=[_repo(task_id="not-a-uuid")]), "/repositories/0/task_id"),
        (config_data(repositories=[_repo(), _repo(repo=REPO.upper())]), "/repositories/1/repo"),
        (config_data(app={"client_id": "bad id", "key_file": "/k"}), "/app/client_id"),
        # the App's numeric ID (ADR-1051: the key of its JWT's gate) is a positive integer
        (config_data(app={"key_file": "/k", "app_id": 0}), "/app/app_id"),
        (config_data(app={"key_file": "/k", "app_id": True}), "/app/app_id"),
        (config_data(app={"key_file": "/k", "app_id": "4242"}), "/app/app_id"),
        (config_data(repositories=[_repo(releases="develop>main")]), "/repositories/0/releases"),
        (config_data(repositories=[_repo(releases=["develop>main"])]), "/repositories/0/releases/0"),
        (config_data(repositories=[_repo(releases=[{"head": "develop"}])]), "/repositories/0/releases/0"),
        (
            config_data(repositories=[_repo(releases=[{"head": "a", "base": "b", "x": 1}])]),
            "/repositories/0/releases/0",
        ),
        (config_data(repositories=[_repo(releases=[{"head": "main", "base": "main"}])]), "/repositories/0/releases/0"),
        (
            config_data(repositories=[_repo(releases=[{"head": "dev elop", "base": "main"}])]),
            "/repositories/0/releases/0",
        ),
        (config_data(repositories=[_repo(releases=[{"head": "develop", "base": 5}])]), "/repositories/0/releases/0"),
        (
            config_data(repositories=[_repo(releases=[{"head": "develop", "base": "main"}] * 2)]),
            "/repositories/0/releases/1",
        ),
        (config_data(repositories=[_repo(statuses="all")]), "/repositories/0/statuses"),
        (config_data(repositories=[_repo(statuses=None)]), "/repositories/0/statuses"),
    ],
)
def test_a_configuration_that_does_not_fit_is_refused(data: Any, pointer: str) -> None:
    with pytest.raises(ConfigError) as refused:
        parse(data)
    assert refused.value.pointer == pointer


@pytest.mark.parametrize("size", ["standard", "large", "xlarge", "huge", 4])
def test_the_former_size_of_a_repository_is_ignored_with_a_warning(size: object) -> None:
    """The repository's default size of its checks is gone (each check names its `cpus`): a device file that still
    names it keeps running, and the controller logs the warning at its start."""
    found = parse(config_data(repositories=[_repo(size=size)]))
    assert not hasattr(found.repositories[0], "size")
    assert found.warnings == ("/repositories/0/size ignored: each check of .agent/ci.json names its cpus",)
    assert parse(config_data()).warnings == ()


def test_an_unreadable_configuration_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load(tmp_path / "missing.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    with pytest.raises(ConfigError):
        load(broken)


def test_the_statuses_setting_of_a_repository() -> None:
    """Which commit statuses a repository's heads get (`repos.STATUS_MODES`): `both` while nothing is set, so a branch
    rule that requires `agent/<name>` keeps working until the repository is switched to `aggregate`."""
    default = parse(config_data()).repositories[0]
    assert (default.statuses, default.per_check, default.aggregated) == ("both", True, True)
    checks = parse(config_data(repositories=[_repo(statuses="checks")])).repositories[0]
    assert (checks.statuses, checks.per_check, checks.aggregated) == ("checks", True, False)
    only = parse(config_data(repositories=[_repo(statuses="aggregate")])).repositories[0]
    assert (only.statuses, only.per_check, only.aggregated) == ("aggregate", False, True)


def test_repository_names() -> None:
    assert repo_name("Example-Org/repo.name_1") == "Example-Org/repo.name_1"
    for bad in (5, "no-slash", "o/..", "o/.", "bad owner/x", "o/bad name"):
        assert repo_name(bad) is None


def test_release_rules_and_their_branch_names() -> None:
    """The release rules of a repository (extension of D-12, spec 16 section 18.2) with strict branch names."""
    rules = [{"head": "develop", "base": "main"}, {"head": "release/2026.12", "base": "main"}]
    repository = parse(config_data(repositories=[_repo(releases=rules)])).repositories[0]
    assert repository.releases == (("develop", "main"), ("release/2026.12", "main"))
    assert parse(config_data()).repositories[0].releases == ()
    assert repository.release("develop", "main", True)
    assert not repository.release("develop", "main", False)  # a fork
    assert not repository.release("Develop", "main", True)  # branch names are exact
    assert not repository.release("main", "develop", True)
    assert not repository.release(None, "main", True)
    assert branch_name("feature/x-1_2.3") == "feature/x-1_2.3"
    for bad in (5, "", "-x", "a b", "a..b", "a/", "/a", "a//b", "a.", "x.lock", "a~b", "a^b", "a:b", "x" * 101, "é"):
        assert branch_name(bad) is None, bad


def test_the_release_rule_attributes_to_the_fixed_task() -> None:
    rules = [{"head": "develop", "base": "main"}]
    repository = parse(config_data(repositories=[_repo(releases=rules)])).repositories[0]
    found = release_attribution(repository, 9, "develop", "main", True)
    assert found == Attribution(FIXED, 9, "repository_task")
    assert found is not None
    assert found.release
    assert not Attribution(PR_OWNER, 7).release
    assert release_attribution(repository, 9, "develop", "main", False) is None
    assert release_attribution(repository, 9, "feature", "main", True) is None


# -- the checks of a repository --------------------------------------------------------------------------------------


def _document(*checks: Any, **extra: Any) -> bytes:
    return json.dumps({"checks": list(checks), **extra}).encode()


def test_the_checks_are_read_with_their_defaults() -> None:
    found = parse_checks(
        _document(
            {"name": "lint", "command": "make lint", "cpus": 2},
            {"name": "unit", "command": "pytest", "cpus": 8, "timeout_seconds": 5280, "cwd": "service/api"},
        )
    )
    assert found == (
        Check("lint", "make lint", 2, 3600, "."),
        Check("unit", "pytest", 8, 5280, "service/api"),
    )
    assert found[0].context == "agent/lint"


@pytest.mark.parametrize("timeout", [5281, 5400, 21600])
def test_a_former_time_limit_is_read_as_the_work_time_of_the_vm(timeout: int) -> None:
    """ADR-1849, addendum of 2026-12-27: a value that was valid before the limit of 5280 may still stand on a base
    branch, so it is read as 5280 and named by the deprecation notice."""
    [check] = parse_checks(_document({**A, "timeout_seconds": timeout}))
    assert (check.timeout_seconds, check.former_timeout) == (5280, timeout)
    assert deprecated((check,)) == (
        f".agent/ci.json: check a asks for timeout_seconds {timeout}, read as 5280, the work time of a CI VM"
        " (ADR-1849)",
    )
    [most] = parse_checks(_document({**A, "timeout_seconds": 5280}))
    assert (most.timeout_seconds, most.former_timeout, deprecated((most,))) == (5280, None, ())


@pytest.mark.parametrize("timeout", [21601, 86400])
def test_a_time_limit_that_was_never_valid_is_refused_with_the_limit(timeout: int) -> None:
    """ADR-1849: a CI VM lives 90 minutes from its allocation, the last 2 minutes kept for the output and the deletion,
    so a check may ask for at most 5280 s; more than the former maximum of 21600 makes the definition invalid with a
    status that names the limit."""
    with pytest.raises(DefinitionError) as refused:
        parse_checks(_document({**A, "timeout_seconds": timeout}))
    assert refused.value.pointer == "/checks/0/timeout_seconds"
    assert (refused.value.code, refused.value.message) == (None, None)
    assert str(refused.value) == (
        ".agent/ci.json invalid at /checks/0/timeout_seconds: timeout_seconds above 5280, the work time of a CI VM"
        " (ADR-1849)"
    )
    assert len(stamped("0123456789ab", str(refused.value))) <= 140  # the status of the definition keeps 140


def test_the_most_a_check_asks_for_is_the_hub_s_work_time_of_a_vm() -> None:
    """The literal of the definition is the hub's value (`run_lifetime.TIMEOUT_MAX_SECONDS`), not one of its own."""
    assert TIMEOUT_MAX == run_lifetime.TIMEOUT_MAX_SECONDS == 5280


@pytest.mark.parametrize("cpus", SIZES)
def test_every_one_of_the_twelve_sizes_is_a_check_s_cpus(cpus: int) -> None:
    """A VM size is the number of CPU cores (owner rule of 2026-12-14): every size of the catalogue is taken."""
    assert parse_checks(_document({"name": "a", "command": "x", "cpus": cpus}))[0].cpus == cpus


A = {"name": "a", "command": "x", "cpus": 4}


def test_a_check_of_16_cores_is_read_without_a_class_and_refused_only_by_the_class() -> None:
    """Review 2 of 856ae74 (ADR-1085 D10): the controller and the merge gate read the definition for no particular
    device, so a size of any class passes - 16 cores, a size of M5 only; a class given (the
    runner) refuses what its table does not offer."""
    [check] = parse_checks(_document({**A, "cpus": 16}))
    assert check.cpus == 16
    assert parse_checks(_document({**A, "cpus": 16}), vm_size.M5)[0].cpus == 16
    with pytest.raises(DefinitionError) as refused:
        parse_checks(_document({**A, "cpus": 16}), vm_size.M6)
    assert refused.value.message == vm_size.message("cores not offered on class M6: 16 (offered: 1, 2, 4, 8, 12)")


@pytest.mark.parametrize(("name", "cpus"), [("standard", 4), ("large", 8), ("xlarge", 12)])
def test_a_former_size_name_alone_is_read_during_the_transition(name: str, cpus: int) -> None:
    """ADR-1085 D10: a check that names only a former size is read (in the class sold here; the runner reads the name
    by its device's class) and named by the deprecation notice."""
    [check] = parse_checks(_document({"name": "a", "command": "x", "size": name}))
    assert (check.size, check.cpus) == (name, cpus)
    assert deprecated((check,)) == (
        f".agent/ci.json: check a names the former size {name}; size names are deprecated, name cpus",
    )
    assert deprecated(parse_checks(_document(A))) == ()


@pytest.mark.parametrize(
    ("check", "pointer", "reason"),
    [
        ({"name": "a", "command": "x"}, "/checks/0/cpus", "cores missing"),  # no default, also not the repository's
        ({**A, "cpus": None}, "/checks/0/cpus", "cores missing"),
        # the definition is read for no particular device: a size of any class passes, the reason names no class
        ({**A, "cpus": 0}, "/checks/0/cpus", "cores not offered: 0"),
        ({**A, "cpus": 13}, "/checks/0/cpus", "cores not offered: 13"),
        ({**A, "cpus": -4}, "/checks/0/cpus", "cores not offered: -4"),
        ({**A, "cpus": True}, "/checks/0/cpus", "cores not offered: True"),
        ({**A, "cpus": "4"}, "/checks/0/cpus", "cores not offered: 4"),
        ({**A, "cpus": 4.0}, "/checks/0/cpus", "cores not offered: 4.0"),
        ({**A, "cpus": 3}, "/checks/0/cpus", "cores not offered: 3"),
        # a former size name next to `cpus`, or one that never was a size, is refused (ADR-1085 D10)
        ({**A, "size": "large"}, "/checks/0/size", "size names are gone: large"),
        ({"name": "a", "command": "x", "size": "huge"}, "/checks/0/size", "size names are gone: huge"),
        ({"name": "a", "command": "x", "size": 8}, "/checks/0/size", "size names are gone: 8"),
    ],
)
def test_a_check_without_its_cores_is_refused_vm_size_invalid(check: dict[str, Any], pointer: str, reason: str) -> None:
    with pytest.raises(DefinitionError) as refused:
        parse_checks(_document(check))
    assert (refused.value.pointer, refused.value.code) == (pointer, "vm_size_invalid")
    assert refused.value.message is not None
    assert refused.value.message == vm_size.message(reason)  # the fixed sentence as `vm_size` words it, then why
    # the status of the definition keeps 140 characters: the code and the short reason, the whole message in the log
    assert str(refused.value) == f".agent/ci.json invalid at {pointer}: vm_size_invalid, {reason}"


@pytest.mark.parametrize(
    ("raw", "pointer"),
    [
        (b"{", ""),
        (b" " * (MAX_BYTES + 1), ""),
        (b"[]", "/checks"),
        (_document(), "/checks"),
        (json.dumps({"checks": "x"}).encode(), "/checks"),
        (_document(*({"name": f"c{n}", "command": "x", "cpus": 4} for n in range(MAX_CHECKS + 1))), "/checks"),
        (_document("x"), "/checks/0"),
        (_document({**A, "runs-on": "ubuntu"}), "/checks/0"),
        (_document({**A, "name": "Bad"}), "/checks/0/name"),
        (_document({**A, "name": 5}), "/checks/0/name"),
        (_document({**A, "name": "ci"}), "/checks/0/name"),  # `agent/ci` is the aggregate
        (_document({**A, "command": ""}), "/checks/0/command"),
        (_document({**A, "command": "a\x00b"}), "/checks/0/command"),
        (_document({**A, "command": "x" * 4097}), "/checks/0/command"),
        (_document({**A, "timeout_seconds": 59}), "/checks/0/timeout_seconds"),
        (_document({**A, "timeout_seconds": True}), "/checks/0/timeout_seconds"),
        (_document({**A, "cwd": "/abs"}), "/checks/0/cwd"),
        (_document({**A, "cwd": "a/../b"}), "/checks/0/cwd"),
        (_document({**A, "cwd": 5}), "/checks/0/cwd"),
        (_document(A, {**A, "command": "y"}), "/checks/1/name"),
    ],
)
def test_a_definition_that_does_not_fit_is_refused(raw: bytes, pointer: str) -> None:
    with pytest.raises(DefinitionError) as refused:
        parse_checks(raw)
    assert refused.value.pointer == pointer
    assert (refused.value.code, refused.value.message) == (None, None)
    assert str(refused.value) == f".agent/ci.json invalid at {pointer or '/'}"


# -- attribution -----------------------------------------------------------------------------------------------------


class Pulls:
    def __init__(self, known: dict[int, Owner]) -> None:
        self.known = known
        self.asked: list[tuple[str, int]] = []
        self.ids: list[int | None] = []

    async def find(self, repo: str, number: int, pull_id: int | None = None) -> Owner | None:
        self.asked.append((repo, number))
        self.ids.append(pull_id)
        return self.known.get(number)


def test_a_pull_request_belongs_to_the_task_of_the_session_that_created_it() -> None:
    pulls = Pulls({7: PR_OWNER})
    assert asyncio.run(attribute(REPO.upper(), 7, config(), pulls)) == Attribution(PR_OWNER, 7)
    assert pulls.asked == [(REPO, 7)]
    assert asyncio.run(attribute(REPO, 7, config(), pulls, 6169217407)) == Attribution(PR_OWNER, 7)
    assert pulls.ids == [None, 6169217407]  # GitHub's ID of the pull request goes on to the runner where known


def test_a_pull_request_a_person_opened_is_not_checked() -> None:
    assert asyncio.run(attribute(REPO, 7, config(), Pulls({}))) == Refusal("pull_request_not_from_agent")


def test_a_repository_that_is_not_served_is_not_checked() -> None:
    pulls = Pulls({7: PR_OWNER})
    assert asyncio.run(attribute("example-org/other", 7, config(), pulls)) == Refusal("repository_not_served")
    assert pulls.asked == []
