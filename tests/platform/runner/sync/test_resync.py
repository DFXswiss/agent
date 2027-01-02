"""HOT-44: a rejected outbox item is logged with kind and code (a session transition also with the hub's and the
reported state), raises an alert and is counted; a refused session transition is followed by the session's full current
state (`session_transition` with `resync`), so the hub's state is never left wrong for good."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import psycopg
import pytest

from agent_runner.subscription_kinds import BY_KIND, SUBSCRIPTIONS
from agent_runner.sync import outbox, push, resync
from agent_runner.sync.http import HubTransportError
from tests.platform.kind_cases import each_kind

from .conftest import Env, Harness, run, uuid
from .test_push import METRICS, adopt

VM = "vm-0a1b2c3d"
AT = "2026-12-01T12:00:00.000Z"
REFUSED = {"status": "rejected", "error": "request_invalid"}


async def add_session(env: Env, state: str, **columns: Any) -> str:
    session_id = uuid()
    fields = {"id": session_id, "task_id": uuid(), "org_id": uuid(), "wg_id": uuid(), "state": state, **columns}
    names = sorted(fields)
    async with env.pool.connection() as conn:
        await conn.execute(
            f"INSERT INTO runner.session ({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))})",
            [fields[name] for name in names],
        )
    return session_id


def transition(session_id: str, state: str, reason: str | None = None, **extra: Any) -> dict[str, Any]:
    return {"session_id": session_id, "state": state, "reason": reason, "at": AT, **extra}


def refuse_transitions(env: Env, *, also_resync: bool = False, hub_state: str | None = "working") -> None:
    """The hub refuses every session transition (a full-state report only with `also_resync`) as `request_invalid`."""

    def reject(item: dict[str, Any]) -> str | None:
        if item["item_kind"] != "session_transition":
            return None
        return "request_invalid" if also_resync or not item["body"].get("resync") else None

    env.hub.reject = reject
    env.hub.hub_state = lambda item: hub_state


def test_a_refused_transition_is_logged_alerted_counted_and_followed_by_the_full_state(harness: Harness) -> None:
    """The case of release 40: `working` -> `suspended` (a credit pause of a running turn) refused by the hub. The
    refused body still names the current state, so it goes again as it was (reason kept), with `resync`."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            session_id = await add_session(env, "suspended", vm_id=VM)
            refuse_transitions(env)
            refused = transition(session_id, "suspended", "credit_exhausted")
            await env.enqueue("session_transition", refused)
            await env.sync.pusher.drain()
            log = env.log()
            assert (
                "runner.sync item_rejected origin_seq=1 item_kind=session_transition error=request_invalid"
                " from=working to=suspended\n"
            ) in log
            assert "runner.alert session_transition_rejected origin_seq=1 from=working to=suspended" in log
            assert f"runner.sync resync session_id={session_id} state=suspended\n" in log
            assert [item["body"] for item in env.hub.items()] == [refused, {**refused, "vm_id": VM, "resync": True}]
            assert env.sync.pusher.rejected == 1
            assert session_id not in log.split("runner.alert", 1)[1].split("\n", 1)[0]  # the alert names no IDs

    run(body)


def test_a_session_that_moved_on_reports_its_current_state_once(harness: Harness) -> None:
    """Two refused transitions of one session in one push give one report: the state the session has now, with the
    device time and its model, VM and conversation fields, without the version only the refused one knew; the hub that
    names no state is logged `unknown`."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            session_id = await add_session(
                env, "idle", vm_id=VM, model_access="platform", model_id="m-1", claude_session_id="c-1"
            )
            refuse_transitions(env, hub_state=None)
            await env.enqueue("session_transition", transition(session_id, "working"))
            await env.enqueue("session_transition", transition(session_id, "suspended", agent_version="2.1.0"))
            await env.sync.pusher.drain()
            log = env.log()
            assert "item_kind=session_transition error=request_invalid from=unknown to=working\n" in log
            assert "item_kind=session_transition error=request_invalid from=unknown to=suspended\n" in log
            assert log.count("runner.sync resync ") == 1
            assert env.hub.items()[2]["body"] == {
                "session_id": session_id,
                "state": "idle",
                "reason": None,
                "at": resync.time_text(env.wall()),
                "model_access": "platform",
                "model_id": "m-1",
                "claude_session_id_present": True,
                "vm_id": VM,
                "resync": True,
            }
            assert env.sync.pusher.rejected == 2

    run(body)


def test_no_report_for_a_refused_report_an_ended_or_an_unknown_session(harness: Harness) -> None:
    """A refused full-state report is not answered by another one (no loop: the hub ends the session), a session that
    ended here has its final transition in the outbox already, an unknown session has nothing to report."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            live = await add_session(env, "working")
            ended = await add_session(env, "failed")
            unknown = uuid()
            refuse_transitions(env, also_resync=True, hub_state="stopping")
            for session_id in (live, ended, unknown):
                await env.enqueue("session_transition", transition(session_id, "idle"))
            await env.sync.pusher.drain()
            log = env.log()
            assert f"runner.sync resync session_id={live} state=working\n" in log
            assert "from=stopping to=working" in log  # the report itself was refused
            for session_id in (live, ended, unknown):
                assert f"runner.sync resync_skipped session_id={session_id}\n" in log
            assert log.count("runner.sync resync ") == 1
            assert len(env.hub.items()) == 4
            assert env.sync.pusher.rejected == 4

    run(body)


def test_data_that_can_never_be_stored_costs_only_its_own_report(harness: Harness) -> None:
    """An ID the store refuses would fail again with every try: the position is stored, the other session reports."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            session_id = await add_session(env, "idle")
            refuse_transitions(env)
            for named in ("no-session", session_id):
                await env.enqueue("session_transition", transition(named, "suspended"))
            await env.sync.pusher.drain()
            env.hub.violations = [found for found in env.hub.violations if "session_id" not in found]
            assert "runner.sync resync_failed session_id=no-session error=InvalidTextRepresentation\n" in env.log()
            assert [item["body"]["state"] for item in env.hub.items()] == ["suspended", "suspended", "idle"]
            assert await position(env) == 3

    run(body)


def test_other_rejected_items_raise_their_own_alert(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            env.hub.reject = lambda item: "kind_not_allowed" if item["item_kind"] == "metrics" else None
            await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            log = env.log()
            assert "runner.sync item_rejected origin_seq=1 item_kind=metrics error=kind_not_allowed\n" in log
            assert "runner.alert outbox_item_rejected origin_seq=1 item_kind=metrics error=kind_not_allowed\n" in log
            assert "resync" not in log
            assert env.sync.pusher.rejected == 1

    run(body)


def usage_with_parts() -> dict[str, Any]:
    counts = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    one = {**dict.fromkeys(counts, 1), "thinking_tokens": 0, "cost_micro_usd": 0}
    return {
        "session_id": uuid(),
        "delta": {name: 2 * count for name, count in one.items()},
        "cost_basis": "subscription_equivalent",
        "context_used_tokens": 1,
        "context_window_tokens": 2,
        "last_provider": None,
        "access_origin": "operator",
        "subscription_id": uuid(),
        "at": AT,
        "parts": [{"at": AT, "delta": one}, {"at": AT, "delta": one}],
    }


def run_usage_with_record() -> dict[str, Any]:
    used = usage_with_parts()
    named = ("delta", "cost_basis", "access_origin", "subscription_id", "at")
    return {"placement_id": uuid(), "model": "claude-haiku-4-5", **{name: used[name] for name in named}}


@pytest.mark.parametrize("fails", [False, True], ids=["stored", "store-fails-once"])
@pytest.mark.parametrize(
    ("kind", "newer", "made"),
    [("usage", "parts", usage_with_parts), ("run_usage", "subscription_id", run_usage_with_record)],
    ids=["usage", "run_usage"],
)
def test_usage_a_rolled_back_hub_refuses_for_a_newer_field_goes_once_more_without_it(  # noqa: PLR0917 - the cases
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    fails: bool,
    kind: str,
    newer: str,
    made: Callable[[], dict[str, Any]],
) -> None:
    """The refused item counted nothing, so nothing is counted twice, and the position never goes without it."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            env.hub.reject = lambda item: "request_invalid" if newer in item["body"] else None
            used, enqueue, tries = made(), outbox.enqueue, list[int]()

            async def failing(*args: Any) -> int:
                tries.append(1)
                if fails and len(tries) == 1:
                    raise psycopg.OperationalError("the store is away")
                return await enqueue(*args)

            await env.enqueue(kind, used)
            monkeypatch.setattr(outbox, "enqueue", failing)
            if fails:
                with pytest.raises(psycopg.OperationalError):
                    await env.sync.pusher.drain()
                assert await position(env) == 0
            await env.sync.pusher.drain()
            plain = {name: value for name, value in used.items() if name != newer}
            assert [item["body"] for item in env.hub.items()] == [used, plain]
            assert (await position(env), env.sync.pusher.rejected) == (2, 1)
            assert env.log().count(f"runner.sync {kind}_again ") == 1

    run(body)


class Unconfirmed:
    """The pool of a store whose confirmation of one commit is lost: of the first transaction with a repeated item."""

    def __init__(self, pool: Any) -> None:
        self.pool, self.wrote, self.lost = pool, False, 0

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        async with self.pool.connection() as conn:
            yield conn
        if self.wrote and not self.lost:
            self.lost += 1
            raise psycopg.OperationalError("the connection is gone")


def test_usage_goes_once_more_only_once_when_the_confirmation_of_its_commit_is_lost(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4447: the store has the repeated item and the position, but the runner only sees an error. The next
    try writes neither again, or the hub would count the use twice."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            env.hub.reject = lambda item: "request_invalid" if "parts" in item["body"] else None
            used, enqueue, pusher = usage_with_parts(), outbox.enqueue, env.sync.pusher
            store = Unconfirmed(pusher.pool)

            async def noted(*args: Any) -> int:
                store.wrote = True
                return await enqueue(*args)

            await env.enqueue("usage", used)
            monkeypatch.setattr(outbox, "enqueue", noted)
            monkeypatch.setattr(pusher, "pool", store)
            with pytest.raises(psycopg.OperationalError):
                await pusher.drain()
            assert (store.lost, await position(env)) == (1, 1)
            await pusher.drain()
            plain = {name: value for name, value in used.items() if name != "parts"}
            assert [item["body"] for item in env.hub.items()] == [used, plain]
            assert await position(env) == 2

    run(body)


def test_a_retry_waits_for_the_commit_whose_answer_was_lost(harness: Harness) -> None:
    """Review 2 of #4449: the store still commits the repeated item when the next try begins. That try reads the
    position only after the commit, or it would write the item a second time."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            used, pusher = usage_with_parts(), env.sync.pusher
            plain = {name: value for name, value in used.items() if name != "parts"}
            await env.enqueue("usage", used)
            pusher._acked, pusher._again = 1, [("usage", plain)]
            async with env.pool.connection() as earlier:
                await outbox.order_lock(earlier)
                await outbox.acknowledge(earlier, 1)
                await outbox.enqueue(earlier, pusher.storage_key, "usage", plain)
                retry = asyncio.ensure_future(pusher._store_acked())
                await asyncio.sleep(0.2)
                assert not retry.done()
            assert await retry
            async with env.pool.connection() as conn:
                kept = await (await conn.execute("SELECT origin_seq FROM runner.outbox")).fetchall()
            assert (len(kept), await position(env)) == (2, 1)

    run(body)


def test_only_a_refusal_for_its_form_sends_usage_again() -> None:
    used = usage_with_parts()
    plain = {name: value for name, value in used.items() if name != "parts"}
    assert resync.as_before("usage", used, REFUSED) == [plain]
    assert resync.as_before("usage", plain, REFUSED) == []  # so the answers end
    assert resync.as_before("metrics", used, REFUSED) == []
    for other in ({"status": "ok"}, {"status": "replayed"}, {"status": "rejected", "error": "forbidden"}):
        assert resync.as_before("usage", used, other) == []


def measured_usage() -> dict[str, Any]:
    """`usage_with_parts` with the prompt cache measurement of its two requests."""
    counts = {"cache_read_tokens": 2, "cache_write_tokens": 2, "cache_write_5m_tokens": 2, "cache_write_1h_tokens": 0}
    row = {"gap": "lt5m", "subscription_changed": None, "cache_ttl": "5m", "requests": 2, **counts}
    return {**usage_with_parts(), "cache": [row]}


def without(sent: dict[str, Any], *names: str) -> dict[str, Any]:
    return {name: value for name, value in sent.items() if name not in names}


def test_a_refused_usage_loses_its_newest_field_first() -> None:
    """A hub from before `cache` still takes `parts`, by which it judges the time of every request: only the refusal
    of that form itself takes them away."""
    sent = measured_usage()
    assert resync.as_before("usage", sent, REFUSED) == [without(sent, "cache")]
    assert resync.as_before("usage", without(sent, "cache"), REFUSED) == [without(sent, "cache", "parts")]
    assert resync.as_before("usage", without(sent, "parts"), REFUSED) == [without(sent, "cache", "parts")]
    assert resync.as_before("usage", sent, {"status": "ok"}) == []


@pytest.mark.parametrize("refused", [("cache",), ("cache", "parts")], ids=["before-cache", "before-parts"])
def test_the_sender_walks_back_to_the_form_a_rolled_back_hub_takes(harness: Harness, refused: tuple[str, ...]) -> None:
    """Both rollback levels: a hub from before `cache` gets the item with `parts`, a still older one that form first and
    then the plain one. Every item but the last was refused and counted nothing, so the use counts once."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            env.hub.reject = lambda item: "request_invalid" if any(name in item["body"] for name in refused) else None
            sent = measured_usage()
            forms = [without(sent, *refused[:steps]) for steps in range(len(refused) + 1)]
            await env.enqueue("usage", sent)
            await env.sync.pusher.drain()
            assert [item["body"] for item in env.hub.items()] == forms
            assert [item["origin_seq"] for item in env.hub.items()] == list(range(1, len(forms) + 1))
            assert (await position(env), env.sync.pusher.rejected) == (len(forms), len(refused))
            assert env.log().count("runner.sync usage_again ") == len(refused)
            await env.sync.pusher.drain()
            assert len(env.hub.items()) == len(forms)  # nothing follows an item the hub took

    run(body)


def combined_runtime(**bearer: Any) -> dict[str, Any]:
    """Three measurements of unequal length and share, across a full second."""
    return {
        **bearer,
        "vm_id": VM,
        "vm_kind": "session",
        "cpus": 2,
        "memory_mib": 4096,
        "disk_gib": 30,
        "from": "2026-12-01T12:00:00.250Z",
        "to": "2026-12-01T12:00:15.257Z",
        "runtime_ms": 7504,
        "ticks": [[5003, 2502], [4999, 2499], [5005, 2503]],
    }


@pytest.mark.parametrize("fails", [False, True], ids=["stored", "store-fails-once"])
@pytest.mark.parametrize("session", [True, False], ids=["session", "workgroup"])
def test_a_combined_runtime_item_refused_alone_goes_again_as_an_item_per_tick(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, session: bool, fails: bool
) -> None:
    """A hub that knows `needs` refuses only the item: the refusal charged nothing, so every millisecond follows once,
    behind the items already written, and what is no longer combined is taken. (`test_push_needs`: an older hub.)"""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            env.hub.reject = lambda item: "request_invalid" if "ticks" in item["body"] else None
            bearer = {"session_id": uuid()} if session else {"bearer_kind": "workgroup", "wg_id": uuid()}
            sent, enqueue, tries = combined_runtime(**bearer), outbox.enqueue, list[int]()

            async def failing(*args: Any) -> int:
                tries.append(1)
                if fails and len(tries) == 2:  # the first of the three is written, but never without the others
                    raise psycopg.OperationalError("the store is away")
                return await enqueue(*args)

            await env.enqueue("runtime", sent)
            await env.enqueue("metrics", METRICS)
            monkeypatch.setattr(outbox, "enqueue", failing)
            if fails:
                with pytest.raises(psycopg.OperationalError):
                    await env.sync.pusher.drain()
                assert await position(env) == 0
            await env.sync.pusher.drain()
            alone = {name: value for name, value in sent.items() if name != "ticks"}
            spans = [
                ("2026-12-01T12:00:00.250Z", "2026-12-01T12:00:05.253Z", 2502),
                ("2026-12-01T12:00:05.253Z", "2026-12-01T12:00:10.252Z", 2499),
                ("2026-12-01T12:00:10.252Z", "2026-12-01T12:00:15.257Z", 2503),
            ]
            parts = [alone | {"from": begin, "to": end, "runtime_ms": share} for begin, end, share in spans]
            assert [item["body"] for item in env.hub.items()] == [sent, METRICS, *parts]
            assert (await position(env), env.sync.pusher.rejected) == (5, 1)
            assert env.log().count("runner.sync runtime_again ") == 3

    run(body)


def test_a_runtime_item_of_one_measurement_is_never_repeated() -> None:
    sent = combined_runtime(session_id=uuid())
    parts = resync.as_before("runtime", sent, REFUSED)
    assert sum(part["runtime_ms"] for part in parts) == sent["runtime_ms"]
    assert all(resync.as_before("runtime", part, REFUSED) == [] for part in parts)
    for other in ({"status": "ok"}, {"status": "replayed"}, {"status": "rejected", "error": "forbidden"}):
        assert resync.as_before("runtime", sent, other) == []


def test_states_in_log_lines_come_from_the_closed_list() -> None:
    assert push._state("resuming") == "resuming"
    assert push._state("dancing") == "unknown"
    assert push._state(None) == "unknown"


def test_the_full_state_names_null_only_to_a_hub_that_takes_it(harness: Harness) -> None:
    """A session on its program's default model, refused for another reason than a null: a hub that sends
    `transition_resets` gets null for the model, an older hub gets the report without the field."""

    async def body() -> None:
        async with harness.env() as env:
            session_id = await add_session(env, "idle", model_access="api_key", model_id=None)
            refused = transition(session_id, "working", model_access="api_key")
            async with env.pool.connection() as conn:
                taken = await resync.body(conn, refused, REFUSED, env.wall(), True)
                older = await resync.body(conn, refused, REFUSED, env.wall())
            assert older is not None
            assert taken == {**older, "model_id": None}  # no golden image yet, so no version is known
            assert not set(resync.RESET_FIELDS) & set(older)
            assert (older["state"], older["model_access"], older["resync"]) == ("idle", "api_key", True)

    run(body)


def fields_of(subscription_kind: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """What a session on its program's default model reports, and what of it a hub that takes no null gets: the first
    program always has a version, a further one none while the golden image names none for it."""
    further = subscription_kind != SUBSCRIPTIONS[0].kind
    known = {"model_access": "subscription", **({} if further else {"agent_version": "2.1.330"})}
    return {**known, "model_id": None, **({"agent_version": None} if further else {})}, known


async def on_its_golden(env: Env, subscription_kind: str, state: str) -> str:
    """A session of the kind on its program's default model, in a VM whose golden image has the versions of
    `fields_of`: one for the first program, none for a further one."""
    async with env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, state)"
            " VALUES ('g-1', 'golden-1', '2.1.330', '0.1.0', 'sha256:x', 'ready') ON CONFLICT DO NOTHING"
        )
        await conn.execute(
            "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
            " VALUES (%s, 'vm-1', 'g-1', 'running', 'x', 1, 1024) ON CONFLICT DO NOTHING",
            (VM,),
        )
    program = BY_KIND[subscription_kind].program
    return await add_session(env, state, vm_id=VM, model_access="subscription", agent_program=program)


async def position(env: Env) -> int | None:
    """The position the hub acknowledged, as stored."""
    async with env.pool.connection() as conn:
        return await outbox.pushed_origin_seq(conn)


def restarted(env: Env) -> push.Pusher:
    """The push loop of a new process on the same store: nothing the old one kept in memory is left."""
    old = env.sync.pusher
    fresh = push.Pusher(
        pool=env.pool,
        client=old.client,
        storage_key=old.storage_key,
        sealer=old.sealer,
        log=old.log,
        clock=env.clock,
        sleep=env.clock.sleep,
        wall=env.wall,
        hedge_min=None,
    )
    fresh.transition_resets = old.transition_resets
    return fresh


async def rolled_back(env: Env, *, refuse_steps: bool = False, known: bool = False) -> None:
    """The hub said that it takes null and was rolled back since: it refuses every transition with a null, and the
    device has not read its device state yet. `refuse_steps`: also every transition that is no full-state report.
    `known`: the position is known already."""
    if not known:
        await adopt(env)
    env.sync.take({resync.RESETS: True})

    def reject(item: dict[str, Any]) -> str | None:
        sent = item["body"]
        null = any(name in sent and sent[name] is None for name in resync.RESET_FIELDS)
        return "request_invalid" if null or (refuse_steps and not sent.get("resync")) else None

    env.hub.reject = reject


def set_nulls_aside(env: Env) -> None:
    """These tests send the null on purpose: the contract of a hub that does not take it names it, and nothing else."""
    env.hub.violations = [
        found for found in env.hub.violations if not any(f"/{name}'" in found for name in resync.RESET_FIELDS)
    ]


@each_kind()
@pytest.mark.parametrize("state", ["stopped", "failed", "idle"])
def test_a_refused_null_goes_again_without_it_before_the_next_device_state(
    harness: Harness, subscription_kind: str, state: str
) -> None:
    """A hub rolled back to one that takes no null refuses the whole transition. A final one is never reported by
    anything else, so without its repetition the hub would keep the session open for good; a live session's full state
    goes without the null as well, although the device still believes that the hub takes it."""
    report = {} if state in resync.FINAL else {"resync": True}
    sent, known = fields_of(subscription_kind)

    async def body() -> None:
        async with harness.env() as env:
            await rolled_back(env)
            session_id = await add_session(env, state, vm_id=VM, model_access="subscription")
            reason = "agent_exited" if state == "failed" else None
            await env.enqueue("session_transition", transition(session_id, state, reason, vm_id=VM, **sent))
            await env.sync.pusher.drain()
            set_nulls_aside(env)
            assert env.sync.transition_resets is True
            assert [item["body"] for item in env.hub.items()] == [
                transition(session_id, state, reason, vm_id=VM, **sent),
                transition(session_id, state, reason, vm_id=VM, **known, **report),
            ]
            assert env.sync.pusher.rejected == 1

    run(body)


@each_kind()
def test_a_refused_null_of_a_session_that_moved_on_is_followed_by_its_current_state(
    harness: Harness, subscription_kind: str
) -> None:
    """The old state is not repeated behind a newer one: the current state goes, without a null; a session that ended
    meanwhile reports nothing for it, since its final transition is in the outbox already."""
    sent, known = fields_of(subscription_kind)

    async def body() -> None:
        async with harness.env() as env:
            await rolled_back(env)
            live = await on_its_golden(env, subscription_kind, "idle")
            ended = await on_its_golden(env, subscription_kind, "stopped")
            for session_id in (live, ended):
                await env.enqueue("session_transition", transition(session_id, "working", **sent))
            await env.sync.pusher.drain()
            set_nulls_aside(env)
            now = {"at": resync.time_text(env.wall()), "vm_id": VM, "resync": True}
            (_first, _second, report) = [item["body"] for item in env.hub.items()]
            assert report == {**transition(live, "idle"), **known, **now}
            assert f"runner.sync resync_skipped session_id={ended}\n" in env.log()

    run(body)


@each_kind()
def test_the_final_state_goes_again_when_an_earlier_one_was_refused_in_the_same_push(
    harness: Harness, subscription_kind: str
) -> None:
    """`working` and `stopped` of one session wait together and are both refused for a null: the one answer a session
    gets in a push is for the later body, so the hub learns that it ended and hears nothing of the older state."""
    sent, known = fields_of(subscription_kind)

    async def body() -> None:
        async with harness.env() as env:
            await rolled_back(env)
            session_id = await add_session(env, "stopped", model_access="subscription")
            for state in ("working", "stopped"):
                await env.enqueue("session_transition", transition(session_id, state, **sent))
            outcome = await env.sync.pusher.push_once()
            assert (outcome.sent, env.sync.pusher.rejected) == (2, 2)  # one push held both
            await env.sync.pusher.drain()
            set_nulls_aside(env)
            assert [item["body"] for item in env.hub.items()] == [
                transition(session_id, "working", **sent),
                transition(session_id, "stopped", **sent),
                transition(session_id, "stopped", **known),
            ]
            assert env.sync.pusher.rejected == 2

    run(body)


def test_a_refused_report_that_named_null_goes_once_more_without_it(harness: Harness) -> None:
    """The refused step named no null, but the full state that follows does: it is refused in turn and goes again
    without the null, still as a full-state report. That one is not repeated when the hub refuses it too."""

    async def body() -> None:
        async with harness.env() as env:
            await rolled_back(env, refuse_steps=True)
            session_id = await add_session(env, "idle", model_access="subscription", model_id=None)
            await env.enqueue("session_transition", transition(session_id, "working"))
            await env.sync.pusher.drain()
            set_nulls_aside(env)
            (_step, report, again) = [item["body"] for item in env.hub.items()]
            assert (report["model_id"], report["resync"]) == (None, True)
            assert again == {name: value for name, value in report.items() if name != "model_id"}
            async with env.pool.connection() as conn:
                assert await resync.body(conn, again, REFUSED, env.wall(), True) is None

    run(body)


def test_a_refused_body_without_a_session_id_has_nothing_to_report() -> None:
    async def body() -> None:
        assert await resync.body(None, {"state": "idle"}, REFUSED, 0.0) is None  # type: ignore[arg-type]

    run(body)


ENDS = pytest.mark.parametrize(("state", "reason"), [("stopped", None), ("failed", "agent_exited")])


@each_kind()
@ENDS
@pytest.mark.parametrize("accepts", [False, True], ids=["refusing-hub", "accepting-hub"])
def test_a_final_state_whose_answer_was_lost_goes_once_more_without_the_null(
    harness: Harness, subscription_kind: str, state: str, reason: str | None, accepts: bool
) -> None:
    """The resent item is answered `replayed`, which does not say whether the hub refused it. The same end follows
    once, without the null and without `resync`: a hub that refused the first one learns of the end, one that took it
    is told the state it has. Neither is asked a third time."""
    sent, known = fields_of(subscription_kind)

    async def body() -> None:
        async with harness.env() as env:
            await rolled_back(env)
            if accepts:
                env.hub.reject = lambda item: None
            session_id = await on_its_golden(env, subscription_kind, state)
            await env.enqueue("session_transition", transition(session_id, state, reason, vm_id=VM, **sent))
            env.hub.tamper = ["unsigned"]  # the hub stored the item, its answer does not arrive
            with pytest.raises(HubTransportError):
                await env.sync.pusher.drain()
            await env.sync.pusher.drain()
            await env.sync.pusher.drain()
            set_nulls_aside(env)
            assert [item["body"] for item in env.hub.items()] == [
                transition(session_id, state, reason, vm_id=VM, **sent),
                transition(session_id, state, reason, vm_id=VM, **known),
            ]
            assert env.sync.pusher.rejected == 0  # the refusal itself never arrived

    run(body)


@each_kind()
@pytest.mark.parametrize("moved", [False, True], ids=["same-state", "moved-on"])
def test_a_live_state_whose_answer_was_lost_is_followed_by_the_present_one(
    harness: Harness, subscription_kind: str, moved: bool
) -> None:
    """While the session is there, its reason and time go again: a hub that refused the first one knows neither."""
    sent, known = fields_of(subscription_kind)

    async def body() -> None:
        async with harness.env() as env:
            await rolled_back(env)
            session_id = await on_its_golden(env, subscription_kind, "idle" if moved else "suspended")
            await env.enqueue("session_transition", transition(session_id, "suspended", "credit_exhausted", **sent))
            env.hub.tamper = ["unsigned"]
            with pytest.raises(HubTransportError):
                await env.sync.pusher.drain()
            await env.sync.pusher.drain()
            set_nulls_aside(env)
            (_lost, report) = [item["body"] for item in env.hub.items()]
            told = {"at": resync.time_text(env.wall())} if moved else {"reason": "credit_exhausted"}
            expected = transition(session_id, "idle" if moved else "suspended")
            assert report == {**expected, **known, **told, "vm_id": VM, "resync": True}

    run(body)


@each_kind()
@pytest.mark.parametrize("named", [False, True], ids=["schema", "state-machine"])
def test_the_stopping_of_a_cut_session_goes_again_in_its_own_form(
    harness: Harness, subscription_kind: str, named: bool
) -> None:
    """A cut (ADR-631) names its prompt and never a `resync`, which the contract refuses beside it. Refused by the
    state machine it is not repeated: only a session that is ending refuses it."""
    sent, known = fields_of(subscription_kind)
    cut = {"cut": True, "prompt_event_id": uuid(), "vm_id": VM}

    async def body() -> None:
        async with harness.env() as env:
            await rolled_back(env)
            env.hub.hub_state = lambda item: "stopped" if named else None
            session_id = await on_its_golden(env, subscription_kind, "stopping")
            await env.enqueue("session_transition", transition(session_id, "stopping", "device_short", **sent, **cut))
            await env.sync.pusher.drain()
            set_nulls_aside(env)
            again = [] if named else [transition(session_id, "stopping", "device_short", **known, **cut)]
            assert [item["body"] for item in env.hub.items()][1:] == again

    run(body)


def test_a_replayed_transition_without_a_null_is_followed_by_nothing(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            session_id = await add_session(env, "stopped")
            await env.enqueue("session_transition", transition(session_id, "stopped"))
            env.hub.tamper = ["unsigned"]
            with pytest.raises(HubTransportError):
                await env.sync.pusher.drain()
            await env.sync.pusher.drain()
            assert (len(env.hub.items()), await position(env)) == (1, 1)
            assert "resync" not in env.log()

    run(body)


@each_kind()
@ENDS
@pytest.mark.parametrize("restart", [False, True], ids=["same-process", "restarted"])
def test_the_acknowledgement_is_never_stored_without_the_final_state_that_follows(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    *,
    subscription_kind: str,
    state: str,
    reason: str | None,
    restart: bool,
) -> None:
    """The store fails between the two: neither is stored. The same process stores both with its next push; a new one
    sends the item again and takes the way of a lost answer."""
    sent, known = fields_of(subscription_kind)

    async def failing(*_args: Any, **_options: Any) -> int:
        raise psycopg.OperationalError("store gone")

    async def body() -> None:
        async with harness.env() as env:
            await rolled_back(env)
            session_id = await on_its_golden(env, subscription_kind, state)
            await env.enqueue("session_transition", transition(session_id, state, reason, vm_id=VM, **sent))
            with monkeypatch.context() as patch:
                patch.setattr(outbox, "enqueue", failing)
                with pytest.raises(psycopg.OperationalError):
                    await env.sync.pusher.drain()
            assert await position(env) == 0
            await (restarted(env) if restart else env.sync.pusher).drain()
            set_nulls_aside(env)
            assert [item["body"] for item in env.hub.items()] == [
                transition(session_id, state, reason, vm_id=VM, **sent),
                transition(session_id, state, reason, vm_id=VM, **known),
            ]
            assert await position(env) == 2

    run(body)


@each_kind()
def test_a_later_refusal_does_not_replace_the_final_state(harness: Harness, subscription_kind: str) -> None:
    """Behind the end waits another item of the session, refused by the state machine in the same push."""
    sent, known = fields_of(subscription_kind)

    async def body() -> None:
        async with harness.env() as env:
            await rolled_back(env)
            env.hub.reject = lambda item: "request_invalid" if item["origin_seq"] < 3 else None
            env.hub.hub_state = lambda item: "working" if item["origin_seq"] == 2 else None
            session_id = await on_its_golden(env, subscription_kind, "stopped")
            await env.enqueue("session_transition", transition(session_id, "stopped", **sent))
            await env.enqueue("session_transition", transition(session_id, "stopped"))
            await env.sync.pusher.drain()
            set_nulls_aside(env)
            assert [item["body"] for item in env.hub.items()][2:] == [transition(session_id, "stopped", **known)]

    run(body)


@each_kind()
@pytest.mark.parametrize("moved", [False, True], ids=["same-state", "moved-on"])
@pytest.mark.parametrize("takes_null", [True, False], ids=["null-taken", "older-hub"])
def test_a_refusal_by_the_state_machine_keeps_the_resets_and_takes_the_present_version(
    harness: Harness, subscription_kind: str, moved: bool, takes_null: bool
) -> None:
    """The hub names its state, so it read the body: null stays "none any more". The refused transition still named a
    model and a version the session no longer has; the report names what the session has now, and to a hub that takes no
    null it leaves out what the session has none of instead of repeating the old one."""
    named, known = fields_of(subscription_kind)
    present = named if takes_null else known
    old = {"model_access": "subscription", "model_id": "model-before", "agent_version": "0.9.0"}

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            env.sync.take({resync.RESETS: takes_null})
            refuse_transitions(env)
            session_id = await on_its_golden(env, subscription_kind, "idle" if moved else "suspended")
            await env.enqueue("session_transition", transition(session_id, "suspended", "credit_exhausted", **old))
            await env.sync.pusher.drain()
            (_refused, report) = [item["body"] for item in env.hub.items()]
            told = {"at": resync.time_text(env.wall())} if moved else {"reason": "credit_exhausted"}
            expected = transition(session_id, "idle" if moved else "suspended")
            assert report == {**expected, **present, **told, "vm_id": VM, "resync": True}

    run(body)


@each_kind()
def test_a_null_the_state_machine_refused_with_goes_again_as_null(harness: Harness, subscription_kind: str) -> None:
    present, _known = fields_of(subscription_kind)

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            env.sync.take({resync.RESETS: True})
            refuse_transitions(env)
            live = await on_its_golden(env, subscription_kind, "suspended")
            ended = await on_its_golden(env, subscription_kind, "stopped")
            await env.enqueue("session_transition", transition(live, "suspended", **present))
            await env.enqueue("session_transition", transition(ended, "stopped", **present))
            await env.sync.pusher.drain()
            (_first, _second, report) = [item["body"] for item in env.hub.items()]
            assert report == {**transition(live, "suspended"), **present, "vm_id": VM, "resync": True}
            assert f"runner.sync resync_skipped session_id={ended}\n" in env.log()  # the hub ended it itself

    run(body)
