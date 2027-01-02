"""The device's part of the hub's order "fix merge conflicts" as priority 1: delivery only (ADR-1088 section 6; hub side
`agent_hub.autofix`).

The hub decides everything from its central pull request state - whether there is a conflict, which task and session
fix it, the text, when an order is handed again and how long a person's prompt waits behind it (E-76, ADR-820). This
device reads nothing of GitHub for it and judges nothing: it fetches the hub's orders for its sessions, hands the hub's
text unchanged as priority 1 and reports what happened.

- **Fetch** (`run_once`, on the hint `fix_order_now` and for a lost hint with the conflict watch's tick, `run`):
  `GET /v1/device/fix-orders` answers `{orders: [...]}`, each `{id, task_id, session_id, priority, prompt_id, text,
  chat, rehand_after_s, hold_s}` (`order_of`): `chat` is `{repo, number, head_sha, base_ref, base_sha}` for the chat
  event, `rehand_after_s` the seconds after which an order an idle or suspended session left untaken (the guest
  withdrew it) is handed again, `hold_s` the seconds a person's prompt not handed yet waits behind a handed order that
  is not accepted. A malformed order, one of a session this device does not run as the task's main session, or a hub
  without the route (an older one, or the feature `auto_fix_conflicts` off) hands nothing.
- **Hand-over** (`deliver`), by the state of the order's session: `working` and the start states after the agent came
  up (`HELD`), `idle` and `suspended` (resumed) get the text at once with `first` - the guest queues it behind the
  prompt it delivers now and ahead of every other waiting one (`agent_guest.delivery`). It waits for the deliverer's
  lock instead of yielding to a person's waiting prompt, and its row in `runner.platform_prompt` (cause `fix_order`,
  no person: the order is the platform's) carries `priority`, `handed_at` and `hold_until` (now plus the order's
  `hold_s`), so the deliverer hands no person's prompt meanwhile (`prompts.deliver.PRIORITY_OPEN`). A credit or model
  pause holds the hand-over as it holds a person's prompt; the start states before the agent came up wait. An order
  handed before is handed again under the same prompt ID only to an idle or suspended session, once its `handed_at` is
  `rehand_after_s` old. With the first hand-over to a session the device writes the sealed chat event
  `pr.fix_instruction` (`EVENT`, `chat`) through its outbox. An order whose conflict a notice of the watch told the
  session already, or handed to it, is not handed and nothing is reported of it (`watch.claim_order`): the watch reports
  who was told, and the hub drops the order. A handed order takes the conflict's row, so the watch tells it no more.
- **Outcome** (`report`, `POST /v1/device/fix-orders/{id}` with `{outcome, session_id, code}`): `handed`, `taken` (its
  platform prompt was accepted), `lost` (the session ended, `stopping` included, before its agent took it - also when
  it was never handed: the hub wakes the task) or `refused` with the guest's code (`guest_unsupported` for a guest
  that does not know `first`: the order fails visibly, logged and reported, and is never handed without its priority).
  Each outcome is reported once while the hub lists the order (`Memory.reported`); one the hub could not be told, or
  refused as busy (`BUSY`), is reported again with the next fetch.

Nothing is logged with a repository, branch or text.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.billing import pause as credit
from agent_runner.errors import RunnerError
from agent_runner.github import events, fix_instruction, watch
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.operations.rules import branch_valid
from agent_runner.orchestrator import gate
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.deliver import deliverer_for
from agent_runner.prompts.resume import PLATFORM_WAKE, RESUMED, vm_running
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.events import session_event
from agent_runner.sync.hints import at_once
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/fix-orders"
ATTRIBUTE = "github_autofix"
CAUSE = "fix_order"
LEVEL = 1
"""The only priority the hub's order has today (`priority: 1`, ADR-1088 section 4); another is no order here."""
EVENT = "pr.fix_instruction"
LINE = speaker.check(
    speaker.PLATFORM + "a pull request of this task no longer merges into its base branch, and the platform orders"
    " its fix as priority 1."
)
HELD = frozenset({"working", "agent_starting", "prompt_delivering"})
"""States whose guest holds the prompt until the agent can take it (`watch.HELD`)."""
ACTIVE = frozenset({"idle", "suspended"})
ENDED = records.FINAL | {"stopping"}
HANDED, TAKEN, LOST, REFUSED = "handed", "taken", "lost", "refused"
UNSUPPORTED = "guest_unsupported"
"""The code of `refused` for a guest that does not know `first` (it refuses the field, `400 request_invalid`)."""
REUSED = "prompt_id_reused"
"""The code of `refused` for an order whose prompt ID another session of this device holds already: the hub derives a
prompt ID per order and session, so this is a defect of the hub, reported instead of a hand-over that `taken` could
never see."""
BUSY = "unavailable"
"""The hub's refusal of an outcome while another request holds the order's pull request (`503`, `Retry-After: 1`,
ADR-1088 section 14): the hub took nothing, so the outcome is reported again with the next fetch."""

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_UUID7_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")


@dataclass(frozen=True)
class Chat:
    """The pull request, head and base of the order, for the sealed chat event (`chat`)."""

    repo: str
    number: int
    head_sha: str
    base_ref: str
    base_sha: str


@dataclass(frozen=True)
class Order:
    """One order of `GET /v1/device/fix-orders` (`order_of`)."""

    id: str
    task_id: str
    session_id: str
    prompt_id: str
    text: str
    chat: Chat
    rehand_after_s: int
    hold_s: int
    priority: int = LEVEL


@dataclass
class Memory:
    """What the fetches of this daemon keep between rounds, only for the orders the hub lists."""

    reported: dict[str, tuple[str, str, str | None]] = field(default_factory=dict)
    """Order -> the outcome the hub took (`report`): the same outcome is not reported twice."""
    refused: dict[str, str] = field(default_factory=dict)
    """Order -> the guest's code of a refused hand-over: never handed again while the hub lists the order."""
    unavailable: bool = False
    """The hub answered without the route once (logged once per daemon)."""


def memory(context: Any) -> Memory:
    found = getattr(context, ATTRIBUTE, None)
    if not isinstance(found, Memory):
        found = Memory()
        setattr(context, ATTRIBUTE, found)
    return found


def _line(env: Any, text: str) -> None:
    env.log(f"runner.github autofix {text}")


# -- the hub's orders ------------------------------------------------------------------------------------------------


def _seconds(value: object) -> int | None:
    """A whole number of seconds the hub set (1 to one day), None otherwise."""
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 86_400:
        return None
    return value


def _chat_of(value: object) -> Chat | None:
    if not isinstance(value, Mapping):
        return None
    repo, number, head, ref, base = (value.get(key) for key in ("repo", "number", "head_sha", "base_ref", "base_sha"))
    if not isinstance(repo, str) or not _REPO_RE.fullmatch(repo):
        return None
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        return None
    if not all(isinstance(sha, str) and _SHA_RE.fullmatch(sha) for sha in (head, base)) or not branch_valid(ref):
        return None
    return Chat(repo, number, str(head), str(ref), str(base))


def order_of(value: object) -> Order | None:
    """An order as the hub sends it (module docstring, "Fetch"), None when any field is missing or malformed."""
    if not isinstance(value, Mapping):
        return None
    ident, task, session, prompt = (value.get(key) for key in ("id", "task_id", "session_id", "prompt_id"))
    if not isinstance(ident, str) or not _UUID7_RE.fullmatch(ident):
        return None
    if not all(isinstance(item, str) and _UUID_RE.fullmatch(item) for item in (task, session, prompt)):
        return None
    text, priority = value.get("text"), value.get("priority")
    if not isinstance(text, str) or not text.strip() or priority != LEVEL or isinstance(priority, bool):
        return None
    chat = _chat_of(value.get("chat"))
    rehand, hold = _seconds(value.get("rehand_after_s")), _seconds(value.get("hold_s"))
    if chat is None or rehand is None or hold is None:
        return None
    return Order(ident, str(task), str(session), str(prompt), text, chat, rehand, hold)


async def fetch(env: SessionEnv) -> list[Order] | None:
    """The hub's open orders for the sessions of this device; None while the hub cannot be asked or has no such route
    (logged once per daemon); malformed orders are logged and left out."""
    sync = runtime(env.context)
    if sync is None:
        return None
    try:
        answer = await sync.client.request("GET", TARGET)
    except HubRefusal as refused:
        kept = memory(env.context)
        if not kept.unavailable:
            kept.unavailable = True
            _line(env, f"fetch_refused code={refused.code}")
        return None
    except HubTransportError as failed:
        _line(env, f"fetch_failed error={type(failed).__name__}")
        return None
    listed = answer.get("orders") if isinstance(answer, dict) else None
    orders: list[Order] = []
    for value in listed if isinstance(listed, list) else []:
        order = order_of(value)
        if order is None:
            ident = value.get("id") if isinstance(value, Mapping) else None
            named = ident if isinstance(ident, str) and _UUID_RE.fullmatch(ident) else ""
            _line(env, f"order_invalid order_id={named}")
            continue
        orders.append(order)
    return orders


# -- the hand-over ---------------------------------------------------------------------------------------------------

PROMPT = (
    "SELECT accepted_at IS NOT NULL, priority IS NOT NULL, COALESCE(now() - handed_at >= make_interval(secs => %s),"
    " true), handed_at IS NOT NULL FROM runner.platform_prompt WHERE prompt_id = %s AND session_id = %s"
)
"""The order's platform prompt for the session: accepted, handed (a row whose hand-over failed or was refused has no
priority), whether its last hand-over is `rehand_after_s` old, and whether the guest ever took a hand-over of it (a
first hand-over that failed leaves no `handed_at`: the chat event follows the first one that reached the guest)."""
HAND = (
    "INSERT INTO runner.platform_prompt (prompt_id, session_id, actor_id, cause, actor_typed, priority, handed_at,"
    " hold_until) VALUES (%s, %s, NULL, %s, false, %s, now(), now() + make_interval(secs => %s))"
    " ON CONFLICT (prompt_id) DO UPDATE SET priority = EXCLUDED.priority, handed_at = EXCLUDED.handed_at,"
    " hold_until = EXCLUDED.hold_until"
    " WHERE runner.platform_prompt.session_id = EXCLUDED.session_id AND runner.platform_prompt.accepted_at IS NULL"
    " RETURNING 1"
)
"""Write ahead of the guest call, so the acceptance that may follow at once finds the row (`acting.prompt_accepted`)."""
RELEASE = (
    "UPDATE runner.platform_prompt SET priority = NULL, handed_at = CASE WHEN %s THEN NULL ELSE handed_at END"
    " WHERE prompt_id = %s AND session_id = %s"
)
"""A hand-over that failed or was refused holds no person's prompt and counts as not handed; a first one leaves no
`handed_at` (`PROMPT`)."""


async def deliver(deliverer: Any, order: Order) -> tuple[str, str | None] | None:  # noqa: PLR0911 - one per state
    """The order's outcome on this device after it was handed if it is due (module docstring, "Hand-over"):
    `(outcome, code)`, None while it waits (a pause, a start, a guest that cannot be reached) or for a session this
    device does not run as the order's task's main session."""
    env: SessionEnv = deliverer.env
    kept = memory(env.context)
    async with env.transaction() as conn:
        session = await records.get(conn, order.session_id)
        cur = await conn.execute(PROMPT, (order.rehand_after_s, order.prompt_id, order.session_id))
        row = await cur.fetchone()
        refused = await queue.continuation_due(conn, order.session_id)
    if session is None or session.task_id != order.task_id or session.depth != 0:
        _line(env, f"order_elsewhere order_id={order.id}")
        return None
    if order.id in kept.refused:
        return REFUSED, kept.refused[order.id]
    accepted, handed, due, reached = (False, False, True, False)
    if row is not None:
        accepted, handed, due, reached = bool(row[0]), bool(row[1]), bool(row[2]), bool(row[3])
    if accepted:
        return TAKEN, None
    if session.state in ENDED:
        return LOST, None
    if handed and not (session.state in ACTIVE and due):
        return HANDED, None  # held by the guest for the session's next step
    if session.state not in HELD | ACTIVE or refused or credit.deferred(env, session):
        # a start before the agent came up, a pause, or a refused turn the platform still continues: it waits
        return (HANDED, None) if handed else None
    code = await _hand(deliverer, order, first_time=not reached)
    if code is not None:
        kept.refused[order.id] = code
        return REFUSED, code
    async with env.transaction() as conn:
        cur = await conn.execute(PROMPT, (order.rehand_after_s, order.prompt_id, order.session_id))
        after = await cur.fetchone()
    return (HANDED, None) if after is not None and after[1] else None


async def _hand(deliverer: Any, order: Order, *, first_time: bool) -> str | None:  # noqa: PLR0911 - one per step
    """Hand the order under the deliverer's lock (waited for: a person's waiting prompt does not come first), resumed
    when suspended; the refusal's code, None when it was handed or must wait for a later round."""
    env: SessionEnv = deliverer.env
    session_id = order.session_id
    async with deliverer.lock(session_id):
        async with env.transaction() as conn:
            current = await records.get(conn, session_id)
        if current is None or current.state not in HELD | ACTIVE:
            return None
        # a prompt of the platform: a resumed session whose agent does not take it is `idle`, never left `resuming`
        if current.state == "suspended" and await deliverer.resumer.wake(current, reason=PLATFORM_WAKE) != RESUMED:
            return None
        async with env.transaction() as conn:
            current = await records.get(conn, session_id)
        vm = None if current is None else await vm_running(env, current)
        if current is None or vm is None:
            return None
        conflict = (order.chat.repo, order.chat.number, order.chat.head_sha, order.chat.base_sha)
        if not await watch.claim_order(env, current, conflict, order.prompt_id):
            _line(env, f"told_already session_id={session_id} order_id={order.id}")
            return None
        async with env.transaction() as conn:
            cur = await conn.execute(HAND, (order.prompt_id, session_id, CAUSE, order.priority, order.hold_s))
            written = await cur.fetchone()
        if written is None:
            await watch.release_order(env, session_id, order.prompt_id)
            _line(env, f"refused session_id={session_id} order_id={order.id} code={REUSED}")
            return REUSED
        try:
            async with await env.client(vm) as guest:
                own = speaker.platform_line(LINE, order.text)
                # held like every prompt while a hosted orchestrator's tools are not back in its VM: a later round
                line = await gate.passed(env, session_id, vm.id, order.prompt_id, own, limit=speaker.MAX_LENGTH)
                await guest.register_prompt(session_id, order.prompt_id, order.text, line, first=True)
        except GuestRefused as refused:
            code = UNSUPPORTED if speaker.refused_by_older_guest(refused) else str(refused.error)
            await _release(env, order, first_time)
            _line(env, f"refused session_id={session_id} vm_id={vm.id} code={code}")
            return code
        except (GuestError, RunnerError) as exc:
            await _release(env, order, first_time)
            _line(env, f"hand_failed session_id={session_id} code={exc.code}")
            return None
        if first_time:
            async with env.transaction() as conn:
                await session_event(conn, env.outbox, current, kind=EVENT, body=chat(order), ts=env.at())
    _line(env, f"handed session_id={session_id} order_id={order.id} state={current.state}")
    return None


async def _release(env: SessionEnv, order: Order, first_time: bool) -> None:
    async with env.transaction() as conn:
        await conn.execute(RELEASE, (first_time, order.prompt_id, order.session_id))
    await watch.release_order(env, order.session_id, order.prompt_id)


def chat(order: Order) -> dict[str, Any]:
    """The body of the sealed chat event `pr.fix_instruction` (ADR-1088 section 10), from the order the hub handed."""
    return {
        "order_id": order.id,
        "repo": order.chat.repo,
        "number": order.chat.number,
        "head_sha": order.chat.head_sha,
        "base_ref": order.chat.base_ref,
        "base_sha": order.chat.base_sha,
        "instruction_version": fix_instruction.INSTRUCTION_VERSION,
        "priority": order.priority,
        "session_id": order.session_id,
    }


# -- the outcome -----------------------------------------------------------------------------------------------------


async def report(env: SessionEnv, order: Order, outcome: str, code: str | None) -> None:
    """`POST /v1/device/fix-orders/{id}` `{outcome, session_id, code}` once per outcome (`Memory.reported`); a refusal
    of the hub (the order is no longer open) counts as told, a hub that cannot be reached, or that answers `503
    unavailable` because another request holds the pull request (ADR-1088 section 14), is told with the next fetch."""
    sync = runtime(env.context)
    kept = memory(env.context)
    told = (outcome, order.session_id, code)
    if sync is None or kept.reported.get(order.id) == told:
        return
    body = {"outcome": outcome, "session_id": order.session_id, "code": code}
    try:
        await sync.client.request("POST", f"{TARGET}/{order.id}", body)
    except HubRefusal as refused:
        _line(env, f"report_refused order_id={order.id} code={refused.code}")
        if refused.code == BUSY:
            return
    except HubTransportError as failed:
        _line(env, f"report_failed order_id={order.id} error={type(failed).__name__}")
        return
    kept.reported[order.id] = told


def forget(context: Any, listed: set[str]) -> None:
    """What is kept of orders the hub no longer lists goes (it ended them)."""
    kept = memory(context)
    for kept_map in (kept.reported, kept.refused):
        for gone in [ident for ident in kept_map if ident not in listed]:
            del kept_map[gone]


async def run_once(deliverer: Any) -> int:
    """One fetch: every order handed if due and its outcome reported; the number of orders the hub listed. A failure
    of one order is logged and ends only that order's round."""
    env: SessionEnv = deliverer.env
    orders = await fetch(env)
    if orders is None:
        return 0
    forget(env.context, {order.id for order in orders})
    for order in orders:
        try:
            found = await deliver(deliverer, order)
            if found is not None:
                await report(env, order, *found)
        except Exception as exc:  # this order only: the next fetch carries it again
            _line(env, f"order_failed order_id={order.id} error={type(exc).__name__}")
    return len(orders)


# -- the task --------------------------------------------------------------------------------------------------------

WAKE_ATTRIBUTE = "github_autofix_wake"


def _wake(context: Any) -> asyncio.Event:
    found = getattr(context, WAKE_ATTRIBUTE, None)
    if not isinstance(found, asyncio.Event):
        found = asyncio.Event()
        setattr(context, WAKE_ATTRIBUTE, found)
    return found


@at_once
async def hint(context: Any, _hint: Mapping[str, object]) -> None:
    """The hint `fix_order_now {}`: the orders are fetched at once (`run`). It carries nothing and is never trusted."""
    _wake(context).set()


async def run(context: Any) -> None:
    """The daemon task `github_fix_orders`: a fetch with every hint `fix_order_now`, and for a lost hint with the
    conflict watch's tick (`events.TICK_S`); nothing while the device is not enrolled (no deliverer). A failing fetch is
    logged and the loop goes on."""
    wake = _wake(context)
    while not context.stopping.is_set():
        await events.until(context, wake, events.TICK_S)
        wake.clear()
        try:
            deliverer = deliverer_for(context)
            if deliverer is not None:
                await run_once(deliverer)
        except Exception as exc:
            context.log.write(f"runner.github autofix_tick_failed error={type(exc).__name__}\n")
            context.log.flush()
