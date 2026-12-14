"""U-RUN-github ADR-608: the device's part of the central conflict watch (`agent_runner.github.watch`) - every pull
request the hub assigns (whatever opened or linked it) is read, its conflict told to the session that works on it in
whatever state it is, or sealed for the hub when no live session can take it; against the GitHub double, the real
guest file code and a hub that records what it is told.

Red on the old state: the keeper watched only pull requests this device opened, only for a live main session and only
while it was idle or suspended, once per base tip; nothing reached the hub.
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
from agent_runner.github import keeper, merge_base, pull_text, pulls, text_rules, watch
from agent_runner.github.client import GitHubError
from agent_runner.orgs.keys import load_scope_key
from agent_runner.prompts.resume import RESUMED
from agent_runner.sync.http import HubTransportError

from ..operations.kit import TASK, WG
from .conftest import REPO
from .run10_kit import R10, run10
from .test_keeper import SIGNED, Deliverer, guest, opened, state
from .test_merge_base import APP, advance, repo, world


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


def test_a_pull_request_the_task_did_not_open_is_watched_and_told(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cause 1: a person linked the pull request (or another task opened it); the keeper's own query never named it.
    The watch makes it the keeper's candidate, which tells the idle session with the conflicting files."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        async with r.ok.env.pool.connection() as conn:
            assert await keeper.candidates(conn) == []  # the old query sees nothing
        tag = await assign(r, hub, sid)
        assert await watch.run_once(deliverer) == 1
        assert hub.reports[-1]["state"] == "clean"
        conflicting(github)
        assert await watch.run_once(deliverer) == 1
        report = hub.reports[-1]
        assert (report["tag"], report["state"], report["told_session_id"], report["notice"]) == (
            tag,
            "conflict",
            None,
            None,
        )
        assert [row[:3] for row in await rows(r)] == [("conflict", ["src/app.py"], False)]
        assert files.prompts == []  # idle: the keeper's round tells it
        await keeper.run_once(deliverer)
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, keeper.LINE)
        assert "Conflicting files (1): src/app.py" in text
        # handed over, the session counts as told once its agent took the notice; the conflict is never told again
        assert await watch.run_once(deliverer) == 1
        await taken(r)
        assert await watch.run_once(deliverer) == 1
        assert [report["told_session_id"] for report in hub.reports[-2:]] == [None, sid]
        assert hub.reports[-1]["conflict_key"] == report["conflict_key"]
        await keeper.run_once(deliverer)
        assert len(files.prompts) == 1
        # no assignment this tick (the hub cannot be asked): the keeper gets no candidate of the last one
        context = r.ok.kit.session_env.context
        assert len(watch.extra(context, [])) == 1
        hub.down = True
        await watch.run_once(deliverer)
        assert watch.extra(context, []) == []
        # nor when the round fails on the way (the keeper's tick runs after a failed watch round)
        hub.down = False
        await watch.run_once(deliverer)
        assert len(watch.extra(context, [])) == 1

        async def broken(*_args: Any) -> list[watch.Link]:
            raise RuntimeError("database gone")

        monkeypatch.setattr(watch, "local_links", broken)
        with pytest.raises(RuntimeError):
            await watch.run_once(deliverer)
        assert watch.extra(context, []) == []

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
        await watch.run_once(deliverer)
        assert files.prompts == []
        assert [report["told_session_id"] for report in hub.reports] == [None]
        deliverer.wanted.clear()
        await watch.run_once(deliverer)
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, keeper.LINE)
        assert "Conflicting files (1): src/app.py" in text
        assert [report["told_session_id"] for report in hub.reports] == [None, None]  # handed, not taken yet
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1  # never handed twice
        await taken(r)
        await watch.run_once(deliverer)
        assert [report["told_session_id"] for report in hub.reports] == [None, None, None, sid]
        # the keeper's round of the same pull request (once the turn ended) tells nothing again
        await state(r, sid, "idle")
        await keeper.run_once(deliverer)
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
        await watch.run_once(deliverer)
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
        assert "Conflicting files (1): src/app.py" in text
        assert files.prompts == []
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
        assert await watch.run_once(deliverer) == 1
        [(to, prompt, told, line)] = files.prompts
        async with r.ok.env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT base_sha, created_at FROM runner.branch_keeper WHERE session_id = %s", (started,)
            )
            found = await cur.fetchone()
        assert found is not None
        base_sha, created = found
        own = keeper.prompt_id(keeper.Candidate(started, REPO, 1, ""), base_sha, created)  # the row's one prompt ID
        assert (to, prompt, told, line) == (started, own, text, keeper.LINE)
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


def test_a_new_head_is_a_new_conflict_only_with_other_files(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cause 4: the keeper told a conflict once per base tip; a later head that conflicts differently on the same tip
    is told now, the same files on a new head are the same conflict and are not told again."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    advance(github, "main", {APP: "x = 3\n", "docs/a.md": "base\n"})  # only src/app.py conflicts with the branch

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        await taken(r)
        first = hub.reports[-1]["conflict_key"]
        advance(github, "feature", {"docs/b.md": "b\n"})  # a new head, the same conflicting file
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        assert hub.reports[-1]["conflict_key"] != first
        assert hub.reports[-1]["told_session_id"] == sid  # the session knows this conflict
        advance(github, "feature", {"docs/a.md": "branch\n"})  # the same base tip, a head with another file
        await watch.run_once(deliverer)
        assert len(files.prompts) == 2
        assert "Conflicting files (2): docs/a.md, src/app.py" in files.prompts[1][2]
        assert [row[:3] for row in await rows(r)] == [("conflict", ["docs/a.md", "src/app.py"], True)]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


GRAPHQL_ROUTE = "POST /graphql"
"""The route of the rounds' batched read of their pull requests (ADR-809 section 3), which the fault
`mergeable_stale` makes answer an older base."""


def test_a_conflict_github_computed_against_an_older_base_tip_is_checking(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """c92f3ca0: GitHub answers the `mergeable` false of a base tip it computed before while it computes for the current
    one (the double's fault `mergeable_stale`); the merge of the current tip finds no conflict: the link is `checking`,
    nothing is told and no row is written for the current tip, until GitHub reports the current tip."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["state"], len(files.prompts)) == ("conflict", 1)
        await taken(r)
        advance(github, "main", {APP: "x = 2\n"})  # the base takes the branch's line: it merges cleanly now
        # GitHub stays at the older tip for one tick (the round's one batched query, ADR-809)
        github.faults({"route": GRAPHQL_ROUTE, "kind": "mergeable_stale", "times": 1})
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["state"], hub.reports[-1]["conflict_key"]) == ("checking", None)
        assert len(files.prompts) == 1
        assert len(await rows(r)) == 1  # only the row of the older tip
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "clean"
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_stale_answer_of_a_fork_in_one_tick_of_watch_and_keeper_is_never_told(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of c92f3ca0: the watch and then the keeper read GitHub's stale `mergeable` false of a fork's pull
    request in one tick. The keeper's round must not take the watch's disagreement for GitHub's second report (which
    would tell an unnamed conflict that does not exist), and it computes no merge for a base tip it told already."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)
    read_pull = pulls.read_pull

    async def from_fork(client: Any, repo_name: str, number: int, **kwargs: Any) -> dict[str, Any]:
        pull: dict[str, Any] = await read_pull(client, repo_name, number, **kwargs)
        pull["head"]["repo"] = {**pull["head"]["repo"], "full_name": "someone/hello"}
        return pull

    monkeypatch.setattr(pulls, "read_pull", from_fork)

    async def tick(deliverer: Any) -> None:
        await watch.run_once(deliverer)
        await keeper.run_once(deliverer)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        await tick(deliverer)  # the watch writes the confirmed conflict, the keeper tells the idle session
        assert len(files.prompts) == 1
        assert f"Conflicting files (1): {APP}." in files.prompts[0][2]
        await taken(r)
        trees = len([path for path in github.paths() if "/git/trees/" in path])
        await tick(deliverer)  # told for this tip: the keeper computes no merge again
        assert len([path for path in github.paths() if "/git/trees/" in path]) == trees
        advance(github, "main", {APP: "x = 2\n"})  # the base takes the branch's line: it merges cleanly now
        # both rounds of this tick (one batched query each, ADR-809) read the answer of the older tip
        github.faults({"route": GRAPHQL_ROUTE, "kind": "mergeable_stale", "times": 2})
        await tick(deliverer)
        assert hub.reports[-1]["state"] == "checking"
        await tick(deliverer)
        assert hub.reports[-1]["state"] == "clean"
        assert len(files.prompts) == 1
        assert [row[:2] for row in await rows(r)] == [("conflict", [APP])]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_dirty_state_without_a_computed_mergeable_is_no_conflict() -> None:
    """c92f3ca0: only `mergeable` false is a conflict; `mergeable` null with the `mergeable_state` `dirty` of an
    earlier computation is still being computed."""
    assert watch._mergeable({"mergeable": None, "mergeable_state": "dirty"}) == watch.CHECKING
    assert watch._mergeable({"mergeable": False, "mergeable_state": "dirty"}) == watch.CONFLICT
    assert watch._mergeable({"mergeable": True, "mergeable_state": "clean"}) == watch.CLEAN


async def opened_from(r: R10, sid: str, fork: str) -> None:
    """A succeeded `github.create_pull_request` of the session's task for pull request #1 from the identity's fork
    (what `keeper.FORK_CANDIDATES` names, with the fork as the operation's result names it)."""
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, result)"
            " VALUES (%s, %s, %s, %s, 'github.create_pull_request', 'succeeded', %s, %s)",
            (uuid7(), sid, TASK, WG, json.dumps({"repo": REPO}), json.dumps({"number": 1, "fork": fork})),
        )


async def moved_to_repo(r: R10, sid: str, sha: str) -> None:
    """A succeeded `github.create_branch` of the session's task in the repository itself at `sha` (what
    `keeper.moved` looks for: the move of a pull request from a fork that the notice names)."""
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


@pytest.mark.parametrize("fork_case", [("someone/hello", None), (None, None), (None, "Someone/Hello")])
def test_a_pull_request_from_a_fork_is_told_with_its_files_once_per_conflict(
    store_dsn: str,
    start_github: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fork_case: tuple[str | None, str | None],
) -> None:
    """Step 3 for a pull request from a fork - or from a deleted one, whose head repository GitHub names `null`: the
    device merges the current base tip into the head, read in the repository, which holds it (c92f3ca0; before, it
    computed no merge, the row held no files and every new head was told again), so the notice names the fork and the
    conflicting files, and a new head with the same files is the same conflict. The keeper gets the link as its
    candidate with that fork (`extra`). A pull request the task opened from its own fork is named as the keeper names
    it (`own`), so the keeper's notice of the row has the same text (review 1 round 19)."""
    head, own = fork_case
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
    fork = own or head or "(a deleted fork)"

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        if own is not None:
            await opened_from(r, sid, own)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await watch.run_once(deliverer)
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, keeper.LINE)
        assert f"from the fork {fork}" in text
        assert f"Conflicting files (1): {APP}." in text
        assert "github.rebase" not in text
        assert [row[:3] for row in await rows(r)] == [("conflict", [APP], True)]
        assert watch.extra(r.ok.kit.session_env.context, []) == [keeper.Candidate(sid, REPO, 1, fork)]
        advance(github, "feature", {"docs/b.md": "b\n"})  # a new head while the notice waits: no second copy
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        await taken(r)
        advance(github, "feature", {"docs/c.md": "c\n"})  # a new head with the same files: the same conflict
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        advance(github, "feature", {"docs/a.md": "branch\n"})  # another file conflicts now: a new conflict
        advance(github, "main", {"docs/a.md": "base\n"})
        await watch.run_once(deliverer)
        assert len(files.prompts) == 2
        assert f"from the fork {fork}" in files.prompts[1][2]
        assert "Conflicting files (2): docs/a.md, src/app.py." in files.prompts[1][2]
        assert [row[:2] for row in await rows(r)][-1] == ("conflict", ["docs/a.md", APP])
        # review 2 of c92f3ca0: the task moved it into the repository (a branch there at its head commit); the old pull
        # request stays open, its conflict on a new tip is never told again (it would ask for the move once more)
        await moved_to_repo(r, sid, repo(github).refs["refs/heads/feature"])
        advance(github, "main", {"docs/d.md": "base\n"})  # a new tip that still conflicts
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "checking"
        assert len(files.prompts) == 2

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_fixed_conflict_that_comes_back_on_the_same_tip_is_told_again(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A conflict the session fixed (the pull request read `clean`) that comes back in the same files while the base has
    not moved is a new one: told again, not taken for the conflict the row was told of (review 1 round 19) - also when
    the first round could not hand it."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await watch.run_once(deliverer)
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
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        # the row made for the conflict that came back is the current one: handed in the next round (review 1 round 20)
        deliverer.wanted.clear()
        await watch.run_once(deliverer)
        assert len(files.prompts) == 2
        assert "Conflicting files (1): src/app.py" in files.prompts[1][2]
        assert [row[:3] for row in await rows(r)] == [("conflict", ["src/app.py"], True)]
        # what the rounds keep per pull request goes with its link (review 1 round 19: it grew with every session)
        assert (len(kept.clean_at), len(kept.forks)) == (1, 1)
        hub.items = []
        await watch.run_once(deliverer)
        assert (kept.clean_at, kept.forks) == ({}, {})

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_the_base_brings_back_is_told_to_a_session_in_a_turn(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The base takes its change back (the pull request reads `clean`) and brings it again: the same head conflicts in
    the same file on a new tip. The notice of the older tip was handed before the clean read, so it is no conflict the
    session in its turn still knows (`_knows`): told at once."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await watch.run_once(deliverer)
        assert len(files.prompts) == 1
        await taken(r)
        await watch.run_once(deliverer)
        advance(github, "main", {APP: "x = 1\n"})  # the base takes its change back
        await watch.run_once(deliverer)
        assert hub.reports[-1]["state"] == "clean"
        advance(github, "main", {APP: "x = 3\n"})  # and brings it again: a new tip, the same head and file
        await watch.run_once(deliverer)
        assert len(files.prompts) == 2
        assert "Conflicting files (1): src/app.py" in files.prompts[1][2]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_that_came_back_and_the_keeper_told_is_not_told_again_on_a_new_head(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An idle session is told by the keeper: once the conflict that came back after `clean` has its new row, that row
    is the current conflict - a new head with the same files moves only its head, nothing is told a second time (review
    1 round 21: the mark of a conflict that came back stayed until the watch itself handed a notice, which it never
    does for an idle session). After a daemon restart the hub's `clean` stands for the forgotten time, at the hub's time
    of that report."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def tick(deliverer: Deliverer) -> None:
        await watch.run_once(deliverer)
        await keeper.run_once(deliverer)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        await tick(deliverer)
        assert len(files.prompts) == 1
        await taken(r)
        await tick(deliverer)
        advance(github, "feature", {APP: "x = 3\n"})  # fixed
        await tick(deliverer)
        assert hub.reports[-1]["state"] == "clean"
        reported_clean = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")  # the hub's time of that report
        advance(github, "feature", {APP: "x = 2\n"})  # back, on the same base tip
        await tick(deliverer)
        assert len(files.prompts) == 2
        await taken(r)
        await tick(deliverer)
        advance(github, "feature", {"docs/b.md": "b\n"})  # a new head, the same conflicting file
        await tick(deliverer)
        await tick(deliverer)
        assert len(files.prompts) == 2
        # a restarted daemon whose last report was that `clean` (a stale state at the hub, as the report of the
        # conflict was lost): the hub's time of that report is the read, so the row told since is the current conflict
        # - nothing is told again (review 1 round 22)
        kept = watch.memory(r.ok.kit.session_env.context)
        kept.clean_at.clear()
        await assign(r, hub, sid, state_name="idle")
        hub.items[0].update(state="clean", checked_at=reported_clean)
        advance(github, "feature", {"docs/c.md": "c\n"})
        await tick(deliverer)
        assert len(files.prompts) == 2
        # without a time of the hub the read counts as now: the row told before is old, the conflict new
        kept.clean_at.clear()
        hub.items[0]["checked_at"] = "not a time"
        advance(github, "feature", {"docs/d.md": "d\n"})
        await tick(deliverer)
        assert len(files.prompts) == 3

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_a_conflict_a_previous_session_was_told_is_not_told_again(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub's `told_key`: a session started later holds its predecessor's context; neither the watch nor the keeper
    tells it the same conflict again."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await watch.run_once(deliverer)
        key = hub.reports[-1]["conflict_key"]
        assert len(files.prompts) == 1
        later, later_deliverer = await checked_out(r, 2)
        await assign(r, hub, later, told_key=key)
        await watch.run_once(later_deliverer)
        await keeper.run_once(later_deliverer)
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
        assert watch.memory(r.ok.kit.session_env.context).links == []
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
    """The hub relays a notice of the link's current conflict (base tip and head as GitHub has them now); its key."""
    workgroup_key = await wg_key(r)
    conflict = prnotice.conflict_key(
        prnotice.conflict_mac_key(workgroup_key),
        base_sha=str(repo(github).refs["refs/heads/main"]),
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
        # an earlier merge of the keeper on an older tip whose notice was never handed: the row's text names it
        # (`keeper.notice_of`), so the relayed hand-over tells it too (review 1 round 21)
        earlier = "f" * 40
        async with r.ok.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.branch_keeper (session_id, repo, number, base_sha, head_sha, outcome, merge_sha)"
                " VALUES (%s, %s, 1, %s, %s, 'merged', %s)",
                (sid, REPO.lower(), "e" * 40, "d" * 40, earlier),
            )
        deliverer.answer = "not_resumed"
        await watch.run_once(deliverer)
        deliverer.answer = RESUMED
        await watch.run_once(deliverer)
        assert deliverer.resumed == [sid, sid]
        async with r.ok.env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT notified_at IS NOT NULL FROM runner.branch_keeper WHERE merge_sha = %s", (earlier,)
            )
            assert await cur.fetchone() == (True,)
        # the row's own notice text under the row's prompt ID, not the sealed one: one ID, one text (defect 1 of
        # review 1 round 16)
        [(_to, _id, text, _line)] = files.prompts
        assert "Conflicting files (1): src/app.py" in text
        await taken(r)
        await watch.run_once(deliverer)
        assert [(report["conflict_key"], report["told_session_id"]) for report in hub.reports] == [
            (conflict, None),
            (conflict, None),  # handed, not taken yet
            (conflict, sid),
        ]
        # the keeper's round tells nothing more: the relayed notice was this conflict's one
        await keeper.run_once(deliverer)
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
        hub.notices[0]["conflict_key"] = stale  # a notice of another (older) conflict state
        await watch.run_once(deliverer)  # the new conflict is told by the round itself
        assert [prompt[2] for prompt in files.prompts if prompt[2] == "Old conflict."] == []
        assert len(files.prompts) == 1
        await taken(r)
        advance(github, "main", {"docs/later.md": "later\n"})  # a new tip, the same conflict files
        current = await relay_for(r, hub, github, sid, tag, text="Relayed.")
        await watch.run_once(deliverer)
        # once: the relayed one, no own notice besides it - with the text of the row's own notice under the row's
        # prompt ID, not the sealed one (one ID, one text: defect 1 of review 1 round 16)
        relayed = [prompt[2] for prompt in files.prompts][1:]
        assert len(relayed) == 1
        assert "Conflicting files (1): src/app.py" in relayed[0]
        assert (hub.reports[-1]["state"], hub.reports[-1]["conflict_key"]) == ("conflict", current)
        await watch.run_once(deliverer)
        assert [prompt[2] for prompt in files.prompts][1:] == relayed  # handed: never again
        await taken(r)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["told_session_id"] == sid
        # a new head with the same conflicting files: the session still counts as told (defect 3 of review 1 round 6)
        advance(github, "feature", {"docs/b.md": "b\n"})
        await watch.run_once(deliverer)
        assert hub.reports[-1]["conflict_key"] != current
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
    first = prnotice.conflict_key(mac, base_sha="a" * 40, head_sha="b" * 40, tag=tag)
    assert first == prnotice.conflict_key(mac, base_sha="a" * 40, head_sha="b" * 40, tag=tag)
    assert first != prnotice.conflict_key(mac, base_sha="a" * 40, head_sha="c" * 40, tag=tag)
    assert first != prnotice.conflict_key(key, base_sha="a" * 40, head_sha="b" * 40, tag=tag)
    assert len(first) == 43
    sealed = prnotice.seal_notice(key, wg_id=WG, epoch=1, tag=tag, task_id=TASK, actor=None, conflict=first, text="x")
    assert prnotice.open_notice(key, wg_id=WG, epoch=1, tag=tag, task_id=TASK, sealed=sealed) == (None, first, "x")
    from agent_runner.crypto.errors import CryptoError  # noqa: PLC0415

    for change in ({"epoch": 2}, {"task_id": WG}, {"tag": "U" * 42 + "E"}):
        where: dict[str, Any] = {"wg_id": WG, "epoch": 1, "tag": tag, "task_id": TASK, **change}
        with pytest.raises(CryptoError):
            prnotice.open_notice(key, sealed=sealed, **where)
    for bad in ({"base_sha": "x" * 40}, {"head_sha": "a" * 39}):
        with pytest.raises(CryptoError):
            prnotice.conflict_key(key, **{"base_sha": "a" * 40, "head_sha": "b" * 40, "tag": tag, **bad})
    for text in ("", "x" * (prnotice.TEXT_MAX + 1)):
        with pytest.raises(CryptoError):
            prnotice.seal_notice(key, wg_id=WG, epoch=1, tag=tag, task_id=TASK, actor=None, conflict=first, text=text)
    with pytest.raises(CryptoError):
        prnotice.seal_notice(key, wg_id=WG, epoch=0, tag=tag, task_id=TASK, actor=None, conflict=first, text="x")


def test_the_daemon_tick_runs_the_watch_before_the_keeper(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio  # noqa: PLC0415

    from agent_runner.github import moved_target, tasks  # noqa: PLC0415

    order: list[str] = []
    stopping = asyncio.Event()

    async def step(name: str) -> None:
        order.append(name)
        if name == "moved":
            stopping.set()

    async def nap(_seconds: float) -> None:
        return None

    monkeypatch.setattr(tasks, "deliverer_for", lambda _context: object())
    monkeypatch.setattr(watch, "run_once", lambda _d: step("watch"))
    monkeypatch.setattr(keeper, "run_once", lambda _d: step("keeper"))
    monkeypatch.setattr(moved_target, "run_once", lambda _d: step("moved"))
    context = SimpleNamespace(stopping=stopping, host=SimpleNamespace(sleep=nap), log=None)
    asyncio.run(tasks.run_keeper(context))
    assert order == ["watch", "keeper", "moved"]


RULES = (Path(__file__).resolve().parents[4] / "CONTRIBUTING.md").read_text("utf-8")
KEPT = (
    "EN:\nThe feature.\n\n## Production impact\n\n- Running processes: the feature runs.\n"
    "- Customers and partners: none - nobody sees a change.\n- Data changes: none - no row changes.\n"
    "- Deploy concerns: none - any order works.\n- Who has to act after the merge: nobody - no manual step.\n\n"
    "## Depends on\n\n- Companion PRs: none - it ships alone.\n"
    "- PRs touching the same files or functions: none - no other open change.\n- Merge order: any.\n"
)
PROSE = "EN:\nThe feature.\n\n## Production impact\n\nNone.\n\n## Depends on\n\nNothing.\n"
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
        pull.body = "EN:\nThe feature."
        await watch.run_once(deliverer)
        assert hub.reports[-1]["text"] == ["section_missing"]
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, keeper.LINE)
        assert "pull request octo-org/hello#1 breaks the binding rule" in text
        assert "comment_rules=section_missing" in text
        assert "github.update_pull_request" in text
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
        # the base branch's tip: no batch answer (GraphQL fails), and its REST read answers 502
        (
            {"route": "POST /graphql", "kind": "error", "status": 502, "times": 100},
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
            contents = [path for path in paths if "/contents/" in path]
            assert sorted(contents) == [
                f"GET /repos/{REPO}/contents/.github/CONTRIBUTING.md",
                f"GET /repos/{REPO}/contents/CONTRIBUTING.md",
            ]  # the rule: one read for the base, shared by both pull requests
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
