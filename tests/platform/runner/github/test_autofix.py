"""U-RUN-github ADR-1088 Part B: the device's part of the hub's order "fix merge conflicts" as priority 1 - delivery
only (`agent_runner.github.autofix`): the hub's orders fetched (`GET /v1/device/fix-orders`, the hint
`fix_order_now`), the hub's text handed unchanged with `first` in an idle, working, starting and suspended session
without yielding to a person's waiting prompt, the hub's hold (`hold_s`) and re-hand time (`rehand_after_s`) on the
platform prompt, the outcomes `handed`, `taken`, `lost` and `refused` (an older guest without `first` fails visibly),
the sealed chat event `pr.fix_instruction`, and no notice of the conflict watch while an order is open
(`auto_fix.open`, `agent_runner.github.watch`); against a hub double, a guest double that records `first`, a GitHub
double that fails on any call and a real PostgreSQL.

Red on the old state: the device read GitHub for the hub (the facts, a re-read before every hand-over), sealed a step,
built the text itself and re-handed and held by its own times (`REHAND_S`, `TYPED_RETRY_S`).
"""

from __future__ import annotations

import asyncio
import io
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner.billing import pause
from agent_runner.errors import RunnerError
from agent_runner.github import autofix, events, fix_instruction, hints, watch
from agent_runner.github.client import GitHubClient
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.orchestrator import gate
from agent_runner.prompts import speaker
from agent_runner.sessions import records
from agent_runner.sync import outbox
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..operations.kit import TASK
from .conftest import REPO
from .run10_kit import R10, MockDouble, run10
from .test_merge_base import APP, advance, world
from .test_watch import NOTICE, Hub, also_assign, assign, checked_out, conflicting, with_hub
from .watch_kit import SIGNED, Deliverer, PromptGuest, state

ORDER = "01a27394-0000-7000-8000-000000000001"
PROMPT = "01a27394-0000-7000-8000-0000000000f1"
HEAD, BASE = "a" * 40, "b" * 40
TEXT = fix_instruction.ordered(REPO, 1, base_ref="main", base_sha=BASE, head_sha=HEAD, order_id=ORDER)
"""The text the hub built (the device builds none and hands it unchanged)."""
OTHER_TASK = "01930005-0000-7000-8000-0000000000dd"
CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"


@dataclass
class FirstGuest(PromptGuest):
    """The run10 guest that takes prompts and records `first`; `refuse` makes it refuse the next `first` prompts."""

    firsts: list[bool] = field(default_factory=list)
    refuse: list[Exception] = field(default_factory=list)

    async def register_prompt(
        self,
        sid: str,
        prompt_id: str,
        text: str,
        speaker: str | None = None,
        *,
        first: bool = False,
        shared: bool = False,
    ) -> None:
        if first and self.refuse:
            raise self.refuse.pop(0)
        await super().register_prompt(sid, prompt_id, text, speaker, shared=shared)
        self.firsts.append(first)


@dataclass
class OrderHub:
    """The hub's two device routes of the orders: the list it hands out and every outcome it is told."""

    orders: list[Any] = field(default_factory=list)
    told: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    fail: list[Exception] = field(default_factory=list)
    """Raised by the next fetches."""
    post_fail: list[Exception] = field(default_factory=list)
    """Raised by the next reports."""
    answer: Any = None

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        if method == "GET":
            if self.fail:
                raise self.fail.pop(0)
            assert path == autofix.TARGET
            return {"orders": self.orders} if self.answer is None else self.answer
        assert method == "POST"
        assert path.startswith(autofix.TARGET + "/")
        if self.post_fail:
            raise self.post_fail.pop(0)
        self.told.append((path.rsplit("/", 1)[1], body))
        return {"state": body["outcome"]}


def with_orders(monkeypatch: pytest.MonkeyPatch, hub: OrderHub | None) -> None:
    monkeypatch.setattr(autofix, "runtime", lambda _context: None if hub is None else SimpleNamespace(client=hub))


def no_github(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A GitHub double that fails on any call: every client the device would build is recorded and refused."""
    calls: list[str] = []

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        calls.append("client")
        raise AssertionError("the delivery of a fix order reads nothing of GitHub")

    monkeypatch.setattr(GitHubClient, "__init__", refuse)
    return calls


def order(sid: str, **changes: Any) -> dict[str, Any]:
    """An order as the hub sends it (ADR-1088 section 13)."""
    found: dict[str, Any] = {
        "id": ORDER,
        "task_id": TASK,
        "session_id": sid,
        "priority": 1,
        "prompt_id": PROMPT,
        "text": TEXT,
        "chat": {"repo": REPO, "number": 1, "head_sha": HEAD, "base_ref": "main", "base_sha": BASE},
        "rehand_after_s": 600,
        "hold_s": 900,
    }
    return {**found, **changes}


def guest_of(tmp_path: Path) -> FirstGuest:
    return FirstGuest(root=tmp_path / "guest")


async def platform_rows(r: R10) -> list[tuple[Any, ...]]:
    async with r.ok.env.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT prompt_id::text, session_id::text, cause, priority, actor_id, accepted_at IS NOT NULL,"
            " extract(epoch FROM hold_until - handed_at)::int FROM runner.platform_prompt ORDER BY created_at"
        )
        return list(await cur.fetchall())


async def age(r: R10, seconds: int) -> None:
    """The order's last hand-over was `seconds` ago."""
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "UPDATE runner.platform_prompt SET handed_at = now() - make_interval(secs => %s),"
            " hold_until = now() - make_interval(secs => %s) + make_interval(secs => 900)",
            (seconds, seconds),
        )


async def accept(r: R10) -> None:
    async with r.ok.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.platform_prompt SET accepted_at = now() WHERE accepted_at IS NULL")


async def chat_events(r: R10) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    since = datetime.now(UTC) - timedelta(hours=1)
    async with r.ok.env.pool.connection() as conn:
        async for draft in outbox.event_drafts(conn, r.ok.kit.session_env.storage_key, since):
            if draft["header"]["kind"] == autofix.EVENT:
                found.append(draft)
    return found


def fixes(files: FirstGuest) -> list[tuple[str, str, str, str | None]]:
    return [prompt for prompt in files.prompts if prompt[3] == autofix.LINE]


def told(hub: OrderHub, outcome: str, sid: str, code: str | None = None) -> tuple[str, dict[str, Any]]:
    return (ORDER, {"outcome": outcome, "session_id": sid, "code": code})


async def ready(r: R10, session_state: str = "idle") -> tuple[str, Deliverer]:
    sid = await r.session()
    await state(r, sid, session_state)
    return sid, Deliverer(r.ok.kit.session_env)


@pytest.mark.parametrize("session_state", ["idle", "working", "agent_starting", "suspended"])
def test_the_order_is_handed_as_priority_1_with_the_hubs_text_hold_and_chat_and_reported_taken(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_state: str
) -> None:
    """Section 6: the hub's text goes to the guest unchanged with `first` - also while a person's prompt waits for the
    session (priority 1 does not yield) and for a suspended session (resumed) -, its platform prompt is the platform's
    (no person) with priority 1 and exactly the hub's hold, the chat event names pull request, head and base once,
    `handed` is reported once and `taken` once the agent took it. Nothing of GitHub is read."""
    hub = OrderHub()
    with_orders(monkeypatch, hub)
    files = guest_of(tmp_path)
    calls = no_github(monkeypatch)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r, session_state)
        hub.orders = [order(sid)]
        deliverer.wanted.add(sid)  # a person's prompt waits for the session
        assert await autofix.run_once(deliverer) == 1
        [(to, prompt_id, text, _line)] = fixes(files)
        assert (to, prompt_id, text) == (sid, PROMPT, TEXT)
        assert files.firsts == [True]
        assert await platform_rows(r) == [(PROMPT, sid, "fix_order", 1, None, False, 900)]
        assert deliverer.resumed == ([sid] if session_state == "suspended" else [])
        assert hub.told == [told(hub, "handed", sid)]
        [event] = await chat_events(r)
        assert (event["header"]["session"], event["header"]["task"]) == (sid, TASK)
        assert event["body"] == {
            "order_id": ORDER,
            "repo": REPO,
            "number": 1,
            "head_sha": HEAD,
            "base_ref": "main",
            "base_sha": BASE,
            "instruction_version": 3,
            "priority": 1,
            "session_id": sid,
        }
        await state(r, sid, "idle")
        await autofix.run_once(deliverer)  # held by the guest: not handed again, nothing told twice
        assert len(fixes(files)) == 1
        assert hub.told == [told(hub, "handed", sid)]
        await accept(r)
        await autofix.run_once(deliverer)
        await autofix.run_once(deliverer)
        assert hub.told == [told(hub, "handed", sid), told(hub, "taken", sid)]
        assert len(await chat_events(r)) == 1
        assert calls == []

    run10(store_dsn, MockDouble(), tmp_path, body, guest=files, extra=SIGNED)


def test_an_order_waits_while_the_orchestrators_tools_are_not_back(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`orchestrator.gate`: the order is not handed, holds no prompt of a person and is told to nobody; the next round
    hands it once, with the line the gate answers."""
    hub = OrderHub()
    with_orders(monkeypatch, hub)
    files = guest_of(tmp_path)
    held = [True]

    async def passed(_env: Any, session_id: str, vm_id: str, prompt_id: str, line: str, limit: int) -> str:
        assert (prompt_id, limit) == (PROMPT, speaker.MAX_LENGTH)
        if held:
            raise RunnerError(gate.RESTORING)
        return line

    monkeypatch.setattr(gate, "passed", passed)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        hub.orders = [order(sid)]
        await autofix.run_once(deliverer)
        assert fixes(files) == []
        # the row written ahead of the hand-over stays, released: no priority over a person's prompt and not handed
        assert await platform_rows(r) == [(PROMPT, sid, "fix_order", None, None, False, None)]
        assert (hub.told, await chat_events(r)) == ([], [])
        held.clear()
        await autofix.run_once(deliverer)
        await autofix.run_once(deliverer)
        assert [prompt[:3] for prompt in fixes(files)] == [(sid, PROMPT, TEXT)]
        assert hub.told == [told(hub, "handed", sid)]
        assert len(await chat_events(r)) == 1

    run10(store_dsn, MockDouble(), tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize("ended", ["stopping", "stopped", "failed"])
def test_a_session_that_ends_before_taking_the_order_reports_it_lost(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ended: str
) -> None:
    """Section 6: an ended session is handed nothing and the order is `lost` (the hub wakes the task); one handed and
    not taken before the session ended is `lost` too."""
    hub = OrderHub()
    with_orders(monkeypatch, hub)
    files = guest_of(tmp_path)
    no_github(monkeypatch)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r, ended)
        hub.orders = [order(sid)]
        await autofix.run_once(deliverer)
        assert fixes(files) == []
        assert await platform_rows(r) == []
        assert hub.told == [told(hub, "lost", sid)]
        other = await r.session(2)
        await state(r, other, "working")
        hub.orders = [order(other, id=ORDER, prompt_id="01a27394-0000-7000-8000-0000000000f2")]
        await autofix.run_once(deliverer)
        await state(r, other, ended)
        await autofix.run_once(deliverer)
        assert hub.told[1:] == [told(hub, "handed", other), told(hub, "lost", other)]

    run10(store_dsn, MockDouble(), tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize(
    "case",
    [
        (GuestRefused("prompts", 400, "request_invalid"), "guest_unsupported"),
        (GuestRefused("prompts", 409, "state_conflict"), "state_conflict"),
    ],
)
def test_a_guest_that_refuses_the_order_fails_it_visibly_and_an_unreachable_one_is_tried_again(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: tuple[Exception, str]
) -> None:
    """An older guest without `first` refuses the field: the order is never handed without its priority, it is
    reported `refused` with `guest_unsupported` and logged, and its row holds no person's prompt. A guest that cannot
    be reached reports nothing, holds nothing and gets the order with the next fetch; the chat event follows the first
    hand-over that reached the guest."""
    refusal, code = case
    hub = OrderHub()
    with_orders(monkeypatch, hub)
    files = guest_of(tmp_path)
    files.refuse = [GuestUnreachable("prompts"), refusal]
    no_github(monkeypatch)
    lines: list[str] = []

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r, "working")
        env = r.ok.kit.session_env
        monkeypatch.setattr(env, "log", lines.append)
        hub.orders = [order(sid)]
        await autofix.run_once(deliverer)  # unreachable: nothing told, nothing held
        assert hub.told == []
        assert [row[3] for row in await platform_rows(r)] == [None]
        assert any("autofix hand_failed" in line for line in lines)
        await autofix.run_once(deliverer)
        assert hub.told == [told(hub, "refused", sid, code)]
        assert [row[3] for row in await platform_rows(r)] == [None]
        assert any(f"autofix refused session_id={sid}" in line and f"code={code}" in line for line in lines)
        await autofix.run_once(deliverer)  # kept: never handed again while the hub lists the order
        assert hub.told == [told(hub, "refused", sid, code)]
        assert fixes(files) == []
        assert files.refuse == []
        assert await chat_events(r) == []
        # another order whose first hand-over failed: the chat event comes with the one that reached the guest
        second = "01a27394-0000-7000-8000-000000000002"
        files.refuse = [GuestUnreachable("prompts")]
        hub.orders = [order(sid, id=second, prompt_id="01a27394-0000-7000-8000-0000000000f2")]
        await autofix.run_once(deliverer)
        await autofix.run_once(deliverer)
        assert len(fixes(files)) == 1
        assert [event["body"]["order_id"] for event in await chat_events(r)] == [second]
        assert autofix.memory(env.context).refused == {}  # the hub no longer lists the refused order

    run10(store_dsn, MockDouble(), tmp_path, body, guest=files, extra=SIGNED)


def test_the_order_is_handed_again_only_after_the_hubs_rehand_time_and_only_to_an_idle_session(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`rehand_after_s` is the hub's: an order an idle or suspended session left untaken is handed again under the same
    prompt ID once its last hand-over is that old - after 10 s for an order of 5 s, not after 700 s (beyond the device's
    former 600 s) for one of an hour; a working session's guest keeps it. No second chat event."""
    hub = OrderHub()
    with_orders(monkeypatch, hub)
    files = guest_of(tmp_path)
    no_github(monkeypatch)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        hub.orders = [order(sid, rehand_after_s=3600)]
        await autofix.run_once(deliverer)
        await age(r, 700)
        await autofix.run_once(deliverer)
        assert len(fixes(files)) == 1
        hub.orders = [order(sid, rehand_after_s=5)]
        await age(r, 10)
        await state(r, sid, "working")
        await autofix.run_once(deliverer)
        assert len(fixes(files)) == 1
        await state(r, sid, "idle")
        await autofix.run_once(deliverer)
        assert [prompt[1] for prompt in fixes(files)] == [PROMPT, PROMPT]
        assert [row[6] for row in await platform_rows(r)] == [900]  # the hold starts anew with the hand-over
        assert len(await chat_events(r)) == 1
        assert hub.told == [told(hub, "handed", sid)]

    run10(store_dsn, MockDouble(), tmp_path, body, guest=files, extra=SIGNED)


def test_an_order_waits_for_a_pause_a_start_and_a_resume_and_is_never_handed_elsewhere(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A credit or model pause holds the hand-over as it holds a person's prompt, and so does a continuation the
    platform still owes after a refusal of the model provider; a session in a start state before the
    agent came up, or a suspended one that cannot be resumed now, waits; a handed order of a session in such a state is
    still `handed`. An order of a session this device does not run, of another task or of a subagent hands nothing."""
    hub = OrderHub()
    with_orders(monkeypatch, hub)
    files = guest_of(tmp_path)
    no_github(monkeypatch)
    lines: list[str] = []

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        env = r.ok.kit.session_env
        monkeypatch.setattr(env, "log", lines.append)
        hub.orders = [order(sid)]
        monkeypatch.setattr(pause, "deferred", lambda _env, _session: True)
        await autofix.run_once(deliverer)
        monkeypatch.setattr(pause, "deferred", lambda _env, _session: False)
        async with r.ok.env.pool.connection() as conn:  # the model provider refused its last turn (`model.retry`)
            await conn.execute(
                "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, due_at)"
                " VALUES (%s, 'rate_limit', now(), now())",
                (sid,),
            )
        await autofix.run_once(deliverer)
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.turn_retry")
        deliverer.answer = "retry"
        for waiting in ("vm_ready", "suspended"):
            await state(r, sid, waiting)
            await autofix.run_once(deliverer)
        assert (await platform_rows(r), hub.told, fixes(files)) == ([], [], [])
        deliverer.answer = "resumed"
        await state(r, sid, "idle")
        await autofix.run_once(deliverer)
        await state(r, sid, "vm_ready")
        await age(r, 3600)
        await autofix.run_once(deliverer)
        await state(r, sid, "idle")  # due again, but a pause holds the re-hand: still handed
        monkeypatch.setattr(pause, "deferred", lambda _env, _session: True)
        await autofix.run_once(deliverer)
        monkeypatch.setattr(pause, "deferred", lambda _env, _session: False)
        assert hub.told == [told(hub, "handed", sid)]
        assert len(fixes(files)) == 1
        stranger = "01930005-0000-7000-8000-0000000000ee"
        sub = await r.session(2)
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET depth = 1 WHERE id = %s", (sub,))
        others = [
            order(stranger, id="01a27394-0000-7000-8000-000000000003"),
            order(sid, id="01a27394-0000-7000-8000-000000000004", task_id=OTHER_TASK),
            order(sub, id="01a27394-0000-7000-8000-000000000005"),
        ]
        hub.orders = others
        await autofix.run_once(deliverer)
        assert len(fixes(files)) == 1
        assert hub.told == [told(hub, "handed", sid)]
        assert sum("autofix order_elsewhere" in line for line in lines) == 3

    run10(store_dsn, MockDouble(), tmp_path, body, guest=files, extra=SIGNED)


def test_a_prompt_id_another_session_holds_is_refused_and_a_failing_order_ends_only_itself(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = OrderHub()
    with_orders(monkeypatch, hub)
    files = guest_of(tmp_path)
    no_github(monkeypatch)
    lines: list[str] = []

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        other = await r.session(2)
        await state(r, other, "idle")
        env = r.ok.kit.session_env
        monkeypatch.setattr(env, "log", lines.append)
        hub.orders = [order(sid)]
        await autofix.run_once(deliverer)
        second = "01a27394-0000-7000-8000-000000000002"
        hub.orders = [order(sid), order(other, id=second)]  # the hub's prompt ID of the first session again
        await autofix.run_once(deliverer)
        assert hub.told[-1] == (second, {"outcome": "refused", "session_id": other, "code": autofix.REUSED})
        assert len(fixes(files)) == 1

        real = autofix.deliver

        async def broken(deliverer: Any, found: autofix.Order) -> Any:
            if found.id == second:
                raise RuntimeError("store gone")
            return await real(deliverer, found)

        monkeypatch.setattr(autofix, "deliver", broken)
        await accept(r)
        await autofix.run_once(deliverer)
        assert any(f"autofix order_failed order_id={second} error=RuntimeError" in line for line in lines)
        assert hub.told[-1] == told(hub, "taken", sid)

    run10(store_dsn, MockDouble(), tmp_path, body, guest=files, extra=SIGNED)


def test_a_session_that_ended_or_lost_its_vm_while_waiting_for_the_lock_is_handed_nothing(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hand-over reads the session again under the deliverer's lock: one that ended or went away meanwhile, or
    whose VM does not run, gets nothing and holds no person's prompt (the next fetch tries again)."""
    files = guest_of(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        found = autofix.order_of(order(sid))
        assert found is not None
        await state(r, sid, "stopping")
        assert await autofix._hand(deliverer, found, first_time=True) is None
        await state(r, sid, "idle")
        monkeypatch.setattr(autofix, "vm_running", lambda _env, _session: _async(None))
        assert await autofix._hand(deliverer, found, first_time=True) is None
        real = records.get
        seen: list[str] = []

        async def gone_after_resume(conn: Any, session_id: str) -> Any:
            seen.append(session_id)
            return None if len(seen) == 2 else await real(conn, session_id)

        monkeypatch.setattr(records, "get", gone_after_resume)
        assert await autofix._hand(deliverer, found, first_time=True) is None
        assert await platform_rows(r) == []
        assert files.prompts == []

    run10(store_dsn, MockDouble(), tmp_path, body, guest=files, extra=SIGNED)


async def _async(value: Any) -> Any:
    return value


def test_the_fetch_and_the_report_take_only_what_the_hub_sends(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hub without the route is logged once; a hub that cannot be reached is logged and asked again; malformed orders
    are logged and left out; an outcome the hub refused counts as told, one it did not get is told with the next
    fetch."""
    hub = OrderHub()
    files = guest_of(tmp_path)
    no_github(monkeypatch)
    lines: list[str] = []

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r, "stopped")
        env = r.ok.kit.session_env
        monkeypatch.setattr(env, "log", lines.append)
        with_orders(monkeypatch, None)
        assert await autofix.run_once(deliverer) == 0
        await autofix.report(env, autofix.order_of(order(sid)), "lost", None)  # type: ignore[arg-type]
        with_orders(monkeypatch, hub)
        hub.fail = [HubRefusal(404, "not_found"), HubRefusal(404, "not_found"), HubTransportError("unreachable")]
        for _round in range(3):
            assert await autofix.run_once(deliverer) == 0
        assert sum("autofix fetch_refused code=not_found" in line for line in lines) == 1
        assert any("autofix fetch_failed error=HubTransportError" in line for line in lines)
        hub.answer = ["not", "a", "dict"]
        assert await autofix.run_once(deliverer) == 0
        hub.answer = {"orders": "none"}
        assert await autofix.run_once(deliverer) == 0
        hub.answer = None
        hub.orders = ["x", {"id": "no"}, order(sid, priority=2), order(sid)]
        assert await autofix.run_once(deliverer) == 1
        assert sum("autofix order_invalid" in line for line in lines) == 3
        assert any(line.endswith("order_invalid order_id=") for line in lines)
        assert hub.told == [told(hub, "lost", sid)]
        # the report: a transport failure is told again with the next fetch, a refusal counts as told
        hub.told.clear()
        autofix.memory(env.context).reported.clear()
        hub.post_fail = [HubTransportError("unreachable")]
        await autofix.run_once(deliverer)
        assert hub.told == []
        assert any("autofix report_failed" in line for line in lines)
        await autofix.run_once(deliverer)
        assert hub.told == [told(hub, "lost", sid)]
        hub.told.clear()
        autofix.memory(env.context).reported.clear()
        hub.post_fail = [HubRefusal(409, "order_not_open")]
        await autofix.run_once(deliverer)
        await autofix.run_once(deliverer)
        assert hub.told == []
        assert sum("autofix report_refused" in line for line in lines) == 1
        # a busy hub (another request holds the pull request, ADR-1088 section 14) took nothing: told again
        autofix.memory(env.context).reported.clear()
        hub.post_fail = [HubRefusal(503, autofix.BUSY, retry_after=1)]
        await autofix.run_once(deliverer)
        assert hub.told == []
        await autofix.run_once(deliverer)
        assert hub.told == [told(hub, "lost", sid)]
        assert sum("autofix report_refused" in line for line in lines) == 2

    run10(store_dsn, MockDouble(), tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize(
    "change",
    [
        {"id": "01a27394-0000-4000-8000-000000000001"},
        {"task_id": "x"},
        {"session_id": None},
        {"prompt_id": 7},
        {"text": "  "},
        {"text": None},
        {"priority": True},
        {"priority": 2},
        {"rehand_after_s": 0},
        {"rehand_after_s": True},
        {"hold_s": 86_401},
        {"hold_s": "900"},
        {"chat": None},
        {"chat": {"repo": "no-slash", "number": 1, "head_sha": HEAD, "base_ref": "main", "base_sha": BASE}},
        {"chat": {"repo": REPO, "number": 0, "head_sha": HEAD, "base_ref": "main", "base_sha": BASE}},
        {"chat": {"repo": REPO, "number": True, "head_sha": HEAD, "base_ref": "main", "base_sha": BASE}},
        {"chat": {"repo": REPO, "number": 1, "head_sha": "A" * 40, "base_ref": "main", "base_sha": BASE}},
        {"chat": {"repo": REPO, "number": 1, "head_sha": HEAD, "base_ref": "a..b", "base_sha": BASE}},
        {"chat": {"repo": REPO, "number": 1, "head_sha": HEAD, "base_ref": "main", "base_sha": None}},
    ],
)
def test_a_malformed_order_is_none(change: dict[str, Any]) -> None:
    sid = "01930005-0000-7000-8000-000000000001"
    assert autofix.order_of(order(sid)) is not None
    assert autofix.order_of(order(sid, **change)) is None
    assert autofix.order_of(None) is None


def test_the_chat_event_body_follows_the_contract() -> None:
    """Defect 4 of Review 2: the body of `pr.fix_instruction` the device writes names the full commits of the order and
    follows `body_pr_fix_instruction`; the first 12 characters alone do not."""
    found = autofix.order_of(order("01930005-0000-7000-8000-000000000001"))
    assert found is not None
    body = autofix.chat(found)
    assert (body["head_sha"], body["base_sha"]) == (HEAD, BASE)
    schemas, ref = SchemaSet(CONTRACTS), "events/objects.json#/$defs/body_pr_fix_instruction"
    assert schemas.errors(ref, body) == []
    assert schemas.errors(ref, {**body, "head_sha": HEAD[:12]}) != []
    assert schemas.errors(ref, {**body, "base_sha": BASE[:12]}) != []


def test_the_hint_and_the_task_fetch_the_orders(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hint `fix_order_now` fetches at once; the task fetches with every hint and with the watch's tick, does
    nothing without a deliverer and logs a failing fetch. The first version's hint `pr_watch_now` is gone."""
    assert hints.HANDLERS["fix_order_now"] is autofix.hint
    assert "pr_watch_now" not in hints.HANDLERS
    rounds: list[Any] = []
    stopping = asyncio.Event()
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        await asyncio.sleep(0)

    context = SimpleNamespace(stopping=stopping, host=SimpleNamespace(sleep=sleep), log=io.StringIO())
    found: list[Any] = [None, "d1", "d2"]

    async def once(deliverer: Any) -> int:
        rounds.append(deliverer)
        if deliverer == "d2":
            stopping.set()
            raise RuntimeError("hub gone")
        return 0

    monkeypatch.setattr(autofix, "deliverer_for", lambda _context: found.pop(0))
    monkeypatch.setattr(autofix, "run_once", once)

    async def main() -> None:
        await autofix.hint(context, {})
        assert autofix._wake(context).is_set()
        await autofix.run(context)

    asyncio.run(main())
    assert rounds == ["d1", "d2"]
    assert events.TICK_S in waits
    assert "autofix_tick_failed error=RuntimeError" in context.log.getvalue()


def test_while_an_order_is_open_the_watch_does_not_tell_the_conflict(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One prompt per conflict: an assignment item whose `auto_fix.fixing` names the link's pull request (the hub's
    `<owner>/<name>#<number>`, the repository compared without case) is read and reported as a conflict with `handed`,
    but the watch hands no notice (to a working, an idle or a suspended session alike), and nothing is sealed for an
    ended session; once `fixing` no longer names it the conflict is told as ADR-608 says."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest_of(tmp_path)
    conflicting(github)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        for session_state in ("working", "idle", "suspended", "stopped"):
            await state(r, sid, session_state)
            await assign(r, hub, sid, state_name=session_state)
            hub.items[0]["auto_fix"] = {"open": True, "fixing": [f"{REPO.upper()}#1"]}
            await watch.run_once(deliverer)
            report = hub.reports[-1]
            assert (report["state"], report["reason"], report["notice"]) == ("conflict", "handed", None)
            assert files.prompts == []
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        hub.items[0]["auto_fix"] = {"open": False, "fixing": []}
        await watch.run_once(deliverer)
        await watch.run_once(deliverer)  # GitHub's second report of the conflict (`watch._confirmed`)
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, watch.LINE)
        assert text.startswith(NOTICE)

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_an_open_order_holds_back_only_the_notice_of_its_own_pull_request(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 defect 2: the hub sends every link of the task with an open order `auto_fix {open: true, fixing}`, so
    the device holds back only the notice of the link whose pull request `fixing` names: a second conflicting pull
    request of the same task is still told, and the first is told once `fixing` no longer names it."""
    found = world()
    found["repositories"][0]["pulls"].append(
        {"title": "Topic", "head": "topic", "base": "main", "draft": False, "user": "octo-user"}
    )
    github = start_github(world=found)
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest_of(tmp_path)
    conflicting(github)
    advance(github, "topic", {APP: "x = 4\n"})  # the second pull request changes the same line: a conflict too

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await state(r, sid, "working")
        await assign(r, hub, sid, state_name="working")
        await also_assign(r, hub, sid, 2)
        for item in hub.items:  # the same for every link of the task: the order fixes pull request #1
            item["auto_fix"] = {"open": True, "fixing": [f"{REPO}#1"]}
        for _round in range(2):
            await watch.run_once(deliverer)
        reports = {report["tag"]: report for report in hub.reports[-2:]}
        first, second = (reports[item["tag"]] for item in hub.items)
        assert (first["state"], first["reason"], first["notice"]) == ("conflict", "handed", None)
        assert second["state"] == "conflict"
        assert len(files.prompts) == 1  # the second pull request's notice
        for item in hub.items:  # the order ended: `open` without a matching entry holds nothing back
            item["auto_fix"] = {"open": True, "fixing": []}
        for _round in range(2):
            await watch.run_once(deliverer)
        assert len(files.prompts) == 2
        assert {prompt[0] for prompt in files.prompts} == {sid}

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


@pytest.mark.parametrize(
    ("fixing", "named"),
    [
        (None, set()),
        ("o/r#1", set()),
        ([7, "no-hash", "o/r#", "o/r#x", "o/r#0", "o/r#²", "noslash#3"], set()),
        (["Octo-Org/Hello#7", "o/r#12"], {("octo-org/hello", 7), ("o/r", 12)}),
    ],
)
def test_the_pull_requests_of_fixing_are_only_what_the_hub_names(fixing: Any, named: set[tuple[str, int]]) -> None:
    assert watch._fixing({"auto_fix": {"open": True, "fixing": fixing}}) == named
    assert watch._fixing({}) == frozenset()
