"""The branch keeper's refusals and fallbacks (`agent_runner.github.keeper`, HOT-43 and HOT-54) with in-memory
stand-ins: a pull request it leaves alone, a workspace it does not trust, a merge commit GitHub answers differently, an
import or a notice that fails, an identity it cannot use, too many contents to read, renames it cannot apply and a base
ref it cannot read; and, in a series that takes IDs (ADR-504 section 6), a conversion in the keeper's merge and a later
notice named from the trees. The rounds against the GitHub double are in `test_keeper.py`."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.github import (
    checkout,
    gitobj,
    identity,
    keeper,
    keeper_migrations,
    merge_base,
    merge_prep,
    ops,
    pulls,
    snapshot,
    vendor_names,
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
SIGNER = keeper.Signer("agent", "1+agent@users.noreply.github.com", bytes(32))
ITEM = keeper.Candidate("01930005-0000-7000-8000-000000000001", REPO, 1)


@dataclass
class Session:
    state: str = "idle"
    id: str = ITEM.session_id
    wg_id: str = "01930005-0000-7000-8000-0000000000aa"
    owner_id: str | None = None
    task_id: str = "01930005-0000-7000-8000-0000000000bb"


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

    def wall(self) -> float:
        return 1_796_324_400.0  # 2026-12-03 19:00:00 UTC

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

    async def read_pull(_client: Any, _repo: str, _number: int, **_kw: Any) -> dict[str, Any]:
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

    async def take(*_args: Any, fmt: str) -> Any:
        assert fmt == "sha1"  # the format of the head's ID (`keeper.workspace_is_head`)
        return type("Snap", (), {"skipped": [{"path": "big.bin"}], "files": {}})()

    monkeypatch.setattr(merge_prep, "latest", latest)
    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    monkeypatch.setattr(snapshot, "take", take)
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
    # the text goes inline, GitHub builds another tree, the text goes as a blob and GitHub stores another one
    blobs: Any = Client({"GET /repos/": {"tree": {"sha": A}}, "POST /repos/": {"sha": C}})
    with pytest.raises(keeper.Skip, match="blob_mismatch"):
        run(keeper.merge_commit(blobs, REPO, PULL, computed(tmp_path / "1", new), SIGNER))
    same = computed(tmp_path / "2", {})  # only a deletion: no blob to upload
    trees: Any = Client({"GET /repos/": {"tree": {"sha": A}}, "POST /repos/": {"sha": C}})
    with pytest.raises(keeper.Skip, match="tree_mismatch"):
        run(keeper.merge_commit(trees, REPO, PULL, same, SIGNER))


def test_a_merge_message_the_name_rule_refuses_uploads_nothing(tmp_path: Path) -> None:
    """ADR-657: the merge message names the pull request by number, never its branch; a base or migration name that
    holds a refused word skips the round before any blob, tree or commit reaches GitHub."""
    nothing: Any = Client({})  # every request would fail the test
    named = keeper.Pull("cla" + "ude/fix", A, "main", B, C)  # a branch name is not part of the message
    assert vendor_names.findings(keeper.MESSAGE.format(base="main", number=7)) == []
    note = "Migration numbers: 0051_" + "son" + "net_cache was renamed."
    with pytest.raises(keeper.Skip, match="vendor_names"):
        run(keeper.merge_commit(nothing, REPO, named, computed(tmp_path, {}), SIGNER, migrations=note, number=7))


def test_a_co_author_trailer_the_name_rule_refuses_uploads_nothing(tmp_path: Path) -> None:
    """ADR-657: a company App's merge commit names the acting person as co-author; the message is judged with that
    trailer, before any blob, tree or commit reaches GitHub."""
    nothing: Any = Client({})  # every request would fail the test
    named = ({"name": "cla" + "ude-bot", "email": "1+someone@users.noreply.github.com"},)
    app = keeper.Signer("app[bot]", "2+app[bot]@users.noreply.github.com", None, named)
    with pytest.raises(keeper.Skip, match="vendor_names"):
        run(keeper.merge_commit(nothing, REPO, PULL, computed(tmp_path, {}), app, number=7))


def test_an_import_that_fails_leaves_the_workspace_stale(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def guest_for(_env: Any, _session: Any) -> Guest:
        raise snapshot.NoGuest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    env: Any = Env()
    session: Any = Session()
    known = merge_prep.Known("d", C, "feature")
    assert run(keeper.refresh(env, session, REPO, computed(tmp_path, {}), known)) is False


async def still_acting(_context: Any, _conn: Any, _sid: str, person: str | None) -> str | None:
    """The person still writes in the session's workgroup (the verified log is not part of these edges)."""
    return person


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
    monkeypatch.setattr(acting, "still_acting", still_acting)
    monkeypatch.setattr(acting, "continuation", continuation)
    monkeypatch.setattr(speaker, "register", register)

    async def free(*_args: Any) -> bool:
        return False

    monkeypatch.setattr(keeper, "_interrupted", free)
    lock = asyncio.Lock()
    deliverer: Any = type("Deliverer", (), {"env": Env(), "wanted": set(), "lock": lambda _self, _sid: lock})()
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
        return keeper.Stand("actor"), {}, await load()  # the stand-in the round opens its client for (`Stand.on`)

    class Refused:
        async def __aenter__(self) -> Any:
            raise ops.NotConnected()

        async def __aexit__(self, *exc: object) -> None:
            return None

    def identity_client(*_args: Any) -> Refused:
        return Refused()

    monkeypatch.setattr(records, "get", get)
    monkeypatch.setattr(acting, "turn_actor", turn_actor)
    monkeypatch.setattr(acting, "still_acting", still_acting)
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
    conflicts: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.head = {**self.origin, "db/0002_mine.sql": mig(b"mine"), "docs/n.md": mig(b"0002_mine\n")}
        self.base = {**self.origin, "db/0002_theirs.sql": mig(b"theirs"), "docs/n.md": mig(b"base\n")}
        self.result = {**self.head, "db/0002_theirs.sql": self.base["db/0002_theirs.sql"]}

    async def tree_files(
        self, _client: Any, _repo: str, _sha: str, _fmt: str | None = None
    ) -> dict[str, tuple[str, str]]:
        return self.head

    async def compute(self, *_args: Any, **_kwargs: Any) -> keeper.Computed:
        store = merge_base.Store(self.tmp_path / f"blobs{len(self.computed)}")
        for text in (b"a", b"mine", b"0002_mine\n", b"theirs"):
            store.put(text)
        found = keeper.Computed(self.head, self.base, dict(self.result), dict(self.conflicts), store, self.origin)
        self.computed.append(found)
        return found

    async def fill(
        self, _context: Any, _client: Any, _repo: str, _tips: Any, *, wanted: set[str], store: Any, task_id: Any = None
    ) -> str:
        self.asked.append(set(wanted))
        if self.refusals and self.refusals.pop(0):
            raise merge_base.TooManyBlobs
        return "local"

    async def merge_commit(
        self, _client: Any, _repo: str, _pull: Any, _found: Any, _signer: Any, *, migrations: str = "", number: int = 0
    ) -> str:
        self.messages.append(migrations)
        return C

    def act(self) -> tuple[str, str | None, list[str], str]:
        env: Any = Env()
        session: Any = Session()
        client: Any = None
        found: tuple[str, str | None, list[str], str] = run(
            keeper.act(
                type("Deliverer", (), {"env": env})(),
                session,
                ITEM,
                client=client,
                pull=PULL,
                scratch=self.tmp_path,
                signer=SIGNER,
            )
        )
        return found


@pytest.fixture
def stage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Stage:
    found = Stage(tmp_path)

    async def yes(*_args: Any, fmt: str) -> bool:
        assert fmt == "sha1"  # the format of the pull request head's ID
        return True

    async def declared(*_args: Any) -> tuple[Series, ...]:
        return (Series("db", "db"),)

    monkeypatch.setattr(merge_base, "tree_files", found.tree_files)
    monkeypatch.setattr(keeper, "workspace_is_head", yes)
    monkeypatch.setattr(keeper, "compute", found.compute)
    monkeypatch.setattr(keeper_migrations, "declared", declared)
    monkeypatch.setattr(merge_base, "fill", found.fill)
    monkeypatch.setattr(keeper, "merge_commit", found.merge_commit)

    async def marker(*_args: Any) -> int:
        return 0

    async def merged(*_args: Any, **_kwargs: Any) -> str:
        return keeper.MERGED

    monkeypatch.setattr(keeper, "_marker", marker)
    monkeypatch.setattr(keeper, "_merged", merged)  # the switch itself is tested against the GitHub double
    monkeypatch.setattr(keeper, "refresh", yes)
    monkeypatch.setattr(checkout, "modes_kept", yes)  # the directory holds git's modes (HOT-62)
    return found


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


def test_a_held_rename_is_told_without_a_merge(stage: Stage, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-497 step 4b: a finding the keeper renames nothing for gives no merge (before, the keeper merged the clean
    base anyway, at every move of the base, and the finding stayed)."""

    async def two(*_args: Any) -> tuple[Series, ...]:
        return (Series("db", "db"), Series("hub", "hub"))

    monkeypatch.setattr(keeper_migrations, "declared", two)
    stage.head["hub/0002_mine.sql"] = mig(b"hub")  # the same old name in a second series: held
    stage.result["hub/0002_mine.sql"] = stage.head["hub/0002_mine.sql"]
    outcome, sha, paths, told = stage.act()
    assert (outcome, sha, paths) == (keeper.FINDINGS, None, [])
    assert "0002_mine" in told
    assert stage.messages == []  # no merge commit
    assert stage.asked == []  # nothing read for a merge


def test_renames_apply_refuses_still_leave_the_note_in_the_merge_commit(stage: Stage) -> None:
    stage.result["db/0003_mine.sql"] = mig(b"other")  # the target path exists already
    outcome, _sha, _paths, told = stage.act()
    assert outcome == keeper.MERGED
    assert stage.messages == [told]  # the merge commit carries the note, so a later notice can name it again
    assert "rename it to 0003_mine.sql" in told
    # without a migration of the branch the base took, a clean base is left alone at once (ADR-497)
    stage.head.pop("db/0002_mine.sql")
    stage.result.pop("db/0002_mine.sql")
    stage.refusals[:] = [1]
    assert stage.act() == (keeper.QUIET, None, [], "")
    assert len(stage.asked) == 1  # nothing read for it


def test_too_many_contents_without_base_versions_leave_the_branch_behind(stage: Stage) -> None:
    """A rename whose merge changes no file of the base (no base versions to read): too many contents of the merge
    itself leave the branch behind at once."""
    stage.head["docs/n.md"] = stage.base["docs/n.md"]
    stage.result["docs/n.md"] = stage.base["docs/n.md"]
    stage.refusals[:] = [1]
    assert stage.act()[:2] == (keeper.BEHIND, None)
    assert len(stage.asked) == 1


def test_a_base_ref_that_cannot_be_read_counts_as_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def tip(_client: Any, _repo: str, _ref: str) -> str:
        raise CheckFailed("not_found")

    monkeypatch.setattr(merge_base, "_tip", tip)
    client: Any = None
    assert run(keeper._unchanged(client, ITEM, ("main", B))) is False
    # the same for the branch of a quiet round (ADR-497); without one only the base decides
    assert run(keeper._head_unchanged(client, ITEM, ("feature", B))) is False
    assert run(keeper._head_unchanged(client, ITEM, None)) is True
    context = SimpleNamespace()
    assert keeper.quiet_heads(context) is keeper.quiet_heads(context)


def test_a_numbered_migration_in_an_id_series_is_converted_in_the_merge(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-504 section 6: in a series the base names in `.agent/migration-ids.json` the keeper converts the branch's
    numbered migration to an ID from the time of the round (`SessionEnv.wall`, 2026-12-03 19:00:00 UTC)."""

    async def with_ids(*_args: Any) -> tuple[Series, ...]:
        return (Series("db", "db", ids=True),)

    async def no_rivals(*_args: Any, **_kwargs: Any) -> keeper_migrations.Rivals:
        return keeper_migrations.Rivals()  # the reads of `rivals` run against the double in test_keeper.py

    monkeypatch.setattr(keeper_migrations, "declared", with_ids)
    monkeypatch.setattr(keeper_migrations, "rivals", no_rivals)
    outcome, sha, _paths, told = stage.act()
    assert (outcome, sha) == (keeper.MERGED, C)
    assert "db/0002_mine.sql -> db/20261203190000_mine.sql" in told
    assert "was not read): docs/n.md;" in told  # its base version is not in the stage's store
    assert stage.messages == [told]


def test_a_later_notice_names_the_conversion_from_the_trees(monkeypatch: pytest.MonkeyPatch) -> None:
    """A notice handed over in a later round (`keeper.recall`) for a row the keeper did not merge."""
    trees = {
        C: {"db/0001_a.sql": mig(b"a")},
        A: {"db/0001_a.sql": mig(b"a"), "db/0002_mine.sql": mig(b"mine")},
        B: {"db/0001_a.sql": mig(b"a"), "db/20261203101530_theirs.sql": mig(b"theirs")},
    }

    async def tree_files(_client: Any, _repo: str, sha: str, fmt: str | None = None) -> dict[str, tuple[str, str]]:
        assert fmt == "sha1"  # the format of the pull request head's ID (`merge_base.tree_files`)
        return trees[sha]

    async def with_ids(*_args: Any) -> tuple[Series, ...]:
        return (Series("db", "db", ids=True),)

    async def no_rivals(*_args: Any, **_kwargs: Any) -> keeper_migrations.Rivals:
        return keeper_migrations.Rivals()

    monkeypatch.setattr(merge_base, "tree_files", tree_files)
    monkeypatch.setattr(keeper_migrations, "declared", with_ids)
    monkeypatch.setattr(keeper_migrations, "rivals", no_rivals)
    row = keeper.Row(keeper.FINDINGS, None, [], datetime(2026, 12, 3, tzinfo=UTC), False)
    client: Any = None
    told = run(keeper.recall(client, ITEM, PULL, row))
    assert "db 0002_mine.sql: the name is not <id>_<name>.sql" in told
    assert "rename it to 20261203101531_mine.sql" in told

    async def unreadable(*_args: Any, **_kwargs: Any) -> Any:
        raise GitHubError("server_error", status=502)

    # the reads of `rivals` fail: a conflict notice is still named without them; a findings notice waits, since an
    # empty note from a partial read would count as fixed
    monkeypatch.setattr(keeper_migrations, "rivals", unreadable)
    conflict = keeper.Row(keeper.CONFLICT, None, ["src/app.py"], datetime(2026, 12, 3, tzinfo=UTC), False)
    assert run(keeper.recall(client, ITEM, PULL, conflict)) == told
    with pytest.raises(GitHubError):
        run(keeper.recall(client, ITEM, PULL, row))


def test_a_conflict_is_told_although_the_other_pull_requests_cannot_be_read(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-504 section 6: the tie-break reads the other open pull requests; when that fails, a conflict is still told
    (without the tie-break), and a round without a conflict fails as a whole and is retried."""

    async def unreadable(*_args: Any, **_kwargs: Any) -> Any:
        raise GitHubError("server_error", status=502)

    monkeypatch.setattr(keeper_migrations, "rivals", unreadable)
    stage.conflicts["src/app.py"] = "content"
    outcome, sha, paths, _told = stage.act()
    assert (outcome, sha, paths) == (keeper.CONFLICT, None, ["src/app.py"])
    stage.conflicts.clear()
    with pytest.raises(GitHubError):
        stage.act()
