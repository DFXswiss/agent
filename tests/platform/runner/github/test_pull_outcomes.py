"""U-RUN-contexts HOT-53: the device reads what became of the pull requests its tasks opened and reports it to the hub
(`agent_runner.contexts.outcomes`), against the GitHub double, the runner store and a hub that answers like
`POST /v1/device/pr-outcomes` (its answers are checked against the contract).

Red on the old state: nothing ever looked at a pull request after it was opened - 31 of 72 tasks without an agent were
long done on 2026-12-01 and stayed open until a person closed each one.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_runner.contexts import involvement, obligations, outcomes
from agent_runner.contexts.cache import Cache
from agent_runner.contexts.env import ContextEnv
from agent_runner.crypto import context as crypto
from agent_runner.crypto.ids import uuid7
from agent_runner.github import hubpull, identity, ops, watch
from agent_runner.github.app import NotInstalled
from agent_runner.github.client import GitHubError
from agent_runner.orgs.keys import load_scope_key
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..operations.kit import OWNER, TASK, WG
from ..reconcile.rig import pid
from ..sessions.kit import NOW, ORG, verify_world
from ..sync.fakehub import SCHEMAS
from .conftest import REPO
from .run10_kit import R10, run10
from .test_merge_base import repo, world

MERGED_AT = 1_800_000_100


def contract_check(schema: str, instance: object) -> None:
    assert SCHEMAS.errors(schema, instance) == []


TAG = "qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqo"


@dataclass
class Hub:
    """`POST /v1/device/pr-outcomes` of the hub: the bodies sent and, per request, the answer or the error to raise;
    without one it answers every item with `state` (found, the task of the session)."""

    sent: list[dict[str, Any]] = field(default_factory=list)
    queued: list[Any] = field(default_factory=list)
    state: str = "completed"
    listed: dict[str, Any] | None = None
    """The answer of `GET /v1/device/core-repos`; None: the hub does not answer it."""

    async def request(self, method: str, target: str, body: Any = None) -> dict[str, object]:
        if (method, target) == ("GET", involvement.CORE_TARGET):
            if self.listed is None:
                raise HubTransportError("hub_unreachable")
            return self.listed
        assert (method, target) == ("POST", outcomes.TARGET)
        contract_check("api/device-pr-outcomes-post.request.json", body)
        self.sent.append(body)
        if self.queued:
            found = self.queued.pop(0)
            if isinstance(found, BaseException):
                raise found
            return dict(found)
        answer: dict[str, object] = {
            "items": [
                {
                    "epoch": item["epoch"],
                    "tag": item["tag"],
                    "found": True,
                    "task": {"task_id": TASK, "state": self.state},
                }
                for item in body["items"]
            ]
        }
        contract_check("api/device-pr-outcomes-post.response.json", answer)
        return answer


def contexts(r: R10, hub: Hub, tmp: Path) -> ContextEnv:
    return ContextEnv(
        sessions=r.ok.kit.session_env,
        hub=hub,
        signing_key=Ed25519PrivateKey.generate(),
        cache=Cache(tmp / "contexts"),
        scratch=tmp,
    )


async def opened(
    r: R10, sid: str, number: int = 1, *, link: tuple[int, str] | None = (1, TAG), state: str = "done"
) -> str:
    """A succeeded `github.create_pull_request` of the task whose link the hub accepted (`state`), with its epoch and
    tag (None: registered before the runner kept them)."""
    op_id = uuid7()
    epoch, tag = link or (None, None)
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result)"
            " SELECT %s, %s, %s, %s, org_id, 'github.create_pull_request', 'succeeded', %s, %s FROM runner.session"
            " WHERE id = %s",
            (
                op_id,
                sid,
                TASK,
                WG,
                json.dumps({"repo": REPO, "head": "feature", "base": "main", "title": "Feature"}),
                json.dumps({"number": number, "url": "https://github.test/pull/1"}),
                sid,
            ),
        )
        await conn.execute(
            "INSERT INTO runner.context_pr_link (operation_id, state, epoch, tag) VALUES (%s, %s, %s, %s)",
            (op_id, state, epoch, tag),
        )
    return op_id


def merge(github: Any, number: int = 1, *, merged: bool = True) -> None:
    pull = repo(github).item(number)
    pull.state, pull.closed = "closed", MERGED_AT
    if merged:
        pull.merged_sha, pull.merged_at = "a" * 40, MERGED_AT


async def rows(r: R10) -> list[tuple[Any, ...]]:
    async with r.ok.env.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT outcome, epoch, tag, task_state, waiting, checked_at IS NOT NULL FROM runner.pr_outcome"
            " ORDER BY operation_id"
        )
        return list(await cur.fetchall())


async def session_state(r: R10, sid: str, value: str) -> None:
    async with r.ok.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET state = %s WHERE id = %s", (value, sid))


def reads(github: Any) -> int:
    return sum(1 for path in github.paths() if path.endswith("/pulls/1"))


def test_a_merged_pull_request_is_reported_once_and_never_read_again(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    merge(github)
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 1
        [sent] = hub.sent
        assert sent == {
            "items": [
                {
                    "session_id": sid,
                    "epoch": 1,
                    "tag": TAG,
                    "outcome": "merged",
                    "at": "2027-01-15T08:01:40.000Z",
                    # ADR-1153: a merged item always carries its review facts; the hub did not ask for them yet
                    "reviews": {"review1": "unread", "review2": "unread"},
                }
            ]
        }
        assert await rows(r) == [("merged", 1, TAG, "completed", None, True)]
        before = reads(github)
        assert await outcomes.round(env) == 0  # the task is completed: nothing to read or report
        assert (reads(github), len(hub.sent)) == (before, 1)

    run10(store_dsn, github, tmp_path, body)


def listing(*repositories: str) -> dict[str, Any]:
    return {"org_id": ORG, "repositories": list(repositories), "all_repositories": True, "reached": []}


async def ended_task(r: R10, op_id: str, outcome: str | None, *, tag: str | None = None) -> None:
    """What the store holds of a pull request whose task the hub answered `closed` before its own end was reported."""
    at = None if outcome in (None, "open") else datetime.fromtimestamp(MERGED_AT, UTC)
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.pr_outcome (operation_id, outcome, outcome_at, epoch, tag, task_state, checked_at)"
            " VALUES (%s, %s, %s, %s, %s, 'closed', %s)",
            (op_id, outcome, at, None if tag is None else 1, tag, NOW - timedelta(days=1)),  # the round's clock: due
        )


@pytest.mark.parametrize("merged", [True, False])
def test_one_that_ends_after_its_task_is_read_and_reported(
    store_dsn: str, start_github: Any, tmp_path: Path, *, merged: bool
) -> None:
    """#5838: a person closed the task while its pull request was open in a repository the hub cannot read. Red before:
    the task's answer `closed` stood on the open pull request too and ended its reads, so nobody ever learned of its
    merge or close and the hub kept it open."""
    github = start_github(world=world())
    hub = Hub(state="closed", listed=listing("octo-org/other"))

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        op_id = await opened(r, sid)
        await ended_task(r, op_id, "open")
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 0  # still open at GitHub: read again after `ENDED_RECHECK` alone
        assert await outcomes.round(env) == 0
        assert reads(github) == 1
        merge(github, merged=merged)
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.pr_outcome SET checked_at = checked_at - interval '61 minutes'")
        assert await outcomes.round(env) == 1
        said = "merged" if merged else "closed"
        assert [item["outcome"] for sent in hub.sent for item in sent["items"]] == [said]
        assert await rows(r) == [(said, 1, TAG, "closed", None, True)]
        before = reads(github)
        assert await outcomes.round(env) == 0  # its own end is known to the hub: nothing is left
        assert (reads(github), len(hub.sent)) == (before, 1)

    run10(store_dsn, github, tmp_path, body)


def test_an_end_the_hub_never_got_is_reported_after_its_task_ended(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """#5838: the store knows the end, and the hub answered the task `closed` without having got it: its tag is null. It
    is reported without a read of GitHub, and so once."""
    github = start_github(world=world())
    hub = Hub(state="closed")

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await ended_task(r, await opened(r, sid), "closed")
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 1
        assert await outcomes.round(env) == 0
        assert ([item["outcome"] for sent in hub.sent for item in sent["items"]], reads(github)) == (["closed"], 0)

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("listed", [None, listing(REPO.lower())], ids=["no list", "the hub reads it"])
def test_one_of_an_ended_task_the_hub_reads_itself_costs_no_request(
    store_dsn: str, start_github: Any, tmp_path: Path, *, listed: dict[str, Any] | None
) -> None:
    """The hub reads the links of ended tasks itself where its installation reaches the repository; while it does not
    name these repositories none is read."""
    github = start_github(world=world())
    merge(github)
    hub = Hub(listed=listed)

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await ended_task(r, await opened(r, sid), "open")
        assert await outcomes.round(contexts(r, hub, tmp_path)) == 0
        assert (reads(github), hub.sent) == (0, [])

    run10(store_dsn, github, tmp_path, body)


def test_an_open_pull_request_is_read_sparingly(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "working")
        await opened(r, sid)
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 0
        assert reads(github) == 0  # never while a session of its task works
        await session_state(r, sid, "idle")
        assert await outcomes.round(env) == 0
        assert reads(github) == 1
        assert await rows(r) == [("open", None, None, None, None, True)]
        assert await outcomes.round(env) == 0  # read again only after RECHECK
        assert reads(github) == 1
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.pr_outcome SET checked_at = checked_at - interval '16 minutes'")
        merge(github, merged=False)
        hub.state = "open"
        hub.queued.append(
            {
                "items": [
                    {
                        "epoch": 1,
                        "tag": TAG,
                        "found": True,
                        "task": {"task_id": TASK, "state": "open", "waiting": "agent"},
                    }
                ]
            }
        )
        assert await outcomes.round(env) == 1
        assert hub.sent[-1]["items"][0]["outcome"] == "closed"
        assert await rows(r) == [("closed", 1, TAG, "open", "agent", True)]
        # the task stays open: reported again next round, without reading GitHub
        before = reads(github)
        assert await outcomes.round(env) == 1
        assert reads(github) == before
        assert hub.sent[-1]["items"][0]["outcome"] == "closed"

    run10(store_dsn, github, tmp_path, body)


def test_a_link_without_its_tag_is_named_under_every_epoch(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    merge(github)
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        op_id = await opened(r, sid, link=None)
        async with r.ok.env.pool.connection() as conn:
            key = await load_scope_key(conn, r.ok.kit.session_env.storage_key, "wg", WG, 1)
        assert key is not None
        tag = crypto.pr_link_tag(crypto.pr_link_key(key), REPO, 1)
        hub.queued.append(
            {"items": [{"epoch": 1, "tag": tag, "found": True, "task": {"task_id": TASK, "state": "closed"}}]}
        )
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 1
        assert [(item["epoch"], item["tag"]) for item in hub.sent[0]["items"]] == [(1, tag)]
        assert await rows(r) == [("merged", 1, tag, "closed", None, True)]
        # a link the hub does not know is not reported again
        second = await opened(r, sid, 2, link=(1, TAG))
        async with r.ok.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.pr_outcome (operation_id, outcome, outcome_at, checked_at)"
                " VALUES (%s, 'merged', now(), now())",
                (second,),
            )
        hub.queued.append({"items": [{"epoch": 1, "tag": TAG, "found": False}]})
        assert await outcomes.round(env) == 1
        async with r.ok.env.pool.connection() as conn:
            cur = await conn.execute("SELECT task_state FROM runner.pr_outcome WHERE operation_id = %s", (second,))
            assert await cur.fetchone() == ("unknown",)
        assert await outcomes.round(env) == 0
        assert op_id

    run10(store_dsn, github, tmp_path, body)


SERVED_AT = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
"""GitHub's time of an end the hub served (ADR-2032), unlike the GitHub double's `MERGED_AT`."""


def served(r: R10, state: str, at: datetime | None, *, left_s: float = 60.0) -> None:
    """The state the hub served to this daemon's conflict watch for the link `(WG, 1, TAG)` (switch `rounds_from_hub`
    on, `agent_runner.github.watch.Memory.served`), with the hub's `served_until` `left_s` seconds after now on the
    outcome round's clock (negative: passed)."""
    env = r.ok.kit.session_env
    until = datetime.fromtimestamp(env.wall(), UTC) + timedelta(seconds=left_s)
    watch.memory(env.context).served[(WG, 1, TAG)] = (state, at, until)


def test_a_merge_the_hub_served_is_reported_without_a_read_of_github(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-2032 (switch `rounds_from_hub` on): the merge the hub served for a covered link is the outcome, at GitHub's
    time as the hub's reader keeps it - the round sends no request to GitHub (B-032). The double still shows the pull
    request open, so a read would have reported nothing."""
    github = start_github(world=world())
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        served(r, "merged", SERVED_AT)
        env = contexts(r, hub, tmp_path)
        before = len(github.paths())
        assert await outcomes.round(env) == 1
        assert len(github.paths()) == before  # no request of any kind reached GitHub
        [item] = hub.sent[0]["items"]
        assert (item["outcome"], item["at"]) == ("merged", "2026-12-23T10:00:00.000Z")

    run10(store_dsn, github, tmp_path, body)


def test_an_open_state_the_hub_served_lately_spares_the_read(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """An open state the hub served is the round's answer until the hub's `served_until`: no read of GitHub, nothing
    ended."""
    github = start_github(world=world())
    merge(github)  # a read would report the merge: the hub's state is taken
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        served(r, "clean", None)
        env = contexts(r, hub, tmp_path)
        before = len(github.paths())
        assert await outcomes.round(env) == 0
        assert (len(github.paths()), hub.sent) == (before, [])
        assert await rows(r) == [("open", None, None, None, None, True)]

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize(
    "case",
    [
        ("clean", None, -60.0),  # an open state past the hub's `served_until`: outdated
        ("merged", SERVED_AT, -60.0),  # a merge past it as well
        ("merged", None, 60.0),  # a merge without GitHub's time: never taken
        ("closed", SERVED_AT, 60.0),  # a close, even with its time: a pull request may be reopened
    ],
)
def test_outdated_or_incomplete_served_state_is_never_taken(
    store_dsn: str, start_github: Any, tmp_path: Path, case: tuple[str, datetime | None, float]
) -> None:
    """What the hub served is taken only before the hub's `served_until`, whole and final: a state past that time, a
    merge without its time or a close is never the outcome - the round reads the pull request at GitHub as before the
    switch, and books what GitHub answers."""
    state, at, left_s = case
    github = start_github(world=world())
    merge(github)
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        served(r, state, at, left_s=left_s)
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 1
        assert reads(github) == 1
        [item] = hub.sent[0]["items"]
        assert (item["outcome"], item["at"]) == ("merged", "2027-01-15T08:01:40.000Z")

    run10(store_dsn, github, tmp_path, body)


def test_without_the_hubs_state_every_pull_request_is_read_as_before(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Switch off, an older hub, a link the hub does not cover or one watched on another device: nothing is served, so
    the round reads GitHub as before (B-032 stays); a link without its epoch and tag is never matched to a served
    state."""
    github = start_github(world=world())
    merge(github)
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid, link=None)
        served(r, "merged", SERVED_AT)  # served for the tag, but this registration names none
        async with r.ok.env.pool.connection() as conn:
            key = await load_scope_key(conn, r.ok.kit.session_env.storage_key, "wg", WG, 1)
        assert key is not None
        tag = crypto.pr_link_tag(crypto.pr_link_key(key), REPO, 1)
        hub.queued.append(
            {"items": [{"epoch": 1, "tag": tag, "found": True, "task": {"task_id": TASK, "state": "closed"}}]}
        )
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 1
        assert reads(github) == 1
        assert hub.sent[0]["items"][0]["at"] == "2027-01-15T08:01:40.000Z"  # GitHub's answer, not the served time

    run10(store_dsn, github, tmp_path, body)


def test_what_cannot_be_read_is_logged_and_tried_again(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        env = contexts(r, hub, tmp_path)
        missing = await opened(r, sid, 99, link=(1, TAG))  # GitHub does not know it
        assert await outcomes.round(env) == 0
        assert any(f"pr_outcome_unread operation_id={missing} reason=github_not_found" in line for line in r.ok.lines)
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.pr_outcome SET checked_at = NULL")
            await conn.execute("UPDATE runner.session SET credential_owner = NULL WHERE id = %s", (sid,))
        assert await outcomes.round(env) == 0  # no owner whose identities it may use (ADR-636)
        assert any("reason=identity_identity_forbidden" in line for line in r.ok.lines)
        await r.ok.settings(["octo-org/second"])
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.pr_outcome SET checked_at = NULL")
        assert await outcomes.round(env) == 0
        assert any("reason=repo_not_allowed" in line for line in r.ok.lines)
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.pr_outcome SET checked_at = NULL")
            await conn.execute("UPDATE runner.operation SET session_id = %s WHERE id = %s", (uuid7(), missing))
        assert await outcomes.round(env) == 0
        assert any("reason=session" in line for line in r.ok.lines)
        assert hub.sent == []

    run10(store_dsn, github, tmp_path, body)


def test_a_repository_the_app_is_not_installed_on_is_unread_as_not_found(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A company account's App that is not installed on the pull request's repository (ADR-681): the pull request is
    unread like one GitHub does not know (`github_not_found`) and the round goes on."""
    github = start_github(world=world())
    hub = Hub()

    class NotInstalledClient:
        async def __aenter__(self) -> Any:
            raise NotInstalled("octo-org/hello", "octo-agent")

        async def __aexit__(self, *_exc: object) -> None:  # never entered
            return None

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        env = contexts(r, hub, tmp_path)
        made = await opened(r, sid, 1, link=(1, TAG))
        monkeypatch.setattr(ops, "identity_client", lambda *_args: NotInstalledClient())
        assert await outcomes.round(env) == 0
        assert any(f"pr_outcome_unread operation_id={made} reason=github_not_found" in line for line in r.ok.lines)
        assert hub.sent == []

    run10(store_dsn, github, tmp_path, body)


def test_a_pull_request_of_an_owner_who_left_is_read_for_nobody(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The task owner (who also opened the pull request) was removed from the organization: the owner's connection is
    not used, the read is `owner_gone` and GitHub is not asked (ADR-636)."""
    github = start_github(world=world())
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        log = r.ok.env.world.orgs[ORG].log
        log.add("role", "alice", subject=pid("bob"), role="admin")
        log.add("remove", "bob", subject=pid("alice"))
        await verify_world(r.ok.env)
        assert await outcomes.round(contexts(r, hub, tmp_path)) == 0
        assert any("pr_outcome_unread" in line and "reason=owner_gone" in line for line in r.ok.lines)
        assert reads(github) == 0
        assert hub.sent == []

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("failure", [HubTransportError("hub_unreachable"), ops.NotConnected()])
def test_a_hub_away_or_an_identity_that_no_longer_opens_is_tried_again(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    """The resolution needs the hub, and the resolved record must still open when the client is made: either failing
    is `identity` and the read is tried again after `RECHECK` (no GitHub request)."""
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)

        async def fails(*_args: Any) -> Any:
            raise failure

        monkeypatch.setattr(identity, "resolve", fails)
        assert await outcomes.round(contexts(r, Hub(), tmp_path)) == 0
        assert any("pr_outcome_unread" in line and "reason=identity " in line + " " for line in r.ok.lines)
        assert reads(github) == 0

    run10(store_dsn, github, tmp_path, body)


def test_a_pull_request_of_a_task_whose_owner_left_is_read_for_nobody(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-628, ADR-636: the read uses the task owner's identities, so the owner must still write in the workgroup; the
    person of the last turn, another writer who still writes, does not carry the owner's connection (`owner_gone`)."""
    github = start_github(world=world())
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        bob = pid("bob")
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_actor = %s WHERE id = %s", (bob, sid))
        log = r.ok.env.world.orgs[ORG].log
        log.add("role", "alice", subject=bob, role="admin")
        log.add("remove", "bob", subject=pid("alice"))
        await verify_world(r.ok.env)
        assert await outcomes.round(contexts(r, hub, tmp_path)) == 0
        unread = [line for line in r.ok.lines if "pr_outcome_unread" in line]
        assert [line.rsplit(" ", 1)[-1] for line in unread] == ["reason=owner_gone"]
        assert reads(github) == 0
        assert hub.sent == []

    run10(store_dsn, github, tmp_path, body)


def test_a_refused_token_is_logged(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        assert await outcomes.round(contexts(r, Hub(), tmp_path)) == 0
        unread = [line for line in r.ok.lines if "pr_outcome_unread" in line]
        assert [line.rsplit(" ", 1)[-1] for line in unread] == ["reason=identity_github_not_connected"]

    run10(store_dsn, github, tmp_path, body, token="not a token")


def test_a_hub_that_cannot_name_the_identity_leaves_the_read_for_later(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The identity of the task owner (ADR-628) cannot be read from the hub: the read waits for the next round, and the
    stand-in operation names the session's owner."""
    github = start_github(world=world())
    seen: list[Any] = []

    async def unreachable(request: Any) -> Any:
        seen.append(request.operation)
        raise HubTransportError("hub_unreachable")

    monkeypatch.setattr(identity, "resolve", unreachable)

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        missing = await opened(r, sid)
        assert await outcomes.round(contexts(r, Hub(), tmp_path)) == 0
        assert any(f"pr_outcome_unread operation_id={missing} reason=identity" in line for line in r.ok.lines)
        assert [operation.owner_id for operation in seen] == [OWNER]

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("failure", [HubTransportError("hub_unreachable"), ops.NotConnected("github")])
def test_an_identity_the_hub_or_the_device_cannot_open_is_unread(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    """The identity's client cannot be opened - the hub does not answer, or the record does not open on this device:
    the read is `identity` (no code) and GitHub is not asked."""
    github = start_github(world=world())

    class Unopened:
        async def __aenter__(self) -> Any:
            raise failure

        async def __aexit__(self, *_exc: object) -> None:  # never entered
            return None

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        made = await opened(r, sid)
        monkeypatch.setattr(ops, "identity_client", lambda *_args: Unopened())
        assert await outcomes.round(contexts(r, Hub(), tmp_path)) == 0
        unread = [line for line in r.ok.lines if "pr_outcome_unread" in line]
        assert [line.split("runner.contexts ", 1)[-1] for line in unread] == [
            f"pr_outcome_unread operation_id={made} reason=identity"
        ]
        assert reads(github) == 0

    run10(store_dsn, github, tmp_path, body)


def test_a_pull_request_not_reported_this_round_keeps_its_row(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The hub does not know the link of the merged pull request; the other pull request of the task is still open
    (GitHub does not know it yet): it was not reported, so the answer writes nothing for it."""
    github = start_github(world=world())
    merge(github)
    hub = Hub(queued=[{"items": [{"epoch": 1, "tag": TAG, "found": False}]}])

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        first = await opened(r, sid)
        second = await opened(r, sid, 99, link=(1, "rrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrk"))
        assert await outcomes.round(contexts(r, hub, tmp_path)) == 1
        assert [len(sent["items"]) for sent in hub.sent] == [1]
        async with r.ok.env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT operation_id, outcome, task_state FROM runner.pr_outcome WHERE operation_id IN (%s, %s)",
                (first, second),
            )
            found = {str(row[0]): (row[1], row[2]) for row in await cur.fetchall()}
        assert found == {first: ("merged", "unknown"), second: (None, None)}

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize(
    "failure",
    [
        HubTransportError("hub_unreachable"),
        HubRefusal(403, "forbidden"),
        {"items": []},
        {"items": [{"epoch": 1, "tag": TAG, "found": True, "task": {"task_id": TASK, "state": "gone"}}]},
        [],
    ],
)
def test_a_hub_that_does_not_answer_is_asked_again(
    store_dsn: str, start_github: Any, tmp_path: Path, failure: Any
) -> None:
    github = start_github(world=world())
    merge(github)
    hub = Hub(queued=[failure])

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 0
        assert any("pr_outcome_report_" in line for line in r.ok.lines)
        assert await rows(r) == [("merged", None, None, None, None, True)]
        assert await outcomes.round(env) == 1  # next round: reported, without reading GitHub again
        assert await rows(r) == [("merged", 1, TAG, "completed", None, True)]

    run10(store_dsn, github, tmp_path, body)


def test_reports_go_in_pages(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    merge(github)
    hub = Hub()
    monkeypatch.setattr(outcomes, "PAGE", 1)

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        await opened(r, sid, link=(1, "rrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrk"))
        assert await outcomes.round(contexts(r, hub, tmp_path)) == 2
        assert [len(sent["items"]) for sent in hub.sent] == [1, 1]

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize(
    ("core", "kept"),
    [
        (None, [1, 3]),
        ((ORG, frozenset({REPO.lower()})), [1, 3]),
        ((ORG, frozenset({"octo-org/other"})), [1, 2, 3]),
    ],
    ids=["no list", "the hub reads it", "the hub cannot read it"],
)
def test_an_open_one_of_an_ended_task_takes_no_other_out_of_the_round(
    monkeypatch: pytest.MonkeyPatch, core: Any, kept: list[int]
) -> None:
    """Only the open pull request of the ended task (2) depends on the hub's list: one of a task that goes on (1) and
    one whose end is known already (3) stay in the round."""

    async def core_known(_hub: Any, _log: Any) -> Any:
        return core

    monkeypatch.setattr(involvement, "core_known", core_known)

    def pull(n: int, outcome: str, *, task_ended: bool) -> outcomes.Pull:
        found = outcomes.Pull(f"op{n}", "s", "t", "w", REPO, n, outcome, None, None, None, None, busy=False)
        return replace(found, task_ended=task_ended, org_id=ORG)

    round_of = [pull(1, "open", task_ended=False), pull(2, "open", task_ended=True), pull(3, "closed", task_ended=True)]
    env: Any = SimpleNamespace(hub=None, line=None)
    assert [item.number for item in asyncio.run(outcomes._left_to_device(env, round_of))] == kept


def test_due_takes_the_oldest_checks_first_and_bounds_a_round() -> None:
    now = datetime(2026, 12, 1, 12, tzinfo=UTC)

    def pull(n: int, *, checked: datetime | None = None, outcome: str | None = None, busy: bool = False) -> Any:
        return outcomes.Pull(f"op{n}", "s", "t", "w", REPO, n, outcome, None, checked, None, None, busy)

    items = [
        pull(1, checked=now - timedelta(minutes=20)),
        pull(2),
        pull(3, checked=now - timedelta(minutes=40)),
        pull(4, checked=now - timedelta(minutes=5)),  # checked recently
        pull(5, outcome="merged"),  # ended: never again
        pull(6, busy=True),
    ]
    assert [item.number for item in outcomes.due(items, now)] == [2, 3, 1]
    after = replace(pull(7), task_ended=True)  # one of an ended task waits behind every other
    assert [item.number for item in outcomes.due([after, *items], now)] == [2, 3, 1, 7]
    many = [pull(n) for n in range(100)]
    assert len(outcomes.due(many, now)) == outcomes.READS_PER_ROUND


def test_the_open_ones_of_ended_tasks_cost_a_bounded_number_of_reads() -> None:
    """One that is never closed is read for as long as it is open: seldom, a few a round, and never in the place of one
    whose task goes on."""
    now = datetime(2026, 12, 1, 12, tzinfo=UTC)

    def pull(n: int, minutes: int | None, *, ended: bool = True) -> outcomes.Pull:
        checked = None if minutes is None else now - timedelta(minutes=minutes)
        found = outcomes.Pull(f"op{n}", "s", "t", "w", REPO, n, "open", None, checked, None, None, busy=False)
        return replace(found, task_ended=ended)

    assert [item.number for item in outcomes.due([pull(1, 59), pull(2, 61), pull(3, None)], now)] == [3, 2]
    ended = [pull(n, 100 + n) for n in range(30)]
    assert [item.number for item in outcomes.due(ended, now)] == [29, 28, 27, 26, 25]
    going = [pull(100 + n, 20, ended=False) for n in range(18)]
    assert [item.number for item in outcomes.due([*ended, *going], now)][-3:] == [117, 29, 28]


def test_the_state_of_an_answer() -> None:
    assert outcomes.state_of({"state": "open"}) == ("open", None)
    merged = {"state": "closed", "merged": True, "merged_at": "2026-12-01T10:00:00Z"}
    assert outcomes.state_of(merged) == ("merged", datetime(2026, 12, 1, 10, tzinfo=UTC))
    closed = {"state": "closed", "merged": False, "closed_at": "2026-12-01T10:00:00.5Z"}
    assert outcomes.state_of(closed)[0] == "closed"
    for invalid in ({"state": "weird"}, {"state": "closed"}, {"state": "closed", "merged": True}):
        with pytest.raises(GitHubError):
            outcomes.state_of(invalid)
    assert outcomes.utc_time(datetime(2026, 12, 1, 11, 2, 3, 456789, tzinfo=UTC)) == "2026-12-01T11:02:03.456Z"


# -- the hub's answer by the pull request's name (ADR-2032 S11) --------------------------------------------------------

KEPT = {
    "number": 1,
    "title": "Feature",
    "state": "open",
    "ended_at": None,
    "draft": False,
    "labels": [],
    "author": "someone",
    "node_id": None,
    "head": {"ref": "feature", "sha": "a" * 40},
    "base": "main",
    "changed_files": None,
    "release": False,
    "default_branch": "main",
    "as_of": "2026-12-26T10:00:00.000Z",
}


def names(monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any]) -> list[str]:
    """The hub answers `GET /v1/device/core-pulls/...` with `answer` (checked against the contract); its calls."""
    contract_check("api/device-core-pull.response.json", answer)
    calls: list[str] = []

    async def request(_method: str, target: str) -> dict[str, Any]:
        calls.append(target)
        return answer

    monkeypatch.setattr(hubpull, "runtime", lambda _context: SimpleNamespace(client=SimpleNamespace(request=request)))
    return calls


@pytest.mark.parametrize("state", ["open", "merged", "closed"])
def test_a_pull_request_the_hub_keeps_costs_no_request_to_github(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """B-032: a link no watch item of this daemon names (watched on another device, or its task closed) is asked of the
    hub with its session and the operation that opened it; its state and GitHub's time are the outcome, and no request
    reaches GitHub. The double shows another state, so a read would have reported something else."""
    github = start_github(world=world())
    if state == "open":
        merge(github)
    ended = None if state == "open" else "2026-12-23T10:00:00.000Z"
    calls = names(monkeypatch, {"kept": True, "facts": {**KEPT, "state": state, "ended_at": ended}})
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        op_id = await opened(r, sid)
        env = contexts(r, hub, tmp_path)
        before = len(github.paths())
        watch.memory(env.sessions.context).core_repos = frozenset({REPO.lower()})
        assert await outcomes.round(env) == (0 if state == "open" else 1)
        assert len(github.paths()) == before
        assert calls == [f"/v1/device/core-pulls/{REPO}/1?session={sid}&operation={op_id}"]
        assert [(item["outcome"], item["at"]) for sent in hub.sent for item in sent["items"]] == (
            [] if state == "open" else [(state, ended)]
        )
        [row] = await rows(r)
        assert row[0] == state

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("reason", ["stale", "not_core", "written", None])
def test_a_pull_request_the_hub_does_not_keep_current_is_read_as_before(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str | None
) -> None:
    """Also a repository the hub lists as no core one (None): it is not even named to the hub."""
    github = start_github(world=world())
    merge(github)
    calls = names(monkeypatch, {"kept": False, "reason": reason or "not_core"})
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        env = contexts(r, hub, tmp_path)
        listed = {REPO.lower()} if reason else {"octo-org/other"}
        watch.memory(env.sessions.context).core_repos = frozenset(listed)
        before = reads(github)
        assert await outcomes.round(env) == 1
        assert (reads(github), len(calls)) == (before + 1, 1 if reason else 0)
        assert hub.sent[0]["items"][0]["outcome"] == "merged"

    run10(store_dsn, github, tmp_path, body)


def test_the_merged_head_and_base_come_from_the_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    """B-033: what the watch covers first, then the hub's answer by name, asked only while the head and base are not
    kept yet; a pull request the hub names as anything but merged gives none."""
    env: Any = SimpleNamespace(sessions=SimpleNamespace(context=None))
    known: set[str] = set()
    monkeypatch.setattr(obligations, "merged_known", lambda _env, op: op in known)
    covered: list[tuple[str, str] | None] = [("b" * 40, "develop"), None, None, None]
    fake = SimpleNamespace(covered_pull=lambda _context, _key: covered.pop(0), lists_core=lambda _context, _repo: True)
    monkeypatch.setattr(outcomes, "_watch", lambda: fake)
    ended = {**KEPT, "state": "merged", "ended_at": "2026-12-23T10:00:00.000Z"}
    calls = names(monkeypatch, {"kept": True, "facts": ended})
    pull = outcomes.Pull("op", "s", TASK, WG, REPO, 1, "merged", SERVED_AT, None, 1, TAG, False)

    def merged(found: outcomes.Pull = pull) -> tuple[str, str] | None:
        return asyncio.run(outcomes._merged_pull(env, found))

    assert (merged(), calls) == (("b" * 40, "develop"), [])
    assert (merged(), len(calls)) == (("a" * 40, "main"), 1)
    assert merged(replace(pull, epoch=None, tag=None)) == ("a" * 40, "main")  # a link without its tag
    names(monkeypatch, {"kept": True, "facts": KEPT})
    assert merged() is None
    names(monkeypatch, {"kept": False, "reason": "stale"})
    assert merged() is None
    known.add("op")
    calls = names(monkeypatch, {"kept": True, "facts": ended})
    covered.append(None)
    assert (merged(), calls) == (None, [])


def test_the_merged_head_is_known_once_its_rule_loaded() -> None:
    env: Any = SimpleNamespace()
    assert obligations.merged_known(env, "op") is False
    kept = obligations.kept(env)
    kept.merged["op"] = obligations.Merged("a" * 40, "main", None, loaded=False)
    assert obligations.merged_known(env, "op") is False
    kept.merged["op"] = obligations.Merged("a" * 40, "main", None)
    assert obligations.merged_known(env, "op") is True
