"""ADR-695 section 10: the central watch (`agent_runner.github.watch`, step 7) reports the auto-merge facts of a link
the hub made a candidate and carries out the merge the hub orders - in the assignment or in the answer of a report -
at most once per attempt, also across a restart; the outcome is reported until the hub's answer took it. An item
without `auto_merge` is read and reported as before. Against the RUN-10 kit (real store, the GitHub double for the
watch's own reads) and a hub that records what it is told; the facts' reader and the merge account's client are
replaced (`automerge` proves them on their own, `test_automerge.py`).

Red on the old state: the watch ignored `auto_merge` of the assignment and never merged."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from agent_runner.crypto import prnotice
from agent_runner.crypto.ids import uuid7
from agent_runner.github import automerge, merge, watch
from agent_runner.github.ops import READ_CONTENTS
from agent_runner.operations.settings import WorkgroupSettings
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.taskwipe import wipe

from ..operations.kit import TASK, WG
from . import light_answers
from .conftest import REPO
from .run10_kit import R10, run10
from .test_keeper import SIGNED, guest
from .test_merge_base import world
from .test_watch import Hub, assign, checked_out, with_hub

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
    answer never arrives, and it cannot be asked about attempts."""

    orders: dict[str, Any] = field(default_factory=dict)
    awaited: set[str] = field(default_factory=set)
    asked: list[list[str]] = field(default_factory=list)
    lost: bool = False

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


@dataclass
class World:
    """The facts' reader and the merge account's client, replaced and recorded."""

    head: str = HEAD
    facts: dict[str, Any] = field(default_factory=lambda: dict(FACTS))
    unread: bool = False
    reads: list[tuple[str, int, str | None]] = field(default_factory=list)
    merges: list[tuple[str, str, Any]] = field(default_factory=list)
    opened: list[tuple[str, str | None]] = field(default_factory=list)

    def read(self, target: automerge.Target) -> automerge.Read:
        keys = {
            "head_key": prnotice.head_key(target.keys.head, head_sha=self.head, tag=target.tag),
            "facts_key": prnotice.facts_key(target.keys.facts, facts=self.facts, head_sha=self.head, tag=target.tag),
        }
        return automerge.Read({**keys, **self.facts}, self.head, "develop")

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def facts_of(env: Any, target: automerge.Target, ordered: automerge.Order) -> automerge.Read | None:
            self.reads.append((target.repo, target.number, ordered.identity_id))
            return None if self.unread else self.read(target)

        world = self

        class Client:
            """The merge account's client: the pull request as `github.merge`'s checks read it, the green light check
            of the head (`light_answers`), and the merge."""

            async def request(self, method: str, path: str, *, body: Any = None, **_: Any) -> Any:
                if method == "GET":
                    light = light_answers.answer(path)
                    base = light_answers.base("develop", "develop", REPO)
                    head = {"sha": world.head, "ref": "feature"}
                    pull = {"state": "open", "head": head, "base": base}
                    return type("Answer", (), {"data": pull if light is None else light, "status": 200})()
                world.merges.append((method, path, body))
                return type("Answer", (), {"data": {"merged": True}, "status": 200})()

            async def items(self, path: str, *, key: str, **_: Any) -> list[Any]:
                return list(light_answers.answer(path)[key])

        async def migration_refusal(*_args: Any, **_kwargs: Any) -> None:
            return None  # `github.merge`'s migration check passes (proved in `merge`'s own tests)

        @asynccontextmanager
        async def merger_client(
            env: Any, target: automerge.Target, ordered: automerge.Order, op_type: str, reads: tuple[str, ...] = ()
        ) -> AsyncIterator[tuple[Any, WorkgroupSettings]]:
            self.opened.append((op_type, ordered.identity_id))
            yield Client(), SETTINGS

        monkeypatch.setattr(automerge, "facts_of", facts_of)
        monkeypatch.setattr(automerge, "merger_client", merger_client)
        monkeypatch.setattr(merge, "migration_refusal", migration_refusal)


def attempt_of(found: automerge.Read, **changes: Any) -> dict[str, Any]:
    return {
        "id": str(uuid7()),
        "head_key": found.facts["head_key"],
        "facts_key": found.facts["facts_key"],
        "merge_method": "merge",
        **changes,
    }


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


def test_a_candidate_reports_its_facts_and_the_merge_the_hub_orders_is_carried_out_once(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order of the answer is carried out right after the report with the merge account at exactly the head; its
    outcome goes with the next report until the hub's answer took it; the same attempt in the assignment (the hub has
    not seen the outcome yet) and after a restart is never carried out again."""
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
        assert report["auto_merge"]["attempt"] is None
        facts = report["auto_merge"]["facts"]
        assert {key: facts[key] for key in FACTS} == FACTS
        assert automerge.KEY_RE.fullmatch(facts["head_key"])
        assert automerge.KEY_RE.fullmatch(facts["facts_key"])
        assert state.reads == [(REPO, 1, IDENTITY)]
        ordered = {
            "id": str(uuid7()),
            "head_key": facts["head_key"],
            "facts_key": facts["facts_key"],
            "merge_method": "merge",
        }
        hub.orders[tag] = ordered
        await watch.run_once(deliverer)  # the answer orders the merge: carried out after the report
        assert state.merges == [("PUT", f"/repos/{REPO}/pulls/1/merge", {"sha": HEAD, "merge_method": "merge"})]
        # the base and `github.merge`'s checks read with the merge account, then the merge with it
        assert state.opened == [(READ_CONTENTS, IDENTITY), (automerge.MERGE_TYPE, IDENTITY)]
        assert merged_part(hub)["attempt"] is None  # reported with the next report
        hub.items[0]["auto_merge"] = order(attempt=ordered)  # the hub has not seen the outcome yet
        await watch.run_once(deliverer)
        assert merged_part(hub)["attempt"] == {"id": ordered["id"], "outcome": "merged", "code": None}
        assert len(state.merges) == 1  # carried out at most once
        await watch.run_once(deliverer)  # the hub took the outcome with the last answer
        assert merged_part(hub)["attempt"] is None
        assert await attempts(r) == [(ordered["id"], "merged", None, True)]
        # a restart: the daemon's memory is gone, the store is not
        setattr(r.ok.kit.session_env.context, watch.ATTRIBUTE, None)
        await watch.run_once(deliverer)
        assert len(state.merges) == 1

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


@pytest.mark.parametrize("change", ["head", "facts", "unread"])
def test_an_order_on_a_stale_head_or_changed_facts_is_outdated_without_a_merge(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The assignment's order is carried out before the facts of the report are read; the facts read right before the
    merge call are not the ones the hub decided on, so nothing merges and the attempt is `outdated`."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    state = World()
    state.install(monkeypatch)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await candidate(r, hub, sid)
        await watch.run_once(deliverer)
        facts = merged_part(hub)["facts"]
        ordered = {
            "id": str(uuid7()),
            "head_key": facts["head_key"],
            "facts_key": facts["facts_key"],
            "merge_method": "merge",
        }
        if change == "head":
            state.head = OTHER  # a push after the hub decided
        elif change == "facts":
            state.facts = {**FACTS, "approvals": 1}  # the facts changed since
        else:
            state.unread = True
        hub.items[0]["auto_merge"] = order(attempt=ordered)
        await watch.run_once(deliverer)
        assert state.merges == []
        assert state.opened == [(READ_CONTENTS, IDENTITY)]  # only the base was read
        report = merged_part(hub)
        assert report["attempt"] == {"id": ordered["id"], "outcome": "outdated", "code": None}
        assert (report["facts"] is None) == (change == "unread")
        assert tag == hub.reports[-1]["tag"]

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


def test_an_order_that_misses_a_field_reports_no_facts_and_merges_nothing(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-820 section 4: an `auto_merge` without `checks` (or any other required field) is reported with facts null -
    no default of the device's own - and neither its attempt nor one of the answer is carried out."""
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
        key = "A" * 43
        hub.orders[tag] = {"id": str(uuid7()), "head_key": key, "facts_key": key, "merge_method": "merge"}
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
    never began the hub's attempt (the answer that ordered it was lost) never merges it, also when an answer names an
    attempt; one that carried the attempt out reports its outcome, also when the facts cannot be read."""
    github = start_github(world=world())
    hub = MergeHub()
    with_hub(monkeypatch, hub)
    state = World()
    state.install(monkeypatch)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await candidate(r, hub, sid, order(identity_id=identity))
        await watch.run_once(deliverer)
        assert merged_part(hub)["attempt"] is None
        assert (merged_part(hub)["facts"] is None) == (identity is None)
        assert len(state.reads) == (1 if identity else 0)
        if identity is None:  # no merge account: an attempt of an answer is not carried out either
            key = "A" * 43
            hub.orders[tag] = {"id": str(uuid7()), "head_key": key, "facts_key": key, "merge_method": "merge"}
            await watch.run_once(deliverer)
        assert (state.merges, state.opened, await attempts(r)) == ([], [], [])
        # a device that carried out the attempt the hub ordered while the link was a candidate
        hub.items[0]["auto_merge"] = order()
        await watch.run_once(deliverer)
        facts = merged_part(hub)["facts"]
        ordered = {
            "id": str(uuid7()),
            "head_key": facts["head_key"],
            "facts_key": facts["facts_key"],
            "merge_method": "merge",
        }
        hub.orders[tag] = ordered
        await watch.run_once(deliverer)
        assert len(state.merges) == 1
        # then the link is no candidate any more: only the stored outcome goes with the report
        hub.items[0]["auto_merge"] = order(identity_id=identity)
        state.unread = True
        await watch.run_once(deliverer)
        assert merged_part(hub) == {"facts": None, "attempt": {"id": ordered["id"], "outcome": "merged", "code": None}}
        await watch.run_once(deliverer)  # the hub took it with the last answer
        assert merged_part(hub) == {"facts": None, "attempt": None}
        assert len(state.merges) == 1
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
        key = "A" * 43
        full = {"id": ident, "head_key": key, "facts_key": key, "merge_method": "merge"}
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
        monkeypatch.setattr(automerge, "carry_out", broken)
        key = "A" * 43
        hub.orders[tag] = {"id": str(uuid7()), "head_key": key, "facts_key": key, "merge_method": "merge"}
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
    """Defect 1 of Review 2 on 5c16404: the hub took the reported `merged`, but the answer of that report was lost (and
    the hub could not be asked); then the hub assigns the link without `auto_merge` or not at all, so no report carries
    the outcome again. After the round the device names its unreported rows to the hub, which no longer awaits this one:
    the row is marked reported and the wipe's gate holds nothing. An attempt the hub still awaits is never marked."""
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
        facts = merged_part(hub)["facts"]
        ordered = {
            "id": str(uuid7()),
            "head_key": facts["head_key"],
            "facts_key": facts["facts_key"],
            "merge_method": "merge",
        }
        hub.orders[tag] = ordered
        await watch.run_once(deliverer)  # carried out after the report; still awaited: kept
        assert len(state.merges) == 1
        assert hub.asked == [[ordered["id"]]]
        assert await attempts(r) == [(ordered["id"], "merged", None, False)]
        hub.lost = True
        await watch.run_once(deliverer)
        assert merged_part(hub)["attempt"] == {"id": ordered["id"], "outcome": "merged", "code": None}
        assert ordered["id"] not in hub.awaited  # the hub took it
        assert await attempts(r) == [(ordered["id"], "merged", None, False)]
        assert await gated(r) != []
        hub.lost = False
        if how == "no_auto_merge":
            del hub.items[0]["auto_merge"]
        else:
            hub.items = []
        await watch.run_once(deliverer)
        assert hub.asked[-1] == [ordered["id"]]
        assert await attempts(r) == [(ordered["id"], "merged", None, True)]
        assert await gated(r) == []
        asked = len(hub.asked)
        await watch.run_once(deliverer)  # nothing unreported: no question
        assert len(hub.asked) == asked
        assert len(state.merges) == 1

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
        ident, key = str(uuid7()), "A" * 43
        if named == "stored":
            await stored(r, ident, tag, "merged", task)
        elif named == "unsettled":
            await stored(r, ident, tag, None, task)
        raw: Any = order(identity_id=None, pending_attempt={"id": ident})
        if named == "ordered":
            raw = order(attempt={"id": ident, "head_key": key, "facts_key": key, "merge_method": "merge"})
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

    async def carry_out(env: Any, target: Any, ordered: Any, attempt: Any, **_: Any) -> None:
        carried.append((target.tag, attempt.id))

    async def acknowledge(env: Any, ids: list[str]) -> None:
        taken.append(ids)

    monkeypatch.setattr(automerge, "carry_out", carry_out)
    monkeypatch.setattr(automerge, "acknowledge", acknowledge)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        tag = await candidate(r, hub, sid)
        links = (await watch.assignment(deliverer) or ([], [], []))[0]
        [link] = links
        plain = replace(link, tag="p" * 43, merging=False, auto_merge=None)
        key = "A" * 43
        ordered = {"id": str(uuid7()), "head_key": key, "facts_key": key, "merge_method": "merge"}
        reported = {"id": str(uuid7()), "outcome": "merged", "code": None}
        items = [
            {"wg_id": link.wg_id, "epoch": 1, "tag": tag, "auto_merge": {"facts": None, "attempt": reported}},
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


def test_the_watch_remembers_the_newest_heads_of_an_assigned_link_only() -> None:
    """`_remember`: a head read again becomes the newest, at most `SEEN_HEADS` heads of a link are kept, and a link
    that is assigned no more is forgotten."""
    kept = watch.Memory()
    key, gone = ("wg", 1, "t" * 43), ("wg", 1, "g" * 43)
    kept.seen[gone] = {"k": ("h", None)}
    for index in range(watch.SEEN_HEADS + 1):
        kept.heads = {key: (f"k{index}", f"h{index}", "status")}
        watch._remember(kept, {key})
    kept.heads = {key: ("k1", "h1", "approval")}
    watch._remember(kept, {key})
    assert list(kept.seen[key]) == [f"k{index}" for index in range(2, watch.SEEN_HEADS + 1)] + ["k1"]
    assert kept.seen[key]["k1"] == ("h1", "approval")
    assert gone not in kept.seen


def test_a_tell_without_a_text_hands_no_notice() -> None:
    """`_tell_notice`: a `tell` of the head a round read whose event or waiting reason has no text
    (`automerge.tell_text` None) hands nothing; one with a text is handed."""
    link = watch.Link(WG, 1, "t" * 43, TASK, "session", REPO, 1, None, b"", b"")
    kept = watch.Memory()
    kept.seen[link.report_key] = {"k": ("h" * 40, None)}
    assert watch._tell_notice(kept, link, {"event": "waiting", "head_key": "k", "reason": "no_such_reason"}) is None
    assert watch._tell_notice(kept, link, {"event": "no_such_event", "head_key": "k"}) is None
    found = watch._tell_notice(kept, link, {"event": "merged", "head_key": "k"})
    assert found is not None
    assert "h" * 40 in found[0]
    # a waiting reason of a head this device did not read is handed only when it says why the hub has no facts
    # (ADR-1316 P5): it names no head of the device's read
    assert watch._tell_notice(kept, link, {"event": "waiting", "head_key": "other", "reason": "guard"}) is None
    told = watch._tell_notice(
        kept, link, {"event": "waiting", "head_key": None, "reason": "not_read_yet", "detail": {}}
    )
    assert told is not None
    assert told[0].startswith("The hub cannot decide the auto-merge of pull request")
    assert told[2].endswith(":None:waiting:not_read_yet")


def test_the_answer_starts_the_light_checks_and_tells_the_session(  # noqa: PLR0915 - one answer, its orders in turn
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner decision of 2026-12-14: the answer's `dispatch` is carried out with the link's order
    (`automerge.dispatch`), and its `tell` is handed to the link's session as a notice of the platform when it names the
    head a round read (`_told`, `_hand`); a session that cannot take it gets it again after the next report with the
    same prompt ID, and a link no longer assigned drops it with the heads read of it."""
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

    async def ready(env: Any, target: Any, ordered: Any, wanted: Any, told: Any = None) -> bool:
        started.append((target.tag, {"ready": wanted}))
        if wanted.get("fail"):  # the mutation failed, e.g. GitHub's 403 for a merge account without the right
            key = wanted["head_key"]
            told.append({"event": automerge.NOT_READY, "reason": None, "code": "GitHub 403", "head_key": key})
            return False
        return True

    monkeypatch.setattr(automerge, "ready", ready)

    async def hand(deliverer: Any, session_id: str, prompt_id: str, text: str, actor: Any) -> bool:
        handed.append((session_id, prompt_id, text))
        return takes[0]

    monkeypatch.setattr(automerge, "dispatch", dispatch)
    monkeypatch.setattr(watch, "_hand", hand)

    async def body(r: R10) -> None:  # noqa: PLR0915 - one answer, its orders in turn
        sid, deliverer = await checked_out(r)
        tag = await candidate(r, hub, sid)
        assert await watch.run_once(deliverer) == 1  # the facts of the head: the round knows its head
        facts = merged_part(hub)["facts"]
        [link] = (await watch.assignment(deliverer) or ([], [], []))[0]
        items = [{"wg_id": link.wg_id, "epoch": 1, "tag": tag, "auto_merge": {"facts": facts, "attempt": None}}]
        names = {"wg_id": link.wg_id, "epoch": 1, "tag": tag, "found": True}
        start = {"head_key": facts["head_key"], "workflow": "ci-after-review-1.yml"}
        tell = {"event": "merged", "reason": None, "code": None, "head_key": facts["head_key"]}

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
        # a link no longer assigned drops a notice its session did not take, and the heads read of it
        takes[0] = False
        await watch.answered(deliverer.env, [link], items, answer(tell=tell), deliverer)
        told = len(handed)
        await watch.answered(deliverer.env, [], items, [], deliverer)
        assert watch.memory(deliverer.env.context).seen == {}
        await watch.answered(deliverer.env, [link], items, [], deliverer)
        assert len(handed) == told
        # without the round's deliverer nothing is told (an older caller), the start is still carried out
        await watch.answered(deliverer.env, [link], items, answer(dispatch=start, tell=tell))
        assert (len(started), len(handed)) == (2, told)
        # a link whose order is out of form starts nothing
        broken = replace(link, auto_merge={"identity_id": IDENTITY})
        await watch.answered(deliverer.env, [broken], items, answer(dispatch=start))
        assert len(started) == 2
        # the Ready step: a finished draft is marked ready first, then the start of its checks (owner decision of
        # 2026-12-14, "Ready"); a link whose order is out of form marks nothing
        marked = {"head_key": facts["head_key"]}
        await watch.answered(deliverer.env, [link], items, answer(ready=marked, dispatch=start))
        assert started[2:] == [(tag, {"ready": marked}), (tag, start)]
        await watch.answered(deliverer.env, [broken], items, answer(ready=marked))
        assert len(started) == 4
        # a repository without the ordered workflow (GitHub's 404 of the start): the task is told, not only a log line
        takes[0] = True
        missing = {**start, "workflow": "missing.yml"}
        await watch.answered(deliverer.env, [link], items, answer(dispatch=missing), deliverer)
        assert started[-1] == (tag, missing)
        assert "has no workflow missing.yml" in handed[-1][2]
        assert handed[-1][0] == sid
        # Review 2 at 7d03ccb: the hub's `readied` is handed only when the draft was marked ready in this round; a
        # failed mutation drops it and hands the device's own notice that the pull request is still a draft
        readied = {"event": "readied", "reason": "draft", "code": None, "head_key": facts["head_key"]}
        await watch.answered(deliverer.env, [link], items, answer(ready=marked, tell=readied), deliverer)
        assert "had the draft marked ready for review" in handed[-1][2]
        count = len(handed)
        failing = {**marked, "fail": True}
        await watch.answered(deliverer.env, [link], items, answer(ready=failing, tell=readied), deliverer)
        assert started[-1] == (tag, {"ready": failing})
        assert len(handed) == count + 1
        assert "so it is still a draft" in handed[-1][2]
        assert "(GitHub 403)" in handed[-1][2]
        assert all("had the draft marked ready" not in entry[2] for entry in handed[count:])

    run10(store_dsn, github, tmp_path, body, guest=guest(tmp_path), extra=SIGNED)


def test_the_notices_name_the_head_a_round_read_and_wait_in_order(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_told`: a waiting reason of a head no round read is no notice, an outcome of such a head is told without it
    (`automerge.UNKNOWN_HEAD`); a round whose facts did not read still names the head an earlier round read under the
    tell's head key (`Memory.seen`); the notices a session does not take wait in the order the hub told them, the
    oldest handed first, and a newer one never replaces one that waits."""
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
        assert await watch.run_once(deliverer) == 1  # the facts of the head: the round knows its head
        facts = merged_part(hub)["facts"]
        [link] = (await watch.assignment(deliverer) or ([], [], []))[0]
        items = [{"wg_id": link.wg_id, "epoch": 1, "tag": tag, "auto_merge": {"facts": facts, "attempt": None}}]
        names = {"wg_id": link.wg_id, "epoch": 1, "tag": tag, "found": True}

        async def told(tell: Any = None) -> None:
            orders = {} if tell is None else {"tell": tell}
            decided = {"state": "waiting", "reason": None, "attempt": None, **orders}
            await watch.answered(deliverer.env, [link], items, [{**names, "auto_merge": decided}], deliverer)

        other = "A" * 43
        await told({"event": "waiting", "reason": "checks", "code": None, "head_key": other})
        assert handed == []
        await told({"event": "merged", "reason": None, "code": None, "head_key": other})
        assert automerge.UNKNOWN_HEAD in handed[-1][2]
        watch.memory(deliverer.env.context).heads.clear()  # a round whose facts did not read
        refused = {"event": "refused", "reason": "refused", "code": "merge_outdated", "head_key": facts["head_key"]}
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
