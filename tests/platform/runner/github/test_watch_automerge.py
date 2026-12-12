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
    next answer only) and says nothing of auto-merge for an item without it."""

    orders: dict[str, Any] = field(default_factory=dict)

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        answer = await super().request(method, path, body)
        if method == "POST":
            reported = {item["tag"] for item in body["items"] if "auto_merge" in item}
            for item in answer["items"]:
                attempt = self.orders.pop(item["tag"], None)
                if item["tag"] in reported:  # the hub answers `auto_merge` for every item it decided on
                    item["auto_merge"] = {"state": "waiting", "reason": None, "attempt": None}
                if attempt is not None:
                    item["auto_merge"] = {"state": "merging", "reason": None, "attempt": attempt}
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
            """The merge account's client: the pull request as `github.merge`'s checks read it, and the merge."""

            async def request(self, method: str, path: str, *, body: Any = None, **_: Any) -> Any:
                if method == "GET":
                    pull = {"state": "open", "head": {"sha": world.head}, "base": {"ref": "develop"}}
                    return type("Answer", (), {"data": pull, "status": 200})()
                world.merges.append((method, path, body))
                return type("Answer", (), {"data": {"merged": True}, "status": 200})()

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
    return {"id": str(uuid7()), "head_key": found.facts["head_key"], "facts_key": found.facts["facts_key"], **changes}


async def candidate(r: R10, hub: Hub, sid: str, raw: Any = None) -> str:
    """The hub assigns pull request #1 to the session as an auto-merge candidate; its tag."""
    tag = await assign(r, hub, sid)
    hub.items[0]["auto_merge"] = order() if raw is None else raw
    return tag


def merged_part(hub: Hub) -> Any:
    """The `auto_merge` of the newest report item."""
    return hub.reports[-1]["auto_merge"]


async def attempts(r: R10) -> list[tuple[Any, ...]]:
    async with r.ok.env.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT id::text, outcome, code, reported_at IS NOT NULL FROM runner.auto_merge_attempt ORDER BY created_at"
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
        ordered = {"id": str(uuid7()), "head_key": facts["head_key"], "facts_key": facts["facts_key"]}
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
        ordered = {"id": str(uuid7()), "head_key": facts["head_key"], "facts_key": facts["facts_key"]}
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
        hub.orders[tag] = {"id": str(uuid7()), "head_key": key, "facts_key": key}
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
            hub.orders[tag] = {"id": str(uuid7()), "head_key": key, "facts_key": key}
            await watch.run_once(deliverer)
        assert (state.merges, state.opened, await attempts(r)) == ([], [], [])
        # a device that carried out the attempt the hub ordered while the link was a candidate
        hub.items[0]["auto_merge"] = order()
        await watch.run_once(deliverer)
        facts = merged_part(hub)["facts"]
        ordered = {"id": str(uuid7()), "head_key": facts["head_key"], "facts_key": facts["facts_key"]}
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
        full = {"id": ident, "head_key": key, "facts_key": key}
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
        hub.orders[tag] = {"id": str(uuid7()), "head_key": key, "facts_key": key}
        assert await watch.run_once(deliverer) == 1
        assert merged_part(hub) == {"facts": None, "attempt": None}
        assert hub.reports[-1]["state"] == "clean"
        assert [line for line in lines if "auto_merge_failed" in line] == [
            f"runner.github watch auto_merge_failed session_id={sid} error=RuntimeError"
        ] * 2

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
        ordered = {"id": str(uuid7()), "head_key": key, "facts_key": key}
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
