"""The device's part of the hub's order "fix merge conflicts" as priority 1 (ADR-1088; hub side `agent_hub.autofix`).

The hub decides; the device measures, reports and carries out what the hub orders (ADR-820). Nothing here runs unless
the hub's assignment of the conflict watch (`agent_runner.github.watch`) carries `auto_fix` for a link, which it does
only while the feature `auto_fix_conflicts` is on (ADR-1088 section 1): an item without it is read and reported
exactly as before.

- **Plan** (`plan_of`): the item's `auto_fix {in_effect, responsible, order}`; `order {id, conflict_key, priority}`
  the hub's open order of the link (`order_of`). A malformed plan or order is none: nothing is carried out. An order of
  a link whose auto-fix is no longer in effect (a person switched it off after the hand-over) is carried out no more,
  only its outcome is reported until the hub ends it.
- **Facts** (`facts`, section 5): with every `conflict` of a link with auto-fix in effect, `head_key`
  (`crypto.prnotice.fix_head_key`), `writable` and, when the branch is not writable, `unwritable` and `sealed_step`.
  `writable` is read as the pre-checks of `github.merge_base` and `github.push` read it: the task's identity
  (`identity`), the workgroup's repository list (`repo_not_allowed`), a head in a fork other than the task's own
  (`fork_unwritable`: the step is the platform App's install link for the fork's owner, `reach.install_step` with
  `PLATFORM_APP`) and the workgroup's protected branches (`branch_protected`). A fact that cannot be read is its
  failing value, never a pass. Every fact is a flag, a key or a word; the step is sealed for the workgroup
  (`crypto.prnotice.seal_step`), so no repository, branch or URL reaches the hub in clear.
- **Carry-out** (`carry_out`, section 6): only on the same conflict key the device read right before; another key, or
  none, is `outdated`. The text is the instruction v2 with its reason line (`fix_instruction.ordered`), built here
  where the link is opened, under one prompt ID per order and session (`prompt_id`): a repeated hand-over is the same
  prompt, which the guest takes once. By the state of the task's newest main session: `working` and the start states
  after the agent came up (`HELD`), `idle` and `suspended` (resumed) are handed at once with `first` - the guest queues
  it behind the prompt it delivers now and ahead of every other waiting one (`agent_guest.delivery`); it waits for the
  deliverer's lock instead of yielding to a person's waiting prompt, and its platform prompt row carries `priority`, so
  the deliverer hands no person's prompt meanwhile (`prompts.deliver.PRIORITY_OPEN`). An ended session is handed
  nothing (the hub wakes the task). A credit or model pause holds the hand-over as it holds a person's prompt. With the
  hand-over the device writes the sealed chat event `pr.fix_instruction` (`EVENT`) through its outbox, once per order
  and session.
- **Outcome** (`outcome`, section 5): `handed` (with `session_id`), `taken` (its platform prompt was accepted),
  `lost` (handed to a session that ended before its agent took it), `outdated` and `refused` (with the guest's code;
  `guest_unsupported` for a guest without `first`, which refuses the field: the order fails visibly, logged and
  reported, and is never handed without its priority). Outcomes of the device's own reads (`outdated`, `refused`) are
  kept in memory (`Memory.outcomes`) and reported until the hub stops naming the order.

Nothing is logged with a repository, branch, path or text.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.crypto import prnotice
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.github import fix_instruction, reach
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.operations.rules import protected
from agent_runner.prompts import speaker
from agent_runner.prompts.resume import RESUMED, vm_running
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.events import session_event
from agent_runner.sessions.records import LocalSession

ATTRIBUTE = "github_autofix"
CAUSE = "conflict_fix"
LEVEL = 1
"""The only priority the hub's order has today (`priority: 1`, ADR-1088 section 4); another is no order here."""
EVENT = "pr.fix_instruction"
PLATFORM_APP = "dfx-agent"
"""The platform's GitHub App (`dfx-agent[bot]`, `label_ci.PLATFORM_APPS`): its install link unblocks a fork."""
LINE = speaker.check(
    speaker.PLATFORM + "a pull request of this task no longer merges into its base branch, and the platform orders"
    " its fix as priority 1."
)
HELD = frozenset({"working", "agent_starting", "prompt_delivering"})
"""States whose guest holds the prompt until the agent can take it (`watch.HELD`)."""
ACTIVE = frozenset({"idle", "suspended"})
ENDED = records.FINAL
HANDED, TAKEN, OUTDATED, LOST, REFUSED = "handed", "taken", "outdated", "lost", "refused"
UNSUPPORTED = "guest_unsupported"
"""The code of `refused` for a guest that does not know `first` (it refuses the field, `400 request_invalid`)."""
REASON_IDENTITY, REASON_REPO, REASON_FORK, REASON_PROTECTED = (
    "identity",
    "repo_not_allowed",
    "fork_unwritable",
    "branch_protected",
)


@dataclass(frozen=True)
class Order:
    """The hub's open order of a link (`order_of`)."""

    id: str
    conflict_key: str
    priority: int = LEVEL


@dataclass(frozen=True)
class Plan:
    """The `auto_fix` of an assignment item (`plan_of`)."""

    in_effect: bool
    order: Order | None = None
    read_only: bool = False
    """A closed task's link without an open responsible task (ADR-1088 section 3, decision 2): read and reported only -
    the device tells nothing, hands nothing and starts nothing for it."""


@dataclass(frozen=True)
class Read:
    """What the device read of the pull request right before a hand-over: the conflict key of the current base tip and
    head (None when the pull request ended or does not conflict) and the commits of the reason line."""

    conflict_key: str | None
    head_sha: str = ""
    base_ref: str = ""
    base_sha: str = ""


class Target(Protocol):
    """What a carry-out needs of an opened link (`watch.Link`)."""

    @property
    def wg_id(self) -> str: ...

    @property
    def task_id(self) -> str: ...

    @property
    def session_id(self) -> str: ...

    @property
    def repo(self) -> str: ...

    @property
    def number(self) -> int: ...


@dataclass
class Memory:
    """What the rounds of this daemon keep between ticks: the outcomes of the device's own reads per order."""

    outcomes: dict[str, dict[str, Any]] = field(default_factory=dict)


def memory(context: Any) -> Memory:
    found = getattr(context, ATTRIBUTE, None)
    if not isinstance(found, Memory):
        found = Memory()
        setattr(context, ATTRIBUTE, found)
    return found


def _line(env: Any, text: str) -> None:
    env.log(f"runner.github autofix {text}")


# -- the hub's plan --------------------------------------------------------------------------------------------------


_UUID7_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")


def order_of(value: object) -> Order | None:
    """The hub's order (`{id, conflict_key, head_key, priority, state}`, `auto_fix_order` of contracts/api/objects.json;
    the device needs its ID, conflict key and priority), None when there is none or it is malformed."""
    if not isinstance(value, Mapping):
        return None
    ident, key, priority = value.get("id"), value.get("conflict_key"), value.get("priority")
    if not isinstance(ident, str) or not _UUID7_RE.fullmatch(ident):
        return None
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key) or priority != LEVEL or isinstance(priority, bool):
        return None
    return Order(ident, key, LEVEL)


def plan_of(item: Mapping[str, Any]) -> Plan | None:
    """The item's `auto_fix {in_effect, read_only, responsible, order}` (`auto_fix_assignment`), None when the hub sent
    none (the feature is off, or an older hub). A read-only link carries no order."""
    value = item.get("auto_fix")
    if not isinstance(value, Mapping):
        return None
    read_only = value.get("read_only") is True
    order = None if read_only else order_of(value.get("order"))
    return Plan(value.get("in_effect") is True and not read_only, order, read_only)


# -- facts -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Keys:
    """`k_fix_head` and `k_fix_step` of the link's workgroup epoch."""

    head: bytes
    step: bytes


def keys_of(workgroup_key: bytes) -> Keys:
    return Keys(prnotice.fix_head_mac_key(workgroup_key), prnotice.fix_step_key(workgroup_key))


def unwritable(
    *, identity: bool, allowed: bool, fork: str, own_fork: str, head_ref: str, protected_branches: Any
) -> str | None:
    """Why `github.merge_base` and `github.push` of the task's identity could not write the head branch, in the order
    of their pre-checks; None when they could (module docstring, "Facts")."""
    if not identity:
        return REASON_IDENTITY
    if not allowed:
        return REASON_REPO
    if fork and fork.lower() != own_fork.lower():
        return REASON_FORK
    if protected(head_ref, protected_branches):
        return REASON_PROTECTED
    return None


def step_of(reason: str, *, web_url: str, repo: str, fork: str) -> dict[str, str]:
    """The step that unblocks `reason`: for a fork the platform App's install link for the fork's owner; for every
    other reason the owner of the repository and no link (a person acts in the workgroup's settings or connections)."""
    if reason == REASON_FORK and fork:
        step = reach.install_step(web_url, PLATFORM_APP, fork)
        return {"reason": reason, "url": step["url"], "owner": step["owner"]}
    return {"reason": reason, "url": "", "owner": repo.split("/", 1)[0]}


def facts(
    keys: Keys,
    target: Target,
    *,
    epoch: int,
    tag: str,
    head_sha: str,
    reason: str | None,
    web_url: str,
    fork: str,
) -> dict[str, Any]:
    """`auto_fix.facts` of a conflict (module docstring; `auto_fix_facts`: `unwritable` and `sealed_step` null when the
    branch is writable)."""
    found: dict[str, Any] = {
        "head_key": prnotice.fix_head_key(keys.head, head_sha=head_sha, tag=tag),
        "writable": reason is None,
        "unwritable": None,
        "sealed_step": None,
    }
    if reason is not None:
        step = step_of(reason, web_url=web_url, repo=target.repo, fork=fork)
        found["unwritable"] = reason
        found["sealed_step"] = prnotice.seal_step(
            keys.step,
            wg_id=target.wg_id,
            epoch=epoch,
            tag=tag,
            task_id=target.task_id,
            reason=step["reason"],
            url=step["url"],
            owner=step["owner"],
        )
    return found


# -- carry-out -------------------------------------------------------------------------------------------------------


def prompt_id(order_id: str, session_id: str) -> str:
    """The stable prompt ID of an order handed to one session: the order's time with a seed of both IDs."""
    seed = hashlib.sha256(f"conflict-fix:{order_id}:{session_id}".encode()).digest()
    millis = int(order_id.replace("-", "")[:12], 16)
    return uuid7(millis, seed[:10])


PROMPT = "SELECT accepted_at IS NOT NULL FROM runner.platform_prompt WHERE prompt_id = %s AND session_id = %s"


async def _prompt(env: SessionEnv, order_id: str, session_id: str) -> bool | None:
    """Whether the order's prompt for the session was accepted; None when it was never handed to it."""
    async with env.transaction() as conn:
        cur = await conn.execute(PROMPT, (prompt_id(order_id, session_id), session_id))
        row = await cur.fetchone()
    return None if row is None else bool(row[0])


async def outcome(
    env: SessionEnv, order: Order, session: LocalSession | None, session_id: str
) -> dict[str, Any] | None:
    """`auto_fix.outcome` of the order for the link's session (module docstring), None while there is none."""
    kept = memory(env.context).outcomes.get(order.id)
    if kept is not None:
        return kept
    accepted = await _prompt(env, order.id, session_id)
    if accepted is None:
        return None
    if accepted:
        return _outcome(order, TAKEN, session_id=session_id)
    if session is None or session.state in ENDED:
        return _outcome(order, LOST)
    return _outcome(order, HANDED, session_id=session_id)


def _outcome(order: Order, event: str, *, session_id: str | None = None, code: str | None = None) -> dict[str, Any]:
    """`{id, outcome, session_id, code}` (`auto_fix_outcome`): the session only with `handed` and `taken`, the code
    only with `refused`."""
    return {"id": order.id, "outcome": event, "session_id": session_id, "code": code}


def _keep(env: SessionEnv, order: Order, event: str, code: str | None = None) -> None:
    memory(env.context).outcomes[order.id] = _outcome(order, event, code=code)


def forget(context: Any, open_orders: set[str]) -> None:
    """The outcomes of orders the hub no longer names are reported no more (it took them)."""
    kept = memory(context).outcomes
    for gone in [ident for ident in kept if ident not in open_orders]:
        del kept[gone]


async def carry_out(
    deliverer: Any, target: Target, order: Order, read: Read, *, actor: str | None, rehand_s: float
) -> None:
    """Section 6: hand the order to the link's session on the same conflict key (`outdated` otherwise). A prompt the
    session holds is not handed again; one an idle or suspended session left untaken for `rehand_s` (the guest withdrew
    it) is handed again under the same prompt ID."""
    env: SessionEnv = deliverer.env
    if read.conflict_key != order.conflict_key:
        _keep(env, order, OUTDATED)
        _line(env, f"outdated session_id={target.session_id}")
        return
    if order.id in memory(env.context).outcomes:
        return  # refused or outdated before: reported until the hub ends the order
    async with env.transaction() as conn:
        session = await records.get(conn, target.session_id)
        cur = await conn.execute(
            "SELECT accepted_at IS NOT NULL, created_at FROM runner.platform_prompt WHERE prompt_id = %s"
            " AND session_id = %s",
            (prompt_id(order.id, target.session_id), target.session_id),
        )
        handed = await cur.fetchone()
    if session is None or session.state not in HELD | ACTIVE or credit.deferred(env, session):
        return  # ended (the hub wakes the task), not started yet, or held by a pause like a person's prompt
    if handed is not None and (
        handed[0] or session.state not in ACTIVE or (datetime.now(UTC) - handed[1]).total_seconds() <= rehand_s
    ):
        return  # taken, or held by the guest for the session's next step
    text = fix_instruction.ordered(
        target.repo,
        target.number,
        base_ref=read.base_ref,
        base_sha=read.base_sha,
        head_sha=read.head_sha,
        order_id=order.id,
    )
    refused = await _hand(deliverer, target, order, text, actor=actor, first_time=handed is None, read=read)
    if refused is not None:
        _keep(env, order, REFUSED, refused)


async def _hand(
    deliverer: Any, target: Target, order: Order, text: str, *, actor: str | None, first_time: bool, read: Read
) -> str | None:
    """Hand the order under the deliverer's lock (waited for: a person's waiting prompt does not come first), resumed
    when suspended; the guest's refusal code, None when it was handed or must wait for a later round."""
    env: SessionEnv = deliverer.env
    session_id = target.session_id
    ident = prompt_id(order.id, session_id)
    async with deliverer.lock(session_id):
        async with env.transaction() as conn:
            current = await records.get(conn, session_id)
        if current is None or current.state not in HELD | ACTIVE:
            return None
        if current.state == "suspended" and await deliverer.resumer.resume(current) != RESUMED:
            return None
        async with env.transaction() as conn:
            current = await records.get(conn, session_id)
        row = None if current is None else await vm_running(env, current)
        if current is None or row is None:
            return None
        async with env.transaction() as conn:
            acts = await acting.still_acting(env.context, conn, session_id, actor)
            await acting.continuation(
                conn, session_id=session_id, prompt_id=ident, actor_id=acts, cause=CAUSE, priority=order.priority
            )
        try:
            async with await env.client(row) as guest:
                await guest.register_prompt(session_id, ident, text, speaker.platform_line(LINE, text), first=True)
        except GuestRefused as refused:
            code = UNSUPPORTED if speaker.refused_by_older_guest(refused) else str(refused.error)
            await _release(env, ident, session_id)
            _line(env, f"refused session_id={session_id} vm_id={row.id} code={code}")
            return code
        except (GuestError, RunnerError) as exc:
            _line(env, f"hand_failed session_id={session_id} code={exc.code}")
            return None
        if first_time:
            async with env.transaction() as conn:
                await session_event(conn, env.outbox, current, kind=EVENT, body=chat(target, order, read), ts=env.at())
    _line(env, f"handed session_id={session_id} state={current.state}")
    return None


async def _release(env: SessionEnv, ident: str, session_id: str) -> None:
    """A prompt the guest refused holds no person's prompt (`prompts.deliver.PRIORITY_OPEN`)."""
    async with env.transaction() as conn:
        await conn.execute(
            "UPDATE runner.platform_prompt SET priority = NULL WHERE prompt_id = %s AND session_id = %s",
            (ident, session_id),
        )


def chat(target: Target, order: Order, read: Read) -> dict[str, Any]:
    """The body of the sealed chat event `pr.fix_instruction` (ADR-1088 section 10)."""
    return {
        "order_id": order.id,
        "repo": target.repo,
        "number": target.number,
        "head_sha": read.head_sha,
        "base_ref": read.base_ref,
        "base_sha": read.base_sha,
        "instruction_version": fix_instruction.INSTRUCTION_VERSION,
        "priority": order.priority,
        "session_id": target.session_id,
    }
