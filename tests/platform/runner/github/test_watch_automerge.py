"""ADR-695 section 10: the central watch (`agent_runner.github.watch`, step 7) reports the auto-merge outcomes of a link
the hub made a candidate until the hub's answer took them. Since RG-04 (WP-29a) the device merges nothing: an attempt an
older hub still orders - in the assignment or in the answer of a report - is recorded `outdated` with no GitHub write,
and a row a device before WP-29a wrote is reported and settled as before. An item without `auto_merge` is read and
reported as before. Against the RUN-10 kit (real store, the GitHub double for the watch's own reads) and a hub that
records what it is told; the merge account's client is replaced and recorded (`automerge` proves it on its own,
`test_automerge.py`)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.github import automerge, merge, review_rule, watch
from agent_runner.operations.settings import WorkgroupSettings
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.taskwipe import wipe

from ..operations.kit import TASK, WG
from . import light_answers
from .conftest import REPO
from .run10_kit import R10, run10
from .test_merge_base import world
from .test_watch import Hub, assign, checked_out, with_hub
from .watch_kit import SIGNED, guest

HEAD = "a" * 40
OTHER = "b" * 40
IDENTITY = "01930005-0000-7000-8000-00000000000d"
FACTS = {"open": True, "draft": False, "approvals": 0, "head_at": "2026-12-11T10:00:00.000Z"}
SETTINGS = WorkgroupSettings(frozenset(), (), False)


@dataclass
class MergeHub(Hub):
    """The hub of `test_watch` that also orders a merge in the answer of a report (`orders`: tag -> attempt, for the
    next answer only) and says nothing of auto-merge for an item without it. It awaits the attempts it ordered in an
    answer or in the assignment (`awaited`) until a report carries their outcomes, and names the others on
    `POST /v1/device/auto-merge-attempts` (`asked`: the IDs of each question). `lost`: the hub takes a report, but its
    answer never arrives, and it cannot be asked about attempts. `untold`: tag -> the notice of an outcome the hub took
    in its own pass (`automerge.store.State.untold`), handed over as the answer's `tell` and consumed only by a report
    of a link the device opened - never by one with the reason `unopened` (Review 2 of #3843,
    `store.Report.unopened`)."""

    orders: dict[str, Any] = field(default_factory=dict)
    awaited: set[str] = field(default_factory=set)
    asked: list[list[str]] = field(default_factory=list)
    lost: bool = False
    untold: dict[str, Any] = field(default_factory=dict)

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        if path == automerge.SETTLED_TARGET:
            if self.lost:
                raise HubTransportError("unreachable")
            self.asked.append(list(body["ids"]))
            return {"settled": [ident for ident in body["ids"] if ident not in self.awaited]}
        answer = await super().request(method, path, body)
        if method == "GET":
            for item in self.items:
                found = (item.get("auto_merge") or {}).get("attempt") or (item.get("auto_merge") or {}).get(
                    "pending_attempt"
                )
                if isinstance(found, dict):
                    self.awaited.add(found["id"])
            return answer
        reported = {item["tag"] for item in body["items"] if "auto_merge" in item}
        opened = {item["tag"] for item in body["items"] if "auto_merge" in item and item.get("reason") != "unopened"}
        for item in body["items"]:
            outcome = (item.get("auto_merge") or {}).get("attempt")
            if outcome is not None:
                self.awaited.discard(outcome["id"])  # taken
        for item in answer["items"]:
            attempt = self.orders.pop(item["tag"], None)
            if item["tag"] in reported:  # the hub answers `auto_merge` for every item it decided on
                item["auto_merge"] = {"state": "waiting", "reason": None, "attempt": None}
            if attempt is not None:
                item["auto_merge"] = {"state": "merging", "reason": None, "attempt": attempt}
                self.awaited.add(attempt["id"])
            if item["tag"] in opened and item["tag"] in self.untold:
                item["auto_merge"]["tell"] = self.untold.pop(item["tag"])  # handed over once, and gone
        if self.lost:
            raise HubTransportError("answer lost")
        return answer


def order(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "identity_id": IDENTITY,
        "protected_paths": [".github/workflows/**"],
        "release_bases": ["staging", "main"],
        "checks": [],
        "attempt": None,
    }
    found.update(changes)
    return found


MERGER_ID = 900
"""The merge account's own GitHub user."""
HEAD_KEY = "A" * 43
FACTS_KEY = "B" * 42 + "A"
"""The hub's opaque keys of the head and the facts it decided on (ADR-1316 P5: the device computes none)."""


def attempt_of(head: str = HEAD, **changes: Any) -> dict[str, Any]:
    """An attempt as the hub orders it: its keys and the head in the clear."""
    return {
        "id": str(uuid7()),
        "head_key": HEAD_KEY,
        "facts_key": FACTS_KEY,
        "merge_method": "merge",
        "head_sha": head,
        **changes,
    }


@dataclass
class World:
    """The merge account's client, replaced and recorded; the device reads no facts any more (ADR-1316 P5: there is no
    reader of them left to call), so `reads` stays empty."""

    head: str = HEAD
    unread: bool = False
    """GitHub does not answer the pull request under the merge lock."""
    reads: list[tuple[str, int, str | None]] = field(default_factory=list)
    merges: list[tuple[str, str, Any]] = field(default_factory=list)
    opened: list[tuple[str, str | None]] = field(default_factory=list)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        world = self

        class Client:
            """The merge account's client: the pull request as `github.merge`'s checks read it, the merger's own user
            and the commits (decision D4), the green light check of the head (`light_answers`), and the merge."""

            api_url = "https://api.github.com"
            company_app = None
            bot_id = None

            async def request(self, method: str, path: str, *, body: Any = None, **_: Any) -> Any:
                if method == "GET" and path == "/user":
                    own = {"data": {"id": MERGER_ID, "login": "merger"}, "status": 200, "headers": {}}
                    return type("Answer", (), own)()
                if method == "GET":
                    light = light_answers.answer(path)
                    base = light_answers.base("develop", "develop", REPO)
                    head = {"sha": world.head, "ref": "feature"}
                    pull = {
                        "state": "open",
                        "head": head,
                        "base": base,
                        "user": {"id": 3},
                        "mergeable": True,
                        "mergeable_state": "clean",
                    }
                    if light is None and world.unread:
                        raise RuntimeError("GitHub does not answer")
                    return type("Answer", (), {"data": pull if light is None else light, "status": 200})()
                world.merges.append((method, path, body))
                return type("Answer", (), {"data": {"merged": True}, "status": 200})()

            async def items(self, path: str, *, key: str | None = None, **_: Any) -> list[Any]:
                if path.endswith("/commits"):
                    return [{"sha": world.head, "author": {"id": 3}, "committer": {"id": 3}}]
                if path.endswith("/reviews"):
                    return []  # no approval of the merge account
                return list(light_answers.answer(path)[key])

        async def migration_refusal(*_args: Any, **_kwargs: Any) -> None:
            return None  # `github.merge`'s migration check passes (proved in `merge`'s own tests)

        async def facts(*_args: Any, **_kwargs: Any) -> review_rule.Reviews:
            # the counted review comments of the head, posted by others (the Ready rule's read; proved in
            # `test_automerge.py`)
            return review_rule.Reviews("ok", "clean", {"user": {"id": 41}}, {"user": {"id": 42}})

        @asynccontextmanager
        async def merger_client(
            env: Any, target: automerge.Target, ordered: automerge.Order, op_type: str, reads: tuple[str, ...] = ()
        ) -> AsyncIterator[tuple[Any, WorkgroupSettings]]:
            self.opened.append((op_type, ordered.identity_id))
            yield Client(), SETTINGS

        monkeypatch.setattr(automerge, "merger_client", merger_client)
        monkeypatch.setattr(merge, "migration_refusal", migration_refusal)
        monkeypatch.setattr(review_rule, "facts", facts)


async def candidate(r: R10, hub: Hub, sid: str, raw: Any = None) -> str:
    """The hub assigns pull request #1 to the session as an auto-merge candidate; its tag."""
    tag = await assign(r, hub, sid)
    hub.items[0]["auto_merge"] = order() if raw is None else raw
    return tag


def merged_part(hub: Hub) -> Any:
    """The `auto_merge` of the newest report item."""
    return hub.reports[-1]["auto_merge"]


async def attempts(r: R10, *, task: bool = False) -> list[tuple[Any, ...]]:
    """The device's attempt rows, oldest first: ID, outcome, code, reported; with `task`, then the task they belong to
    (the column the wipe and its gate `auto_merge` find them by)."""
    owner = ", task_id::text" if task else ""
    async with r.ok.env.pool.connection() as conn:
        cur = await conn.execute(
            f"SELECT id::text, outcome, code, reported_at IS NOT NULL{owner} FROM runner.auto_merge_attempt"
            " ORDER BY created_at"
        )
        return list(await cur.fetchall())


def test_an_item_without_auto_merge_is_read_and_reported_as_before(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    state = World()
    state.install(monkeypatch)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        assert await watch.run_once(deliverer) == 1
        assert "auto_merge" not in hub.reports[-1]
        assert hub.reports[-1]["state"] == "clean"
        assert (state.reads, state.merges, await attempts(r)) == ([], [], [])

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


@pytest.mark.parametrize("where", ["answer", "assignment"])
def test_an_attempt_an_older_hub_orders_is_recorded_outdated_and_never_merged(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """RG-04 (WP-29a, ADR-1932): only the hub's merge executor merges. ADR-1316 P5: a candidate's item carries no facts.
    An attempt an older hub orders - in the answer of a report or in the assignment - opens no client and writes nothing
    at GitHub: it is recorded `outdated` and reported until the hub's answer took it, also after a restart."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    state = World()
    state.install(monkeypatch)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await candidate(r, hub, sid)
        assert await watch.run_once(deliverer) == 1
        report = hub.reports[-1]
        assert report["state"] == "clean"  # the watch's own state as before
        assert report["auto_merge"] == {"facts": None, "attempt": None}  # no facts: the device reads none
        ordered = attempt_of()
        if where == "answer":
            hub.orders[tag] = ordered
            await watch.run_once(deliverer)  # recorded after the report, reported with the next one
            assert merged_part(hub)["attempt"] is None
        else:
            hub.items[0]["auto_merge"] = order(attempt=ordered)
        await watch.run_once(deliverer)
        assert merged_part(hub)["attempt"] == {"id": ordered["id"], "outcome": "outdated", "code": None}
        await watch.run_once(deliverer)  # the hub took the outcome with the last answer
        assert merged_part(hub)["attempt"] is None
        assert await attempts(r) == [(ordered["id"], "outdated", None, True)]
        # a restart: the daemon's memory is gone, the store is not
        setattr(r.ok.kit.session_env.context, watch.ATTRIBUTE, None)
        await watch.run_once(deliverer)
        assert (state.merges, state.opened, state.reads) == ([], [], [])

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


def test_an_order_that_misses_a_field_merges_nothing(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-820 section 4: an `auto_merge` without `checks` (or any other required field) is no order - no default of
    the device's own - and neither its attempt nor one of the answer is carried out."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    state = World()
    state.install(monkeypatch)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        broken = {key: value for key, value in order().items() if key != "checks"}
        tag = await candidate(r, hub, sid, broken)
        await watch.run_once(deliverer)
        assert merged_part(hub) == {"facts": None, "attempt": None}
        assert hub.reports[-1]["state"] == "clean"
        hub.orders[tag] = attempt_of()
        await watch.run_once(deliverer)
        assert (state.reads, state.merges, await attempts(r)) == ([], [], [])
        hub.items[0]["auto_merge"] = None  # present but no object: no order either
        await watch.run_once(deliverer)
        assert merged_part(hub) == {"facts": None, "attempt": None}

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


@pytest.mark.parametrize("identity", [IDENTITY, None])
def test_a_link_whose_outcome_alone_is_pending_reports_it_and_merges_nothing(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, identity: str | None
) -> None:
    """ADR-695 section 10 point 2 (defect 1 of Review 2 on #956): a link that is no candidate any more is assigned with
    `attempt` null (and `identity_id` null while the workgroup holds it) only for its pending outcome. A device that
    never began the hub's attempt (the answer that ordered it was lost) never merges it; one whose earlier runner
    release carried the attempt out before WP-29a reports the stored outcome, also when GitHub cannot be read."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    state = World()
    state.install(monkeypatch)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await candidate(r, hub, sid, order(identity_id=identity))
        await watch.run_once(deliverer)
        assert merged_part(hub) == {"facts": None, "attempt": None}
        assert (state.reads, state.merges, state.opened, await attempts(r)) == ([], [], [], [])
        # the attempt a device before WP-29a carried out while the link was a candidate (its row survives the update)
        ordered = attempt_of()
        await stored(r, ordered["id"], tag, "merged")
        hub.awaited.add(ordered["id"])
        # the link is no candidate any more: only the stored outcome goes with the report
        state.unread = True
        await watch.run_once(deliverer)
        assert merged_part(hub) == {"facts": None, "attempt": {"id": ordered["id"], "outcome": "merged", "code": None}}
        await watch.run_once(deliverer)  # the hub took it with the last answer
        assert merged_part(hub) == {"facts": None, "attempt": None}
        assert (state.merges, state.opened) == ([], [])
        assert await attempts(r) == [(ordered["id"], "merged", None, True)]

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


def test_a_pending_attempt_the_device_never_began_is_reported_outdated_and_never_carried_out(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pending_attempt` of an attempt this device has no row for (the ordering answer was lost): reported `outdated`
    until the hub's answer took it, and the same ID ordered later - in the assignment or in an answer - is never
    carried out."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    state = World()
    state.install(monkeypatch)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        ident = str(uuid7())
        tag = await candidate(r, hub, sid, order(identity_id=None, pending_attempt={"id": ident}))
        await watch.run_once(deliverer)
        assert merged_part(hub) == {"facts": None, "attempt": {"id": ident, "outcome": "outdated", "code": None}}
        await watch.run_once(deliverer)  # the hub took it with the last answer
        assert merged_part(hub) == {"facts": None, "attempt": None}
        assert await attempts(r) == [(ident, "outdated", None, True)]
        full = attempt_of(id=ident)
        hub.items[0]["auto_merge"] = order(attempt=full)
        hub.orders[tag] = full
        await watch.run_once(deliverer)
        assert (state.merges, state.opened) == ([], [])
        assert await attempts(r) == [(ident, "outdated", None, True)]

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


def test_a_failure_of_auto_merge_ends_only_its_part_of_the_link(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device's own records fail: the item reports neither facts nor an outcome (nothing merges), the watch's own
    state still goes; a failed order of an answer is logged and the round goes on."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    World().install(monkeypatch)

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("store gone")

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await candidate(r, hub, sid)
        lines: list[str] = []
        env = deliverer.env
        original = env.log

        def log(text: str) -> None:
            lines.append(text)
            original(text)

        monkeypatch.setattr(env, "log", log)
        monkeypatch.setattr(automerge, "item", broken)
        monkeypatch.setattr(automerge, "unbegun", broken)
        hub.orders[tag] = attempt_of()
        assert await watch.run_once(deliverer) == 1
        assert merged_part(hub) == {"facts": None, "attempt": None}
        assert hub.reports[-1]["state"] == "clean"
        assert [line for line in lines if "auto_merge_failed" in line] == [
            f"runner.github watch auto_merge_failed session_id={sid} error=RuntimeError"
        ] * 2

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


async def gated(r: R10) -> list[Any]:
    """What the wipe's gate `auto_merge` finds of the task (`taskwipe.wipe.GATES`)."""
    async with r.ok.env.pool.connection() as conn:
        cur = await conn.execute(dict(wipe.GATES)["auto_merge"], {"task": TASK})
        return list(await cur.fetchall())


@pytest.mark.parametrize("how", ["no_auto_merge", "unassigned"])
def test_an_outcome_whose_answer_was_lost_is_settled_once_the_hub_no_longer_awaits_it(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """Defect 1 of Review 2 on 5c16404: the hub took the reported outcome, but the answer of that report was lost (and
    the hub could not be asked); then the hub assigns the link without `auto_merge` or not at all, so no report carries
    the outcome again. After the round the device names its unreported rows to the hub, which no longer awaits this one:
    the row is marked reported and the wipe's gate holds nothing. An attempt the hub still awaits is never marked. The
    attempt is one an older hub ordered in its answer: recorded `outdated`, never merged (RG-04)."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    state = World()
    state.install(monkeypatch)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await candidate(r, hub, sid)
        await watch.run_once(deliverer)
        assert hub.asked == []  # no row: nothing to ask
        ordered = attempt_of()
        hub.orders[tag] = ordered
        await watch.run_once(deliverer)  # recorded after the report; still awaited: kept
        assert state.merges == []
        assert hub.asked == [[ordered["id"]]]
        assert await attempts(r) == [(ordered["id"], "outdated", None, False)]
        hub.lost = True
        await watch.run_once(deliverer)
        assert merged_part(hub)["attempt"] == {"id": ordered["id"], "outcome": "outdated", "code": None}
        assert ordered["id"] not in hub.awaited  # the hub took it
        assert await attempts(r) == [(ordered["id"], "outdated", None, False)]
        assert await gated(r) != []
        hub.lost = False
        if how == "no_auto_merge":
            del hub.items[0]["auto_merge"]
        else:
            hub.items = []
        await watch.run_once(deliverer)
        assert hub.asked[-1] == [ordered["id"]]
        assert await attempts(r) == [(ordered["id"], "outdated", None, True)]
        assert await gated(r) == []
        asked = len(hub.asked)
        await watch.run_once(deliverer)  # nothing unreported: no question
        assert len(hub.asked) == asked
        assert (state.merges, state.opened) == ([], [])

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


async def stored(r: R10, ident: str, tag: str, outcome: str | None, task: str = TASK) -> None:
    """A row of the device for the attempt `ident` of the link `tag` of `task` (`outcome` None: its daemon stopped
    during the merge call)."""
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.auto_merge_attempt (id, task_id, wg_id, epoch, tag, outcome, done_at)"
            " VALUES (%s, %s, %s, 1, %s, %s, CASE WHEN %s::text IS NULL THEN NULL ELSE now() END)",
            (ident, task, WG, tag, outcome, outcome),
        )


def test_the_device_marks_only_what_the_hub_names_of_its_question(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`watch.settled`: the oldest unreported rows (at most `SETTLE_PAGE`) are asked; only IDs the question named and
    the answer lists are marked - also a row without an outcome -, never an ID the hub still awaits or one it was not
    asked about; an answer out of form, an older hub without the route (a refusal), an unreachable hub or none at all
    mark nothing."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    World().install(monkeypatch)
    answers: list[Any] = []

    async def body(r: R10) -> None:
        _sid, deliverer = await checked_out(r)
        first, second, third = str(uuid7()), str(uuid7()), str(uuid7())
        await stored(r, first, "t" * 43, None)
        await stored(r, second, "t" * 43, "refused")
        await stored(r, third, "u" * 43, "merged")
        with_hub(monkeypatch, None)
        await watch.settled(deliverer)
        with_hub(monkeypatch, hub)
        monkeypatch.setattr(automerge, "SETTLE_PAGE", 2)
        hub.awaited.add(second)
        original = hub.request

        async def request(method: str, path: str, body: Any = None) -> Any:
            if answers:
                found = answers.pop(0)
                if isinstance(found, Exception):
                    raise found
                hub.asked.append(list(body["ids"]))
                return found
            return await original(method, path, body)

        monkeypatch.setattr(hub, "request", request)
        for wrong in (
            HubRefusal(404, "not_found"),
            HubTransportError("unreachable"),
            ["settled"],
            {"settled": {first: True}},  # no list
            {"settled": [third, 7]},  # not asked (beyond the page), and no ID
        ):
            answers.append(wrong)
            await watch.settled(deliverer)
            assert [row[3] for row in await attempts(r)] == [False, False, False], wrong
        await watch.settled(deliverer)  # the hub: the first is no longer awaited, the second is
        assert hub.asked[-1] == [first, second]
        assert [row[3] for row in await attempts(r)] == [True, False, False]
        monkeypatch.setattr(automerge, "SETTLE_PAGE", 100)
        await watch.settled(deliverer)
        assert hub.asked[-1] == [second, third]
        assert [row[3] for row in await attempts(r)] == [True, False, True]

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


@pytest.mark.parametrize("named", ["pending", "ordered", "stored", "unsettled", "candidate", "none"])
def test_a_link_the_device_cannot_open_reports_the_outcome_of_its_attempt_and_merges_nothing(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named: str
) -> None:
    """Defect 3 of Review 2 on 5c16404: a link this device cannot open (it holds no record of the link's session) is
    reported `checking`; the attempt its assignment names - pending or ordered - is never carried out and no fact is
    read: an attempt without a row is recorded and reported `outdated`, a stored outcome is reported, a row without an
    outcome is not (no pull request is read), and an item without an order carries no `auto_merge`. The row belongs to
    the item's task (Review 2 on 0bd038a, defect 2), here one the device holds nothing else of: the sweep finds it by
    that row (`wipe.HELD`, defect 1)."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    state = World()
    state.install(monkeypatch)
    task = str(uuid7())

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await candidate(r, hub, sid)
        hub.items[0]["session_id"] = str(uuid7())  # no record of that session on this device
        hub.items[0]["task_id"] = task  # nor anything else of its task
        ident = str(uuid7())
        if named == "stored":
            await stored(r, ident, tag, "merged", task)
        elif named == "unsettled":
            await stored(r, ident, tag, None, task)
        raw: Any = order(identity_id=None, pending_attempt={"id": ident})
        if named == "ordered":
            raw = order(attempt=attempt_of(id=ident))
        elif named == "candidate":
            raw = order()  # a candidate without an attempt: nothing to record, nothing stored
        elif named == "none":
            raw = {key: value for key, value in order().items() if key != "checks"}  # no order in its form
        hub.items[0]["auto_merge"] = raw
        assert await watch.run_once(deliverer) == 1
        report = hub.reports[-1]
        assert (report["tag"], report["state"]) == (tag, "checking")
        assert (state.merges, state.opened, state.reads) == ([], [], [])
        if named in ("candidate", "none"):
            assert report.get("auto_merge") == ({"facts": None, "attempt": None} if named == "candidate" else None)
            assert await attempts(r) == []
            return
        outcome = {"pending": "outdated", "ordered": "outdated", "stored": "merged", "unsettled": None}[named]
        expected = None if outcome is None else {"id": ident, "outcome": outcome, "code": None}
        assert report["auto_merge"] == {"facts": None, "attempt": expected}
        # the answer took a reported outcome; a row without one stays, and the hub awaits it (asked, kept)
        assert await attempts(r, task=True) == [(ident, outcome, None, outcome is not None, task)]
        assert hub.asked == ([[ident]] if outcome is None else [])
        async with r.ok.env.pool.connection() as conn:
            cur = await conn.execute(wipe.HELD, {"profile_kinds": []})
            assert task in {row[0] for row in await cur.fetchall()}

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


def test_a_failure_of_an_unopened_links_auto_merge_reports_nothing_of_it(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device's records fail for a link it cannot open: its report carries neither facts nor an outcome, and the
    failure is logged."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    World().install(monkeypatch)

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("store gone")

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await candidate(r, hub, sid, order(identity_id=None, pending_attempt={"id": str(uuid7())}))
        other = str(uuid7())
        hub.items[0]["session_id"] = other
        lines: list[str] = []
        env = deliverer.env
        original = env.log

        def log(text: str) -> None:
            lines.append(text)
            original(text)

        monkeypatch.setattr(env, "log", log)
        monkeypatch.setattr(automerge, "unopened_item", broken)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["auto_merge"] == {"facts": None, "attempt": None}
        assert [line for line in lines if "auto_merge_failed" in line] == [
            f"runner.github watch auto_merge_failed session_id={other} error=RuntimeError"
        ]

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


def test_a_kept_notice_reaches_the_session_once_the_device_opens_the_link_again(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3843, finding 2: the hub keeps the notice of an outcome it took itself. While this device cannot
    open the link it reports the reason `unopened` and hands no tell (`answered` takes tells of opened links only), so
    the hub keeps the notice (`store.Report.unopened`); once the device opens the link again, the next report's answer
    hands it over and the session is told once, through the round's real delivery path (`run_once`, `answered`,
    `_told`)."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    World().install(monkeypatch)
    handed: list[tuple[str, str, str]] = []

    async def hand(deliverer: Any, session_id: str, prompt_id: str, text: str, actor: Any) -> bool:
        handed.append((session_id, prompt_id, text))
        return True

    monkeypatch.setattr(watch, "_hand", hand)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await candidate(r, hub, sid)
        refused = {"event": "refused", "reason": "refused", "code": "github_refused"}
        hub.untold[tag] = {**refused, "head_key": HEAD_KEY, "head_sha": HEAD}
        hub.items[0]["session_id"] = str(uuid7())  # no record of that session on this device: it cannot open the link
        for _ in range(2):
            assert await watch.run_once(deliverer) == 1
            assert (hub.reports[-1]["state"], hub.reports[-1]["reason"]) == ("checking", "unopened")
            assert handed == []
            assert tag in hub.untold  # kept for a report that can hand it over
        hub.items[0]["session_id"] = sid  # the device opens the link again
        assert await watch.run_once(deliverer) == 1
        [(session, _prompt, text)] = handed
        assert session == sid
        assert f"{REPO}#1" in text
        assert hub.untold == {}
        assert await watch.run_once(deliverer) == 1
        assert len(handed) == 1  # told once

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


def test_the_answers_acknowledge_only_what_was_reported_and_order_only_candidates(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`answered`: an answer item without its names, of a link not reported, or of a link that is no candidate takes
    nothing and orders nothing; a reported outcome is taken by the answer of its item."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    state = World()
    state.install(monkeypatch)
    carried: list[Any] = []
    taken: list[list[str]] = []

    async def unbegun(env: Any, target: Any, attempt_id: str) -> bool:
        carried.append((target.tag, attempt_id))  # recorded `outdated`, never carried out (RG-04)
        return True

    async def acknowledge(env: Any, ids: list[str]) -> None:
        taken.append(ids)

    monkeypatch.setattr(automerge, "unbegun", unbegun)
    monkeypatch.setattr(automerge, "acknowledge", acknowledge)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await candidate(r, hub, sid)
        links = (await watch.assignment(deliverer) or ([], [], []))[0]
        [link] = links
        plain = replace(link, tag="p" * 43, merging=False, auto_merge=None)
        ordered = attempt_of()
        reported = {"id": str(uuid7()), "outcome": "merged", "code": None}
        items = [
            {"wg_id": link.wg_id, "epoch": 1, "tag": tag, "auto_merge": {"attempt": reported}},
            {"wg_id": link.wg_id, "epoch": 1, "tag": plain.tag},
        ]
        names = {"wg_id": link.wg_id, "epoch": 1}
        answers: list[dict[str, Any]] = [
            {"found": True},  # no names
            {**names, "tag": "q" * 43, "found": True, "auto_merge": {"attempt": ordered}},  # not reported
            {**names, "tag": plain.tag, "found": True, "auto_merge": {"attempt": ordered}},  # no candidate
            {**names, "tag": tag, "found": True, "auto_merge": {"attempt": ordered}},
        ]
        await watch.answered(deliverer.env, [link, plain], items, answers)
        assert taken == [[reported["id"]]]
        assert carried == [(tag, ordered["id"])]
        await watch.answered(deliverer.env, [link], items[1:], answers)
        assert taken[-1] == []
        assert len(carried) == 1
        # an answer that names the item but did not take it keeps the outcome: `found` false (the hub did not take the
        # report), `found` missing, or no `auto_merge` (the hub decided nothing of it) - and orders nothing
        for answer in (
            {**names, "tag": tag, "found": False, "auto_merge": {"attempt": ordered}},
            {**names, "tag": tag, "auto_merge": {"attempt": ordered}},
            {**names, "tag": tag, "found": True},
            {**names, "tag": tag, "found": True, "auto_merge": None},
        ):
            await watch.answered(deliverer.env, [link], items, [answer])
            assert taken[-1] == [], answer
        assert len(carried) == 1

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


def test_a_tell_without_a_text_hands_no_notice() -> None:
    """`_tell_notice`: a `tell` whose event or waiting reason has no text (`automerge.tell_text` None) hands nothing;
    one with a text is handed with the head the hub names in the clear (ADR-1316 P5: the device reads no head), and
    the source of a red guard the hub's facts named."""
    link = watch.Link(WG, 1, "t" * 43, TASK, "session", REPO, 1, None, b"", b"")
    head = "h" * 40
    assert watch._tell_notice(link, {"event": "waiting", "head_key": "k", "reason": "no_such_reason"}) is None
    assert watch._tell_notice(link, {"event": "no_such_event", "head_key": "k"}) is None
    found = watch._tell_notice(link, {"event": "merged", "head_key": "k", "head_sha": "a" * 40})
    assert found is not None
    assert "a" * 40 in found[0]
    guard = {"event": "waiting", "head_key": "k", "head_sha": head, "reason": "guard", "guard_source": "approval"}
    told = watch._tell_notice(link, guard)
    assert told is not None
    assert "agent/approval is red" in told[0]
    unread = watch._tell_notice(link, {**guard, "reason": "checks_unread"})
    assert unread is not None
    assert "does not know whether one is red" in unread[0]
    assert unread[2] != told[2]  # a notice of its own: neither replaces the other while both wait
    assert watch._tell_notice(link, {"event": "waiting", "head_key": None, "reason": "not_read_yet"}) is None


def test_the_answer_starts_the_light_checks_and_tells_the_session(  # noqa: PLR0915 - one answer, its orders in turn
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner decision of 2026-12-14: the answer's `dispatch` is carried out with the link's order
    (`automerge.dispatch`), and its `tell` is handed to the link's session as a notice of the platform with the head it
    names in the clear (`_told`, `_hand`); a session that cannot take it gets it again after the next report with the
    same prompt ID, and a link no longer assigned drops it."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    state = World()
    state.install(monkeypatch)
    started: list[tuple[str, Any]] = []
    handed: list[tuple[str, str, str]] = []
    takes = [False]

    async def dispatch(env: Any, target: Any, ordered: Any, wanted: Any, told: Any = None) -> bool:
        started.append((target.tag, wanted))
        if wanted.get("workflow") == "missing.yml":  # GitHub's 404: the repository has no such workflow
            told.append({"event": automerge.NO_WORKFLOW, "reason": None, "code": None, **wanted})
            return False
        return True

    async def hand(deliverer: Any, session_id: str, prompt_id: str, text: str, actor: Any) -> bool:
        handed.append((session_id, prompt_id, text))
        return takes[0]

    monkeypatch.setattr(automerge, "dispatch", dispatch)
    monkeypatch.setattr(watch, "_hand", hand)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await candidate(r, hub, sid)
        assert await watch.run_once(deliverer) == 1
        [link] = (await watch.assignment(deliverer) or ([], [], []))[0]
        items = [{"wg_id": link.wg_id, "epoch": 1, "tag": tag, "auto_merge": {"attempt": None}}]
        names = {"wg_id": link.wg_id, "epoch": 1, "tag": tag, "found": True}
        start: dict[str, Any] = {"head_key": HEAD_KEY, "head_sha": HEAD, "workflow": "ci-after-review-1.yml"}
        tell = {"event": "merged", "reason": None, "code": None, "head_key": HEAD_KEY, "head_sha": HEAD}

        def answer(**orders: Any) -> list[dict[str, Any]]:
            return [{**names, "auto_merge": {"state": "merged", "reason": None, "attempt": None, **orders}}]

        await watch.answered(deliverer.env, [link], items, answer(dispatch=start, tell=tell), deliverer)
        assert started == [(tag, start)]
        [(session, prompt, text)] = handed
        assert session == sid
        assert f"The hub merged pull request {REPO}#1 at head {HEAD}" in text
        # not taken: handed again after the next report with the same prompt ID, and nothing more once taken
        takes[0] = True
        await watch.answered(deliverer.env, [link], items, answer(), deliverer)
        assert [entry[:2] for entry in handed] == [(session, prompt)] * 2
        await watch.answered(deliverer.env, [link], items, answer(), deliverer)
        assert len(handed) == 2
        # a link no longer assigned drops a notice its session did not take
        takes[0] = False
        await watch.answered(deliverer.env, [link], items, answer(tell=tell), deliverer)
        told = len(handed)
        await watch.answered(deliverer.env, [], items, [], deliverer)
        assert watch.memory(deliverer.env.context).tells == {}
        await watch.answered(deliverer.env, [link], items, [], deliverer)
        assert len(handed) == told
        # without the round's deliverer nothing is told (an older caller), the start is still carried out
        await watch.answered(deliverer.env, [link], items, answer(dispatch=start, tell=tell))
        assert (len(started), len(handed)) == (2, told)
        # a link whose order is out of form starts nothing
        broken = replace(link, auto_merge={"identity_id": IDENTITY})
        await watch.answered(deliverer.env, [broken], items, answer(dispatch=start))
        assert len(started) == 2
        # an older hub's `ready` order is left alone (WP-29b of ADR-1932: the hub marks a draft ready itself)
        marked: dict[str, Any] = {"head_key": HEAD_KEY, "head_sha": HEAD}
        await watch.answered(deliverer.env, [link], items, answer(ready=marked, dispatch=start))
        assert started[2:] == [(tag, start)]
        # a repository without the ordered workflow (GitHub's 404 of the start): the task is told, not only a log line
        takes[0] = True
        missing = {**start, "workflow": "missing.yml"}
        await watch.answered(deliverer.env, [link], items, answer(dispatch=missing), deliverer)
        assert started[-1] == (tag, missing)
        assert "has no workflow missing.yml" in handed[-1][2]
        assert handed[-1][0] == sid
        # the hub's `readied` (a hub of WP-29b wrote Ready itself) is handed; with an older hub's `ready` order beside
        # it nobody marked the draft, so it is not handed
        readied = {"event": "readied", "reason": "draft", "code": None, "head_key": HEAD_KEY, "head_sha": HEAD}
        await watch.answered(deliverer.env, [link], items, answer(tell=readied), deliverer)
        assert "had the draft marked ready for review" in handed[-1][2]
        count = len(handed)
        await watch.answered(deliverer.env, [link], items, answer(ready=marked, tell=readied), deliverer)
        # the device writes no notice of its own for an older hub's order (E-88, Review 1 of #1939): the updated hub
        # finds the head without a hub Ready and writes it itself (`readying.failed`, `orphaned`)
        await watch.answered(deliverer.env, [link], items, answer(ready=marked), deliverer)
        assert len(handed) == count

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


def test_the_notices_name_the_head_the_hub_names_and_wait_in_order(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_told`: a notice names the head the hub's tell names in the clear (ADR-1316 P5), an outcome whose tell names
    none is told without it (`automerge.UNKNOWN_HEAD`); the notices a session does not take wait in the order the hub
    told them, the oldest handed first, and a newer one never replaces one that waits."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    World().install(monkeypatch)
    handed: list[tuple[str, str, str]] = []
    takes = [True]

    async def hand(deliverer: Any, session_id: str, prompt_id: str, text: str, actor: Any) -> bool:
        handed.append((session_id, prompt_id, text))
        return takes[0]

    monkeypatch.setattr(watch, "_hand", hand)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await candidate(r, hub, sid)
        assert await watch.run_once(deliverer) == 1
        [link] = (await watch.assignment(deliverer) or ([], [], []))[0]
        items = [{"wg_id": link.wg_id, "epoch": 1, "tag": tag, "auto_merge": {"attempt": None}}]
        names = {"wg_id": link.wg_id, "epoch": 1, "tag": tag, "found": True}

        async def told(tell: Any = None) -> None:
            orders = {} if tell is None else {"tell": tell}
            decided = {"state": "waiting", "reason": None, "attempt": None, **orders}
            await watch.answered(deliverer.env, [link], items, [{**names, "auto_merge": decided}], deliverer)

        other = "Q" * 43
        await told({"event": "merged", "reason": None, "code": None, "head_key": other, "head_sha": None})
        assert automerge.UNKNOWN_HEAD in handed[-1][2]
        await told({"event": "waiting", "reason": "checks", "code": None, "head_key": other, "head_sha": OTHER})
        assert f"at head {OTHER}" in handed[-1][2]
        refused = {
            "event": "refused",
            "reason": "refused",
            "code": "merge_outdated",
            "head_key": HEAD_KEY,
            "head_sha": HEAD,
        }
        await told(refused)
        assert f"merge of pull request {REPO}#1 at head {HEAD}" in handed[-1][2]
        takes[0] = False
        stopped = {**refused, "event": "stopped", "reason": "stopped"}
        await told({**refused, "code": "rights_denied"})
        await told(stopped)
        await told(stopped)  # the same notice waits already
        assert [entry[1] for entry in handed[-3:]] == [handed[-1][1]] * 3  # only the oldest is handed, again
        assert "(rights_denied)" in handed[-1][2]
        takes[0] = True
        before = len(handed)
        await told()
        texts = [text for _session, _prompt, text in handed[before:]]
        assert len(texts) == 2
        assert "(rights_denied)" in texts[0]
        assert "three refused merges" in texts[1]
        assert watch.memory(deliverer.env.context).tells == {}

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)
