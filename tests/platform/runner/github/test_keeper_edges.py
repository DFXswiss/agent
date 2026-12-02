"""The branch keeper's refusals and fallbacks (`agent_runner.github.keeper`, HOT-43 and HOT-54) with in-memory
stand-ins: a pull request it leaves alone, a workspace it does not trust, a merge commit GitHub answers differently, an
import or a notice that fails, an identity it cannot use, too many contents to read, renames it cannot apply and a base
ref it cannot read. The rounds against the GitHub double are in `test_keeper.py`."""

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
from agent_runner.github import (
    checkout,
    gitobj,
    heavy,
    identity,
    keeper,
    keeper_migrations,
    merge_base,
    merge_prep,
    ops,
    pulls,
    snapshot,
)
from agent_runner.github.client import GitHubError
from agent_runner.github.migration_numbers import Series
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


class Signed:
    """A signer with the data of the signing identity and an attribution (FIX-03); never reached where the merge
    commit is refused before it is made."""

    request: Any = type("Request", (), {"operation": None})()

    async def attribution(self) -> tuple[dict[str, Any], dict[str, Any]]:
        return {"github_identity": "signing"}, {"signing": "key"}


NEVER: Any = (Signed(), {})


def test_a_merge_without_a_usable_identity_is_not_signed_and_not_made(monkeypatch: pytest.MonkeyPatch) -> None:
    """FIX-03: the identity of the merge commit is resolved only when the keeper merges; when none can be used, there
    is no attribution (the keeper does not merge) and the log says so."""

    async def resolve(_request: Any) -> Any:
        raise CheckFailed("github_not_connected")

    monkeypatch.setattr(identity, "resolve", resolve)
    env: Any = Env()
    request: Any = type("Request", (), {"session": Session()})()
    assert run(keeper.Signer(request, env).attribution()) is None
    assert any("unsigned_refused" in line and "code=identity" in line for line in env.lines)


def test_a_merge_commit_github_answers_differently_is_not_made(tmp_path: Path) -> None:
    new = {"README.md": ("100644", gitobj.blob_sha(b"new\n"))}
    blobs: Any = Client({"POST /repos/": {"sha": C}})
    with pytest.raises(keeper.Skip, match="blob_mismatch"):
        run(keeper.merge_commit(blobs, REPO, PULL, computed(tmp_path / "1", new), signed=NEVER))
    same = computed(tmp_path / "2", {})  # only a deletion: no blob to upload
    trees: Any = Client({"GET /repos/": {"tree": {"sha": A}}, "POST /repos/": {"sha": C}})
    with pytest.raises(keeper.Skip, match="tree_mismatch"):
        run(keeper.merge_commit(trees, REPO, PULL, same, signed=NEVER))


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
            run(keeper._client_data(env, session, "actor", REPO))

    async def get(_conn: Any, _sid: str) -> Any:
        return Session()

    async def turn_actor(_conn: Any, _sid: str) -> str:
        return "actor"

    async def client_data(*_args: Any) -> Any:
        return None, {}, await load(), Signed()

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


MIG = "100644"


def mig(text: bytes) -> tuple[str, str]:
    return (MIG, gitobj.blob_sha(text))


@dataclass
class Stage:
    """`keeper.act` on a branch whose `db/0002_mine.sql` the base took, with `docs/n.md` naming it (HOT-54)."""

    tmp_path: Path
    origin: dict[str, tuple[str, str]] = field(default_factory=lambda: {"db/0001_a.sql": mig(b"a")})
    head: dict[str, tuple[str, str]] = field(default_factory=dict)
    base: dict[str, tuple[str, str]] = field(default_factory=dict)
    result: dict[str, tuple[str, str]] = field(default_factory=dict)
    refusals: list[int] = field(default_factory=list)
    """One entry per `merge_base.fill`: 1 raises `TooManyBlobs`."""
    asked: list[set[str]] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    computed: list[keeper.Computed] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.head = {**self.origin, "db/0002_mine.sql": mig(b"mine"), "docs/n.md": mig(b"0002_mine\n")}
        self.base = {**self.origin, "db/0002_theirs.sql": mig(b"theirs"), "docs/n.md": mig(b"base\n")}
        self.result = {**self.head, "db/0002_theirs.sql": self.base["db/0002_theirs.sql"]}

    async def tree_files(self, _client: Any, _repo: str, _sha: str) -> dict[str, tuple[str, str]]:
        return self.head

    async def compute(self, *_args: Any, **_kwargs: Any) -> keeper.Computed:
        store = merge_base.Store(self.tmp_path / f"blobs{len(self.computed)}")
        for text in (b"a", b"mine", b"0002_mine\n", b"theirs"):
            store.put(text)
        found = keeper.Computed(self.head, self.base, dict(self.result), {}, store, self.origin)
        self.computed.append(found)
        return found

    async def fill(self, _context: Any, _client: Any, _repo: str, _tips: Any, *, wanted: set[str], store: Any) -> str:
        self.asked.append(set(wanted))
        if self.refusals and self.refusals.pop(0):
            raise merge_base.TooManyBlobs
        return "local"

    async def merge_commit(
        self, _client: Any, _repo: str, _pull: Any, _found: Any, migrations: str = "", *, signed: Any
    ) -> str:
        assert signed is not None
        self.messages.append(migrations)
        return C

    def act(self, env: Any = None) -> tuple[str, str | None, list[str], str]:
        session: Any = Session()
        client: Any = None
        stub: Any = Signed()
        used: Any = env or Env()
        found: tuple[str, str | None, list[str], str] = run(
            keeper.act(used, session, ITEM, client=client, pull=PULL, scratch=self.tmp_path, signer=stub)
        )
        return found


class Writer:
    """The client of the signing identity (FIX-03); `refused`: the identity does not open; `low`: its account's
    quota is below the reserve (HOT-52)."""

    def __init__(self, refused: bool = False, low: bool = False) -> None:
        self.refused = refused
        self.budget_low = low
        self.opened: list[Any] = []

    def __call__(self, _context: Any, _operation: Any, data: Any) -> Writer:
        self.opened.append(data)
        return self

    def low(self) -> bool:
        return self.budget_low

    async def __aenter__(self) -> Any:
        if self.refused:
            raise ops.NotConnected()
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


@pytest.fixture
def stage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Stage:
    found = Stage(tmp_path)
    monkeypatch.setattr(ops, "identity_client", Writer())

    async def yes(*_args: Any) -> bool:
        return True

    async def declared(*_args: Any) -> tuple[Series, ...]:
        return (Series("db", "db"),)

    monkeypatch.setattr(merge_base, "tree_files", found.tree_files)
    monkeypatch.setattr(keeper, "workspace_is_head", yes)
    monkeypatch.setattr(keeper, "compute", found.compute)
    monkeypatch.setattr(keeper_migrations, "declared", declared)
    monkeypatch.setattr(merge_base, "fill", found.fill)
    monkeypatch.setattr(keeper, "merge_commit", found.merge_commit)
    monkeypatch.setattr(keeper, "refresh", yes)
    monkeypatch.setattr(checkout, "modes_kept", yes)  # the directory holds git's modes (HOT-62)
    return found


def test_the_merge_is_written_with_the_identity_that_signs_it(stage: Stage, monkeypatch: pytest.MonkeyPatch) -> None:
    """FIX-03: the blobs, tree, commit and ref update of the keeper's merge go out with the client of the identity its
    signature belongs to; when that identity does not open, nothing is merged and the session merges itself."""
    writer = Writer()
    monkeypatch.setattr(ops, "identity_client", writer)
    assert stage.act()[:2] == (keeper.MERGED, C)
    assert writer.opened == [{"github_identity": "signing"}]
    monkeypatch.setattr(ops, "identity_client", Writer(refused=True))
    env: Any = Env()
    assert stage.act(env)[:2] == (keeper.BEHIND, None)
    assert any("unsigned_refused" in line and "code=not_connected" in line for line in env.lines)
    # the writing account's quota below its reserve: no merge in this round, a later round merges (HOT-52)
    monkeypatch.setattr(ops, "identity_client", Writer(low=True))
    merged = len(stage.messages)
    with pytest.raises(keeper.Skip, match="quota_low"):
        stage.act()
    assert len(stage.messages) == merged


def test_too_many_base_versions_cost_only_the_references(stage: Stage) -> None:
    """HOT-54: base versions too many to read only cost the line-by-line references (the file keeps its text and is
    named); too many contents of the merge itself leave the branch behind."""
    stage.refusals[:] = [1, 0]  # the base version of docs/n.md is one content too many
    outcome, sha, _paths, told = stage.act()
    assert (outcome, sha) == (keeper.MERGED, C)
    assert stage.base["docs/n.md"][1] in stage.asked[0]
    assert stage.base["docs/n.md"][1] not in stage.asked[1]
    assert "db/0002_mine.sql -> db/0003_mine.sql" in told
    assert "These files of the branch were left alone and may still name an old name" in told
    assert "was not read): docs/n.md;" in told
    assert stage.messages == [told]
    assert stage.computed[-1].result["docs/n.md"] == stage.head["docs/n.md"]  # its text is left alone
    stage.refusals[:] = [1, 1]
    assert stage.act()[:2] == (keeper.BEHIND, None)


def test_a_merge_with_a_held_rename_says_the_platform_renamed_nothing(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def two(*_args: Any) -> tuple[Series, ...]:
        return (Series("db", "db"), Series("hub", "hub"))

    monkeypatch.setattr(keeper_migrations, "declared", two)
    stage.head["hub/0002_mine.sql"] = mig(b"hub")  # the same old name in a second series: held
    stage.result["hub/0002_mine.sql"] = stage.head["hub/0002_mine.sql"]
    outcome, _sha, _paths, told = stage.act()
    assert outcome == keeper.MERGED
    assert "the platform renamed nothing because 0002_mine also names another migration" in told
    assert stage.messages == [told]


def test_renames_apply_refuses_still_leave_the_note_in_the_merge_commit(stage: Stage) -> None:
    stage.result["db/0003_mine.sql"] = mig(b"other")  # the target path exists already
    outcome, _sha, _paths, told = stage.act()
    assert outcome == keeper.MERGED
    assert stage.messages == [told]  # the merge commit carries the note, so a later notice can name it again
    assert "rename it to 0003_mine.sql" in told
    # without renames, too many contents leave the branch behind at once
    stage.head.pop("db/0002_mine.sql")
    stage.result.pop("db/0002_mine.sql")
    stage.refusals[:] = [1]
    assert stage.act()[:2] == (keeper.BEHIND, None)
    assert len(stage.asked) == 2


def test_a_base_ref_that_cannot_be_read_counts_as_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def tip(_client: Any, _repo: str, _ref: str) -> str:
        raise CheckFailed("not_found")

    monkeypatch.setattr(merge_base, "_tip", tip)
    client: Any = None
    assert run(keeper._unchanged(client, ITEM, ("main", B))) is False
