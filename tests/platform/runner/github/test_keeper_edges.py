"""The branch keeper's refusals and fallbacks (`agent_runner.github.keeper`, HOT-43 and HOT-54) with in-memory stand-ins:
a pull request it leaves alone, a workspace it does not trust, a merge commit GitHub answers differently, an import
or a notice that fails, an identity it cannot use and a base ref it cannot read. The rounds against the GitHub double
are in `test_keeper.py`."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.github import gitobj, heavy, identity, keeper, merge_base, merge_prep, ops, pulls, snapshot
from agent_runner.github.client import GitHubError
from agent_runner.guestlink.errors import GuestError
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import CheckFailed
from agent_runner.prompts import speaker
from agent_runner.sessions import records

REPO = "octo-org/hello"
A, B, C = "a" * 40, "b" * 40, "c" * 40
PULL = keeper.Pull("feature", A, "main", B, C)
ITEM = keeper.Candidate("01930005-0000-7000-8000-000000000001", REPO, 1)


@dataclass
class Session:
    state: str = "idle"
    id: str = ITEM.session_id
    wg_id: str = "01930005-0000-7000-8000-0000000000aa"


@dataclass
class Guest:
    async def __aenter__(self) -> Guest:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


@dataclass
class Env:
    context: Any = None
    lines: list[str] = field(default_factory=list)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield None

    def log(self, text: str) -> None:
        self.lines.append(text)

    async def client(self, row: Any) -> Guest:
        return Guest()


@dataclass
class Answer:
    data: Any


@dataclass
class Client:
    """`GitHubClient.request` answering by method and path prefix."""

    answers: dict[str, Any]

    async def request(self, method: str, path: str, **_kwargs: Any) -> Answer:
        for key, value in self.answers.items():
            if f"{method} {path}".startswith(key):
                return Answer(value)
        raise AssertionError(f"{method} {path}")


@asynccontextmanager
async def no_slot(*_args: Any) -> AsyncIterator[None]:
    yield


def run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def pull_answer(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "state": "open",
        "merged": False,
        "head": {"ref": "feature", "sha": A, "repo": {"full_name": REPO}},
        "base": {"ref": "main", "sha": B},
    }
    found.update(changes)
    return found


def test_read_leaves_closed_foreign_and_unreadable_pull_requests_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    answers: list[dict[str, Any]] = []

    async def read_pull(_client: Any, _repo: str, _number: int) -> dict[str, Any]:
        return answers.pop(0)

    async def tip(_client: Any, _repo: str, _ref: str) -> str:
        raise CheckFailed("not_found")

    monkeypatch.setattr(pulls, "read_pull", read_pull)
    monkeypatch.setattr(merge_base, "_tip", tip)
    client: Any = None
    answers.append(pull_answer(state="closed"))
    assert run(keeper.read(client, REPO, 1)) is None
    answers.append(pull_answer(head={"ref": "feature", "sha": A, "repo": {"full_name": "someone/hello"}}))
    assert run(keeper.read(client, REPO, 1)) is None
    answers.append(pull_answer(base={"ref": None}))
    with pytest.raises(GitHubError):
        run(keeper.read(client, REPO, 1))
    answers.append(pull_answer())  # the base ref is gone: no common history to merge
    assert run(keeper.read(client, REPO, 1)) is None


def test_the_workspace_is_trusted_only_when_nothing_is_prepared_and_it_exports_completely(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prepared: list[Any] = [merge_prep.PENDING]

    async def latest(_conn: Any, _sid: str, _repo: str) -> Any:
        state = prepared.pop(0)
        return None if state is None else type("Prep", (), {"state": state})()

    guests: list[Any] = []

    async def guest_for(_env: Any, _session: Any) -> Guest:
        found = guests.pop(0)
        if isinstance(found, Exception):
            raise found
        return Guest()

    async def take(*_args: Any) -> Any:
        return type("Snap", (), {"skipped": [{"path": "big.bin"}], "files": {}})()

    monkeypatch.setattr(merge_prep, "latest", latest)
    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    monkeypatch.setattr(snapshot, "take", take)
    monkeypatch.setattr(heavy, "slot", no_slot)
    env: Any = Env()
    session: Any = Session()
    assert run(keeper.workspace_is_head(env, session, REPO, {}, tmp_path)) is False  # a merge is prepared
    prepared.append(None)
    guests.append(snapshot.NoGuest())
    assert run(keeper.workspace_is_head(env, session, REPO, {}, tmp_path)) is False  # no VM to export from
    prepared.append(None)
    guests.append(None)
    assert run(keeper.workspace_is_head(env, session, REPO, {}, tmp_path)) is False  # a file was left out


def computed(tmp_path: Path, result: dict[str, tuple[str, str]]) -> keeper.Computed:
    tmp_path.mkdir(parents=True, exist_ok=True)
    store = merge_base.Store(tmp_path / "blobs")
    store.put(b"new\n")
    head = {"README.md": ("100644", gitobj.blob_sha(b"old\n"))}
    return keeper.Computed(head, dict(head), result, {}, store, dict(head))


def test_a_merge_commit_github_answers_differently_is_not_made(tmp_path: Path) -> None:
    new = {"README.md": ("100644", gitobj.blob_sha(b"new\n"))}
    blobs: Any = Client({"POST /repos/": {"sha": C}})
    with pytest.raises(keeper.Skip, match="blob_mismatch"):
        run(keeper.merge_commit(blobs, REPO, PULL, computed(tmp_path / "1", new)))
    same = computed(tmp_path / "2", {})  # only a deletion: no blob to upload
    trees: Any = Client({"GET /repos/": {"tree": {"sha": A}}, "POST /repos/": {"sha": C}})
    with pytest.raises(keeper.Skip, match="tree_mismatch"):
        run(keeper.merge_commit(trees, REPO, PULL, same))


def test_an_import_that_fails_leaves_the_workspace_stale(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def guest_for(_env: Any, _session: Any) -> Guest:
        raise snapshot.NoGuest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    env: Any = Env()
    session: Any = Session()
    known = merge_prep.Known("d", C, "feature")
    assert run(keeper.refresh(env, session, REPO, computed(tmp_path, {}), known)) is False


def test_a_notice_waits_for_a_session_and_a_vm_and_survives_a_refusing_guest(monkeypatch: pytest.MonkeyPatch) -> None:
    sessions: list[Any] = [None]
    rows: list[Any] = [None]

    async def get(_conn: Any, _sid: str) -> Any:
        return sessions.pop(0) if sessions else Session()

    async def vm_running(_env: Any, _session: Any) -> Any:
        return rows.pop(0) if rows else type("Row", (), {"id": "vm-00000001"})()

    async def turn_actor(_conn: Any, _sid: str) -> str:
        return "actor"

    async def continuation(_conn: Any, **_kwargs: Any) -> None:
        return None

    async def register(*_args: Any, **_kwargs: Any) -> None:
        raise GuestError("guest_refused", "register_prompt")

    monkeypatch.setattr(records, "get", get)
    monkeypatch.setattr(keeper, "vm_running", vm_running)
    monkeypatch.setattr(credit, "deferred", lambda _env, _session: False)
    monkeypatch.setattr(acting, "turn_actor", turn_actor)
    monkeypatch.setattr(acting, "continuation", continuation)
    monkeypatch.setattr(speaker, "register", register)
    deliverer: Any = type("Deliverer", (), {"env": Env()})()
    assert run(keeper.notify(deliverer, ITEM.session_id, "n", "text")) is False  # the session is gone
    sessions.extend([Session(), Session()])
    assert run(keeper.notify(deliverer, ITEM.session_id, "n", "text")) is False  # its VM does not run
    assert run(keeper.notify(deliverer, ITEM.session_id, "n", "text")) is False  # the guest refused it
    assert any("notice_failed" in line and "code=guest_refused" in line for line in deliverer.env.lines)


def test_an_identity_that_cannot_be_used_or_connected_skips_the_round(monkeypatch: pytest.MonkeyPatch) -> None:
    resolved: list[Any] = [CheckFailed("github_not_connected"), None]

    async def load(*_args: Any) -> Any:
        return type("Settings", (), {"allows": lambda _self, _repo: True, "protected_branches": []})()

    async def resolve(_request: Any) -> Any:
        found = resolved.pop(0)
        if isinstance(found, Exception):
            raise found
        return found

    monkeypatch.setattr(workgroup_settings, "load", load)
    monkeypatch.setattr(identity, "resolve", resolve)
    env: Any = Env()
    env.storage_key = b"k"
    session: Any = Session()
    for _ in range(2):
        with pytest.raises(keeper.Skip, match="identity"):
            run(keeper._client_data(env, session, "actor"))

    async def get(_conn: Any, _sid: str) -> Any:
        return Session()

    async def turn_actor(_conn: Any, _sid: str) -> str:
        return "actor"

    async def client_data(*_args: Any) -> Any:
        return None, {}, await load()

    class Refused:
        async def __aenter__(self) -> Any:
            raise ops.NotConnected()

        async def __aexit__(self, *exc: object) -> None:
            return None

    def identity_client(*_args: Any) -> Refused:
        return Refused()

    monkeypatch.setattr(records, "get", get)
    monkeypatch.setattr(acting, "turn_actor", turn_actor)
    monkeypatch.setattr(keeper, "_client_data", client_data)
    monkeypatch.setattr(ops, "identity_client", identity_client)
    deliverer: Any = type("Deliverer", (), {"env": env})()
    with pytest.raises(keeper.Skip, match="not_connected"):
        run(keeper.keep(deliverer, ITEM))


def test_a_base_ref_that_cannot_be_read_counts_as_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def tip(_client: Any, _repo: str, _ref: str) -> str:
        raise CheckFailed("not_found")

    monkeypatch.setattr(merge_base, "_tip", tip)
    client: Any = None
    assert run(keeper._unchanged(client, ITEM, ("main", B))) is False
