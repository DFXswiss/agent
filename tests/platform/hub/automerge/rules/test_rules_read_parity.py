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
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_cli import a38_errors
from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules import checks, gate, guard, migrations, policy
from agent_hub.pulls.github_app import GitHubAppError, RestAnswer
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

    fresh = get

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
    assert run(migrations.state(read, "o/r", "develop", statuses, None)) == run(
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
        run(migrations.state(Read(client), "o/r", "develop", [], None))
    assert run(migrations.files(Read(client), "o/r", "develop", ["a.sql"])) is run(
        device.migration_files(client, "o/r", "develop", ["a.sql"])
    )
    held = FakeGitHub(answers={"/repos/o/r/contents/.agent/migrations.json": GitHubError("rate_limited")})
    with pytest.raises(GitHubAppError):
        run(migrations.files(Read(held), "o/r", "develop", ["a.sql"]))


HUB_DIR = migration_cases.HUB["dir"]
TREE, NEW_BLOB = "7" * 40, "8" * 40
NEW_ID = "20261226120000_b"
ADDED = [{"filename": f"{HUB_DIR}/{NEW_ID}.sql", "status": "added", "sha": NEW_BLOB, "changes": 2}]


def _blob(text: str) -> dict[str, Any]:
    return {**contents(text.encode()), "sha": NEW_BLOB, "size": len(text.encode())}


def _tree(*names: str) -> dict[str, Any]:
    return {"truncated": False, "tree": [{"path": name, "type": "blob", "mode": "100644"} for name in names]}


def _declaring(text: str = "SELECT 1;\n", answers: dict[str, Any] | None = None) -> FakeGitHub:
    """A base with the ID series `hub`, which holds `0001_a.sql`, and the blob of the new migration."""
    client = migration_cases.files(migration_cases.DECLARATIONS[2], migration_cases.IDS[1])
    parent, _, name = HUB_DIR.rpartition("/")
    client.answers.update(
        {
            f"/repos/o/r/contents/{parent}": [{"name": name, "type": "dir", "sha": TREE}],
            f"/repos/o/r/git/trees/{TREE}": _tree("0001_a.sql"),
            f"/repos/o/r/git/blobs/{NEW_BLOB}": _blob(text),
            **(answers or {}),
        }
    )
    return client


def _state(client: FakeGitHub, *states: str, files: list[dict[str, Any]] | None = ADDED) -> str:
    migrations.REQUIRED.clear()
    statuses = [{"context": "agent/migrations", "state": state} for state in states]
    return str(run(migrations.state(Read(client), "o/r", "develop", statuses, files)))


def test_the_hub_judges_the_migrations_without_a_status() -> None:
    """DFXswiss/agent#2735 waited for a status nobody wrote; a finding still holds the head, also beside a green
    status, and a red or pending one is never lifted."""
    assert _state(_declaring()) == "success"
    assert _state(_declaring(f"-- requires: 0001_a\n-- requires: {NEW_ID}\n")) == "failure"
    assert _state(_declaring("-- requires: 0001_a\n")) == "success"
    assert _state(_declaring("-- requires: 0002_x\n"), "success") == "failure"
    assert [_state(_declaring(), state) for state in ("success", "pending", "failure")] == [
        "success",
        "pending",
        "failure",
    ]
    edited = [{"filename": f"{HUB_DIR}/0001_a.sql", "status": "modified", "sha": NEW_BLOB, "changes": 1}]
    assert _state(_declaring(), files=edited) == "failure"
    taken = _tree("20261226120000_z.sql")
    assert _state(_declaring(answers={f"/repos/o/r/git/trees/{TREE}": taken}), "success") == "failure"


def test_what_the_hub_cannot_judge_never_passes_by_itself() -> None:
    cut = {f"/repos/o/r/git/trees/{TREE}": {"truncated": True, "tree": []}}
    assert _state(_declaring(answers=cut)) == "missing"
    assert _state(_declaring(), files=None) == "missing"
    assert _state(_declaring(), files=[{"filename": "README.md", "status": "modified"}]) == "missing"
    unread = {f"/repos/o/r/git/blobs/{NEW_BLOB}": GitHubError("unreachable")}
    assert _state(_declaring(answers=unread), "success") == "missing"
    other = {f"/repos/o/r/git/blobs/{NEW_BLOB}": {**_blob("SELECT 1;\n"), "sha": TREE}}
    assert _state(_declaring(answers=other)) == "missing"
    with pytest.raises(GitHubAppError):
        _state(_declaring(answers={f"/repos/o/r/git/trees/{TREE}": GitHubError("rate_limited")}))


@pytest.mark.parametrize(
    "answers",
    [
        {f"/repos/o/r/git/trees/{TREE}": []},
        {f"/repos/o/r/git/trees/{TREE}": {"truncated": False, "tree": ["0001_a.sql"]}},
        {f"/repos/o/r/git/trees/{TREE}": {"truncated": False, "tree": [{"type": "blob"}]}},
        {f"/repos/o/r/contents/{HUB_DIR.rpartition('/')[0]}": {"type": "file"}},
        {f"/repos/o/r/contents/{HUB_DIR.rpartition('/')[0]}": ["migrations"]},
        {
            f"/repos/o/r/contents/{HUB_DIR.rpartition('/')[0]}": [
                {"name": f"n{n}", "type": "file", "sha": TREE} for n in range(1000)
            ]
        },
        {f"/repos/o/r/git/blobs/{NEW_BLOB}": {"encoding": "none", "content": "", "sha": NEW_BLOB, "size": 0}},
        {f"/repos/o/r/git/blobs/{NEW_BLOB}": {**_blob("SELECT 1;\n"), "size": 1}},
    ],
)
def test_a_malformed_or_limited_answer_holds_the_head(answers: dict[str, Any]) -> None:
    assert _state(_declaring(answers=answers)) == "missing"


@pytest.mark.parametrize(
    "change",
    [{"type": None}, {"type": "file"}, {"mode": None}, {"path": None}, {"type": ""}, {"mode": ""}, {"path": ""}],
)
def test_an_entry_of_the_base_that_misses_a_part_holds_the_head(change: dict[str, Any]) -> None:
    """Review 2 of #2914: a tree entry without its type was left out, so an edit of that migration passed."""
    tree = _tree("0001_a.sql")
    tree["tree"][0].update(change)
    edited = [{"filename": f"{HUB_DIR}/0001_a.sql", "status": "modified", "sha": NEW_BLOB, "changes": 1}]
    for states in ((), ("success",)):
        assert _state(_declaring(answers={f"/repos/o/r/git/trees/{TREE}": tree}), *states, files=edited) == "missing"


@pytest.mark.parametrize("missing", ["name", "type", "sha"])
def test_a_directory_entry_that_misses_a_part_holds_the_head(missing: str) -> None:
    parent, _, name = HUB_DIR.rpartition("/")
    entry = {key: value for key, value in (("name", name), ("type", "dir"), ("sha", TREE)) if key != missing}
    assert _state(_declaring(answers={f"/repos/o/r/contents/{parent}": [entry]}), "success") == "missing"
    entry[missing] = ""
    assert _state(_declaring(answers={f"/repos/o/r/contents/{parent}": [entry]}), "success") == "missing"


def test_a_directory_entry_of_an_unknown_type_holds_the_head() -> None:
    """Review 2 of #3027: a series whose entry had another type than a directory counted as one without files."""
    parent, _, name = HUB_DIR.rpartition("/")
    path = f"/repos/o/r/contents/{parent}"
    for kind, expected in (("directory", "missing"), ("file", "success"), ("symlink", "success"), ("dir", "success")):
        entry = {"name": name, "type": kind, "sha": TREE}
        assert _state(_declaring(answers={path: [entry]}), "success") == expected, kind
        beside = [{"name": name, "type": "dir", "sha": TREE}, {**entry, "name": "other"}]
        assert _state(_declaring(answers={path: beside}), "success") == expected, kind


def test_a_directory_that_does_not_read_holds_the_head() -> None:
    """Only `not_found` says that a series has no directory; every other failure says nothing about its files."""
    path = f"/repos/o/r/contents/{HUB_DIR.rpartition('/')[0]}"
    assert _state(_declaring(answers={path: GitHubError("unreachable")}), "success") == "missing"
    with pytest.raises(GitHubAppError):
        _state(_declaring(answers={path: GitHubError("rate_limited")}))


def _shared(client: FakeGitHub) -> hubfacts.AppRead:
    """The read the builds of one pass share, whose clock stands still, so every answer stays within its memo."""

    class App:
        async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
            return RestAnswer(await Read(client).get(path, params))

    migrations.REQUIRED.clear()
    return hubfacts.AppRead(cast(Any, App()), lambda: datetime(2026, 12, 26, tzinfo=UTC))


def test_a_build_after_a_merge_judges_on_the_base_after_it() -> None:
    """Review 2 of #2914: the builds of a pass share one `AppRead`, which gave the second build the directory of the
    base from before the merge, so a head with the ID the merged one took passed."""
    client = _declaring()
    shared = _shared(client)

    async def builds() -> tuple[str, str]:
        before = await migrations.state(shared, "o/r", "develop", [], ADDED)
        parent, _, name = HUB_DIR.rpartition("/")
        client.answers[f"/repos/o/r/contents/{parent}"] = [{"name": name, "type": "dir", "sha": "9" * 40}]
        client.answers[f"/repos/o/r/git/trees/{'9' * 40}"] = _tree("0001_a.sql", "20261226120000_z.sql")
        return before, await migrations.state(shared, "o/r", "develop", [], ADDED)

    assert run(builds()) == ("success", "failure")


def test_a_build_after_a_release_judges_on_the_released_files_after_it() -> None:
    """Review 2 of #3027: the repair of a duplicate passes only until a release holds the file it moves, also for the
    second build of a pass."""
    stem = "20261225120000_b"
    path = f"/repos/o/r/contents/{HUB_DIR}/released.txt"
    tree = _tree("20261225120000_a.sql", f"{stem}.sql")
    client = _declaring(
        answers={f"/repos/o/r/git/trees/{TREE}": tree, path: contents(b"# seed 3\n0001_x 4\n")},
    )
    shared = _shared(client)
    moved = [{**ADDED[0], "previous_filename": f"{HUB_DIR}/{stem}.sql", "status": "renamed", "changes": 0}]

    async def builds() -> tuple[str, str]:
        before = await migrations.state(shared, "o/r", "develop", [], moved)
        client.answers[path] = contents(f"# seed 3\n0001_x 4\n{stem} 5\n".encode())
        return before, await migrations.state(shared, "o/r", "develop", [], moved)

    assert run(builds()) == ("success", "failure")


def test_a_record_of_a_file_that_misses_a_part_holds_the_head() -> None:
    """Review 2 of #2914: an edited migration whose record had no status was left out, and the head passed."""
    edited = {"filename": f"{HUB_DIR}/0001_a.sql", "sha": NEW_BLOB, "changes": 1}
    assert _state(_declaring(), "success", files=[*ADDED, edited]) == "missing"
    assert _state(_declaring(), "success", files=[*ADDED, {**edited, "status": "moved"}]) == "missing"
    assert _state(_declaring(), "success", files=[*ADDED, {"status": "modified"}]) == "missing"
    for sha in (None, ""):
        assert _state(_declaring(), "success", files=[{**ADDED[0], "sha": sha}]) == "missing"
    unnamed = {**edited, "status": "modified", "filename": ""}
    assert _state(_declaring(), "success", files=[*ADDED, unnamed]) == "missing"
    moved = {**edited, "status": "renamed", "filename": "notes/a.sql"}
    for part in ({}, {"previous_filename": None}, {"previous_filename": ""}):
        assert _state(_declaring(), "success", files=[*ADDED, {**moved, **part}]) == "missing"
    assert _state(_declaring(), files=[*ADDED, {"filename": "README.md"}]) == "success"  # no migration


def test_a_series_without_a_directory_and_a_link_in_it_hold_no_files() -> None:
    parent = HUB_DIR.rpartition("/")[0]
    answers: tuple[Any, ...] = (GitHubError("not_found"), [])
    for answer in answers:
        assert _state(_declaring(answers={f"/repos/o/r/contents/{parent}": answer})) == "success"
    link = {"path": "20261226120000_z.sql", "type": "blob", "mode": migrations.SYMLINK}
    linked = {f"/repos/o/r/git/trees/{TREE}": {"truncated": False, "tree": [link]}}
    assert _state(_declaring(answers=linked)) == "success"


def test_the_bounds_of_the_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _state(_declaring("-- requires: 0001_a, 0002_b\n")) == "failure"  # a malformed requirement
    monkeypatch.setattr(migrations, "MAX_NEW", 0)
    assert _state(_declaring()) == "missing"
    assert _state(_declaring(), "success") == "success"  # what the hub cannot judge keeps the word of the status
    monkeypatch.setattr(migrations, "MAX_NEW", 1)
    monkeypatch.setattr(migrations, "REQUIRED_MAX", 1)
    assert _state(_declaring()) == "success"
    migrations.REQUIRED["o/r@older"] = ()
    migrations.REQUIRED.move_to_end("o/r@older", last=False)
    other = [{**ADDED[0], "sha": TREE}]
    client = _declaring(answers={f"/repos/o/r/git/blobs/{TREE}": {**_blob("SELECT 1;\n"), "sha": TREE}})
    assert run(migrations.state(Read(client), "o/r", "develop", [], other)) == "success"
    assert list(migrations.REQUIRED) == [f"o/r@{TREE}"]


def test_a_green_status_the_app_did_not_post_passes_no_migration(monkeypatch: pytest.MonkeyPatch) -> None:
    """Where the hub cannot judge a migration, a `success` of any account passed it. A head without a migration, one
    the hub judges and a status that is not green need no proof."""
    asked: list[bool] = []

    def state(word: str, files: Any, *, own: bool, client: FakeGitHub | None = None) -> str:
        async def proven() -> bool:
            asked.append(own)
            return own

        migrations.REQUIRED.clear()
        statuses = [{"context": "agent/migrations", "state": word}]
        read = Read(client or _declaring())
        return str(run(migrations.state(read, "o/r", "develop", statuses, files, proven=proven)))

    readme = [{"filename": "README.md", "status": "modified"}]
    assert [state("success", files, own=False) for files in (ADDED, readme)] == ["success", "success"]
    assert [state(word, None, own=False) for word in ("failure", "pending")] == ["failure", "pending"]
    assert asked == []
    broken: Any = migration_cases.files(b"{", None)
    monkeypatch.setattr(migrations, "MAX_NEW", 0)
    for files, client in ((ADDED, None), (None, None), (ADDED, broken)):
        assert [state("success", files, own=own, client=client) for own in (True, False)] == ["success", "missing"]
    assert asked == [True, False] * 3


def test_the_requirements_of_a_blob_are_read_once() -> None:
    client = _declaring("-- requires: 0001_a\n")
    assert _state(client) == "success"
    del client.answers[f"/repos/o/r/git/blobs/{NEW_BLOB}"]
    assert run(migrations.state(Read(client), "o/r", "develop", [], ADDED)) == "success"


def test_a_repair_reads_the_released_files() -> None:
    """The rename of a duplicate of the base passes only when `released.txt` can be trusted and names no moved file."""
    tree = _tree("0001_a.sql", "0001_b.sql")
    files = [
        {
            "filename": f"{HUB_DIR}/{NEW_ID}.sql",
            "previous_filename": f"{HUB_DIR}/0001_b.sql",
            "status": "renamed",
            "sha": NEW_BLOB,
            "changes": 0,
        }
    ]
    # a number twice is no duplicate of an ID series: the rename stays a change of the base
    assert _state(_declaring(answers={f"/repos/o/r/git/trees/{TREE}": tree}), files=files) == "failure"
    tree = _tree("20261225120000_a.sql", "20261225120000_b.sql")
    files[0]["previous_filename"] = f"{HUB_DIR}/20261225120000_b.sql"
    released = f"/repos/o/r/contents/{HUB_DIR}/released.txt"
    for text, expected in (
        (None, "failure"),
        ("# seed 3\n", "failure"),
        ("# seed 3\n0001_x 4\n", "success"),
        ("# seed 3\n20261225120000_b 4\n", "failure"),
    ):
        answers: dict[str, Any] = {f"/repos/o/r/git/trees/{TREE}": tree}
        if text is not None:
            answers[released] = contents(text.encode())
        assert _state(_declaring(answers=answers), files=files) == expected, text
    for answer in (GitHubError("unreachable"), {"type": "dir"}, contents(b"\xff")):
        answers = {f"/repos/o/r/git/trees/{TREE}": tree, released: answer}
        assert _state(_declaring(answers=answers), files=files) == "missing"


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
    proven: set[str] = set()
    named: dict[str, Any] = {"gated": True, "login": gate_cases.LOGIN, "proven": proven}
    assert run(gate.gate_passes(read, "o/r", 7, "b" * 40, **named)) is False
    assert proven == set()  # another head is a refusal
    client.answers[f"/repos/{gate_cases.REPO}/commits/{gate_cases.HEAD}/status"] = GitHubError("unreachable")
    assert run(gate.gate_passes(read, "o/r", 7, gate_cases.HEAD, **named)) is False
    assert proven == {checks.GATE_UNREAD}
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
        for ident in range(1, 1 + rng.randint(0, 3))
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
    proven: set[str] = set()
    client.answers[f"/repos/{gate_cases.REPO}/pulls/{gate_cases.NUMBER}"] = GitHubError("unreachable")
    args = (gate_cases.REPO, gate_cases.NUMBER, gate_cases.HEAD)
    assert run(gate.light_passes(Read(client), *args, proven=proven)) is False
    assert proven == {checks.LIGHT_UNREAD}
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


def test_the_guard_asks_the_review_rules_at_the_tip_the_build_names() -> None:
    """#4601: `rules_at` reaches the read of REVIEW.md; without it the recorded base is asked as before."""
    repo, number, head = guard_cases.REPO, guard_cases.NUMBER, guard_cases.HEAD
    tip, pull = "1" * 40, guard_cases.pull(head, False)
    api = guard_cases.Api({f"/repos/{repo}/contents/REVIEW.md?ref={tip}": guard_cases.RateLimit()})
    with pytest.raises(GitHubAppError):
        run(guard.guarded(GuardRead(api), repo, number, pull, head, rules_at=tip))
    assert run(guard.guarded(GuardRead(api), repo, number, pull, head)).review1 == "missing"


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
