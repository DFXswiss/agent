"""U-RUN-inbox: pull loop, cursors, gaps and paging, inbound verification before acting, consumers, L10 refresh."""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import psycopg
import pytest

from agent_runner.crypto.log import vectors as v
from agent_runner.inbox import connect, hints, pull, tasks
from agent_runner.inbox.dispatch import Consumer, VerifiedEvent
from agent_runner.inbox.pull import PERIOD_S, Inbox, inbox_for, parse_page
from agent_runner.orgs.book import book_for
from agent_runner.reconcile import connect as reconcile_connect
from agent_runner.reconcile import hints as reconcile_hints
from agent_runner.reconcile import wire
from agent_runner.reconcile import wraps as reconcile_wraps
from agent_runner.reconcile.engine import Engine
from agent_runner.reconcile.reconcile import STEPS
from agent_runner.sync.http import HubRefusal

from ..reconcile.rig import DEVICE, Env, OrgSpec, Rig, World, pid, prompt, seal, standard_world, wrap_for


class Recorder:
    def __init__(self, kinds: frozenset[str] = frozenset({"prompt"}), fail: int = 0) -> None:
        self.seen: list[VerifiedEvent] = []
        self.fail = fail
        self.consumer = Consumer("test.recorder", kinds, self.handle)

    async def handle(self, _context: Any, conn: Any, event: VerifiedEvent) -> None:
        if self.fail and event.kind == "prompt":
            self.fail -= 1
            raise RuntimeError("consumer down")
        await conn.execute("SELECT 1")
        self.seen.append(event)


async def ready(env: Env, recorder: Recorder) -> Inbox:
    """Reconcile once (verified logs and keys), then an inbox with the recorder as the only consumer."""
    engine = Engine(env.context, STEPS)
    env.context.reconcile_engine = engine
    run = await engine.run_once()
    assert run is not None
    assert run.halted is None
    inbox = Inbox(env.context, [recorder.consumer])
    env.context.inbox = inbox
    return inbox


async def cursors(env: Env) -> dict[str, int]:
    return {str(s): int(q) for s, q in await env.rows("SELECT scope_id::text, scope_seq FROM runner.inbox_cursor")}


async def rejections(env: Env) -> list[tuple[str, str]]:
    return [
        (a["target_id"], a["detail"]["code"]) for a in await env.audits() if a["action"] == "runner.inbound_rejected"
    ]


def one_org() -> tuple[World, OrgSpec]:
    world = standard_world("a")
    return world, next(iter(world.orgs.values()))


def test_verified_events_reach_the_consumer_with_their_body(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        wg = spec.default_wg
        world.add_event(wg, 1, prompt(spec, label="p1"))
        world.add_event(wg, 4, prompt(spec, "bob", label="p2"))  # gap: 2 and 3 never reach devices
        world.add_event(wg, 5, seal(spec, "alice", "settings.workgroup", label="s1", body={"repositories": []}))
        world.add_event(spec.org, 2, seal(spec, "alice", "org.profile", scope="org", label="o1", body={"name": "Ä"}))
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            assert await inbox.pull_all() == 2
            assert [(e.scope_seq, e.author, e.body["text"]) for e in recorder.seen] == [
                (1, pid("alice"), "Grüße p1"),
                (4, pid("bob"), "Grüße p2"),
            ]
            first = recorder.seen[0]
            assert (first.kind, first.org_id, first.scope, first.scope_id) == ("prompt", spec.org, "wg", wg)
            assert first.event_id == pid("event/a/p1")
            assert first.sealed["header"] == dict(first.header)
            assert first.received_at == "2026-11-21T12:31:00.000Z"
            world.heads = True  # the setting and the profile have no consumer here: the cursor passes them
            assert await inbox.pull_all() == 0
            assert await cursors(env) == {wg: 5, spec.org: 2}
            assert set(inbox.drained) == {wg, spec.org}  # pulled to the end (ADR-433: a start reads settings only then)
            assert await rejections(env) == []
            assert await inbox.pull_all() == 0
            assert len(recorder.seen) == 2
            assert inbox.pulls == 3
            query = env.hub.targets("/v1/device/pull")[-1]
            assert (
                query
                == "/v1/device/pull?"
                + "&".join(sorted([f"cursor={spec.org}:2", f"cursor={wg}:5"]))
                + "&kinds=prompt&heads=true&limit=200"
            )

    asyncio.run(body())


def test_pending_probes_one_event_of_the_kinds_after_the_cursor(rig: Rig) -> None:
    """ADR-433 section 1: a start asks whether a `settings.skills` is left after the device's cursor; events of other
    kinds of the scope, handled or held, do not count."""

    async def body() -> None:
        world, spec = one_org()
        world.add_event(spec.org, 1, seal(spec, "alice", "org.profile", scope="org", label="o1", body={"name": "n"}))
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder())
            assert not await inbox.pending(spec.org, ["settings.skills"])
            query = env.hub.targets("/v1/device/pull")[-1]
            assert query == f"/v1/device/pull?cursor={spec.org}:0&kinds=settings.skills&limit=1"
            source = {"source": {"repo": "example-org/team-skills", "ref": "main", "manifest": "skills.json"}}
            world.add_event(
                spec.org, 2, seal(spec, "alice", "settings.skills", scope="org", label="s", body=source, ref=spec.org)
            )
            assert await inbox.pending(spec.org, ["settings.skills"])
            async with env.pool.connection() as conn:
                await conn.execute("INSERT INTO runner.inbox_cursor (scope_id, scope_seq) VALUES (%s, 2)", (spec.org,))
            assert not await inbox.pending(spec.org, ["settings.skills"])

    asyncio.run(body())


def test_pull_follows_more_pages_and_skips_repeats(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        for seq in range(1, 6):
            world.add_event(spec.default_wg, seq, prompt(spec, label=f"p{seq}"))
        world.pull_page = 2
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            assert await inbox.pull_all() == 5
            assert [e.scope_seq for e in recorder.seen] == [1, 2, 3, 4, 5]
            # the begin, at the position 0 the hub names (ADR-538 section 6a), then three pages
            assert len(env.hub.targets("/v1/device/pull")) == 4
            # a hub repeating old events changes nothing
            env.hub.scripted = []
            async with env.pool.connection() as conn:
                await conn.execute("UPDATE runner.inbox_cursor SET scope_seq = 3")
            world.events[spec.default_wg] = world.events[spec.default_wg][:2] + world.events[spec.default_wg]
            items, more = parse_page({"events": [], "more": False})
            assert (items, more) == ([], False)
            assert await inbox.pull_all() == 2
            assert [e.scope_seq for e in recorder.seen][-2:] == [4, 5]

    asyncio.run(body())


def test_events_failing_verification_are_audited_and_skipped(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        wg, one = spec.default_wg, pid("a/wg/one")
        forged = prompt(spec, label="forged")
        forged["sig"] = prompt(spec, label="other")["sig"]
        not_writer = prompt(spec, "bob", label="early", lh=2)  # bob was no member at lh 2
        device_kind = seal(spec, "alice", "session.hook", label="o", session=pid("s"), task=pid("t"))
        wrong_scope = prompt(spec, label="w", scope_id=one, key=b"\x01" * 32)
        world.add_event(wg, 1, forged)
        world.add_event(wg, 2, not_writer)
        world.add_event(wg, 3, device_kind)
        world.add_event(wg, 4, wrong_scope)
        world.add_event(wg, 5, {"header": {"kind": "prompt"}})
        world.add_event(wg, 6, prompt(spec, label="ok"))
        async with rig.env(world) as env:
            env.hub.check = lambda *_args: None  # type: ignore[method-assign]
            recorder = Recorder(frozenset({"prompt", "session.hook"}))
            inbox = await ready(env, recorder)
            assert await inbox.pull_all() == 6
            assert [e.event_id for e in recorder.seen] == [pid("event/a/ok")]
            assert await rejections(env) == [
                (f"{wg}:1", "signature_invalid"),
                (f"{wg}:2", "author_not_writer"),
                (f"{wg}:3", "kind_not_allowed"),
                (f"{wg}:4", "header_invalid"),
                (f"{wg}:5", "header_invalid"),
            ]
            assert await cursors(env) == {wg: 6}
            assert "runner.inbound rejected source=event code=signature_invalid" in env.log()

    asyncio.run(body())


def test_bodies_that_do_not_open_are_refused(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        world.add_event(spec.default_wg, 1, prompt(spec, label="k", key=b"\x02" * 32))
        world.add_event(spec.default_wg, 2, prompt(spec, label="list", body=["not", "an", "object"]))
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            assert await inbox.pull_all() == 2
            assert recorder.seen == []
            assert await rejections(env) == [
                (f"{spec.default_wg}:1", "decrypt_failed"),
                (f"{spec.default_wg}:2", "header_invalid"),
            ]

    asyncio.run(body())


def test_events_without_a_consumer_only_move_the_cursor(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        world.add_event(spec.default_wg, 1, prompt(spec, label="p", epoch=7))  # no key for epoch 7 is needed
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder(frozenset({"settings.workgroup"})))
            assert await inbox.pull_all() == 0  # begun at position 0 (`World.heads`), the prompt is not sent
            world.heads = True
            assert await inbox.pull_all() == 0
            assert await cursors(env) == {spec.default_wg: 1}
            assert env.hub.targets("/v1/device/wraps") == ["/v1/device/wraps"]

    asyncio.run(body())


def test_a_missing_key_refreshes_the_wraps_once_then_skips(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        spec.log.add("rotate", "alice", scope="wg", scope_id=spec.default_wg, epoch=2)
        world.add_event(spec.default_wg, 1, prompt(spec, label="new", epoch=2))
        world.add_event(spec.default_wg, 2, prompt(spec, label="newer", epoch=3))
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            world.wraps.append(wrap_for("alice", "wg", spec.default_wg, 2))  # arrives after the reconcile
            assert await inbox.pull_all() == 2
            assert [e.event_id for e in recorder.seen] == [pid("event/a/new")]
            assert len(env.hub.targets("/v1/device/wraps")) == 2
            assert f"runner.inbox key_missing scope={spec.default_wg} seq=2 epoch=3" in env.log()

    asyncio.run(body())


def test_a_consumer_that_names_unopened_gets_the_events_this_device_cannot_open(rig: Rig) -> None:
    """ADR-433 section 1: an event of an epoch this device holds no key of, or whose body is no object, reaches a
    consumer that names `unopened`, with its verified header and sealed form and no body; a consumer of the same kind
    without it never sees it."""

    async def body() -> None:
        world, spec = one_org()
        wg = spec.default_wg
        old = prompt(spec, label="old", epoch=3)  # an epoch this device never held
        world.add_event(wg, 1, old)
        world.add_event(wg, 2, prompt(spec, label="held"))
        world.add_event(wg, 3, prompt(spec, label="list", body=["not", "an", "object"]))  # opens, but no object
        async with rig.env(world) as env:
            recorder, other = Recorder(), Recorder()
            unopened: list[VerifiedEvent] = []

            async def take(_context: Any, _conn: Any, event: VerifiedEvent) -> None:
                unopened.append(event)

            await ready(env, recorder)
            consumer = Consumer("test.unopened", frozenset({"prompt"}), other.handle, unopened=take)
            inbox = Inbox(env.context, [recorder.consumer, consumer])
            env.context.inbox = inbox
            assert await inbox.pull_all() == 3
            assert [e.event_id for e in recorder.seen] == [pid("event/a/held")]
            assert [e.event_id for e in other.seen] == [pid("event/a/held")]
            assert [(e.event_id, e.scope_seq, e.opened, dict(e.body)) for e in unopened] == [
                (pid("event/a/old"), 1, False, {}),
                (pid("event/a/list"), 3, False, {}),
            ]
            assert unopened[0].sealed == old
            assert recorder.seen[0].opened
            assert await rejections(env) == []  # the body that is no object went to `unopened`, not refused
            assert await cursors(env) == {wg: 3}
            assert f"runner.inbox key_missing scope={wg} seq=1 epoch=3" in env.log()

    asyncio.run(body())


def test_an_lh_beyond_the_verified_head_refreshes_the_log(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            spec.log.add("grant", "alice", subject=pid("bob"), wg=pid("a/wg/one"), access="write")  # 5
            world.add_event(spec.default_wg, 1, prompt(spec, label="fresh", lh=5))
            assert await inbox.pull_all() == 1
            assert len(recorder.seen) == 1
            assert env.context.org_book.head(spec.org).seq == 5

    asyncio.run(body())


def test_an_lh_the_refreshed_log_does_not_reach_is_a_fork(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        world.add_event(spec.default_wg, 1, prompt(spec, label="ahead", lh=9))
        world.add_event(spec.default_wg, 2, prompt(spec, label="after"))
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            assert await inbox.pull_all() == 0
            assert recorder.seen == []
            book = env.context.org_book
            assert book.stopped == {spec.org: "log_fork"}
            assert book.pull_scopes() == {}
            fork = [a for a in await env.audits() if a["action"] == "runner.log_fork"]
            assert [a["detail"] for a in fork] == [{"verified_seq": 4, "offered_seq": 9}]
            assert await cursors(env) == {spec.default_wg: 0}  # begun at the position 0 the hub names, nothing taken

    asyncio.run(body())


def test_an_lh_refresh_that_finds_a_rollback_stops_the_org(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        world.add_event(spec.default_wg, 1, prompt(spec, label="ahead", lh=9))
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder())
            world.served[spec.org] = spec.log.entries[:2]
            assert await inbox.pull_all() == 0
            assert env.context.org_book.stopped == {spec.org: "log_rollback"}

    asyncio.run(body())


def test_a_failing_consumer_holds_its_scope_and_is_retried(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        world.add_event(spec.default_wg, 1, prompt(spec, label="p1"))
        world.add_event(spec.default_wg, 2, prompt(spec, label="p2"))
        world.add_event(spec.org, 1, seal(spec, "alice", "org.profile", scope="org", label="o", body={"name": "n"}))
        async with rig.env(world) as env:
            recorder = Recorder(frozenset({"prompt", "org.profile"}), fail=1)
            inbox = await ready(env, recorder)
            assert await inbox.pull_all() == 1
            assert [e.kind for e in recorder.seen] == ["org.profile"]
            assert await cursors(env) == {spec.default_wg: 0, spec.org: 1}  # the workgroup begun at 0, its prompt held
            assert "runner.inbox consumer_failed scope=" in env.log()
            assert "error=RuntimeError" in env.log()
            assert "consumer down" not in env.log()
            assert await inbox.pull_all() == 2
            assert [e.scope_seq for e in recorder.seen if e.kind == "prompt"] == [1, 2]

    asyncio.run(body())


def test_what_a_consumer_does_after_the_commit_finds_the_event_committed(rig: Rig) -> None:
    """`Consumer.committed`: it runs once for each event the consumer took and could open, after the transaction that
    moved the cursor; a failed one leaves nothing to wake a loop for."""

    async def body() -> None:
        world, spec = one_org()
        wg = spec.default_wg
        world.add_event(wg, 1, prompt(spec, label="p1"))
        world.add_event(wg, 2, prompt(spec, label="list", body=["not", "an", "object"]))
        async with rig.env(world) as env:
            recorder = Recorder(fail=1)
            seen: list[tuple[int, int]] = []

            def committed(_context: Any, event: VerifiedEvent) -> None:
                with psycopg.connect(env.pool.conninfo) as conn:
                    found = conn.execute("SELECT scope_seq FROM runner.inbox_cursor WHERE scope_id = %s", (wg,))
                    [(cursor,)] = found.fetchall()
                seen.append((event.scope_seq, int(cursor)))

            await ready(env, recorder)
            inbox = Inbox(env.context, [dataclasses.replace(recorder.consumer, committed=committed)])
            env.context.inbox = inbox
            await inbox.pull_all()
            assert seen == []  # the consumer failed
            await inbox.pull_all()
            assert seen == [(1, 1)]
            assert await cursors(env) == {wg: 2}

    asyncio.run(body())


def test_unexpected_scopes_and_invalid_pages(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder())
            stray = prompt(spec, label="x", scope_id=pid("a/wg/one"))
            env.hub.scripted = [
                (200, {"events": [], "more": False, "heads": {spec.default_wg: 0}}, {}),  # the begin
                (
                    200,
                    {
                        "events": [
                            {
                                "scope_id": pid("a/wg/one"),
                                "scope_seq": 1,
                                "received_at": "2026-11-21T12:31:00.000Z",
                                "event": stray,
                            }
                        ],
                        "more": True,
                        "heads": {spec.default_wg: 0, spec.org: 0},
                    },
                    {},
                ),
            ]
            assert await inbox.pull_all() == 0
            assert f"runner.inbox unexpected_scope scope={pid('a/wg/one')}" in env.log()
            for answer in (
                {"events": [], "more": "no"},
                {"events": [{"scope_id": spec.default_wg}], "more": False},
                {"events": "none", "more": False},
            ):
                with pytest.raises(wire.ResponseInvalid):
                    parse_page(answer)

    asyncio.run(body())


def test_decertified_authors_are_refused(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        found = v.secrets("pdev")
        world.platform.add("device_invite", invite_id=found.invite_id, pk_inv=found.pk_inv, expires=v.EXPIRES)  # 3
        world.platform.certify("pdev")  # 4
        world.platform.add("device_decertify", device=pid("pdev"))  # 5
        spec.log.add("device_assign", "alice", device=pid("pdev"), wg=spec.default_wg, platform_seq=4)  # 5
        world.add_event(
            spec.default_wg, 1, seal(spec, "pdev", "operation.params", label="op", ref=pid("op"), body={"x": 1})
        )
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder(frozenset({"operation.params"})))
            assert await inbox.pull_all() == 1
            assert await rejections(env) == [(f"{spec.default_wg}:1", "author_not_writer")]

    asyncio.run(body())


def test_nothing_is_pulled_without_acting_scopes_or_enrollment(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env(World()) as env:
            inbox = Inbox(env.context, [])
            assert await inbox.pull_all() == 0
            assert env.hub.targets("/v1/device/pull") == []
        async with rig.env(enrolled=False) as env:
            assert inbox_for(env.context) is None
            assert await Inbox(env.context, []).pull_all() == 0
            # ADR-433: without enrolment nothing is known of a scope, so a setting may still wait (no request)
            assert await Inbox(env.context, []).pending(pid("a/org"), ["settings.skills"]) is True
            assert env.hub.targets("/v1/device/pull") == []
            await tasks.run_inbox(env.context)
            await hints.events(env.context, {"type": "events"})
            await connect.pull_now(env.context)
            assert "runner.inbox not_enrolled" in env.log()

    asyncio.run(body())


def test_task_hint_and_connect_hook(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        world.add_event(spec.default_wg, 1, prompt(spec, label="p1"))
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            assert inbox_for(env.context) is inbox
            await hints.HANDLERS["events"](env.context, {"type": "events"})
            assert inbox.trigger.is_set()
            await connect.HOOKS[0].run(env.context)
            assert (connect.HOOKS[0].phase, connect.HOOKS[0].name) == ("pull", "inbox.pull")
            assert len(recorder.seen) == 1
            env.hub.scripted = [(500, {"error": "unavailable"}, {})]

            def tick(_seconds: float) -> None:
                if len(env.clock.sleeps) == 1:
                    inbox.request()
                if len(env.clock.sleeps) == 2:
                    env.context.stopping.set()

            env.clock.on_sleep = tick
            await tasks.run_inbox(env.context)
            # the failed pull is tried again after `RETRY_FIRST_S`; the next one succeeds, so the period follows
            assert env.clock.sleeps == [pull.RETRY_FIRST_S, PERIOD_S]
            assert "runner.inbox pull_failed error=HubRefusal code=unavailable" in env.log()
            assert [spec.name for spec in tasks.TASKS] == ["inbox"]

    asyncio.run(body())


def test_inbox_for_discovers_consumers(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env() as env:
            inbox = inbox_for(env.context)
            assert inbox is not None
            assert inbox is inbox_for(env.context)
            assert all(isinstance(c, Consumer) for c in inbox.consumers)
            assert DEVICE == "rdev"

    asyncio.run(body())


def test_a_pull_ends_after_the_round_limit(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body() -> None:
        world, spec = one_org()
        for seq in range(1, 4):
            world.add_event(spec.default_wg, seq, prompt(spec, label=f"p{seq}"))
        world.pull_page = 1
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder())
            monkeypatch.setattr(pull, "MAX_ROUNDS", 2)
            assert await inbox.pull_all() == 2
            assert await cursors(env) == {spec.default_wg: 2}

    asyncio.run(body())


def test_l10_refreshes_the_platform_log_first(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            found = v.secrets("pdev")
            world.platform.add("device_invite", invite_id=found.invite_id, pk_inv=found.pk_inv, expires=v.EXPIRES)
            world.platform.certify("pdev")  # 4, unknown to the device's copy so far
            spec.log.add("device_assign", "alice", device=pid("pdev"), wg=spec.default_wg, platform_seq=4)  # 5
            world.add_event(spec.default_wg, 1, prompt(spec, label="after-assign", lh=5))
            assert await inbox.pull_all() == 1
            assert len(recorder.seen) == 1
            book = env.context.org_book
            assert book.stopped == {}
            assert book.head(spec.org).seq == 5
            assert await env.audits() == []

    asyncio.run(body())


def test_an_lh_reached_only_by_refused_entries_refuses_the_event(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder())
            spec.log.add("wg_create", "alice", signer="bob", wg=pid("a/wg/x"), epoch=1)  # 5, bad signature
            world.add_event(spec.default_wg, 1, prompt(spec, label="on-forged", lh=5))
            assert await inbox.pull_all() == 1
            assert env.context.org_book.stopped == {}
            assert await rejections(env) == [(spec.org, "log_signature"), (f"{spec.default_wg}:1", "log_chain")]

    asyncio.run(body())


def test_a_malformed_header_never_refreshes_or_stops(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        bad = prompt(spec, label="m", lh=9)
        bad["header"] = {**bad["header"], "salt": "x"}
        world.add_event(spec.default_wg, 1, bad)
        async with rig.env(world) as env:
            env.hub.check = lambda *_args: None  # type: ignore[method-assign]
            inbox = await ready(env, Recorder())
            logs_before = len(env.hub.targets("/v1/device/logs"))
            assert await inbox.pull_all() == 1
            assert len(env.hub.targets("/v1/device/logs")) == logs_before
            assert env.context.org_book.stopped == {}
            assert await rejections(env) == [(f"{spec.default_wg}:1", "header_invalid")]

    asyncio.run(body())


def test_a_replayed_event_is_refused(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body() -> None:
        world, spec = one_org()
        sealed = prompt(spec, label="once")
        world.add_event(spec.default_wg, 1, sealed)
        world.add_event(spec.default_wg, 2, sealed)
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            assert await inbox.pull_all() == 2
            assert len(recorder.seen) == 1
            assert await rejections(env) == [(f"{spec.default_wg}:2", "event_conflict")]
            monkeypatch.setattr(pull, "MAX_SEEN", 1)
            inbox.remember("x", "a:1")
            assert inbox.seen == {"x": "a:1"}

    asyncio.run(body())


def test_an_entitled_epoch_key_is_waited_for(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        spec.log.add("rotate", "alice", scope="wg", scope_id=spec.default_wg, epoch=2)
        world.add_event(spec.default_wg, 1, prompt(spec, label="new", epoch=2))
        world.add_event(spec.default_wg, 2, prompt(spec, label="newer", epoch=2))
        world.add_event(spec.org, 1, seal(spec, "alice", "org.profile", scope="org", label="o", body={"name": "n"}))
        async with rig.env(world) as env:
            recorder = Recorder(frozenset({"prompt", "org.profile"}))
            inbox = await ready(env, recorder)
            assert await inbox.pull_all() == 1
            assert [e.kind for e in recorder.seen] == ["org.profile"]
            waiting = f"runner.inbox key_waiting scope={spec.default_wg} seq=1 epoch=2"
            assert waiting in env.log()
            assert await cursors(env) == {spec.default_wg: 0, spec.org: 1}  # the workgroup begun at 0, its key waits
            for _ in range(3):  # every pull meets the waiting scope again: logged once, not per pull (2026-12-11)
                assert await inbox.pull_all() == 0
            assert env.log().count(waiting) == 1
            world.wraps.append(wrap_for("alice", "wg", spec.default_wg, 2))
            await wraps_hint(env)  # the hub sends it whenever it stores a wrap for the device
            assert await inbox.pull_all() == 2
            assert [e.scope_seq for e in recorder.seen if e.kind == "prompt"] == [1, 2]
            assert env.log().count(f"runner.inbox key_waiting_ended scope={spec.default_wg} repeated=3") == 1

    asyncio.run(body())


def test_a_key_a_wraps_run_stores_wakes_the_inbox(rig: Rig) -> None:
    """ADR-1191: the hub hints only consumed kinds to a runner of `wait.self_pull`, so a scope held for its key never
    waits for a hint of another kind: the reconcile run that stores the key wakes the inbox (`pull.keys_stored`), and
    the pull it starts hands the held events over."""

    async def body() -> None:
        world, spec = one_org()
        spec.log.add("rotate", "alice", scope="wg", scope_id=spec.default_wg, epoch=2)
        world.add_event(spec.default_wg, 1, prompt(spec, label="new", epoch=2))
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            assert await inbox.pull_all() == 0  # held for the key of epoch 2
            assert not inbox.failing  # a held scope is no failure: the stored key wakes it
            world.wraps.append(wrap_for("alice", "wg", spec.default_wg, 2))
            inbox.trigger.clear()
            run = await env.context.reconcile_engine.run_once()
            assert run is not None
            assert run.halted is None
            assert inbox.trigger.is_set()  # the loop's wait ends at once
            assert await inbox.pull_all() == 1
            assert [e.scope_seq for e in recorder.seen] == [1]
            inbox.trigger.clear()
            await env.context.reconcile_engine.run_once()  # nothing stored, no new scope: no wake
            assert not inbox.trigger.is_set()
            pull.keys_stored(object())  # a daemon without an inbox: nothing to wake

    asyncio.run(body())


def test_a_blocked_scope_is_pulled_again_after_a_doubling_wait_until_a_pull_drains(rig: Rig) -> None:
    """ADR-1191: a scope blocked by a failing consumer is tried again after `RETRY_FIRST_S`, then after twice the wait
    before, without a hint; the pull that hands the event over ends the series, and the loop waits `PERIOD_S` again."""

    async def body() -> None:
        world, spec = one_org()
        world.add_event(spec.default_wg, 1, prompt(spec, label="p1"))
        async with rig.env(world) as env:
            recorder = Recorder(fail=3)
            inbox = await ready(env, recorder)

            def tick(_seconds: float) -> None:
                if recorder.seen:
                    env.context.stopping.set()

            env.clock.on_sleep = tick
            await tasks.run_inbox(env.context)
            first = pull.RETRY_FIRST_S
            assert env.clock.sleeps == [first, 2 * first, 4 * first, PERIOD_S]
            assert [e.scope_seq for e in recorder.seen] == [1]
            assert (inbox.failing, inbox.retry.failures) == (False, 0)
            assert env.log().count("runner.inbox consumer_failed scope=") == 3

    asyncio.run(body())


def test_a_lasting_failure_is_asked_ever_more_rarely_up_to_the_period(rig: Rig) -> None:
    """ADR-1191: a pull that keeps failing (the hub answers 500) never becomes a tight loop: the waits double from
    `RETRY_FIRST_S` and stay at `PERIOD_S`; none is shorter than the first, which is longer than the 0.6 to 0.75 s the
    `events` hints of a busy workgroup gave before."""

    async def body() -> None:
        world, _spec = one_org()
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder())
            await inbox.pull_all()  # the workgroup begun: every later pull is one request
            env.hub.scripted = [(500, {"error": "unavailable"}, {})] * 20

            def tick(_seconds: float) -> None:
                if len(env.clock.sleeps) == 8:
                    env.context.stopping.set()

            env.clock.on_sleep = tick
            await tasks.run_inbox(env.context)
            assert env.clock.sleeps == [1.0, 2.0, 4.0, 8.0, 16.0, PERIOD_S, PERIOD_S, PERIOD_S]
            assert min(env.clock.sleeps) == pull.RETRY_FIRST_S > 0.75
            assert inbox.failing

    asyncio.run(body())


def test_a_failed_pull_of_another_caller_shortens_the_loops_wait_to_the_retry(rig: Rig) -> None:
    """ADR-1191: the retry series holds for every pull, not only the loop's own: while the loop waits `PERIOD_S`, a
    pull of the connect hook that leaves a scope blocked by a failing consumer ends that wait, and the loop waits
    `RETRY_FIRST_S` from there; one that raises (the hub refuses) goes on with twice that; the loop's next pull then
    hands the event over and the period follows."""

    async def body() -> None:
        world, spec = one_org()
        async with rig.env(world) as env:
            recorder = Recorder(fail=1)
            inbox = await ready(env, recorder)
            sleeps: list[float] = []
            gates: list[asyncio.Future[None]] = []

            async def sleep(seconds: float) -> None:  # each wait lasts until the test ends it
                sleeps.append(seconds)
                gate = asyncio.get_running_loop().create_future()
                gates.append(gate)
                await gate

            async def until(condition: Any) -> None:
                for _ in range(500):
                    if condition():
                        return
                    await asyncio.sleep(0.01)
                raise AssertionError("the loop did not get there")

            env.context.host.sleep = sleep
            looping = asyncio.ensure_future(tasks.run_inbox(env.context))
            await until(lambda: sleeps == [PERIOD_S])  # the loop's first pull begun the workgroup
            world.add_event(spec.default_wg, 1, prompt(spec, label="p1"))
            await connect.pull_now(env.context)  # the consumer fails: the scope stays blocked
            assert recorder.seen == []
            await until(lambda: sleeps == [PERIOD_S, pull.RETRY_FIRST_S])
            env.hub.scripted = [(500, {"error": "unavailable"}, {})]
            with pytest.raises(HubRefusal):
                await connect.pull_now(env.context)
            await until(lambda: sleeps == [PERIOD_S, pull.RETRY_FIRST_S, 2 * pull.RETRY_FIRST_S])
            gates[-1].set_result(None)  # the retry's wait ends: the loop pulls
            await until(lambda: len(sleeps) == 4)
            assert [e.scope_seq for e in recorder.seen] == [1]
            assert sleeps[-1] == PERIOD_S
            assert (inbox.failing, inbox.retry.failures) == (False, 0)
            env.context.stopping.set()
            await asyncio.wait_for(looping, 5)

    asyncio.run(body())


def test_a_scope_the_verified_logs_add_wakes_the_inbox(rig: Rig) -> None:
    """ADR-1191: a reconcile run whose verified logs give the device a scope its newest pull did not cover wakes the
    inbox (`pull.scopes_added`), so the scope is begun without waiting for a hint or `PERIOD_S`."""

    async def body() -> None:
        world, spec = one_org()
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder())
            await inbox.pull_all()
            assert inbox.pulled == frozenset(env.context.org_book.pull_scopes())
            inbox.trigger.clear()
            pull.scopes_added(env.context, env.context.org_book)
            assert not inbox.trigger.is_set()
            inbox.pulled = frozenset({spec.org})  # the workgroup came after the newest pull
            pull.scopes_added(env.context, env.context.org_book)
            assert inbox.trigger.is_set()
            pull.scopes_added(object(), env.context.org_book)  # a daemon without an inbox

    asyncio.run(body())


def test_a_scope_a_raising_pull_set_out_to_cover_waits_for_the_retry(rig: Rig) -> None:
    """ADR-1191: a pull that raises counts the scopes it set out to cover as pulled (`Inbox.pulled`), so while pulls
    keep raising a reconcile run does not start a pull at once for each of them (`pull.scopes_added`); the retry series
    asks for them again."""

    async def body() -> None:
        world, spec = one_org()
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder())
            await inbox.pull_all()
            inbox.pulled = frozenset({spec.org})  # the workgroup came after the newest pull that ended
            env.hub.scripted = [(500, {"error": "unavailable"}, {})]
            with pytest.raises(HubRefusal):
                await inbox.pull_all()
            assert inbox.pulled == frozenset(env.context.org_book.pull_scopes())
            assert inbox.failing
            inbox.trigger.clear()
            pull.scopes_added(env.context, env.context.org_book)
            assert not inbox.trigger.is_set()

    asyncio.run(body())


def test_a_blocked_scope_does_not_starve_the_others(rig: Rig) -> None:
    async def body() -> None:
        world, spec = one_org()
        for seq in range(1, 6):
            world.add_event(spec.default_wg, seq, prompt(spec, label=f"p{seq}"))
        for seq in range(1, 4):
            world.add_event(
                spec.org, seq, seal(spec, "alice", "org.profile", scope="org", label=f"o{seq}", body={"name": "n"})
            )
        world.pull_page = 2
        async with rig.env(world) as env:
            recorder = Recorder(frozenset({"prompt", "org.profile"}), fail=100)
            inbox = await ready(env, recorder)
            await inbox.pull_all()
            assert [e.scope_seq for e in recorder.seen] == [1, 2, 3]
            assert await cursors(env) == {spec.default_wg: 0, spec.org: 3}  # the workgroup begun at 0, then blocked

    asyncio.run(body())


WRAPS = "/v1/device/wraps"


async def wraps_hint(env: Env) -> None:
    """The hub's `wraps` hint as the WebSocket hands it to its handler."""
    await reconcile_hints.HANDLERS["wraps"](env.context, {"type": "wraps"})


def asked(env: Env) -> int:
    return len(env.hub.targets(WRAPS))


def generations(inbox: Inbox) -> dict[tuple[str, str, int], int]:
    """The generation each kept slot was asked at (without the log state it was judged against)."""
    return {slot: generation for slot, (generation, _judged) in inbox.missing.items()}


def logs_unavailable(env: Env, org: str | None = None) -> list[str]:
    """`GET /v1/device/logs` (of `org` only, if given) answers 503 while the returned list holds an item (as in
    `test_wraps_ahead.py`)."""
    down = ["down"]
    serve = env.hub.logs

    def logs(query: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
        hit = down and org in (None, query["org"][0])
        return (503, {"error": "unavailable"}) if hit else serve(query)

    env.hub.logs = logs  # type: ignore[method-assign]
    return down


def held_world() -> tuple[World, OrgSpec]:
    """A workgroup whose epoch 2 the verified log gives this device (it is assigned) while the hub has no wrap of it
    for the device: the scope waits for its key (ADR-1191, the production case of 2026-12-24)."""
    world, spec = one_org()
    spec.log.add("rotate", "alice", scope="wg", scope_id=spec.default_wg, epoch=2)
    world.add_event(spec.default_wg, 1, prompt(spec, label="new", epoch=2))
    return world, spec


def test_a_held_slot_asks_for_the_wraps_once_until_the_hub_signals(rig: Rig) -> None:
    """One wraps request for the missing slot, none in the following 100 pulls; the hub's `wraps` hint lets the next
    pull ask once more, and a wrap it announces is used by that pull."""

    async def body() -> None:
        world, spec = held_world()
        wg = spec.default_wg
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            before = asked(env)  # the reconcile run of `ready`
            assert await inbox.pull_all() == 0
            assert asked(env) - before == 1
            for _ in range(100):
                assert await inbox.pull_all() == 0
            assert asked(env) - before == 1, f"wraps requests in 101 pulls: {asked(env) - before}"
            assert (await cursors(env))[wg] == 0
            assert generations(inbox) == {("wg", wg, 2): 0}
            await wraps_hint(env)
            assert env.context.reconcile_engine.trigger.is_set()  # the engine still fetches it itself
            assert await inbox.pull_all() == 0
            assert asked(env) - before == 2  # the hint: asked once more, still no wrap
            assert await inbox.pull_all() == 0
            assert asked(env) - before == 2
            world.wraps.append(wrap_for("alice", "wg", wg, 2))
            await wraps_hint(env)
            assert await inbox.pull_all() == 1
            assert asked(env) - before == 3
            assert [e.scope_seq for e in recorder.seen] == [1]
            assert inbox.missing == {}
            assert (await cursors(env))[wg] == 1

    asyncio.run(body())


def test_a_key_the_reconcile_step_stores_wakes_the_held_scope(rig: Rig) -> None:
    """A key stored by the reconcile step `wraps` wakes the inbox at once (not at the next hint or `PERIOD_S`), and the
    pull it starts hands the held event over without a wraps request of its own."""

    async def body() -> None:
        world, spec = held_world()
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            assert await inbox.pull_all() == 0
            world.wraps.append(wrap_for("alice", "wg", spec.default_wg, 2))
            inbox.trigger.clear()
            engine = env.context.reconcile_engine
            run = await engine.run_once()
            assert run is not None
            assert run.halted is None
            assert inbox.trigger.is_set()  # the next wait of the loop returns at once
            before = asked(env)
            assert await inbox.pull_all() == 1
            assert asked(env) == before
            assert [e.scope_seq for e in recorder.seen] == [1]

    asyncio.run(body())


def test_the_loop_pulls_at_once_after_a_stored_key(rig: Rig) -> None:
    """The inbox loop: a key stored while it waits ends the wait before `PERIOD_S`; the held event is handled by the
    pull that follows."""

    async def body() -> None:
        world, spec = held_world()
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            ends: list[str] = []

            async def store_then_stop() -> None:
                while inbox.pulls < 1:
                    await asyncio.sleep(0)
                world.wraps.append(wrap_for("alice", "wg", spec.default_wg, 2))
                await env.context.reconcile_engine.run_once()
                while not recorder.seen:
                    await asyncio.sleep(0)
                ends.append("handled")
                env.context.stopping.set()

            async def never(_seconds: float) -> None:
                await asyncio.Event().wait()  # only the key's wake ends a wait

            env.context.host = dataclasses.replace(env.context.host, sleep=never)
            helper = asyncio.ensure_future(store_then_stop())
            await asyncio.wait_for(inbox.loop(env.context.stopping), timeout=10)
            await helper
            assert ends == ["handled"]
            assert inbox.pulls == 2
            assert [e.scope_seq for e in recorder.seen] == [1]

    asyncio.run(body())


def test_a_hint_during_the_refresh_keeps_the_slot_open(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A `wraps` hint that arrives while the inbox's own refresh waits for the hub moves the generation past that
    refresh: the next pull asks again, the one after it does not."""

    async def body() -> None:
        world, _spec = held_world()
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder())
            original = reconcile_wraps.sync_wraps

            async def hinted(run: Any, **kwargs: Any) -> int:
                stored = await original(run, **kwargs)
                await wraps_hint(env)
                return stored

            monkeypatch.setattr(reconcile_wraps, "sync_wraps", hinted)
            before = asked(env)
            await inbox.pull_all()
            monkeypatch.setattr(reconcile_wraps, "sync_wraps", original)
            await inbox.pull_all()
            assert asked(env) - before == 2
            await inbox.pull_all()
            assert asked(env) - before == 2

    asyncio.run(body())


def test_a_refresh_that_raised_in_a_begin_keeps_no_slot(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #2462: a wraps refresh that raises inside a scope's begin (the pull goes on, `begin_failed`) keeps
    no slot it met later in the same pull as missing; the next pull asks again and hands the held event over once the
    hub has the wrap, without a hint."""

    async def body() -> None:
        world, spec = one_org()
        wg = spec.default_wg
        spec.log.add("rotate", "alice", scope="wg", scope_id=wg, epoch=2)
        spec.log.add("rotate", "alice", scope="org", scope_id=spec.org, epoch=2)
        settings = seal(spec, "alice", "settings.workgroup", label="s2", epoch=2, body={"repositories": []})
        world.add_event(wg, 1, settings)
        profile = seal(spec, "alice", "org.profile", scope="org", label="o2", epoch=2, body={"name": "n"})
        world.add_event(spec.org, 1, profile)
        world.heads = True  # the workgroup is begun at its present position: the begin itself meets the held event
        async with rig.env(world) as env:
            recorder = Recorder(frozenset({"settings.workgroup", "org.profile"}))
            inbox = await ready(env, recorder)
            calls: list[str] = []
            original = reconcile_wraps.sync_wraps

            async def down(_run: Any, **_kwargs: Any) -> int:
                calls.append("down")
                raise wire.ResponseInvalid("wraps")

            monkeypatch.setattr(reconcile_wraps, "sync_wraps", down)
            await inbox.pull_all()
            assert calls == ["down"]  # in the begin of the workgroup; the org scope's slot came after it
            assert f"runner.inbox begin_failed scope={wg}" in env.log()
            assert inbox.missing == {}
            monkeypatch.setattr(reconcile_wraps, "sync_wraps", original)
            world.wraps.append(wrap_for("alice", "wg", wg, 2))
            before = asked(env)
            await inbox.pull_all()
            assert asked(env) - before == 1  # asked again, no hint needed
            assert "settings.workgroup" in [e.kind for e in recorder.seen]

    asyncio.run(body())


def test_a_refresh_that_raised_after_one_that_returned_keeps_no_slot(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2462 at 5f98960: an earlier pull's refresh returned, a later pull's refresh raises
    in a scope's begin; a slot met after it in that pull is not kept with the state of the earlier refresh (each pull
    keeps its own, `_Refresh`), and the next pull asks again."""

    async def body() -> None:
        world, spec = one_org()
        wg = spec.default_wg
        spec.log.add("rotate", "alice", scope="wg", scope_id=wg, epoch=2)
        spec.log.add("rotate", "alice", scope="org", scope_id=spec.org, epoch=2)
        settings = seal(spec, "alice", "settings.workgroup", label="s2", epoch=2, body={"repositories": []})
        world.add_event(wg, 1, settings)
        world.heads = True  # the workgroup is begun at its present position: the begin itself meets the held event
        async with rig.env(world) as env:
            recorder = Recorder(frozenset({"settings.workgroup", "org.profile"}))
            inbox = await ready(env, recorder)
            original = reconcile_wraps.sync_wraps

            async def unsure(run: Any, **kwargs: Any) -> int:
                stored = await original(run, **kwargs)
                run.wraps_unsure.add(("wg", wg, 2))
                return stored

            async def down(_run: Any, **_kwargs: Any) -> int:
                raise wire.ResponseInvalid("wraps")

            monkeypatch.setattr(reconcile_wraps, "sync_wraps", unsure)
            await inbox.pull_all()
            assert inbox.missing == {}  # its only slot was left for later
            profile = seal(spec, "alice", "org.profile", scope="org", label="o2", epoch=2, body={"name": "n"})
            world.add_event(spec.org, 1, profile)
            monkeypatch.setattr(reconcile_wraps, "sync_wraps", down)
            await inbox.pull_all()
            assert f"runner.inbox begin_failed scope={wg}" in env.log()
            assert inbox.missing == {}, "a slot was kept with the state of an earlier refresh"
            monkeypatch.setattr(reconcile_wraps, "sync_wraps", original)
            world.wraps.append(wrap_for("alice", "org", spec.org, 2))
            before = asked(env)
            await inbox.pull_all()
            assert asked(env) - before == 1  # asked again, no hint needed
            assert "org.profile" in [e.kind for e in recorder.seen]

    asyncio.run(body())


def test_a_slot_whose_wrap_the_refresh_left_for_later_is_not_kept(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #2462: a refresh that returns but left the slot's wrap unjudged because the logs could not be
    refreshed (`Run.wraps_unsure`, set by `sync_wraps`, see `test_wraps_ahead.py`) keeps that slot open: the next pull
    asks again."""

    async def body() -> None:
        world, spec = held_world()
        wg = spec.default_wg
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder())
            original = reconcile_wraps.sync_wraps

            async def unsure(run: Any, **kwargs: Any) -> int:
                stored = await original(run, **kwargs)
                run.wraps_unsure.add(("wg", wg, 2))
                return stored

            monkeypatch.setattr(reconcile_wraps, "sync_wraps", unsure)
            before = asked(env)
            await inbox.pull_all()
            assert inbox.missing == {}
            monkeypatch.setattr(reconcile_wraps, "sync_wraps", original)
            await inbox.pull_all()
            assert asked(env) - before == 2
            assert generations(inbox) == {("wg", wg, 2): 0}
            await inbox.pull_all()
            assert asked(env) - before == 2

    asyncio.run(body())


def test_a_kept_slot_is_asked_for_again_once_the_logs_its_wrap_was_judged_against_advanced(rig: Rig) -> None:
    """Review 1 of #2462 at d2cb3c7: a wrap refused against the verified copy (the logs could not be refreshed for
    `REFRESH_TRIES` reconcile runs) is checked again by `sync_wraps` once the logs advanced. A slot the inbox keeps
    after such a refusal is asked for again when the inbox's own L10 refresh brings the copy up, without a hint or a
    reconcile run, and the held event is handed over in that pull."""

    async def body() -> None:
        world, spec = one_org()
        wg = spec.default_wg
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            copy = len(spec.log.entries) - 1  # the device's verified head
            world.offered[spec.org] = world.head(spec.log.entries)  # step 2 fetches nothing
            spec.log.add("rotate", "alice", scope="wg", scope_id=wg, epoch=2)
            world.wraps.append(wrap_for("alice", "wg", wg, 2))
            down = logs_unavailable(env)
            engine = env.context.reconcile_engine
            for _ in range(reconcile_wraps.REFRESH_TRIES):
                await engine.run_once()
            assert (f"wg:{wg}:2", "wrap_unauthorized") in await rejections(env)  # judged against the copy
            world.add_event(wg, 1, prompt(spec, label="old", epoch=2, lh=copy))  # within the copy
            await inbox.pull_all()
            assert generations(inbox) == {("wg", wg, 2): 0}  # refused at the copy's state: kept
            down.clear()
            world.add_event(wg, 2, prompt(spec, label="new", epoch=2))  # written at the rotation, beyond the copy
            runs = engine.runs
            before = asked(env)
            await inbox.pull_all()
            assert engine.runs == runs  # no reconcile run, no hint
            assert asked(env) - before == 1  # the L10 refresh advanced the org's head: asked again
            assert [e.event_id for e in recorder.seen] == [pid("event/a/new")]
            assert inbox.missing == {}

    asyncio.run(body())


def test_a_head_the_refresh_advances_itself_reopens_the_slot(rig: Rig) -> None:
    """Review 1 of #2462 at 1d0743b: the inbox's refresh skips wrap B (the held slot of org X) as refused at X's
    position before the run refreshed its logs; a later wrap A (org Y), refused until the logs are refreshed, makes the
    same run refresh the acting orgs' logs, which advances X and fails for Y (A stays unsure). B is never checked at X's
    new head, so the slot is kept with the heads the refresh began at, and the next pull asks for the wraps again and
    hands B's held event over, without a hint or a reconcile run."""

    async def body() -> None:
        world = standard_world("a", "b")
        x, y = world.orgs.values()
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            engine = env.context.reconcile_engine
            copy_x = len(x.log.entries) - 1
            world.offered[x.org] = world.head(x.log.entries)  # step 2 fetches nothing of X
            x.log.add("rotate", "alice", scope="wg", scope_id=x.default_wg, epoch=2)  # on the hub, no hint
            world.wraps.append(wrap_for("alice", "wg", x.default_wg, 2))  # B
            down_x = logs_unavailable(env, x.org)
            for _ in range(reconcile_wraps.REFRESH_TRIES):
                await engine.run_once()
            assert (f"wg:{x.default_wg}:2", "wrap_unauthorized") in await rejections(env)  # B, at X's copy
            down_x.clear()
            world.offered[y.org] = world.head(y.log.entries)
            y.log.add("rotate", "alice", scope="wg", scope_id=y.default_wg, epoch=2)
            world.wraps.append(wrap_for("alice", "wg", y.default_wg, 2))  # A, after B in the answer
            logs_unavailable(env, y.org)
            world.add_event(x.default_wg, 1, prompt(x, label="x-old", epoch=2, lh=copy_x))  # asks for the wraps
            world.add_event(x.default_wg, 2, prompt(x, label="x-new", epoch=2))  # within X's head after the refresh
            before = asked(env)
            await inbox.pull_all()
            assert asked(env) - before == 1
            head_x = env.context.org_book.head(x.org)
            assert head_x is not None
            assert head_x.seq == len(x.log.entries) - 1  # the refresh advanced X itself
            assert generations(inbox) == {("wg", x.default_wg, 2): 0}  # kept, at the heads the refresh began at
            assert recorder.seen == []  # B's event waits for its key
            runs = engine.runs
            await inbox.pull_all()
            assert engine.runs == runs  # no reconcile run, no hint
            assert asked(env) - before == 2, "the next pull did not ask for the wraps again"
            assert pid("event/a/x-new") in [e.event_id for e in recorder.seen]

    asyncio.run(body())


def test_a_kept_slot_is_asked_for_again_once_the_platform_head_advanced(rig: Rig) -> None:
    """Review 1 of #2462 at c1b4b0d: a wrap's check also depends on the verified platform log (decertified devices,
    `reconcile.wraps._position`). Once only the device's verified platform head advanced - no hint, no stored key, no
    org head moved - the next pull asks for the wraps of a kept slot again, and the pull after it does not."""

    async def body() -> None:
        world, spec = held_world()
        slot = ("wg", spec.default_wg, 2)
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder())
            book = env.context.org_book
            before = asked(env)
            assert await inbox.pull_all() == 0
            assert asked(env) - before == 1
            assert generations(inbox) == {slot: 0}
            platform, org = book.platform_head, book.head(spec.org)
            assert platform is not None
            assert org is not None
            world.platform.add("user_certify", user=pid("sam"), pub=v.pub("sam"))
            await env.context.reconcile_engine.run_once()  # its platform log step; no wrap is new, no key stored
            advanced, same = book.platform_head, book.head(spec.org)
            assert advanced is not None
            assert advanced.seq == platform.seq + 1
            assert same is not None
            assert same.seq == org.seq
            assert inbox.generation == 0
            before = asked(env)  # after the reconcile run's own wraps request
            assert await inbox.pull_all() == 0
            assert asked(env) - before == 1, "the next pull did not ask for the wraps again"
            assert await inbox.pull_all() == 0
            assert asked(env) - before == 1

    asyncio.run(body())


def state_unavailable(env: Env) -> None:
    """`GET /v1/device/state` answers 503: a reconcile run ends in its first step, before the step `wraps`."""

    def state() -> tuple[int, dict[str, Any]]:
        return 503, {"error": "unavailable"}

    env.hub.state_answer = state  # type: ignore[method-assign]


def test_a_reconcile_hint_reopens_a_kept_slot(rig: Rig) -> None:
    """Review 2 of #2462 at 061fa45: the hub replaces hints a device missed (a full socket buffer, a gap of its bus) by
    a `reconcile` hint. A `wraps` hint lost that way must not leave the slot kept while the reconcile run fails before
    its step `wraps`: the next pull asks again and hands the held event over; the pull after it asks no more."""

    async def body() -> None:
        world, spec = held_world()
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            before = asked(env)
            assert await inbox.pull_all() == 0
            assert generations(inbox) == {("wg", spec.default_wg, 2): 0}
            world.wraps.append(wrap_for("alice", "wg", spec.default_wg, 2))  # its `wraps` hint was lost
            state_unavailable(env)
            await reconcile_hints.HANDLERS["reconcile"](env.context, {"type": "reconcile"})
            assert env.context.reconcile_engine.trigger.is_set()
            await env.context.reconcile_engine.run_once()
            assert asked(env) - before == 1  # the run ended before its step `wraps`
            assert await inbox.pull_all() == 1
            assert asked(env) - before == 2
            assert [e.scope_seq for e in recorder.seen] == [1]
            assert await inbox.pull_all() == 0
            assert asked(env) - before == 2

    asyncio.run(body())


def test_a_reconnect_reopens_a_kept_slot(rig: Rig) -> None:
    """Review 2 of #2462 at 061fa45 and 5f98960: a `wraps` hint the hub sent while the device was not connected is lost;
    the first connect hook reopens the kept slots, so the next pull asks for the wraps again, also when the connect's
    reconcile run fails before its step `wraps` and the connection ends before its own pull."""

    async def body() -> None:
        world, spec = held_world()
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            before = asked(env)
            assert await inbox.pull_all() == 0
            assert await inbox.pull_all() == 0
            assert asked(env) - before == 1
            world.wraps.append(wrap_for("alice", "wg", spec.default_wg, 2))
            state_unavailable(env)
            assert reconcile_connect.HOOKS[0].phase == "reconcile"
            await reconcile_connect.HOOKS[0].run(env.context)  # the first connect hook; its run fails at the state
            assert asked(env) - before == 1
            # the connection ends here: no outbox push, no `pull` connect hook; a later pull (a hint, `PERIOD_S`)
            assert await inbox.pull_all() == 1
            assert asked(env) - before == 2
            assert [e.scope_seq for e in recorder.seen] == [1]

    asyncio.run(body())


def test_the_missing_slots_are_bounded_and_signals_need_an_inbox(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body() -> None:
        async with rig.env() as env:
            inbox = Inbox(env.context, [])
            book = book_for(env.context)
            monkeypatch.setattr(pull, "MAX_SEEN", 1)
            inbox._note(book, ("wg", "a", 1), found=False, began=None)  # no refresh of this pull returned
            assert inbox.missing == {}
            began = (0, pull.heads(book))
            inbox._note(book, ("wg", "a", 1), found=False, began=began)
            inbox._note(book, ("wg", "a", 1), found=False, began=began)  # the same slot again: no clearing
            assert inbox.missing == {("wg", "a", 1): (0, (None, None, None))}  # no org, no logs verified
            inbox._note(book, ("wg", "b", 1), found=False, began=began)
            assert generations(inbox) == {("wg", "b", 1): 0}
            inbox._note(book, ("wg", "b", 1), found=True, began=None)
            assert inbox.missing == {}
            assert pull.judged(book, ("org", "o", 1), (7, {"o": 3})) == ("o", 3, 7)
            pull.wraps_hinted(object())  # a daemon without an inbox: nothing waits
            pull.keys_stored(object())
            env.context.inbox = inbox
            pull.wraps_hinted(env.context)
            assert (inbox.generation, inbox.trigger.is_set()) == (1, False)
            pull.keys_stored(env.context)
            assert (inbox.generation, inbox.trigger.is_set()) == (2, True)

    asyncio.run(body())


def test_only_a_scope_the_hub_has_nothing_left_of_counts_as_drained(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-631 section 7 (`Inbox.drained`, read by `subagents.remote`): a pull that ends while the hub still has events
    (`more`) drains nothing, and a later full pull drains the scopes it reached."""

    async def body() -> None:
        world, spec = one_org()
        for seq in range(1, 4):
            world.add_event(spec.default_wg, seq, prompt(spec, label=f"p{seq}"))
        world.pull_page = 1
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder())
            monkeypatch.setattr(pull, "MAX_ROUNDS", 2)
            await inbox.pull_all()
            assert (inbox.started, inbox.drained) == (1, {})  # the hub still had an event: `more`
            monkeypatch.setattr(pull, "MAX_ROUNDS", 10)
            await inbox.pull_all()
            assert inbox.drained.get(spec.default_wg) == 2

    asyncio.run(body())


def test_a_pull_that_ends_at_the_round_limit_with_more_left_asks_for_the_next(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191: a pull that ends at `MAX_ROUNDS` while the hub still answers `more` and every round moved wakes the
    inbox at once (`Inbox.trigger`), so the rest - and the drain `subagents.remote` waits for - does not wait for a
    consumed hint or `PERIOD_S`; the pull that drains the scope wakes nothing."""

    async def body() -> None:
        world, spec = one_org()
        for seq in range(1, 4):
            world.add_event(spec.default_wg, seq, prompt(spec, label=f"p{seq}"))
        world.pull_page = 1
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder())
            monkeypatch.setattr(pull, "MAX_ROUNDS", 2)
            inbox.trigger.clear()
            assert await inbox.pull_all() == 2
            assert inbox.trigger.is_set()
            assert inbox.drained == {}
            monkeypatch.setattr(pull, "MAX_ROUNDS", 10)
            inbox.trigger.clear()
            assert await inbox.pull_all() == 1
            assert not inbox.trigger.is_set()
            assert inbox.drained.get(spec.default_wg) == 2

    asyncio.run(body())


def test_a_blocked_scope_never_counts_as_drained(rig: Rig) -> None:
    """ADR-631 section 7: a scope whose consumer fails is blocked for the pull and stays out of `Inbox.drained`, while
    the other scopes of the same pull are drained."""

    async def blocked() -> None:
        world, spec = one_org()
        world.add_event(spec.default_wg, 1, prompt(spec, label="p1"))
        world.add_event(spec.org, 1, seal(spec, "alice", "org.profile", scope="org", label="o1", body={"name": "n"}))
        async with rig.env(world) as env:
            inbox = await ready(env, Recorder(frozenset({"prompt", "org.profile"}), fail=100))
            await inbox.pull_all()
            assert spec.default_wg not in inbox.drained
            assert inbox.drained.get(spec.org) == 1

    asyncio.run(blocked())


def test_a_support_author_unknown_to_the_platform_copy_refreshes_it_once(rig: Rig) -> None:
    """ADR-096: a prompt of a support person the device's platform log does not know yet is checked again after one
    refresh of the platform log; an author that is neither a member nor support stays refused."""

    async def body() -> None:
        world, spec = one_org()
        spec.log.add("support_grant", "alice", wg=spec.default_wg, access="write")  # 5
        async with rig.env(world) as env:
            recorder = Recorder()
            inbox = await ready(env, recorder)
            world.platform.add("user_certify", user=pid("sam"), pub=v.pub("sam"))  # 3
            world.platform.add("role_grant", subject=pid("sam"), role="support")  # 4
            world.add_event(spec.default_wg, 1, prompt(spec, "sam", label="support", lh=5))
            world.add_event(spec.default_wg, 2, prompt(spec, "erin", label="stranger", lh=5))
            assert await inbox.pull_all() == 2
            assert [(event.author, event.body["text"]) for event in recorder.seen] == [(pid("sam"), "Grüße support")]
            assert await rejections(env) == [(f"{spec.default_wg}:2", "author_not_writer")]
            assert env.context.org_book.support_roster() == env.context.org_book.support_authors()

    asyncio.run(body())
