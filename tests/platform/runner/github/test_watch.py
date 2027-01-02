"""U-RUN-github ADR-608: the device's part of the central conflict watch (`agent_runner.github.watch`) - every pull
request the hub assigns (whatever opened or linked it) is read, its conflict told to the session that works on it in
whatever state it is, or sealed for the hub when no live session can take it; against the GitHub double, the real
guest file code and a hub that records what it is told.

Red on the old state: the keeper watched only pull requests this device opened, only for a live main session and only
while it was idle or suspended, once per base tip; nothing reached the hub. Since ADR-1316 P9a the branch keeper is
gone: the watch tells every live session itself, without a merge of its own, once GitHub reported a new conflict in two
rounds in a row (`watch._confirmed`).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.crypto import context as crypto
from agent_runner.crypto import prnotice
from agent_runner.crypto.ids import uuid7
from agent_runner.github import merge_base, pull_text, pulls, text_rules, watch
from agent_runner.github.client import GitHubError
from agent_runner.orgs.keys import load_scope_key
from agent_runner.prompts.resume import RESUMED
from agent_runner.sync.http import HubTransportError

from ..operations.kit import TASK, WG
from .conftest import REPO
from .run10_kit import R10, no_git, run10
from .test_merge_base import APP, advance, repo, world
from .watch_kit import SIGNED, Deliverer, guest, opened, state


@dataclass
class Hub:
    """The hub's two routes of the watch: the assignment it hands out and every report it is sent."""

    items: list[dict[str, Any]] = field(default_factory=list)
    notices: list[dict[str, Any]] = field(default_factory=list)
    reports: list[dict[str, Any]] = field(default_factory=list)
    down: bool = False

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        assert path == watch.TARGET
        if self.down:
            raise HubTransportError("unreachable")
        if method == "GET":
            return {"items": self.items, "notices": self.notices}
        self.reports += body["items"]
        return {"items": [{**{k: item[k] for k in ("wg_id", "epoch", "tag")}, "found": True} for item in body["items"]]}


async def wg_key(r: R10) -> bytes:
    async with r.ok.env.pool.connection() as conn:
        key = await load_scope_key(conn, r.ok.kit.session_env.storage_key, "wg", WG, 1)
    assert key is not None
    return key


async def assign(
    r: R10,
    hub: Hub,
    sid: str,
    *,
    origin: str = "user:01930005-0000-7000-8000-0000000000aa",
    told_key: str | None = None,
    state_name: str = "idle",
) -> str:
    """The hub assigns pull request #1 to the session (a person's link unless `origin` names a session); its tag."""
    key = await wg_key(r)
    tag = crypto.pr_link_tag(crypto.pr_link_key(key), REPO, 1)
    sealed = crypto.seal_pr_link(
        crypto.pr_link_body_key(key), wg_id=WG, epoch=1, tag=tag, task_id=TASK, origin=origin, repo=REPO, number=1
    )
    hub.items = [
        {
            "wg_id": WG,
            "epoch": 1,
            "tag": tag,
            "sealed": sealed,
            "task_id": TASK,
            "origin": origin,
            "session_id": sid,
            "session_state": state_name,
            "state": None,
            "told_key": told_key,
        }
    ]
    return tag


async def checked_out(r: R10, n: int = 1) -> tuple[str, Deliverer]:
    """An idle main session whose workspace holds the branch; the task never opened the pull request itself."""
    sid = await r.session(n)
    assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
    await state(r, sid, "idle")
    return sid, Deliverer(r.ok.kit.session_env)


def with_hub(monkeypatch: pytest.MonkeyPatch, hub: Hub | None) -> None:
    monkeypatch.setattr(watch, "runtime", lambda _context: None if hub is None else SimpleNamespace(client=hub))


async def taken(r: R10) -> None:
    """The sessions' agents took every platform prompt handed to them (what `acting.prompt_accepted` marks)."""
    async with r.ok.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.platform_prompt SET accepted_at = now() WHERE accepted_at IS NULL")


async def rows(r: R10) -> list[tuple[Any, ...]]:
    async with r.ok.env.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT outcome, conflicts, notified_at IS NOT NULL, head_sha FROM runner.branch_keeper ORDER BY created_at"
        )
        return list(await cur.fetchall())


def conflicting(github: Any) -> None:
    advance(github, "main", {APP: "x = 3\n"})  # the base takes a change of the line the branch changed


NOTICE = "main no longer merges without conflicts into the branch feature of pull request #1 (octo-org/hello)"
"""The start of the conflict notice of pull request #1 (`watch.NOTICE`): it names no files, `github.merge_base` does."""


async def confirmed(deliverer: Deliverer, hub: Hub) -> None:
    """Two rounds: GitHub reports a new conflict of a link it reads (step 2a) in the first, which stays `checking` with
    `pending` (`watch._confirmed`); the second tells it."""
    await watch.run_once(deliverer)
    assert (hub.reports[-1]["state"], hub.reports[-1].get("reason")) == ("checking", "pending")
    await watch.run_once(deliverer)


@pytest.mark.parametrize("session_state", ["idle", "suspended"])
def test_a_pull_request_the_task_did_not_open_is_watched_and_told(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_state: str
) -> None:
    """Cause 1: a person linked the pull request (or another task opened it). The watch tells the idle or suspended
    session itself (resumed for it) once GitHub reported the conflict twice; the branch keeper that told it before left
    the runner (ADR-1316 P9a), and nothing of it computes a merge."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, session_state)
        tag = await assign(r, hub, sid, state_name=session_state)
        assert await watch.run_once(deliverer) == 1
        assert hub.reports[-1]["state"] == "clean"
        conflicting(github)
        trees = len([path for path in github.paths() if "/git/trees/" in path])
        await confirmed(deliverer, hub)
        report = hub.reports[-1]
        assert (report["tag"], report["state"], report["told_session_id"], report["notice"], report["reason"]) == (
            tag,
            "conflict",
            None,
            None,
            "handed",
        )
        assert len([path for path in github.paths() if "/git/trees/" in path]) == trees  # no merge of its own
        assert [row[:3] for row in await rows(r)] == [("conflict", [], True)]
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, watch.LINE)
        assert text.startswith(NOTICE)
        assert "github.merge_base (it names the conflicting files)" in text
        assert deliverer.resumed == ([sid] if session_state == "suspended" else [])
        # handed over, the session counts as told once its agent took the notice; the conflict is never told again
        assert await watch.run_once(deliverer) == 1
        await taken(r)
        assert await watch.run_once(deliverer) == 1
        assert [report["told_session_id"] for report in hub.reports[-2:]] == [None, sid]
        assert hub.reports[-1]["conflict_key"] == report["conflict_key"]
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize("session_state", ["working", "prompt_delivering"])
def test_a_working_session_gets_the_notice_held_for_its_next_step(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_state: str
) -> None:
    """Cause 3: a session in a turn is told at once - the guest holds the notice until the turn ends and tells the agent
    at its next tool answer (#498) - never later than its turn's end; a prompt of a person that waits comes first."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await opened(r, sid)  # also a pull request the task opened itself: told once, not twice
        await state(r, sid, session_state)
        await assign(r, hub, sid, origin=f"device:{sid}", state_name=session_state)
        deliverer.wanted.add(sid)  # a person's prompt waits for the session: it comes first
        await confirmed(deliverer, hub)
        assert files.prompts == []
        assert (hub.reports[-1]["state"], hub.reports[-1]["told_session_id"], hub.reports[-1]["reason"]) == (
            "conflict",
            None,
            "waiting",
        )
        deliverer.wanted.clear()
        await watch.run_once(deliverer)
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, watch.LINE)
        assert text.startswith(NOTICE)
        assert [report["told_session_id"] for report in hub.reports[-1:]] == [None]  # handed, not taken yet
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1  # never handed twice
        await taken(r)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["told_session_id"] == sid
        await state(r, sid, "idle")  # the turn ended: nothing is told again
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        assert [row[2] for row in await rows(r)] == [True]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize("session_state", ["failed", "stopped"])
def test_a_conflict_no_live_session_can_take_goes_sealed_to_the_hub(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_state: str
) -> None:
    """Cause 2: the task's session failed - the notice is sealed for the hub with the person of its last turn, so the
    hub can start a session that takes it; nothing is handed to a guest here."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, session_state)
        tag = await assign(r, hub, sid, state_name=session_state)
        await confirmed(deliverer, hub)
        report = hub.reports[-1]
        assert (report["state"], report["told_session_id"]) == ("conflict", None)
        key = prnotice.notice_key(await wg_key(r))
        actor, conflict, text = prnotice.open_notice(
            key, wg_id=WG, epoch=1, tag=tag, task_id=TASK, sealed=report["notice"]
        )
        async with r.ok.env.pool.connection() as conn:
            cur = await conn.execute("SELECT turn_actor::text FROM runner.session WHERE id = %s", (sid,))
            assert actor == (await cur.fetchone())[0]
        assert conflict == report["conflict_key"]
        assert text.startswith(NOTICE)
        assert files.prompts == []
        await watch.run_once(deliverer)  # sealed once per conflict, row and person: the same sealed notice again
        assert hub.reports[-1]["notice"] == report["notice"]
        # a session started for it takes the notice on this device (prompt_delivering: its first prompt), in the round
        # of the link that still reads the same conflict - instead of a notice of its own
        started = await r.session(2)
        await state(r, started, "prompt_delivering")
        await assign(r, hub, started, state_name="prompt_delivering")
        hub.notices = [
            {
                "wg_id": WG,
                "epoch": 1,
                "tag": tag,
                "task_id": TASK,
                "conflict_key": conflict,
                "sealed": report["notice"],
                "session_id": started,
            }
        ]
        deliverer.wanted.add(started)  # a person's prompt comes first: neither the round nor the relay hands it now
        await confirmed(deliverer, hub)  # the started session's own row needs GitHub's second report too
        assert files.prompts == []
        deliverer.wanted.clear()
        assert await watch.run_once(deliverer) == 1
        [(to, prompt, told, line)] = files.prompts
        async with r.ok.env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT base_sha, created_at FROM runner.branch_keeper WHERE session_id = %s", (started,)
            )
            found = await cur.fetchone()
        assert found is not None
        base_sha, created = found
        own = watch.prompt_id(watch.Candidate(started, REPO, 1), base_sha, created)  # the row's one prompt ID
        assert (to, prompt, told, line) == (started, own, text, watch.LINE)
        assert (hub.reports[-1]["told_session_id"], hub.reports[-1]["notice"]) == (None, None)  # handed, not taken
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1  # the hub still relays it until it is told: never handed twice
        await taken(r)
        await watch.run_once(deliverer)
        assert hub.reports[-1] == {
            "wg_id": WG,
            "epoch": 1,
            "tag": tag,
            "state": "conflict",
            "conflict_key": conflict,
            "told_session_id": started,
            "notice": None,
        }

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_new_tip_is_the_same_conflict_and_a_new_head_is_told_after_the_turn(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A conflict is its pull request and head: new base tips leave the row, its key and the told session as they are,
    in the turn and after it. A new head that still conflicts is a new conflict: reported `in_turn` while the session
    that took the earlier one works, and told once it is idle."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    advance(github, "main", {APP: "x = 3\n", "docs/a.md": "base\n"})  # only src/app.py conflicts with the branch

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await confirmed(deliverer, hub)
        assert len(files.prompts) == 1
        await taken(r)
        first = hub.reports[-1]["conflict_key"]
        for count, session_state in enumerate(("working", "idle")):
            await state(r, sid, session_state)
            advance(github, "main", {f"docs/c{count}.md": "c\n"})  # a new tip, the same head
            await watch.run_once(deliverer)
            report = hub.reports[-1]
            assert (report["state"], report["conflict_key"], report["told_session_id"]) == ("conflict", first, sid)
            assert len(files.prompts) == 1
            assert [row[:3] for row in await rows(r)] == [("conflict", [], True)]
        await state(r, sid, "working")
        advance(github, "feature", {"docs/b.md": "b\n"})  # a new head that still conflicts
        await watch.run_once(deliverer)
        report = hub.reports[-1]
        assert (report["state"], report["reason"], report["told_session_id"]) == ("conflict", "in_turn", None)
        assert report["conflict_key"] != first
        assert len(files.prompts) == 1
        await state(r, sid, "idle")
        await confirmed(deliverer, hub)
        assert len(files.prompts) == 2
        assert files.prompts[1][1] != files.prompts[0][1]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


GRAPHQL_ROUTE = "POST /graphql"
"""The route of the rounds' batched read of their pull requests (ADR-809 section 3), which the fault
`mergeable_stale` makes answer an older base."""


def test_a_conflict_github_computed_against_an_older_base_tip_is_checking(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """c92f3ca0: GitHub answers the `mergeable` false of a base tip it computed before while it computes for the current
    one (the double's fault `mergeable_stale`): one report of a new conflict on the current tip is not confirmed - the
    link is `checking`, nothing is told and no row is written, until GitHub reports the current tip. The round that
    reads the current tip forgets the first report, so two stale answers apart never confirm one. A conflict the session
    knows needs no second report on a new tip: it stays the one it was, told once, until a clean read."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await watch.run_once(deliverer)  # the first report, on the tip that conflicts
        advance(github, "main", {APP: "x = 2\n"})  # the base takes the branch's line: it merges cleanly now
        # GitHub stays at the older tip for one tick (the round's one batched query, ADR-809)
        stale = {"route": GRAPHQL_ROUTE, "kind": "mergeable_stale", "times": 1}
        github.faults(stale)
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["state"], hub.reports[-1]["conflict_key"]) == ("checking", None)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "clean"
        assert watch._unconfirmed(r.ok.kit.session_env.context) == {}  # the clean read forgot the stale report
        assert (files.prompts, await rows(r)) == ([], [])
        conflicting(github)
        await confirmed(deliverer, hub)
        assert (hub.reports[-1]["state"], len(files.prompts)) == ("conflict", 1)
        await taken(r)
        advance(github, "main", {APP: "x = 2\n"})
        github.faults(stale)
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["state"], hub.reports[-1]["told_session_id"]) == ("conflict", sid)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "clean"
        assert len(files.prompts) == 1
        assert [row[0] for row in await rows(r)] == ["stale"]  # the clean read ended the conflict of the row

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_base_that_moves_in_every_round_never_holds_a_conflict_back(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every round reads the conflict of the same head on another base tip: it is `checking` in the first two and told
    in the third (`watch.MOVING_READS`). A new head starts again, and a round that finds GitHub still computing counts
    as no report and forgets none."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        seen = []
        mergeable = watch._mergeable
        for count in range(6):
            if count == 1:
                advance(github, "feature", {"docs/mine.md": "x\n"})
            advance(github, "main", {f"docs/{count}.md": "x\n"})
            # GitHub has not computed the round after the new head's first report
            monkeypatch.setattr(watch, "_mergeable", (lambda _pull: watch.CHECKING) if count == 2 else mergeable)
            await watch.run_once(deliverer)
            seen.append((hub.reports[-1]["state"], len(files.prompts)))
        assert seen == [("checking", 0)] * 4 + [("conflict", 1)] * 2

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_dirty_state_without_a_computed_mergeable_is_no_conflict() -> None:
    """c92f3ca0: only `mergeable` false is a conflict; `mergeable` null with the `mergeable_state` `dirty` of an
    earlier computation is still being computed."""
    assert watch._mergeable({"mergeable": None, "mergeable_state": "dirty"}) == watch.CHECKING
    assert watch._mergeable({"mergeable": False, "mergeable_state": "dirty"}) == watch.CONFLICT
    assert watch._mergeable({"mergeable": True, "mergeable_state": "clean"}) == watch.CLEAN


async def opened_from(r: R10, sid: str, fork: str) -> None:
    """A succeeded `github.create_pull_request` of the session's task for pull request #1 from the identity's fork
    (what `watch.FORK_CANDIDATES` names, with the fork as the operation's result names it)."""
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, result)"
            " VALUES (%s, %s, %s, %s, 'github.create_pull_request', 'succeeded', %s, %s)",
            (uuid7(), sid, TASK, WG, json.dumps({"repo": REPO}), json.dumps({"number": 1, "fork": fork})),
        )


async def moved_to_repo(r: R10, sid: str, sha: str) -> None:
    """A succeeded `github.create_branch` of the session's task in the repository itself at `sha` (what `watch.moved`
    looks for: the move of a pull request from a fork)."""
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, result)"
            " VALUES (%s, %s, %s, %s, 'github.create_branch', 'succeeded', %s, %s)",
            (
                uuid7(),
                sid,
                TASK,
                WG,
                json.dumps({"repo": REPO, "branch": "moved", "from": sha}),
                json.dumps({"branch": "moved", "sha": sha}),
            ),
        )


@pytest.mark.parametrize("head", ["someone/hello", None])
def test_a_pull_request_from_a_fork_is_told_once_per_conflict(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, head: str | None
) -> None:
    """Step 3 for a pull request from a fork - or from a deleted one, whose head repository GitHub names `null`: told
    once GitHub reported it twice on the current tip (c92f3ca0), with the notice of every conflict, which asks for the
    signed merge commit into the branch in the fork (no rebase); a new head gets no second notice while the first one
    waits or the session that took it is in its turn. A pull request the task moved into the repository (a branch there
    at its head commit) is never told again."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)
    read_pull = pulls.read_pull

    async def from_fork(client: Any, repo_name: str, number: int, **kwargs: Any) -> dict[str, Any]:
        pull: dict[str, Any] = await read_pull(client, repo_name, number, **kwargs)
        pull["head"]["repo"] = None if head is None else {**pull["head"]["repo"], "full_name": head}
        return pull

    monkeypatch.setattr(pulls, "read_pull", from_fork)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await confirmed(deliverer, hub)
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, watch.LINE)
        assert text.startswith(NOTICE)
        assert "for a pull request from a fork, its branch in the fork" in text
        assert "github.rebase" not in text
        advance(github, "feature", {"docs/b.md": "b\n"})  # a new head while the notice waits: no second copy
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        await taken(r)
        advance(github, "feature", {"docs/c.md": "c\n"})  # a new head while the session works on it: it waits
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        assert [row[:3] for row in await rows(r)] == [("conflict", [], True)]
        # review 2 of c92f3ca0: the task moved it into the repository (a branch there at its head commit); the old pull
        # request stays open, its conflict on a new tip is never told again (it would ask for the move once more)
        await moved_to_repo(r, sid, repo(github).refs["refs/heads/feature"])
        advance(github, "main", {"docs/d.md": "base\n"})  # a new tip that still conflicts
        await watch.run_once(deliverer)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "checking"
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_fixed_conflict_that_comes_back_on_the_same_tip_is_told_again(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A conflict the session fixed (the pull request read `clean`) that comes back while the base has not moved is a
    new one: told again, not taken for the conflict the row was told of (review 1 round 19) - also when the first round
    could not hand it."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await confirmed(deliverer, hub)
        assert len(files.prompts) == 1
        await taken(r)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["told_session_id"] == sid
        advance(github, "feature", {APP: "x = 3\n"})  # the session's fix: the same change as the base's
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "clean"
        advance(github, "feature", {APP: "x = 2\n"})  # the change comes back; the base did not move
        kept = watch.memory(r.ok.kit.session_env.context)
        deliverer.wanted.add(sid)  # a person's prompt waits: nothing is handed in this round
        await confirmed(deliverer, hub)
        assert len(files.prompts) == 1
        # the row made for the conflict that came back is the current one: handed in the next round (review 1 round 20)
        deliverer.wanted.clear()
        await watch.run_once(deliverer)
        assert len(files.prompts) == 2
        assert files.prompts[1][2].startswith(NOTICE)
        assert [row[:3] for row in await rows(r)] == [("conflict", [], True)]
        # what the rounds keep per pull request goes with its link (review 1 round 19: it grew with every session)
        assert len(kept.clean_at) == 1
        hub.items = []
        await watch.run_once(deliverer)
        assert kept.clean_at == {}

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_the_base_brings_back_is_told_to_a_session_in_a_turn(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The base takes its change back (the pull request reads `clean`) and brings it again: the same head conflicts on
    a new tip. The notice of the older tip was handed before the clean read, which ended that conflict: the one that
    came back is new and told at once."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await confirmed(deliverer, hub)
        assert len(files.prompts) == 1
        await taken(r)
        await watch.run_once(deliverer)
        advance(github, "main", {APP: "x = 1\n"})  # the base takes its change back
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "clean"
        advance(github, "main", {APP: "x = 3\n"})  # and brings it again: a new tip, the same head and file
        await confirmed(deliverer, hub)
        assert len(files.prompts) == 2
        assert files.prompts[1][2].startswith(NOTICE)

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_that_came_back_is_not_told_again_on_a_new_tip(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An idle session: once the conflict that came back after `clean` has its new row, that row is the current
    conflict - a new base tip changes nothing of it, nothing is told a second time.
    After a daemon restart the hub's `clean` stands for the forgotten time, at the hub's time of that report."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        await confirmed(deliverer, hub)
        assert len(files.prompts) == 1
        await taken(r)
        await watch.run_once(deliverer)
        advance(github, "feature", {APP: "x = 3\n"})  # fixed
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "clean"
        reported_clean = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")  # the hub's time of that report
        advance(github, "feature", {APP: "x = 2\n"})  # back, on the same base tip
        await confirmed(deliverer, hub)
        assert len(files.prompts) == 2
        await taken(r)
        await watch.run_once(deliverer)
        advance(github, "main", {"docs/b.md": "b\n"})  # a new tip, the same head
        await watch.run_once(deliverer)
        await watch.run_once(deliverer)
        assert len(files.prompts) == 2
        # a restarted daemon whose last report was that `clean` (a stale state at the hub, as the report of the
        # conflict was lost): the hub's time of that report is the read, so the row told since is the current conflict
        # - nothing is told again (review 1 round 22)
        kept = watch.memory(r.ok.kit.session_env.context)
        kept.clean_at.clear()
        await assign(r, hub, sid, state_name="idle")
        hub.items[0].update(state="clean", checked_at=reported_clean)
        advance(github, "main", {"docs/c.md": "c\n"})
        await watch.run_once(deliverer)
        assert len(files.prompts) == 2
        # without a time of the hub the read counts as now: the row told before is old, the conflict new
        kept.clean_at.clear()
        hub.items[0]["checked_at"] = "not a time"
        advance(github, "main", {"docs/d.md": "d\n"})
        await confirmed(deliverer, hub)
        assert len(files.prompts) == 3

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_a_previous_session_was_told_is_not_told_again(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub's `told_key`: a session started later holds its predecessor's context; the watch does not tell it the
    same conflict again."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await confirmed(deliverer, hub)
        key = hub.reports[-1]["conflict_key"]
        assert len(files.prompts) == 1
        later, later_deliverer = await checked_out(r, 2)
        await assign(r, hub, later, told_key=key)
        await confirmed(later_deliverer, hub)
        await watch.run_once(later_deliverer)
        assert len(files.prompts) == 1
        assert [row[2] for row in await rows(r)] == [True, True]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_what_the_device_cannot_watch_is_left_out(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link of a session this device does not hold (the task moved to another device), a body that does not open, an
    epoch without a key, a notice that does not open: nothing is read, and each is reported `checking` so the hub moves
    it behind the links not checked for longer (defect 4 of review 1 round 3: never reported, they stayed first in every
    assignment); an item without its names is not reported; an unreachable hub or none at all ends the round quietly."""
    github = start_github(world=world())
    hub = Hub()
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        with_hub(monkeypatch, None)
        assert await watch.run_once(deliverer) == 0
        with_hub(monkeypatch, hub)
        await assign(r, hub, "01930005-0000-7000-8000-0000000000bb")  # another device's session
        good = dict(hub.items[0], session_id=sid)
        broken = dict(good, sealed="A" * 379)
        keyless = dict(good, epoch=7)
        hub.items = [hub.items[0], broken, keyless, {"wg_id": WG}]
        hub.notices = [
            {
                "wg_id": WG,
                "epoch": 1,
                "tag": good["tag"],
                "task_id": TASK,
                "conflict_key": "B" * 43,
                "sealed": "C" * 40,
                "session_id": sid,
            }
        ]
        assert await watch.run_once(deliverer) == 3
        # each with its reason (ADR-608 amendment 2026-12-12): the hub shows why the link was not read
        assert hub.reports == [
            {"wg_id": WG, "epoch": epoch, "tag": good["tag"], "state": "checking", "conflict_key": None}
            | {"reason": "unopened"}
            for epoch in (1, 1, 7)
        ]
        hub.reports = []
        hub.down = True
        assert await watch.run_once(deliverer) == 0
        assert any("watch assignment_failed" in line for line in r.ok.lines)
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


async def relay_for(r: R10, hub: Hub, github: Any, sid: str, tag: str, *, text: str = "Fix it.") -> str:
    """The hub relays a notice of the link's current conflict (the head as GitHub has it now); its key."""
    workgroup_key = await wg_key(r)
    conflict = prnotice.conflict_key(
        prnotice.conflict_mac_key(workgroup_key),
        head_sha=str(repo(github).refs["refs/heads/feature"]),
        tag=tag,
    )
    sealed = prnotice.seal_notice(
        prnotice.notice_key(workgroup_key),
        wg_id=WG,
        epoch=1,
        tag=tag,
        task_id=TASK,
        actor=None,
        conflict=conflict,
        text=text,
    )
    hub.notices = [
        {
            "wg_id": WG,
            "epoch": 1,
            "tag": tag,
            "task_id": TASK,
            "conflict_key": conflict,
            "sealed": sealed,
            "session_id": sid,
        }
    ]
    return conflict


def test_a_suspended_session_is_resumed_for_a_relayed_notice(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The round's notice and the relayed one of the same conflict are one notice (the row's prompt ID and text): a
    suspended session is resumed for it - again in a later round when it did not come up - and told once."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "suspended")
        tag = await assign(r, hub, sid, state_name="suspended")
        conflict = await relay_for(r, hub, github, sid, tag)
        deliverer.answer = "not_resumed"
        await confirmed(deliverer, hub)
        assert deliverer.resumed == [sid, sid]  # the round's own hand-over, then the relayed one
        deliverer.answer = RESUMED
        await watch.run_once(deliverer)
        assert deliverer.resumed == [sid, sid, sid]
        # the row's own notice text under the row's prompt ID, not the sealed one: one ID, one text (defect 1 of
        # review 1 round 16)
        [(_to, _id, text, _line)] = files.prompts
        assert text.startswith(NOTICE)
        await taken(r)
        await watch.run_once(deliverer)
        assert [(report["conflict_key"], report["told_session_id"]) for report in hub.reports[1:]] == [
            (conflict, None),
            (conflict, None),  # handed, not taken yet
            (conflict, sid),
        ]
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_relayed_notice_is_handed_over_once_and_never_stale(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 4 of review 1: a relayed notice goes only with the round of its link that reads the same conflict -
    instead of the round's own (one notice per conflict), never for a resolved or a newer conflict, and the round's
    state is the one reported."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        tag = await assign(r, hub, sid, state_name="working")
        stale = await relay_for(r, hub, github, sid, tag, text="Old conflict.")
        await watch.run_once(deliverer)  # no conflict any more: the old notice is not handed over
        assert files.prompts == []
        assert [report["state"] for report in hub.reports] == ["clean"]
        conflicting(github)
        advance(github, "feature", {"docs/a.md": "a\n"})  # the relayed notice is of an older head
        await confirmed(deliverer, hub)  # the new conflict is told by the round itself
        assert hub.reports[-1]["conflict_key"] != stale
        assert [prompt[2] for prompt in files.prompts if prompt[2] == "Old conflict."] == []
        assert len(files.prompts) == 1
        await taken(r)
        advance(github, "feature", {"docs/later.md": "later\n"})  # a new head that still conflicts
        current = await relay_for(r, hub, github, sid, tag, text="Relayed.")
        await watch.run_once(deliverer)  # in its turn: neither the round nor the relay hands a second notice
        assert (hub.reports[-1]["reason"], len(files.prompts)) == ("in_turn", 1)
        await state(r, sid, "idle")
        await confirmed(deliverer, hub)
        # once - with the text of the row's own notice under the row's prompt ID, not the sealed one (one ID, one text:
        # defect 1 of review 1 round 16)
        relayed = [prompt[2] for prompt in files.prompts][1:]
        assert len(relayed) == 1
        assert relayed[0].startswith(NOTICE)
        assert (hub.reports[-1]["state"], hub.reports[-1]["conflict_key"]) == ("conflict", current)
        await watch.run_once(deliverer)
        assert [prompt[2] for prompt in files.prompts][1:] == relayed  # handed: never again
        await taken(r)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["told_session_id"] == sid
        # a new tip of the base: the same conflict, and the session still counts as told
        advance(github, "main", {"docs/b.md": "b\n"})
        await watch.run_once(deliverer)
        assert hub.reports[-1]["conflict_key"] == current
        assert hub.reports[-1]["told_session_id"] == sid
        assert [prompt[2] for prompt in files.prompts][1:] == relayed

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_an_ended_pull_request_is_reported(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 5 of review 1: a merged or closed pull request is reported, also for a link nobody's `pr-outcomes`
    covers (a person's link), so the hub stops relaying its notice and assigns no merged one again."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        pull = repo(github).pulls[1]
        pull.state, pull.closed = "closed", 1
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "closed"
        pull.merged_sha, pull.merged_at = "a" * 40, 1
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "merged"
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_the_notice_crypto_binds_the_link_and_refuses_other_forms() -> None:
    key = prnotice.notice_key(bytes(range(32)))
    mac = prnotice.conflict_mac_key(bytes(range(32)))
    assert mac != key  # one key per purpose (04-crypto.md section 4.11b)
    tag = "T" * 42 + "E"
    first = prnotice.conflict_key(mac, head_sha="b" * 40, tag=tag)
    assert first == prnotice.conflict_key(mac, head_sha="b" * 40, tag=tag)
    assert first != prnotice.conflict_key(mac, head_sha="c" * 40, tag=tag)
    assert first != prnotice.conflict_key(key, head_sha="b" * 40, tag=tag)
    assert len(first) == 43
    sealed = prnotice.seal_notice(key, wg_id=WG, epoch=1, tag=tag, task_id=TASK, actor=None, conflict=first, text="x")
    assert prnotice.open_notice(key, wg_id=WG, epoch=1, tag=tag, task_id=TASK, sealed=sealed) == (None, first, "x")
    from agent_runner.crypto.errors import CryptoError  # noqa: PLC0415

    for change in ({"epoch": 2}, {"task_id": WG}, {"tag": "U" * 42 + "E"}):
        where: dict[str, Any] = {"wg_id": WG, "epoch": 1, "tag": tag, "task_id": TASK, **change}
        with pytest.raises(CryptoError):
            prnotice.open_notice(key, sealed=sealed, **where)
    for bad in ("x" * 40, "a" * 39):
        with pytest.raises(CryptoError):
            prnotice.conflict_key(key, head_sha=bad, tag=tag)
    for text in ("", "x" * (prnotice.TEXT_MAX + 1)):
        with pytest.raises(CryptoError):
            prnotice.seal_notice(key, wg_id=WG, epoch=1, tag=tag, task_id=TASK, actor=None, conflict=first, text=text)
    with pytest.raises(CryptoError):
        prnotice.seal_notice(key, wg_id=WG, epoch=0, tag=tag, task_id=TASK, actor=None, conflict=first, text="x")


def test_the_notice_text_is_one_line_and_bound_to_its_prompt_id() -> None:
    """`watch._notice`: the pull request, its branch and the base tip, one line whatever the branch names hold
    (`speaker.inline`, ADR-083 section 1); its prompt ID is the branch keeper's formula, so a row an older runner handed
    keeps its ID over the upgrade."""
    item = watch.Candidate("01930005-0000-7000-8000-0000000000cc", "Octo-Org/Hello", 7)
    text = watch._notice(item, branch="feat\nure", base_ref="main", base_sha="b" * 40)
    assert "\n" not in text
    assert text.startswith("main no longer merges without conflicts into the branch feat")
    assert f"it conflicts with main at {'b' * 12}." in text
    stamp = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    first = watch.prompt_id(item, "b" * 40, stamp)
    assert first == watch.prompt_id(watch.Candidate(item.session_id, "octo-org/hello", 7), "b" * 40, stamp)
    assert first != watch.prompt_id(item, "e" * 40, stamp)
    assert item.key() == (item.session_id, "octo-org/hello", 7)


def test_the_daemon_tick_runs_the_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    """The daemon task `github_pr_watch` (the branch keeper's task `github_branch_keeper` left with ADR-1316 P9a, the
    moved-target check that ran after the watch with P9b): every tick the watch's round; a failing watch round or tick
    is logged and the loop goes on."""
    from agent_runner.github import events, tasks  # noqa: PLC0415

    order: list[str] = []
    stopping = asyncio.Event()
    pauses: list[float] = []

    async def watched(_deliverer: object) -> None:
        order.append("watch")
        if len(order) == 2:
            stopping.set()
        raise ValueError("watch")  # a failing watch round: logged, the tick ends

    async def pause(_context: object, seconds: float) -> None:
        pauses.append(seconds)

    found = iter([None, RuntimeError("boom"), object(), object()])

    def deliverer_for(_context: object) -> object:
        value = next(found)
        if isinstance(value, RuntimeError):
            raise value  # a failing tick: logged, the next tick runs
        return value

    monkeypatch.setattr(tasks, "deliverer_for", deliverer_for)
    monkeypatch.setattr(watch, "run_once", watched)
    monkeypatch.setattr(events, "keeper_pause", pause)
    lines: list[str] = []
    log = SimpleNamespace(write=lines.append, flush=lambda: None)
    context = SimpleNamespace(stopping=stopping, log=log)
    asyncio.run(tasks.run_watch(context))
    assert order == ["watch", "watch"]
    assert pauses == [events.TICK_S] * 4
    assert sum("watch_tick_failed error=ValueError" in line for line in lines) == 2
    assert sum("watch_round_failed error=RuntimeError" in line for line in lines) == 1
    assert [spec.name for spec in tasks.TASKS] == [
        "github_operator_users",
        "github_pr_watch",
        "github_events",
        "github_budgets",
        "github_approval_gate",
        "github_fix_orders",
    ]


RULES = (Path(__file__).resolve().parents[4] / "CONTRIBUTING.md").read_text("utf-8")
KEPT = (
    "EN:\nThe feature.\n\nDE:\nDas Feature.\n\n## Production impact\n\n- Running processes: the feature runs.\n"
    "- Customers and partners: none - nobody sees a change.\n- Data changes: none - no row changes.\n"
    "- Deploy concerns: none - any order works.\n- Who has to act after the merge: nobody - no manual step.\n\n"
    "## Depends on\n\n- Companion PRs: none - it ships alone.\n"
    "- PRs touching the same files or functions: none - no other open change.\n- Merge order: any.\n"
)
PROSE = "EN:\nThe feature.\n\nDE:\nDas Feature.\n\n## Production impact\n\nNone.\n\n## Depends on\n\nNothing.\n"
"""#1184's form: both headings, prose instead of the lines of the template (ADR-702 second amendment)."""


def test_a_pull_request_text_edited_outside_the_platform_is_marked_and_told(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner decision of 2026-12-14 (ADR-702 amendment): the watch judges the text of every linked pull request under
    the repository's written rule, reports the codes to the hub (`text`) and tells the session once per text; an edit
    on GitHub is judged in the next round."""
    github = start_github(world=world())
    advance(github, "main", {"CONTRIBUTING.md": RULES})  # the base states the rule
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        pull = repo(github).pulls[1]
        pull.title, pull.body = "01a27446 - Feature", KEPT
        assert await watch.run_once(deliverer) == 1
        assert hub.reports[-1]["text"] == []
        assert files.prompts == []
        # a person removes the sections on GitHub
        pull.body = "EN:\nThe feature.\n\nDE:\nDas Feature."
        await watch.run_once(deliverer)
        assert hub.reports[-1]["text"] == ["section_missing"]
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, watch.LINE)
        assert "pull request octo-org/hello#1 breaks the binding rule" in text
        assert "comment_rules=section_missing" in text
        assert "github.update_pull_request" in text
        assert text.endswith(f"until then {watch.TEXT_HELD}.")
        # marked again, told once per text
        await watch.run_once(deliverer)
        assert hub.reports[-1]["text"] == ["section_missing"]
        assert len(files.prompts) == 1
        # a title edited on GitHub as well: a new text, told again
        pull.title = "Feature"
        await watch.run_once(deliverer)
        assert hub.reports[-1]["text"] == ["section_missing", "title_prefix"]
        assert len(files.prompts) == 2
        # both headings with prose (#1184): every line of the template is missing, told again
        pull.title, pull.body = "01a27446 - Feature", PROSE
        await watch.run_once(deliverer)
        assert hub.reports[-1]["text"] == ["section_line_missing"]
        assert len(files.prompts) == 3
        assert "comment_rules=section_line_missing" in files.prompts[-1][2]
        # fixed: it keeps the rule again
        pull.body = KEPT
        await watch.run_once(deliverer)
        assert hub.reports[-1]["text"] == []
        assert len(files.prompts) == 3
        # only the German block is missing: told once, and the notice names Ready, not the merge (2026-12-26)
        pull.body = KEPT.replace("DE:\nDas Feature.\n\n", "")
        await watch.run_once(deliverer)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["text"] == ["summary_missing"]
        assert len(files.prompts) == 4
        assert "**DE:** <the same in German>" in files.prompts[-1][2]
        assert files.prompts[-1][2].endswith(f"until then {watch.TEXT_NOT_READY}.")

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_repository_without_a_written_rule_reports_no_text(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        assert await watch.run_once(deliverer) == 1
        assert "text" not in hub.reports[-1]
        assert files.prompts == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_pull_request_with_more_files_than_the_ceiling_is_judged(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1142: 500 or more changed files are no read failure: the text is judged as a code change."""
    github = start_github(world=world(**{f"src/many/f{n}.py": "x\n" for n in range(501)}))
    advance(github, "main", {"CONTRIBUTING.md": RULES})
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        pull = repo(github).pulls[1]
        pull.title, pull.body = "01a27446 - Feature", KEPT
        assert await watch.run_once(deliverer) == 1
        assert hub.reports[-1]["text"] == []

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_rule_changed_on_the_base_is_applied_in_the_next_round(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1142: the kept judgement of an unchanged pull request is keyed on the base branch's current tip, so
    a rule the base took since is reported and told in the next round, as `github.merge` would refuse it. The pull
    request's own `base.sha` stays where it was, as GitHub keeps it and the double now renders it (#1156: it does not
    move with the base branch), so only the branch's tip can show the change."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        assert await watch.run_once(deliverer) == 1
        assert "text" not in hub.reports[-1]  # no written rule yet
        await watch.run_once(deliverer)
        assert "text" not in hub.reports[-1]  # kept: nothing is judged again while nothing changed
        named = repo(github).pulls[1].base_sha
        tip = advance(github, "main", {"CONTRIBUTING.md": RULES})  # the pull request itself stays as it is
        await watch.run_once(deliverer)
        assert repo(github).pulls[1].base_sha == named != tip  # it still names the old base commit, as on GitHub
        assert hub.reports[-1]["text"] == ["summary_missing", "title_prefix"]
        [(to, _id, text, _line)] = files.prompts
        assert to == sid
        assert "comment_rules=summary_missing,title_prefix" in text

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize(
    "unread",
    [
        # the base branch's tip: no batch answer (GraphQL fails), and its reads over Git and REST answer 502
        (
            {"route": "POST /graphql", "kind": "error", "status": 502, "times": 100},
            {"route": "POST /{owner}/{repo}.git/git-upload-pack", "kind": "error", "status": 502, "times": 100},
            {"route": "GET /repos/{owner}/{repo}/git/ref/{ref}", "kind": "error", "status": 502, "times": 100},
        ),
        # the rule: the repository's CONTRIBUTING.md answers 503
        ({"route": "GET /repos/{owner}/{repo}/contents/{path}", "kind": "error", "status": 503, "times": 100},),
        # the changed files of the pull request (Markdown-only or not) answer 504
        ({"route": "GET /repos/{owner}/{repo}/pulls/{number}/files", "kind": "error", "status": 504, "times": 100},),
    ],
    ids=["base_tip", "rule", "files"],
)
def test_a_text_that_cannot_be_judged_is_not_reported_and_not_told(
    store_dsn: str,
    start_github: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    unread: tuple[dict[str, Any], ...],
) -> None:
    """Review 1 of #1156: when the base branch's tip, the rule or the changed files do not read, the round does not
    judge the text: its report item carries no `text` (the hub keeps the codes it stored) and no notice is handed for
    the new text. The base moves first, so its rule is read again (it is read once per base and tip,
    `watch._rule_of`)."""
    if "contents" in unread[-1]["route"]:  # GitHub serves the file neither way
        no_git(monkeypatch)
    github = start_github(world=world())
    advance(github, "main", {"CONTRIBUTING.md": RULES})
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        assert await watch.run_once(deliverer) == 1
        assert hub.reports[-1]["text"] == ["summary_missing", "title_prefix"]  # judged and told once
        assert len(files.prompts) == 1
        repo(github).pulls[1].body = "EN:\nAn edit on GitHub."  # a new text: judged and told again once it reads
        advance(github, "main", {"docs/later.md": "later\n"})  # the base moves: its rule is read again
        github.faults(*unread)
        assert await watch.run_once(deliverer) == 1
        report = hub.reports[-1]
        assert report["state"] == "clean"  # the merge state is read and reported as always
        assert "text" not in report  # not judged: the hub keeps the codes it stored
        assert len(files.prompts) == 1  # and no notice for the text it could not judge
        failed = {
            "GET /repos/{owner}/{repo}/git/ref/{ref}": "/git/ref/heads/main",
            "GET /repos/{owner}/{repo}/contents/{path}": "/contents/",
            "GET /repos/{owner}/{repo}/pulls/{number}/files": "/pulls/1/files",
        }
        route = unread[-1]["route"]
        assert any(failed[route] in path for path in github.paths())

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize("blocked", ["waiting_prompt", "held_lock"])
def test_a_notice_the_session_cannot_take_now_is_handed_in_a_later_round(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, blocked: str
) -> None:
    """Review 1 of #1156: when the round finds a text that breaks the rule but the session cannot take the notice now -
    a person's prompt waits for it, or the deliverer's lock of the session is held (`_hand` answers False) - the report
    still carries the codes, nothing is handed and the text counts as untold; the next round with nothing in the way
    hands the notice, exactly once."""
    github = start_github(world=world())
    advance(github, "main", {"CONTRIBUTING.md": RULES})
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        kept = watch.memory(r.ok.kit.session_env.context)
        if blocked == "waiting_prompt":
            deliverer.wanted.add(sid)  # a person's prompt waits for the session: it comes first
        else:
            await deliverer.lock(sid).acquire()  # another delivery holds the session's lock
        assert await watch.run_once(deliverer) == 1
        assert hub.reports[-1]["text"] == ["summary_missing", "title_prefix"]  # judged and reported all the same
        assert files.prompts == []  # not handed
        assert kept.text_told == {}  # still untold
        if blocked == "waiting_prompt":
            deliverer.wanted.discard(sid)
        else:
            deliverer.lock(sid).release()
        assert await watch.run_once(deliverer) == 1
        [(to, _id, text, _line)] = files.prompts
        assert to == sid
        assert "comment_rules=summary_missing,title_prefix" in text
        assert len(kept.text_told) == 1
        assert await watch.run_once(deliverer) == 1
        assert len(files.prompts) == 1  # handed exactly once
        assert hub.reports[-1]["text"] == ["summary_missing", "title_prefix"]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_pull_request_read_without_its_base_or_its_text_is_not_judged(monkeypatch: pytest.MonkeyPatch) -> None:
    """Step 9 judges only a read that names its base branch and carries its title and text (a batch answer without
    them): otherwise nothing is read, kept or reported."""
    context = SimpleNamespace()
    deliverer = SimpleNamespace(env=SimpleNamespace(context=context))
    link = watch.Link(WG, 1, "t" * 43, TASK, "session", REPO, 1, None, b"", b"")
    tips: list[str] = []

    async def tip(_client: Any, _repo: str, branch: str) -> str:
        tips.append(branch)
        return "a" * 40

    monkeypatch.setattr(merge_base, "_tip", tip)

    async def judged(pull: dict[str, Any]) -> list[str] | None:
        found = watch.Found(watch.CLEAN)
        await watch._text_round(deliverer, None, None, link, pull=pull, found=found)  # type: ignore[arg-type]
        return found.text_codes

    assert asyncio.run(judged({"title": "T", "body": None, "base": {}})) is None
    assert tips == []  # no base branch: no read at all
    assert asyncio.run(judged({"base": {"ref": "main"}, "head": {"sha": "b" * 40}})) is None
    assert tips == []  # a read without title and text: not judged, and neither the tip nor the rule is read
    assert watch.memory(context).texts == {}


async def also_assign(r: R10, hub: Hub, sid: str, number: int) -> None:
    """The hub assigns pull request `number` to the session too (a person's link), next to the items `assign` set."""
    key = await wg_key(r)
    origin = "user:01930005-0000-7000-8000-0000000000aa"
    tag = crypto.pr_link_tag(crypto.pr_link_key(key), REPO, number)
    sealed = crypto.seal_pr_link(
        crypto.pr_link_body_key(key), wg_id=WG, epoch=1, tag=tag, task_id=TASK, origin=origin, repo=REPO, number=number
    )
    hub.items.append({**hub.items[0], "tag": tag, "sealed": sealed, "origin": origin, "state": None, "told_key": None})


def test_a_base_that_moves_without_changing_the_rule_reads_the_rule_once_and_tells_nothing_again(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1156: commits on the base that leave the rule alone neither tell a text again (once per text and
    verdict) nor cost a read per pull request: the rule is read once per base and tip for all its pull requests, and
    no pull request's changed files are read again (ADR-809 section 3); the reports keep the codes."""
    no_git(monkeypatch)  # the way over REST, which names each file it reads
    found = world()
    found["repositories"][0]["pulls"].append(
        {"title": "Topic", "head": "topic", "base": "main", "draft": False, "user": "octo-user"}
    )
    github = start_github(world=found)
    advance(github, "main", {"CONTRIBUTING.md": RULES})
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    codes = ["summary_missing", "title_prefix"]

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        await also_assign(r, hub, sid, 2)
        assert await watch.run_once(deliverer) == 2
        assert [report["text"] for report in hub.reports[-2:]] == [codes, codes]
        # both notices go to one session: one round may find its lock held by the other's hand-over, so the second
        # is handed in the next round (`_hand` False, covered above); then each text is told once
        assert await watch.run_once(deliverer) == 2
        assert len(files.prompts) == 2  # each pull request's text told once
        for n in range(3):  # three commits on the base that leave the rule alone
            advance(github, "main", {f"docs/unrelated{n}.md": f"{n}\n"})
            seen = len(github.paths())
            assert await watch.run_once(deliverer) == 2
            paths = github.paths()[seen:]
            assert [report["text"] for report in hub.reports[-2:]] == [codes, codes]
            assert len(files.prompts) == 2  # nothing told again
            contents = [path for path in paths if "/contents" in path]
            assert sorted(contents) == [
                f"GET /repos/{REPO}/contents",
                f"GET /repos/{REPO}/contents/CONTRIBUTING.md",
            ]  # the rule: one read for the base, shared by both pull requests (the listing without `.github` first)
            assert not [path for path in paths if path.endswith("/files")]  # no pull request's files
        await watch.run_once(deliverer)  # the base did not move: not even the rule is read
        assert len(files.prompts) == 2

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_the_rules_of_bases_no_round_asks_for_any_more_are_dropped(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1156: `Memory.rules` keeps only the bases the rounds of the last tick asked for, so it never grows
    with the bases the daemon ever watched: a pull request on another base that is no longer watched takes its base's
    entry with it at the end of the next tick."""
    found = world()
    found["repositories"][0]["pulls"].append(
        {"title": "Topic", "head": "topic", "base": "feature", "draft": False, "user": "octo-user"}
    )
    github = start_github(world=found)
    advance(github, "main", {"CONTRIBUTING.md": RULES})
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        await also_assign(r, hub, sid, 2)  # pull request 2 targets the base `feature`
        kept = watch.memory(r.ok.kit.session_env.context)
        assert await watch.run_once(deliverer) == 2
        assert {key[:2] for key in kept.rules} == {(REPO, "main"), (REPO, "feature")}
        hub.items = hub.items[:1]  # the next tick watches pull request 1 only
        assert await watch.run_once(deliverer) == 1
        assert {key[:2] for key in kept.rules} == {(REPO, "main")}

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_rule_whose_read_is_pending_is_kept_when_pruned() -> None:
    """`_prune_rules` drops a done read no round asked for and keeps one a round asked for, or one still pending."""

    async def check() -> None:
        loop = asyncio.get_running_loop()
        done, pending, asked = loop.create_future(), loop.create_future(), loop.create_future()
        done.set_result((None, "digest"))
        asked.set_result((None, "digest"))
        kept = watch.Memory()
        kept.rules = {
            ("o/r", "a", "k"): ("1", done),
            ("o/r", "b", "k"): ("2", pending),
            ("o/r", "c", "k"): ("3", asked),
        }
        kept.rules_asked = {("o/r", "c", "k")}
        watch._prune_rules(kept)
        assert set(kept.rules) == {("o/r", "b", "k"), ("o/r", "c", "k")}
        pending.cancel()

    asyncio.run(check())


def test_a_rule_read_that_fails_otherwise_ends_every_round_that_waits_for_it(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1156: a shared read of the rule that fails with something other than a `GitHubError` still
    resolves for every round that waits for it: the tick ends, both pull requests of the base stay unjudged, and the
    next round reads the rule again and judges them."""
    found = world()
    found["repositories"][0]["pulls"].append(
        {"title": "Topic", "head": "topic", "base": "main", "draft": False, "user": "octo-user"}
    )
    github = start_github(world=found)
    advance(github, "main", {"CONTRIBUTING.md": RULES})
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    read = pull_text.rule_with_digest
    calls: list[str] = []
    waits = asyncio.Event()
    shield = asyncio.shield

    kept: list[watch.Memory] = []

    def waiting(future: Any) -> Any:
        if kept and any(future is reading for _tip, reading in kept[0].rules.values()):
            waits.set()  # another round waits for the rule's read in flight
        return shield(future)

    async def failing(client: Any, repo: str, ref: str | None) -> Any:
        calls.append(str(ref))
        if len(calls) == 1:
            await asyncio.wait_for(waits.wait(), 10)  # the other round of the base waits for this read
            raise RuntimeError("the read broke")
        return await read(client, repo, ref)

    monkeypatch.setattr(pull_text, "rule_with_digest", failing)
    monkeypatch.setattr(asyncio, "shield", waiting)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        await also_assign(r, hub, sid, 2)
        kept.append(watch.memory(r.ok.kit.session_env.context))
        assert await asyncio.wait_for(watch.run_once(deliverer), 60) == 2  # the tick ends
        assert calls == ["main"]  # one read, shared
        assert ["text" in report for report in hub.reports[-2:]] == [False, False]  # both unjudged
        assert await asyncio.wait_for(watch.run_once(deliverer), 60) == 2
        assert calls == ["main", "main"]  # read again, and judged
        assert [report["text"] for report in hub.reports[-2:]] == [["summary_missing", "title_prefix"]] * 2

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_rule_read_is_shared_per_identity_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #1156: rounds with the same identity share one read of a base's rule; a round with another identity
    reads with its own, so a read the first identity may not make never holds the other's round back."""
    reads: list[str] = []
    first = asyncio.Event()

    async def rule(client: Any, repo: str, ref: str | None) -> tuple[Any, str]:
        reads.append(client.cache_key)
        if client.cache_key == "denied":
            await first.wait()
            raise GitHubError("forbidden", status=403)
        return text_rules.TEAM, "digest"

    monkeypatch.setattr(pull_text, "rule_with_digest", rule)
    denied, allowed = SimpleNamespace(cache_key="denied"), SimpleNamespace(cache_key="allowed")

    async def check() -> None:
        kept = watch.Memory()
        tip = "a" * 40
        asked = [
            asyncio.create_task(watch._rule_of(kept, client, REPO, "main", tip))  # type: ignore[arg-type]
            for client in (denied, denied, allowed, allowed)
        ]
        await asyncio.sleep(0)
        first.set()
        done = await asyncio.gather(*asked, return_exceptions=True)
        assert [type(item).__name__ for item in done] == ["GitHubError", "GitHubError", "tuple", "tuple"]
        assert sorted(reads) == ["allowed", "denied"]  # one read per identity, shared within it
        assert set(kept.rules) == {(REPO, "main", "allowed")}  # the failed read is dropped: read again next round

    asyncio.run(check())
