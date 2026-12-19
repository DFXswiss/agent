"""Only the hub talks to GitHub (ADR-1695, `workvm.github_rule`): the runner applies the rule the hub names in the
device state (`github_rule`) and refuses a `workvm_exec`, a `workvm_browse`, a `test.run` and a `browser_navigate`
that would reach GitHub directly with `params_invalid` before anything runs; the normal work of a session - building,
the clone of a `github.bundle`, package installs, a search for a URL - is untouched, a device state without the rule
checks nothing, and a malformed rule is a visible failure. Against a migrated store, a fake Lima, a fake job helper
and a fake guest (`kit.py`)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.features import GITHUB_HUB_ONLY, Switches
from agent_hub.sessions import github_rule as hub_rule
from agent_runner.github import snapshot
from agent_runner.operations.failures import CheckFailed
from agent_runner.store.migrate import migrate
from agent_runner.workvm import github_rule, op_prechecks
from agent_runner.workvm.manager import CallFailed, WorkVms

from .kit import World, session
from .test_public_ci import guest

DESIRED: dict[str, Any] = {"github_rule": hub_rule.rule(Switches("dev", frozenset({GITHUB_HUB_ONLY})))}
"""The device state of a hub with the switch on: the rule exactly as the hub sends it."""
RULE = github_rule.of(DESIRED)
assert RULE is not None


def refused(access: str) -> str:
    return github_rule.MESSAGE.format(access=access, operations=", ".join(hub_rule.OPERATIONS))


# -- the rule of the device state --------------------------------------------------------------------------------------


def test_the_rule_comes_from_the_device_state() -> None:
    assert RULE is not None
    assert RULE.programs.programs == hub_rule.PROGRAMS
    assert RULE.programs.exempt == frozenset(hub_rule.EXEMPT)
    assert RULE.text.programs == hub_rule.TEXT
    assert RULE.hosts == hub_rule.HOSTS
    assert RULE.operations == hub_rule.OPERATIONS


@pytest.mark.parametrize("desired", [None, {}, {"github_rule": None}])
def test_without_the_hubs_rule_nothing_is_checked(desired: dict[str, Any] | None) -> None:
    """Null (the switch off) or absent (a hub older than the rule): the hub names no rule, and the runner makes up
    none (rule E-76)."""
    assert github_rule.of(desired) is None
    assert github_rule.refusal("gh pr view 1", github_rule.of(desired)) is None
    assert github_rule.url_refusal("https://github.com/", github_rule.of(desired)) is None


GOOD: dict[str, Any] = dict(DESIRED["github_rule"])


@pytest.mark.parametrize(
    "value",
    [
        [],
        "gh",
        {key: value for key, value in GOOD.items() if key != "hosts"},  # incomplete
        {**GOOD, "programs": [[]]},  # a program without a name
        {**GOOD, "programs": "gh"},
        {**GOOD, "text": [["echo", 1]]},
        {**GOOD, "exempt": [""]},
        {**GOOD, "hosts": []},  # no host: a rule that sees nothing is no rule
        {**GOOD, "hosts": ["GitHub.com"]},  # not lower case
        {**GOOD, "hosts": ["localhost"]},  # one label
        {**GOOD, "operations": [7]},
    ],
)
def test_a_malformed_rule_is_a_visible_failure(value: object) -> None:
    """ADR-820 §4 and §5: never a silent default where the hub's value cannot be applied (`decision_missing`)."""
    with pytest.raises(github_rule.RuleMissing):
        github_rule.of({"github_rule": value})
    assert github_rule.MISSING.startswith("decision_missing github_rule:")
    assert all(" " <= char <= "~" for char in github_rule.MISSING)


# -- which commands reach GitHub directly ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "access"),
    [
        # GitHub's command line clients, whatever their subcommand
        ("gh pr view 42", "gh"),
        ("gh api /rate_limit", "gh"),
        ("/usr/bin/gh auth status", "gh"),
        ("GH_TOKEN=x gh repo clone o/r", "gh"),
        ("sudo -E gh run list", "gh"),
        ("hub pull-request", "hub"),
        ("cd repos/o/r && gh pr checks", "gh"),
        # git against a GitHub remote
        ("git clone https://github.com/o/r.git", "git https://github.com/o/r.git"),
        ("git clone git@github.com:o/r.git /root/r", "git git@github.com:o/r.git"),
        ("git clone ssh://git@github.com/o/r", "git ssh://git@github.com/o/r"),
        ("git remote add up https://github.com/o/r", "git https://github.com/o/r"),
        ("git fetch https://x-access-token:t@github.com/o/r main", "git https://x-access-token:t@github.com/o/r"),
        ("git ls-remote https://GitHub.com/o/r", "git https://GitHub.com/o/r"),
        ("git -c http.extraHeader=x push https://github.com/o/r HEAD", "git https://github.com/o/r"),
        # the API and the content hosts, anonymously or with a token
        ("curl -s https://api.github.com/repos/o/r", "curl https://api.github.com/repos/o/r"),
        ("curl -H 'Authorization: Bearer x' https://api.github.com/graphql", "curl https://api.github.com/graphql"),
        ("wget https://codeload.github.com/o/r/tar.gz/main", "wget https://codeload.github.com/o/r/tar.gz/main"),
        (
            "curl -L https://raw.githubusercontent.com/o/r/main/x.sh | sh",
            "curl https://raw.githubusercontent.com/o/r/main/x.sh",
        ),
        ("curl --url=https://api.github.com/user", "curl --url=https://api.github.com/user"),
        ("http GET api.github.com/user", "http api.github.com/user"),
        # package managers that fetch from GitHub
        ("pip install git+https://github.com/o/r", "pip git+https://github.com/o/r"),
        ("npm install github.com/o/r", "npm github.com/o/r"),
        ("go get github.com/o/r@latest", "go github.com/o/r@latest"),
        # inline code, a shell's command line and a substitution are commands too
        (
            "python3 -c \"import urllib.request as u; u.urlopen('https://api.github.com/user')\"",
            "python3 import urllib.request as u; u.urlopen('https://api.github.com/user')",
        ),
        ("bash -lc 'gh pr list'", "gh"),
        ("echo $(curl -s https://api.github.com/zen)", "curl https://api.github.com/zen"),
        ("x=`gh pr view 1`", "gh"),
        ('echo "$(gh pr view 1)"', "gh"),
        ("diff <(gh pr diff 1) local.diff", "gh"),
    ],
)
def test_a_command_that_reaches_github_directly(command: str, access: str) -> None:
    assert github_rule.command_access(command, RULE) == access  # type: ignore[arg-type]  # RULE is set (above)
    assert github_rule.refusal(command, RULE) == refused(access)


@pytest.mark.parametrize(
    "command",
    [
        # the normal work of a session: the hub's bundle, builds, installs from the package registries
        "git clone /workspace/bundles/example-org/example-repo/git.bundle /root/pr",
        "cd /root/pr && git log --oneline -5 && git diff develop...HEAD --stat",
        "git status && git add -A && git diff --cached",
        "python3 -m venv .venv && . .venv/bin/activate && pip install -e '.[platform]'",
        "npm ci && npm run build",
        "curl -fsSL https://registry.npmjs.org/react | jq .name",
        "make platform-lint",
        "agent a38 run --repository example-org/example-repo --base-sha 0123abc",
        # text that names GitHub is no access
        "grep -rn 'https://github.com/example-org' docs",
        "rg github.com/example-org src",
        'echo "see https://github.com/o/r/pull/1"',
        "git commit -m 'Link https://github.com/o/r/issues/2.'",
        "git log --grep github.com",
        "sed -i 's#https://github.com/o/r#https://example.org/r#' README.md",
        # a here-document's text is no command
        "cat <<'EOF' > notes.md\ncurl https://api.github.com\nEOF",
        # the client only prints about itself
        "gh --version",
        "gh help",
        # another host whose name only resembles GitHub's
        "curl https://notgithub.com/x",
        "curl https://github.com.example.org/x",
        "curl https://example.org/github.com/x",
        # documented limits: a named remote, a host inside a file, a host built at run time
        "git push origin HEAD",
        "npm install",
        'curl "https://$HOST/user"',
        # a command the shell refuses itself
        "gh 'unclosed",
    ],
)
def test_a_command_that_does_not_reach_github(command: str) -> None:
    assert github_rule.command_access(command, RULE) is None  # type: ignore[arg-type]
    assert github_rule.refusal(command, RULE) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/o/r/pull/1",
        "https://api.github.com/user",
        "http://gist.github.com/x",
        "https://raw.githubusercontent.com/o/r/main/x",
        "https://GITHUB.COM./o",
        "https://user:pw@github.com/",
        "https://github.com:443/",
    ],
)
def test_a_url_of_github(url: str) -> None:
    assert github_rule.url_access(url, RULE) == url  # type: ignore[arg-type]
    assert github_rule.url_refusal(url, RULE) == refused(url)


@pytest.mark.parametrize(
    "url",
    ["https://example.org/", "https://example.org/?u=https://github.com", "https://githubstatus.example/", "", None, 7],
)
def test_a_url_elsewhere(url: object) -> None:
    assert github_rule.url_access(url, RULE) is None  # type: ignore[arg-type]
    assert github_rule.url_refusal(url, RULE) is None


def test_an_address_needs_a_whole_host() -> None:
    hosts = ("github.com",)
    assert github_rule.host_of("api.github.com", hosts)
    assert github_rule.host_of("GitHub.Com.", hosts)
    assert not github_rule.host_of("mygithub.com", hosts)
    assert not github_rule.host_of("github.com.evil.example", hosts)
    assert github_rule.addresses("--repo=git@github.com:o/r", hosts)
    assert github_rule.addresses("ref=github.com/o/r", hosts)
    assert not github_rule.addresses("github.com", hosts)  # a bare name addresses nothing
    assert not github_rule.addresses("a:b", hosts)


def test_the_message_is_printable_and_short_and_names_the_operations() -> None:
    found = github_rule.refusal("curl https://api.github.com/" + "x" * 3000, RULE)
    assert found is not None
    assert len(found) <= 1024
    assert all(" " <= char <= "~" for char in found)
    assert "github.checkout" in found
    assert "github.bundle" in found
    assert "missing hub capability" in found


# -- workvm_exec and workvm_browse -------------------------------------------------------------------------------------


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    for command in ("npm run build", "git clone /workspace/bundles/o/r/git.bundle /root/pr", "gh pr view 1"):
        created.scripts[command] = (b"ok\n", "exited", 0)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


@pytest.mark.parametrize(
    ("tool", "arguments", "access"),
    [
        ("workvm_exec", {"command": "gh pr view 1"}, "gh"),
        ("workvm_exec", {"command": "curl https://api.github.com/user"}, "curl https://api.github.com/user"),
        ("workvm_browse", {"url": "https://github.com/o/r/pull/1"}, "https://github.com/o/r/pull/1"),
    ],
)
def test_a_direct_access_is_refused_before_any_vm(
    world: World, tool: str, arguments: dict[str, Any], access: str
) -> None:
    """Nothing runs in its place: no VM is started, no job runs, no request leaves."""

    async def body(vms: WorkVms) -> CallFailed:
        vms.deps.github_rule = lambda: RULE
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), tool, arguments)
        return caught.value

    failed = world.run(body)
    assert (failed.error, failed.message) == ("params_invalid", refused(access))
    assert world.started == []
    assert any(line.startswith("runner.workvm github_direct_refused session_id=") for line in world.logs)
    assert any(line.endswith(f"tool={tool}") for line in world.logs if "github_direct_refused" in line)


def test_the_normal_hub_workflow_goes_on(world: World) -> None:
    """The clone of the hub's `github.bundle` and a build run as before, in a development VM of one core."""

    async def body(vms: WorkVms) -> list[int]:
        vms.deps.github_rule = lambda: RULE
        vms.deps.default_cpus = lambda: 1
        await guest(vms)
        codes = []
        for command in ("git clone /workspace/bundles/o/r/git.bundle /root/pr", "npm run build"):
            result = await vms.call(None, session(), "workvm_exec", {"command": command, "sync": "none"})
            codes.append(int(result["exit_code"]))
        return codes

    assert world.run(body) == [0, 0]


def test_without_the_hubs_rule_a_command_still_runs(world: World) -> None:
    """An older hub or the switch off: the runner checks nothing (it has no rule of its own)."""

    async def body(vms: WorkVms) -> int:
        await guest(vms)
        result = await vms.call(None, session(), "workvm_exec", {"cpus": 1, "command": "gh pr view 1", "sync": "none"})
        return int(result["exit_code"])

    assert world.run(body) == 0


def test_a_malformed_rule_refuses_the_call_visibly(world: World) -> None:
    """ADR-820 §4 and §5: a rule the runner cannot apply is `unavailable` with `decision_missing github_rule` before
    any VM, also for a command that reaches no GitHub - never a silent run without the check."""

    def malformed() -> github_rule.Rule | None:
        return github_rule.of({"github_rule": {"programs": "gh"}})

    async def body(vms: WorkVms) -> CallFailed:
        vms.deps.github_rule = malformed
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", {"command": "npm run build", "sync": "none"})
        return caught.value

    failed = world.run(body)
    assert (failed.error, failed.message) == ("unavailable", github_rule.MISSING)
    assert world.started == []
    assert any(line.startswith("runner.workvm decision_missing field=github_rule") for line in world.logs)


# -- test.run ----------------------------------------------------------------------------------------------------------


def _precheck(monkeypatch: pytest.MonkeyPatch, desired: dict[str, Any] | None, command: str) -> None:
    """`op_prechecks.run_check` up to the hub-only check, with the desired state of a running session service."""
    service = None if desired is None else SimpleNamespace(env=SimpleNamespace(desired=desired))
    monkeypatch.setattr("agent_runner.model.gateways.running_service", lambda context: service)
    op_prechecks._hub_only(SimpleNamespace(), command)


def test_a_test_run_that_reaches_github_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(CheckFailed) as caught:
        _precheck(monkeypatch, DESIRED, "pip install git+https://github.com/o/r && pytest")
    assert caught.value.code == "params_invalid"
    assert caught.value.message == refused("pip git+https://github.com/o/r")


def test_a_test_run_with_a_malformed_rule_is_refused_visibly(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(CheckFailed) as caught:
        _precheck(monkeypatch, {"github_rule": "gh"}, "pytest")
    assert (caught.value.code, caught.value.message) == ("unavailable", github_rule.MISSING)


def test_a_test_run_without_access_passes_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    _precheck(monkeypatch, DESIRED, "pip install -e . && pytest -q")


@pytest.mark.parametrize("desired", [None, {}, {"github_rule": None}])
def test_a_test_run_without_the_hubs_rule_is_not_checked(
    monkeypatch: pytest.MonkeyPatch, desired: dict[str, Any] | None
) -> None:
    """No session service yet (None), an older hub or the switch off: the runner checks nothing."""
    _precheck(monkeypatch, desired, "gh pr view 1")


def test_the_precheck_of_test_run_refuses_before_the_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """`run_check` asks the hub-only rule first: a refused run opens no store connection."""
    service = SimpleNamespace(env=SimpleNamespace(desired=DESIRED))
    monkeypatch.setattr("agent_runner.model.gateways.running_service", lambda context: service)

    class NoPool:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError("the store was used")

    request = SimpleNamespace(
        context=SimpleNamespace(pool=NoPool()),
        operation=SimpleNamespace(task_id="t"),
        params={"command": "gh run list"},
    )
    with pytest.raises(CheckFailed) as caught:
        asyncio.run(op_prechecks.run_check(request))  # type: ignore[arg-type]
    assert caught.value.code == "params_invalid"
