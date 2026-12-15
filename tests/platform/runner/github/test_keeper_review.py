"""U-RUN-github: the defects of the review of HOT-43 in the branch keeper, against the GitHub double and the real guest
file code. The tests of defects 2 to 4 and of the second review are red on the state of the review (`782e742ed`); the
tests of defect 7 cover branches of the keeper that worked before and only had no test:

- an instruction of a person never waits for the keeper: the keeper takes the session's lock only for its short
  switch, never while somebody waits for it or queued for it, and gives way at every safe point (defect 2);
- a daemon that stops between moving the branch and the import leaves a `merging` row the next round finishes, also
  when commits came on top of the merge; a failure of the branch update after which GitHub may have moved the branch
  leaves the row (defect 3, second review);
- the keeper's merge commit is signed with the identity's key, and without a key the keeper never merges (defect 4);
- a conflict notice of an older base tip is dropped, and a call of `run_once` before an earlier one ended leaves a
  candidate whose round still runs alone (second review; the daemon's loop never makes such a call);
- every branch of the keeper is covered (defect 7).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.github import identity, keeper, merge_base, merge_prep, ops
from agent_runner.github.client import GitHubError
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.operations import pipeline as pipeline_module
from agent_runner.operations.extensions import CheckFailed
from agent_runner.prompts import queue
from agent_runner.prompts.deliver import Deliverer as RealDeliverer
from agent_runner.sessions import records

from ..credentials.kit import ALICE, RELEASED_WG
from . import test_keeper, test_merge_base
from .conftest import REPO
from .run10_kit import R10, PublicHost, run10
from .test_keeper import MINE, SIGNED, THEIRS, guest, item, opened, ready, state
from .test_merge_base import repo, root_of


def keyed_world(**extra_files: Any) -> dict[str, Any]:
    """`test_keeper.keyed_world` with the branch's own migration `MINE`: since ADR-497 the keeper merges a clean base
    only when it took a migration number of the branch, and these tests are about how it merges."""
    return test_keeper.keyed_world(**{MINE: "mine\n", **extra_files})


def world(**extra_files: Any) -> dict[str, Any]:
    """`test_merge_base.world` with the branch's own migration `MINE` (see `keyed_world`)."""
    return test_merge_base.world(**{MINE: "mine\n", **extra_files})


def advance(github: Any, branch: str, files: dict[str, Any]) -> str:
    """`test_merge_base.advance`; a move of `main` also takes the number of `MINE` (see `keyed_world`)."""
    return test_merge_base.advance(github, branch, {**THEIRS, **files} if branch == "main" else files)


class Intercept(httpx.AsyncBaseTransport):
    """The double, except for requests `answer` takes (it returns a response or None)."""

    def __init__(self, url: str, answer: Callable[[httpx.Request], httpx.Response | None]) -> None:
        self.inner = PublicHost(url)
        self.answer = answer

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        found = self.answer(request)
        return found if found is not None else await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.close()  # this transport is the test's own: closing it ends the shared one too


def intercept(r: R10, github: Any, answer: Callable[[httpx.Request], httpx.Response | None]) -> None:
    """Answers of `answer` for every later GitHub request of the daemon (the settings are made at the first one)."""
    r.ok.env.context.github_settings.transport = Intercept(github.url, answer)
    r.ok.env.context.github_settings.cache.clear()


def pull_json(github: Any, **changes: Any) -> dict[str, Any]:
    head = repo(github).refs["refs/heads/feature"]
    found: dict[str, Any] = {
        "number": 1,
        "state": "open",
        "merged": False,
        "head": {"ref": "feature", "sha": head, "repo": {"full_name": REPO}},
        "base": {"ref": "main", "sha": head, "repo": {"full_name": REPO}},
    }
    for key, value in changes.items():
        if isinstance(value, dict):
            found[key] = {**found[key], **value}
        else:
            found[key] = value
    return found


def answering(path_end: str, status: int, body: Any, method: str = "GET") -> Callable[[httpx.Request], Any]:
    def answer(request: httpx.Request) -> httpx.Response | None:
        if request.method == method and request.url.path.endswith(path_end):
            return httpx.Response(status, json=body)
        return None

    return answer


def clean_line_merge(github: Any) -> None:
    """Both sides change README.md in other lines: the clean line merge is a blob neither side has (uploaded)."""
    advance(github, "main", {"README.md": "base\nhello\nworld\n"})


def two_sided_world() -> dict[str, Any]:
    return keyed_world(**{"README.md": "hello\nworld\nfeature\n"})


async def rows(r: R10) -> list[tuple[str, bool]]:
    async with r.ok.env.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT outcome, notified_at IS NOT NULL FROM runner.branch_keeper ORDER BY created_at"
        )
        return [(str(a), bool(b)) for a, b in await cur.fetchall()]


# -- defect 2: an instruction never waits ----------------------------------------------------------------------------


def test_a_waiting_prompt_stops_the_keeper_before_it_moves_the_branch(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=keyed_world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        head = repo(github).refs["refs/heads/feature"]
        deliverer.wanted.add(sid)  # the deliverer waits for the session's lock with a person's prompt
        with pytest.raises(keeper.Skip, match="prompt_waiting"):
            await keeper.keep(deliverer, item(sid))
        assert repo(github).refs["refs/heads/feature"] == head  # nothing moved, nothing imported
        assert await rows(r) == []
        assert not (root_of(r, sid) / "docs" / "new.md").exists()
        deliverer.wanted.clear()
        assert await keeper.keep(deliverer, item(sid)) == keeper.MERGED  # the next round goes on

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_the_keeper_never_waits_for_a_held_lock(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=keyed_world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        lock = deliverer.lock(sid)
        await lock.acquire()  # a delivery holds it
        try:
            async with asyncio.timeout(30):  # gives way at once, never waits for the delivery
                with pytest.raises(keeper.Skip, match="prompt_waiting"):
                    await keeper.keep(deliverer, item(sid))
        finally:
            lock.release()
        assert await rows(r) == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_prompt_that_arrives_while_the_keeper_takes_the_lock_comes_first(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=keyed_world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)
    answers = iter([False, True])
    real = keeper._interrupted

    async def second_time(deliverer: Any, session_id: str, marker: int | None) -> bool:
        await real(deliverer, session_id, marker)
        return next(answers)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        monkeypatch.setattr(keeper, "_interrupted", second_time)
        with pytest.raises(keeper.Skip, match="prompt_waiting"):
            await keeper.keep(deliverer, item(sid))
        assert not deliverer.locks[sid].locked()

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_prompt_queued_while_the_keeper_looks_comes_first(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The look at the session (`_interrupted`) found nothing, but a delivery asked for the lock while it ran: the
    check right before the acquire gives way to it."""
    github = start_github(world=keyed_world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)
    real = keeper._interrupted

    async def queued_meanwhile(deliverer: Any, session_id: str, marker: int | None) -> bool:
        found = await real(deliverer, session_id, marker)
        deliverer.wanted.add(session_id)  # a person's prompt now waits for the session's lock
        return found

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        head = repo(github).refs["refs/heads/feature"]
        monkeypatch.setattr(keeper, "_interrupted", queued_meanwhile)
        with pytest.raises(keeper.Skip, match="prompt_waiting"):
            await keeper.keep(deliverer, item(sid))
        assert not deliverer.lock(sid).locked()
        assert repo(github).refs["refs/heads/feature"] == head
        assert await rows(r) == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_the_keeper_waits_while_an_operation_waits_for_github(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HOT-52: while an operation a person waits for is held for GitHub, the keeper asks GitHub nothing."""
    github = start_github(world=keyed_world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        pipeline = r.ok.pipeline
        monkeypatch.setattr(pipeline_module, "existing", lambda _context: pipeline)
        pipeline._quota_until["01930005-0000-7000-8000-0000000000ee"] = ("github_quota", 0.0, sid)
        before = len(github.paths())
        with pytest.raises(keeper.Skip, match="github_waiting"):
            await keeper.keep(deliverer, item(sid))
        assert len(github.paths()) == before
        pipeline._quota_until.clear()
        assert await keeper.keep(deliverer, item(sid)) == keeper.MERGED

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_interruptions_the_keeper_gives_way_to(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        marker = await keeper._marker(deliverer.env, sid)
        assert not await keeper._interrupted(deliverer, sid, marker)
        assert not await keeper._interrupted(deliverer, sid, None)
        assert await keeper._interrupted(deliverer, sid, marker + 1)  # a prompt came since the export
        assert await keeper._interrupted(deliverer, "01930005-0000-7000-8000-000000000077", None)  # gone
        await state(r, sid, "working")
        assert await keeper._interrupted(deliverer, sid, None)  # a turn runs
        await state(r, sid, "idle")

        async def open_rows(_conn: Any, _sid: str) -> list[object]:
            return [object()]

        monkeypatch.setattr(queue, "open_rows", open_rows)
        assert await keeper._interrupted(deliverer, sid, None)  # a delivery is open

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_the_deliverer_names_the_sessions_whose_prompt_waits(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        real = RealDeliverer(r.ok.kit.session_env, idle_seconds=60)
        lock = real.lock(sid)
        await lock.acquire()
        task = asyncio.ensure_future(real.advance(sid))
        await asyncio.sleep(0.01)
        assert sid in real.wanted  # the keeper sees it at its next safe point
        lock.release()
        await task
        assert not real.wanted
        assert not lock.locked()

    run10(store_dsn, github, tmp_path, body)


def test_candidates_run_side_by_side(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    files = guest(tmp_path)
    running: list[int] = []
    most = [0]

    async def slow(_deliverer: Any, _item: Any) -> None:
        running.append(1)
        most[0] = max(most[0], len(running))
        await asyncio.sleep(0.05)
        running.pop()

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        await opened(r, sid, 2)
        monkeypatch.setattr(keeper, "keep", slow)
        await keeper.run_once(deliverer)
        assert most[0] == 2  # within one round a slow candidate delays no other

    run10(store_dsn, github, tmp_path, body, guest=files)


# -- defect 3: a stopped daemon between the ref update and the import ------------------------------------------------


def test_a_merging_row_whose_branch_moved_is_finished_as_stale(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=keyed_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        head = repo(github).refs["refs/heads/feature"]
        base = repo(github).refs["refs/heads/main"]
        # the daemon stopped after the ref update: the branch is at the merge commit, the row says `merging`
        async with r.ok.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.branch_keeper (session_id, repo, number, base_sha, head_sha, outcome, merge_sha)"
                " VALUES (%s, %s, 1, %s, %s, 'merging', %s)",
                (sid, REPO.lower(), base, head, head),
            )
        assert await keeper.keep(deliverer, item(sid)) == keeper.STALE
        assert await rows(r) == [("stale", True)]
        [(_to, _id, text, _line)] = files.prompts
        assert "could not be updated" in text

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_merging_row_whose_branch_never_moved_goes(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=keyed_world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        base = repo(github).refs["refs/heads/main"]
        async with r.ok.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.branch_keeper (session_id, repo, number, base_sha, head_sha, outcome, merge_sha)"
                " VALUES (%s, %s, 1, %s, %s, 'merging', %s)",
                (sid, REPO.lower(), base, base, "f" * 40),
            )
        assert await keeper.keep(deliverer, item(sid)) == keeper.MERGED  # the stopped attempt left nothing behind
        assert await rows(r) == [("merged", True)]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_refused_ref_update_leaves_no_row(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=keyed_world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        refused = answering("/git/refs/heads/feature", 422, {"message": "Update is not a fast forward"}, "PATCH")
        intercept(r, github, refused)
        with pytest.raises(GitHubError):
            await keeper.keep(deliverer, item(sid))
        assert await rows(r) == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_failed_import_is_stale(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=keyed_world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        files.fail["import_files"] = GuestUnreachable("files_import")
        assert await keeper.keep(deliverer, item(sid)) == keeper.STALE
        del files.fail["import_files"]
        assert await rows(r) == [("stale", True)]
        assert "check out the branch again" in files.prompts[0][2]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


# -- defect 4: signed, or not merged ---------------------------------------------------------------------------------


def test_without_a_signing_key_the_keeper_never_merges(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        head = repo(github).refs["refs/heads/feature"]
        assert await keeper.keep(deliverer, item(sid)) == keeper.BEHIND
        assert repo(github).refs["refs/heads/feature"] == head

    run10(store_dsn, github, tmp_path, body, guest=files, keyed=False)  # the acting user's record holds no key


def test_a_signing_key_that_does_not_open_is_no_key(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        assert await keeper.keep(deliverer, item(sid)) == keeper.BEHIND
        stand = keeper.Stand(ALICE, RELEASED_WG)
        other = {"github_identity": "x", "identity_owner": ALICE, "identity_primary": True}
        assert await keeper.signer_of(deliverer.env, stand, other) is None  # a record that does not open

    run10(store_dsn, github, tmp_path, body, guest=files, extra={"signing_key": {"seed": "not base64url!"}})


def test_a_clean_line_merge_uploads_its_blob_and_signs(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=two_sided_world())
    clean_line_merge(github)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        assert await keeper.keep(deliverer, item(sid)) == keeper.MERGED
        assert (root_of(r, sid) / "README.md").read_text() == "base\nhello\nworld\nfeature\n"
        merged = repo(github).refs["refs/heads/feature"]
        assert repo(github).verification(merged).verified is True

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def inline_refused(request: httpx.Request) -> httpx.Response | None:
    """GitHub refuses the tree with a text inline (`422`) and stores the text's blob under another SHA."""
    if request.method == "POST" and request.url.path.endswith("/git/trees") and b'"content"' in request.content:
        return httpx.Response(422, json={"message": "Invalid tree"})
    found: httpx.Response | None = answering("/git/blobs", 201, {"sha": "e" * 40}, "POST")(request)
    return found


@pytest.mark.parametrize(
    ("answer", "reason"),
    [(inline_refused, "blob_mismatch"), (answering("/git/trees", 201, {"sha": "e" * 40}, "POST"), "tree_mismatch")],
)
def test_github_storing_something_else_is_never_merged(
    store_dsn: str,
    start_github: Any,
    tmp_path: Path,
    *,
    answer: Callable[[httpx.Request], httpx.Response | None],
    reason: str,
) -> None:
    github = start_github(world=two_sided_world())
    clean_line_merge(github)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        head = repo(github).refs["refs/heads/feature"]
        intercept(r, github, answer)
        with pytest.raises(keeper.Skip, match=reason):
            await keeper.keep(deliverer, item(sid))
        assert repo(github).refs["refs/heads/feature"] == head

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


# -- defect 7: the remaining branches --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"state": "closed"},
        {"merged": True},
        {"head": {"repo": {"full_name": "someone/hello"}}},
        {"head": {"repo": None}},
    ],
)
def test_pull_requests_the_keeper_leaves_alone(
    store_dsn: str, start_github: Any, tmp_path: Path, changes: dict[str, Any]
) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        keeper.seen(r.ok.env.context)[item(sid).key()] = ("main", "a" * 40)
        intercept(r, github, answering("/pulls/1", 200, pull_json(github, **changes)))
        assert await keeper.keep(deliverer, item(sid)) is None
        assert item(sid).key() not in keeper.seen(r.ok.env.context)
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_a_base_ref_github_should_never_name_is_refused(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        intercept(r, github, answering("/pulls/1", 200, pull_json(github, base={"ref": "bad..ref"})))
        with pytest.raises(GitHubError):
            await keeper.keep(deliverer, item(sid))

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_no_common_history_and_a_missing_base_are_left_alone(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        intercept(
            r,
            github,
            lambda request: (
                httpx.Response(404, json={"message": "Not Found"}) if "/compare/" in request.url.path else None
            ),
        )
        assert await keeper.keep(deliverer, item(sid)) is None
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_a_seen_base_that_cannot_be_read_any_more_is_read_again(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        keeper.seen(r.ok.env.context)[item(sid).key()] = ("gone-branch", "a" * 40)
        assert await keeper.keep(deliverer, item(sid)) is None  # the pull request read anew: up to date
        assert keeper.seen(r.ok.env.context)[item(sid).key()][0] == "main"

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_the_workspace_is_not_the_head(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=keyed_world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        env = deliverer.env
        async with env.transaction() as conn:
            session = await records.get(conn, sid)
        assert session is not None
        head = repo(github).refs["refs/heads/feature"]
        data = await identity_data(env, session)
        async with ops.identity_client(env.context, cast(Any, keeper.Stand(ALICE, RELEASED_WG)), data) as client:
            tree = await merge_base.tree_files(client, REPO, head)
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        assert await keeper.workspace_is_head(env, session, REPO, tree, scratch)
        files.fail["export_files"] = GuestUnreachable("files_export")
        assert not await keeper.workspace_is_head(env, session, REPO, tree, scratch)
        del files.fail["export_files"]
        (root_of(r, sid) / "link").symlink_to("README.md")  # the export skips it
        assert not await keeper.workspace_is_head(env, session, REPO, tree, scratch)
        (root_of(r, sid) / "link").unlink()
        prep = merge_prep.Prep(
            id="01930005-0000-7000-8000-0000000000aa",
            session_id=sid,
            repo=REPO,
            number=1,
            branch="feature",
            head_sha=head,
            base_sha=head,
            merge_base_sha=head,
            changed={},
            conflicts={},
            sides={},
            markers={},
            state=merge_prep.PENDING,
            commit_sha=None,
        )
        async with env.transaction() as conn:
            await merge_prep.save(conn, prep)
        assert not await keeper.workspace_is_head(env, session, REPO, tree, scratch)  # a merge is prepared

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


async def identity_data(env: Any, session: Any) -> dict[str, Any]:
    _operation, data, _settings = await keeper._client_data(env, session, ALICE)
    return data


def test_notices_that_must_wait(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    advance(github, "main", {"src/app.py": "x = 3\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        # a person's prompt comes first: the conflict is recorded, its notice waits
        deliverer.wanted.add(sid)
        assert await keeper.keep(deliverer, item(sid)) is None  # nothing acted on yet
        assert any(f"keeper pending session_id={sid} outcome=conflict" in line for line in r.ok.lines)
        assert await rows(r) == [("conflict", False)]
        deliverer.wanted.clear()
        # a guest that does not take it: logged, later again
        files.fail["register_prompt"] = GuestUnreachable("prompt")
        assert await keeper.keep(deliverer, item(sid)) is None
        assert any("notice_failed" in line for line in r.ok.lines)
        del files.fail["register_prompt"]
        # a credit pause, then a session without a running VM: later again
        monkeypatch.setattr(credit, "deferred", lambda *_: True)
        assert await keeper.keep(deliverer, item(sid)) is None
        monkeypatch.setattr(credit, "deferred", lambda *_: False)

        async def no_vm(*_args: Any) -> None:
            return None

        monkeypatch.setattr(keeper, "vm_running", no_vm)
        assert await keeper.keep(deliverer, item(sid)) is None
        assert await rows(r) == [("conflict", False)]
        monkeypatch.undo()
        assert await keeper.keep(deliverer, item(sid)) == keeper.CONFLICT  # handed over now: acted on
        acted = [line for line in r.ok.lines if f"keeper acted session_id={sid} outcome=conflict" in line]
        [line] = acted  # once, in the round that handed it over
        assert "late=yes" in line
        assert await rows(r) == [("conflict", True)]
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_identity_and_connection_refusals_skip_the_round(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)

        async def refused(*_args: Any) -> Any:
            raise CheckFailed("github_not_connected")

        async def nothing(*_args: Any) -> Any:
            return None

        for resolve in (refused, nothing):
            monkeypatch.setattr(identity, "resolve", resolve)
            with pytest.raises(keeper.Skip, match="identity"):
                await keeper.keep(deliverer, item(sid))
        monkeypatch.undo()

        class NotConnected(contextlib.AbstractAsyncContextManager[Any]):
            async def __aenter__(self) -> Any:
                raise ops.NotConnected

            async def __aexit__(self, *_exc: object) -> None:
                return None

        monkeypatch.setattr(ops, "identity_client", lambda *_args: NotConnected())
        with pytest.raises(keeper.Skip, match="not_connected"):
            await keeper.keep(deliverer, item(sid))

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_the_marker_counts_every_prompt(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        env = r.ok.kit.session_env
        before = await keeper._marker(env, sid)
        async with env.transaction() as conn:
            await acting.continuation(
                conn,
                session_id=sid,
                prompt_id="01930005-0000-7000-8000-0000000000bb",
                actor_id=ALICE,
                cause=keeper.CAUSE,
            )
        assert await keeper._marker(env, sid) == before + 1

    run10(store_dsn, github, tmp_path, body)


# -- the second review -----------------------------------------------------------------------------------------------


def test_a_merging_row_with_commits_on_top_of_the_merge_is_stale(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The branch moved to the merge commit, then got another commit before the next round: it still holds the merge,
    so the session is told its workspace is stale (before: "never moved", the row dropped silently)."""
    github = start_github(world=keyed_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        merge = repo(github).refs["refs/heads/feature"]
        base = repo(github).refs["refs/heads/main"]
        async with r.ok.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.branch_keeper (session_id, repo, number, base_sha, head_sha, outcome, merge_sha)"
                " VALUES (%s, %s, 1, %s, %s, 'merging', %s)",
                (sid, REPO.lower(), base, merge, merge),
            )
        advance(github, "feature", {"later.md": "on top\n"})  # a commit on top of the merge
        assert await keeper.keep(deliverer, item(sid)) == keeper.STALE
        assert await rows(r) == [("stale", True)]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_lost_answer_of_the_ref_update_keeps_the_merging_row(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """GitHub may have moved the branch although its answer was lost: when the keeper cannot tell, the `merging` row
    stays and the next round decides (before: every failure dropped the row)."""
    github = start_github(world=keyed_world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)

        patched: list[bool] = []

        def lost(request: httpx.Request) -> httpx.Response | None:
            if request.method == "PATCH" and request.url.path.endswith("/git/refs/heads/feature"):
                patched.append(True)
                return httpx.Response(502, json={"message": "bad gateway"})
            if patched and "/compare/" in request.url.path:  # GitHub cannot say where the branch is either
                return httpx.Response(502, json={"message": "bad gateway"})
            return None

        intercept(r, github, lost)
        with pytest.raises(GitHubError):
            await keeper.keep(deliverer, item(sid))
        assert await rows(r) == [("merging", False)]
        intercept(r, github, lambda _request: None)
        # the next round: the branch does not hold the merge, so the row goes and the round merges again
        assert await keeper.keep(deliverer, item(sid)) == keeper.MERGED
        assert await rows(r) == [("merged", True)]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_notice_of_an_older_base_tip_is_dropped(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """A conflict notice that could not be handed over while a person's prompt came first is out of date once the
    base moved: it is never handed over late."""
    github = start_github(world=keyed_world())
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        head = repo(github).refs["refs/heads/feature"]
        async with r.ok.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.branch_keeper (session_id, repo, number, base_sha, head_sha, outcome, conflicts)"
                " VALUES (%s, %s, 1, %s, %s, 'conflict', '[\"README.md\"]')",
                (sid, REPO.lower(), "e" * 40, head),
            )
        assert await keeper.keep(deliverer, item(sid)) is None  # the branch is up to date with the current tip
        assert await rows(r) == [("conflict", True)]
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_second_call_while_a_round_runs_leaves_its_candidate_alone_and_any_failure_ends_one_candidate(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    files = guest(tmp_path)
    gate = asyncio.Event()
    calls: list[int] = []

    async def slow(_deliverer: Any, candidate: Any) -> None:
        calls.append(candidate.number)
        if candidate.number == 2:
            raise ValueError("unexpected")  # not one of the keeper's own refusals
        await gate.wait()

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        await opened(r, sid, 2)
        monkeypatch.setattr(keeper, "keep", slow)
        first = asyncio.ensure_future(keeper.run_once(deliverer))
        await asyncio.sleep(0.05)
        await keeper.run_once(deliverer)  # a second call while candidate 1 still runs
        gate.set()
        await first
        assert sorted(calls) == [1, 2, 2]  # candidate 1 once, candidate 2 (failing at once) in both calls
        assert any("reason=round_running" in line for line in r.ok.lines)
        assert any("error=ValueError" in line for line in r.ok.lines)
        assert keeper.running(deliverer.env.context) == set()

    run10(store_dsn, github, tmp_path, body, guest=files)


def test_a_second_waiting_delivery_keeps_the_session_wanted(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two deliveries wait for one session; once the first holds the lock the second still waits, and the keeper must
    still see the session as wanted (before: a set, emptied by the first)."""
    github = start_github(world=world())
    inside = asyncio.Event()
    hold = asyncio.Event()
    real_rows = queue.open_rows

    async def held_rows(conn: Any, session_id: str) -> Any:
        inside.set()
        await hold.wait()  # the first delivery stays inside its lock here
        return await real_rows(conn, session_id)

    async def body(r: R10) -> None:
        sid = await r.session()
        real = RealDeliverer(r.ok.kit.session_env, idle_seconds=60)
        lock = real.lock(sid)
        await lock.acquire()
        tasks = [asyncio.ensure_future(real.advance(sid)) for _ in range(2)]
        await asyncio.sleep(0.01)
        assert real.wanted == {sid: 2}
        monkeypatch.setattr(queue, "open_rows", held_rows)
        lock.release()
        async with asyncio.timeout(10):
            await inside.wait()
        assert lock.locked()  # the first delivery holds it ...
        assert real.wanted == {sid: 1}  # ... and the second, still waiting, keeps the session wanted
        hold.set()
        await asyncio.gather(*tasks)
        assert not real.wanted

    run10(store_dsn, github, tmp_path, body)


def test_a_lost_answer_of_a_ref_update_github_made_goes_on_as_moved(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """GitHub moved the branch, but its answer was lost: the branch holds the merge, so the keeper finishes the switch
    at once - the workspace is updated before any turn runs on it (first review, second round)."""
    github = start_github(world=keyed_world())
    advance(github, "main", {"docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)

        def lost(request: httpx.Request) -> httpx.Response | None:
            if request.method == "PATCH" and request.url.path.endswith("/git/refs/heads/feature"):
                moved_to = json.loads(request.content)["sha"]
                repo(github).refs["refs/heads/feature"] = moved_to  # GitHub did it ...
                return httpx.Response(502, json={"message": "bad gateway"})  # ... but the answer is lost
            return None

        intercept(r, github, lost)
        assert await keeper.keep(deliverer, item(sid)) == keeper.MERGED
        assert await rows(r) == [("merged", True)]
        assert (root_of(r, sid) / "docs" / "new.md").read_text() == "new\n"  # the workspace has the merge

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_commit_remembers_the_artefacts_its_tree_tracks(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """`github.commit` remembers the build artefacts its tree tracks, so a later change of one makes the workspace
    dirty for `github.merge_base` and the keeper (review of HOT-43, migration 0057)."""
    github = start_github(world=world(**{"node_modules/kept.js": "kept\n"}))
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, _deliverer = await ready(r)
        (root_of(r, sid) / "README.md").write_text("changed\n")
        op = await r.run(sid, "github.commit", {"repo": REPO, "branch": "feature", "message": "Change."})
        assert op.state == "succeeded", op.answer
        async with r.ok.env.pool.connection() as conn:
            known = await merge_prep.remembered(conn, sid, "repos/octo-org/hello")
        assert known is not None
        assert known.artefacts == ("node_modules/kept.js",)

    run10(store_dsn, github, tmp_path, body, guest=files)
