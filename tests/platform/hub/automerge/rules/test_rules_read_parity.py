"""Parity of the backbone's calls of pieces 3, 5 and 6 of ADR-1316 P5 (`gate.light_passes`, `gate.gate_passes`,
`migrations.state`, `migrations.files`, `guard.guarded`) with the device's originals (`agent_runner.github.automerge`
`light_passes`, `gate_passes`, `migrations_state`, `migration_files` and `guard_sync`): the device reads a double of
GitHub, the hub reads the same answers through a double of the backbone's `read.GitHubRead`, and both must give the same
fact. A `read.HOLDING` code is the one place they differ on purpose: the hub re-raises it, the device read a failing
value."""

from __future__ import annotations

import asyncio
import base64
import json
import random
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_cli import a38_errors
from agent_hub.automerge.rules import gate, guard, migrations, policy
from agent_hub.pulls.github_app import GitHubAppError
from agent_runner.github import merge as device_merge
from agent_runner.github.client import GitHubError
from agent_runner.operations import settings as workgroup_settings
from tests.platform.hub.automerge.rules import device_original as device

from . import test_gate_parity as gate_cases
from . import test_guard_reviews_parity as guard_cases
from . import test_migrations_parity as migration_cases
from .fake_github import FakeGitHub, contents

ROOT = Path(__file__).resolve().parents[5]
GUARD_CONFIG = (ROOT / ".github" / "pr-guard.json").read_bytes()


class Read:
    """The backbone's `read.GitHubRead` over the answers of a `FakeGitHub` (a `GitHubError` is a `GitHubAppError` of
    the same code)."""

    def __init__(self, fake: FakeGitHub) -> None:
        self.fake = fake

    async def get(self, path: str, params: Any = None) -> Any:
        try:
            return (await self.fake.request("GET", path)).data
        except GitHubError as error:
            raise GitHubAppError(error.kind) from None

    async def items(self, path: str, *, key: str | None = None, params: Any = None, max_pages: int = 10) -> list[Any]:
        query = {"filter": "all"} if params and params.get("filter") == "all" else None
        return await self.fake.items(path, query=query)

    async def file(self, repo: str, path: str, ref: str) -> str | None:
        try:
            data = (await self.fake.request("GET", f"/repos/{repo}/contents/{path}")).data
        except GitHubError as error:
            if error.kind == "not_found":
                return None
            raise GitHubAppError(error.kind) from None
        try:
            return base64.b64decode(data["content"]).decode("utf-8")
        except (KeyError, TypeError, ValueError):
            raise GitHubAppError("invalid_answer") from None


def run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


# -- migrations ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("declaration", migration_cases.DECLARATIONS)
@pytest.mark.parametrize("ids", migration_cases.IDS[:4])
def test_the_migration_facts_agree(declaration: bytes | None, ids: bytes | None) -> None:
    client: Any = migration_cases.files(declaration, ids)
    read = Read(client)
    statuses = [{"context": "agent/migrations", "state": "error"}]
    assert run(migrations.state(read, "o/r", "develop", statuses)) == run(
        device.migrations_state(client, "o/r", "develop", statuses)
    )
    for paths in (None, ["src/agent_hub/db/migrations/0001_a.sql"], ["README.md"]):
        assert run(migrations.files(read, "o/r", "develop", paths)) == run(
            device.migration_files(client, "o/r", "develop", paths)
        )


def test_a_migration_file_that_does_not_read() -> None:
    client: Any = FakeGitHub(answers={"/repos/o/r/contents/.agent/migrations.json": GitHubError("unreachable")})
    with pytest.raises(GitHubError):
        run(device.migrations_state(client, "o/r", "develop", []))
    with pytest.raises(GitHubAppError):
        run(migrations.state(Read(client), "o/r", "develop", []))
    assert run(migrations.files(Read(client), "o/r", "develop", ["a.sql"])) is run(
        device.migration_files(client, "o/r", "develop", ["a.sql"])
    )
    held = FakeGitHub(answers={"/repos/o/r/contents/.agent/migrations.json": GitHubError("rate_limited")})
    with pytest.raises(GitHubAppError):
        run(migrations.files(Read(held), "o/r", "develop", ["a.sql"]))


# -- the gate and the light checks -----------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", gate_cases.DEFINITIONS[:12])
def test_the_gate_agrees(raw: bytes | None) -> None:
    rng = random.Random(len(raw or b""))
    target: Any = SimpleNamespace(repo=gate_cases.REPO, number=gate_cases.NUMBER, task_id="t", wg_id="w")
    for _ in range(20):
        client: Any = gate_cases.scenario(rng, raw)
        if rng.random() < 0.2:
            client.answers[f"/repos/{gate_cases.REPO}/pulls/{gate_cases.NUMBER}"]["draft"] = True
        for login in (gate_cases.LOGIN, None):
            expected = run(
                device.gate_passes(
                    client,
                    None,
                    workgroup_settings.DEFAULTS,
                    target=target,
                    head=gate_cases.HEAD,
                    gate=device_merge.Gate(login),
                )
            )
            found = run(
                gate.gate_passes(
                    Read(client), gate_cases.REPO, gate_cases.NUMBER, gate_cases.HEAD, gated=True, login=login
                )
            )
            assert found == expected
        ungated = run(gate.gate_passes(Read(client), gate_cases.REPO, gate_cases.NUMBER, gate_cases.HEAD))
        assert ungated is run(
            device.gate_passes(
                client, None, workgroup_settings.DEFAULTS, target=target, head=gate_cases.HEAD, gate=None
            )
        )


def test_the_gate_of_another_head_and_a_held_read() -> None:
    client: Any = gate_cases.scenario(random.Random(1), gate_cases.DEFINITIONS[7])
    read = Read(client)
    assert run(gate.gate_passes(read, "o/r", 7, "b" * 40, gated=True, login=gate_cases.LOGIN)) is False
    client.answers[f"/repos/{gate_cases.REPO}/commits/{gate_cases.HEAD}/status"] = GitHubError("unreachable")
    assert run(gate.gate_passes(read, "o/r", 7, gate_cases.HEAD, gated=True, login=gate_cases.LOGIN)) is False
    client.answers[f"/repos/{gate_cases.REPO}/commits/{gate_cases.HEAD}/status"] = GitHubError("rate_limited")
    with pytest.raises(GitHubAppError):
        run(gate.gate_passes(read, "o/r", 7, gate_cases.HEAD, gated=True, login=gate_cases.LOGIN))


STATUS = f"/repos/{gate_cases.REPO}/commits/{gate_cases.HEAD}/status"
CHECK_RUNS = f"/repos/{gate_cases.REPO}/commits/{gate_cases.HEAD}/check-runs"


@pytest.mark.parametrize(
    "change",
    [
        lambda client: client.answers[STATUS].update(statuses="x"),
        lambda client: client.answers[STATUS].update(sha="x"),
        lambda client: client.lists[CHECK_RUNS].append({"id": 1, "name": "x", "status": "Bad", "conclusion": None}),
        lambda client: client.lists[f"/repos/{gate_cases.REPO}/commits/{gate_cases.HEAD}/statuses"].append("x"),
        lambda client: client.answers.__setitem__(f"/repos/{gate_cases.REPO}/pulls/{gate_cases.NUMBER}", "x"),
    ],
)
def test_answers_out_of_form_hold_the_gate_alike(change: Any) -> None:
    client: Any = gate_cases.scenario(random.Random(5), gate_cases.DEFINITIONS[7])
    change(client)
    target: Any = SimpleNamespace(repo=gate_cases.REPO, number=gate_cases.NUMBER, task_id="t", wg_id="w")
    gate_of = device_merge.Gate(gate_cases.LOGIN)
    expected = run(
        device.gate_passes(client, None, workgroup_settings.DEFAULTS, target=target, head=gate_cases.HEAD, gate=gate_of)
    )
    found = run(
        gate.gate_passes(
            Read(client), gate_cases.REPO, gate_cases.NUMBER, gate_cases.HEAD, gated=True, login=gate_cases.LOGIN
        )
    )
    assert found is expected is False


def light_world(rng: random.Random, config: bytes | None) -> FakeGitHub:
    repo, number, head = gate_cases.REPO, gate_cases.NUMBER, gate_cases.HEAD
    default = rng.choice(("develop", None, "bad..name"))
    answers: dict[str, Any] = {
        f"/repos/{repo}/pulls/{number}": {
            "base": {"ref": "develop", "repo": {"default_branch": default}},
            "labels": rng.choice(([], [{"name": "ci"}], "x")),
        },
        f"/repos/{repo}": {"default_branch": rng.choice(("develop", "bad..name"))},
    }
    if config is not None:
        answers[f"/repos/{repo}/contents/.github/pr-guard.json"] = contents(config)
    states = (("completed", "success"), ("completed", "failure"), ("in_progress", None))
    workflows = [
        {
            "id": ident,
            "path": rng.choice((".github/workflows/platform-pr-check.yml", ".github/workflows/platform-static.yml")),
            "status": (pair := rng.choice(states))[0],
            "conclusion": pair[1],
            "created_at": "2026-12-15T10:00:00Z",
        }
        for ident in range(rng.randint(0, 3))
    ]
    runs = [
        {"id": ident, "name": rng.choice(("check", "static")), "status": "completed", "conclusion": "success"}
        for ident in range(rng.randint(0, 2))
    ]
    return FakeGitHub(
        answers=answers,
        lists={f"/repos/{repo}/actions/runs": workflows, f"/repos/{repo}/commits/{head}/check-runs?all": runs},
    )


@pytest.mark.parametrize("config", [GUARD_CONFIG, None, b"{", b"[]"])
def test_the_light_checks_agree(config: bytes | None) -> None:
    rng = random.Random(len(config or b""))
    for _ in range(60):
        client: Any = light_world(rng, config)
        args = (gate_cases.REPO, gate_cases.NUMBER, gate_cases.HEAD)
        assert run(gate.light_passes(Read(client), *args)) == run(device.light_passes(client, *args))


LISTED_ONLY = json.dumps(
    {key: value for key, value in json.loads(GUARD_CONFIG).items() if key not in ("lifecycle", "public_ci_on_github")}
).encode()
"""A trusted file that lists its workflows for the approval of held runs and requires none."""


@pytest.mark.parametrize(
    ("config", "passes"),
    [(None, False), (LISTED_ONLY, False), (GUARD_CONFIG, True)],
    ids=["no file", "listed only", "required"],
)
def test_a_repository_that_must_require_a_light_check_is_held_without_one(config: bytes | None, passes: bool) -> None:
    """ADR-2869: a green head passes with a file that requires its light checks; without one no head passes, and only
    a repository that need not require them passes as before, also a head on which nothing ran."""
    repo, head = gate_cases.REPO, gate_cases.HEAD
    client: Any = light_world(random.Random(0), config)
    client.answers[f"/repos/{repo}"] = {"default_branch": "develop"}
    client.answers[f"/repos/{repo}/pulls/{gate_cases.NUMBER}"] = {
        "base": {"ref": "develop", "repo": {"default_branch": "develop"}},
        "labels": [],
    }
    client.lists[f"/repos/{repo}/actions/runs"] = [
        {
            "id": ident,
            "path": f".github/workflows/{name}.yml",
            "status": "completed",
            "conclusion": "success",
            "created_at": "2026-12-15T10:00:00Z",
        }
        for ident, name in enumerate(("platform-pr-check", "platform-static"))
    ]
    client.lists[f"/repos/{repo}/commits/{head}/check-runs?all"] = [
        {"id": ident, "name": name, "status": "completed", "conclusion": "success"}
        for ident, name in enumerate(("check", "static"))
    ]
    if not passes:  # nothing ran on the head
        client.lists[f"/repos/{repo}/actions/runs"] = []
        client.lists[f"/repos/{repo}/commits/{head}/check-runs?all"] = []
    args = (repo, gate_cases.NUMBER, head)
    assert run(gate.light_passes(Read(client), *args)) is True
    assert run(gate.light_passes(Read(client), *args, named=True)) is passes


def test_a_held_light_read_is_raised() -> None:
    client: Any = light_world(random.Random(2), GUARD_CONFIG)
    client.answers[f"/repos/{gate_cases.REPO}/pulls/{gate_cases.NUMBER}"] = GitHubError("rate_limited")
    with pytest.raises(GitHubAppError):
        run(gate.light_passes(Read(client), gate_cases.REPO, gate_cases.NUMBER, gate_cases.HEAD))


def test_branch_names_agree() -> None:
    from agent_runner.operations.rules import branch_valid  # noqa: PLC0415 - the original of `gate.branch_valid`

    for name in ("develop", "refs/heads/x", "a..b", "-a", "a.lock", "a/.b", "HEAD", "", "a b", 5, "x" * 201):
        assert gate.branch_valid(name) == branch_valid(name)


# -- the guard's facts -----------------------------------------------------------------------------------------------


class GuardApi(guard_cases.Api):
    """The guard's interface whose timeline is walked from the newest (the hub reads it oldest first)."""

    def iter_pages_newest_first(self, path: str, **_: Any) -> Any:
        found = self.answers.get(path, [])
        if isinstance(found, Exception):
            raise found
        yield from reversed(found)


class GuardRead:
    """The backbone's read over the same answers as `GuardApi`: `(status, data)` answers, lists for the paged ones."""

    def __init__(self, api: guard_cases.Api) -> None:
        self.answers = api.answers

    async def get(self, path: str, params: Any = None) -> Any:
        key = path if not params else path + "?" + "&".join(f"{name}={value}" for name, value in params.items())
        found = self.answers.get(key, (404, None))
        if isinstance(found, guard_cases.RateLimit):
            raise GitHubAppError("rate_limited")
        if isinstance(found, Exception):
            raise GitHubAppError("unavailable")
        if found[0] == 404:
            raise GitHubAppError("not_found", 404)
        if found[0] != 200:
            raise GitHubAppError("refused", found[0])
        return found[1]

    async def items(self, path: str, *, key: str | None = None, params: Any = None, max_pages: int = 10) -> list[Any]:
        found = self.answers.get(path, [])
        if isinstance(found, guard_cases.RateLimit):
            raise GitHubAppError("rate_limited")
        if isinstance(found, Exception):
            raise GitHubAppError("unavailable")
        return list(found)

    async def file(self, repo: str, path: str, ref: str) -> str | None:  # the guard reads no file
        raise AssertionError(path)


PERSON = {"type": "User", "login": "p", "id": 5}
EVENTS = [
    {"event": "convert_to_draft", "actor": PERSON, "created_at": "2026-12-15T10:30:00Z", "id": 1},
    {"event": "ready_for_review", "actor": PERSON, "created_at": "2026-12-15T11:30:00Z", "id": 2},
    {"event": "convert_to_draft", "actor": {"type": "Bot", "login": "b[bot]", "id": 6}, "created_at": "x", "id": 3},
    {"event": "labeled"},
]


def test_the_guard_facts_agree() -> None:
    rng = random.Random(4)
    repo, number, head = guard_cases.REPO, guard_cases.NUMBER, guard_cases.HEAD
    for _ in range(400):
        answers = guard_cases.reads(rng)
        found = guard_cases.comments(rng, rng.randint(0, 5))
        answers[f"/repos/{repo}/issues/{number}/comments"] = rng.choice((found, found, RuntimeError("x")))
        answers[f"/repos/{repo}/pulls/{number}/files"] = rng.choice(guard_cases.FILE_LISTS[1:6])
        answers[f"/repos/{repo}/issues/{number}/timeline"] = rng.choice(
            ([], EVENTS[:1], EVENTS[:2], EVENTS[2:], EVENTS, RuntimeError("timeline"))
        )
        pull = guard_cases.pull(rng.choice((head, head, guard_cases.OTHER)), rng.random() < 0.5)
        if rng.random() < 0.1:
            pull["user"] = {"id": "x"}
        answers[f"/repos/{repo}/pulls/{number}"] = (200, pull)
        api: Any = GuardApi(answers, user=guard.NO_GUARD)
        expected = device.guard_sync(api, repo, number, head, {})
        result = run(guard.guarded(GuardRead(api), repo, number, pull, head))
        assert (result.draft_hold, result.review1, result.review2, result.people) == (
            expected.draft_hold,
            expected.review1,
            expected.review2,
            expected.people,
        ), (pull, answers[f"/repos/{repo}/issues/{number}/timeline"])


PULL_FORMS: list[Any] = [
    "x",
    {"head": "x", "base": {}, "user": {}},
    {"head": {}, "base": {"repo": None}, "user": {}},
    {"state": "closed", "head": {"repo": None, "sha": "a" * 40}, "base": {"repo": {"full_name": "o/r"}}, "user": {}},
    {"head": {"repo": {"full_name": "o/r"}}, "base": {"repo": {"full_name": "x/y"}}, "user": {}},
    {"head": {"repo": {"full_name": "bad"}}, "base": {"repo": {"full_name": "o/r"}}, "user": {}},
]


def fetch_pull(form: Any) -> Any:
    """The guard's own check of the pull request (`a38_guard.fetch_pull`) on `form`."""
    from agent_cli import a38_guard  # noqa: PLC0415 - the original of `guard.snapshot_of`

    return a38_guard.fetch_pull(cast(Any, guard_cases.Api({"/repos/o/r/pulls/7": (200, form)})), "o/r", 7)


@pytest.mark.parametrize("form", PULL_FORMS)
def test_a_pull_out_of_form_is_unavailable(form: Any) -> None:
    with pytest.raises(a38_errors.GuardError):
        fetch_pull(form)
    assert run(guard.guarded(GuardRead(guard_cases.Api({})), "o/r", 7, form, guard_cases.HEAD)) == guard.Guarded(
        "unavailable"
    )


def base_of(*, sha: object = "0" * 40, ref: object = "develop", private: object = False, default: object = "d") -> Any:
    """The base of a pull request, its repository without a default branch for `default` None."""
    repo: dict[str, Any] = {"full_name": "o/r", "private": private}
    if default is not None:
        repo["default_branch"] = default
    return {"sha": sha, "ref": ref, "repo": repo}


@pytest.mark.parametrize(
    "changes",
    [
        {"state": "merged"},
        {"base": base_of(ref="a..b")},
        {"base": base_of(ref=5)},
        {"base": base_of(sha=5)},
        {"base": base_of(private="no")},
        {"base": base_of(default=None)},
        {"base": base_of(default="x/")},
        {"base": base_of(sha="zz")},
        {"state": "closed", "base": base_of(default=None)},
    ],
)
def test_the_checks_of_the_pull_agree(changes: dict[str, Any]) -> None:
    form = {**guard_cases.pull(guard_cases.HEAD, False), **changes}
    try:
        expected: Any = fetch_pull(form)
        expected = (expected.author_id, expected.head_sha, expected.base_sha, expected.draft)
    except a38_errors.GuardError:
        expected = "refused"
    try:
        found: Any = guard.snapshot_of("o/r", form)
        found = (found.author_id, found.head_sha, found.base_sha, found.draft)
    except ValueError:
        found = "refused"
    assert found == expected


def test_a_held_guard_read_is_raised() -> None:
    repo, number, head = guard_cases.REPO, guard_cases.NUMBER, guard_cases.HEAD
    pull = guard_cases.pull(head, False)
    for path in (
        f"/repos/{repo}/issues/{number}/comments",
        f"/repos/{repo}/contents/REVIEW.md?ref={guard_cases.BASE}",
        f"/repos/{repo}/pulls/{number}/files",
        f"/repos/{repo}/issues/{number}/timeline",
    ):
        api = guard_cases.Api({path: guard_cases.RateLimit()})
        with pytest.raises(GitHubAppError) as raised:
            run(guard.guarded(GuardRead(api), repo, number, pull, head))
        assert raised.value.code == "rate_limited"
    assert run(guard.guarded(GuardRead(guard_cases.Api({})), "o/r", 7, pull, head)).draft_hold == "none"


def test_a_failing_file_list_and_a_policy_that_does_not_load(monkeypatch: pytest.MonkeyPatch) -> None:
    repo, number = guard_cases.REPO, guard_cases.NUMBER
    api = guard_cases.Api({f"/repos/{repo}/pulls/{number}/files": RuntimeError("x")})
    assert run(guard._files(GuardRead(api), repo, number)) is None
    api = guard_cases.Api({f"/repos/{repo}/pulls/{number}/files": [{"x": 1}] * 3000})
    assert run(guard._files(GuardRead(api), repo, number)) is None

    def broken() -> Any:
        raise ValueError("policy")

    monkeypatch.setattr(policy, "load", broken)
    assert guard._model(repo, "develop") is None
    assert guard._base_ref({"base": "x"}) is None
