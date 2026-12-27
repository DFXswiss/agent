"""Test kit of the model suites (ADR-081, ADR-818): the model kit (credential hub, fake guest, real store) with the
organization's pool of two shared subscriptions `a` and `b` (`SeatPool`), a deliverer, one wall clock for the session
area, a usage double that answers each subscription token with its own quota document, and helpers that feed the
gateway's `usage` records through the real journal handlers. The device state of the kit is that of a hub that decides
the model access (`state`: `subscriptions.api` 6): a session gets the access its order names (`given`, `order`), and
none without one.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from agent_runner import registry
from agent_runner.model import operator, orders, pauses
from agent_runner.model import session_request as model_request
from agent_runner.model.operator import Entry, Pool, Use
from agent_runner.prompts.deliver import Deliverer, install
from agent_runner.sessions import records
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.records import time_text
from agent_runner.sessions.start import Starter
from agent_runner.subagents import guest_features
from agent_runner.vm import records as vm_records

from ..credentials.kit import BOB
from ..prompts.kit import PromptGuest
from ..quota.double import USAGE_PATH, Answer, UsageDouble
from ..sessions.kit import ORG, desired, session_id, wire
from .kit import OPUS, TOKEN, Env, Kit, attach, model_kit, store_record, subscription_body
from .test_operator import Clock, token

T0 = 1_795_000_000.0
"""The wall time of the suites (the credential kit's hub time)."""
HOUR = 3600.0
AT = T0 + 20.0
"""The first whole minute after `T0`: quota release times are whole minutes (`quota.parsers`)."""


def entry_id(name: str) -> str:
    """The record ID of the shared subscription `name` of the kit."""
    return f"01930070-0000-7000-8000-{name.encode().hex():0>12}"


def entry_name(name: str) -> str:
    """The name of the shared subscription `name` in the pool."""
    return orders.SHARED_PREFIX + entry_id(name)


ENTRY_A = entry_name("a")
ENTRY_B = entry_name("b")
BROKEN = "broken"
"""A shared subscription the hub lists and whose record does not open on this device."""
LISTED = [{"subscription_id": entry_id(name), "owner_id": BOB, "orgs": [ORG]} for name in ("a", "b", BROKEN)]
"""`subscriptions.shared` of the device state: the subscriptions of the kit, released for the session's organization."""


@dataclass
class SeatPool(Pool):
    """The organization's pool whose shared subscriptions the test holds itself instead of sealed records."""

    seats: dict[str, tuple[int, str] | None] = field(default_factory=dict)
    """Record ID -> version and token of the record, None for one that does not open."""
    sealed_for: frozenset[str] = frozenset({ORG})
    """The organizations the sealed use of every record names."""


SEAM = "_shared_entry"
OPENED = operator._shared_entry


async def _seated(context: Any, pool: Pool, record_id: str, owner: str) -> bool:
    """`operator._shared_entry` for a record a `SeatPool` holds, published under the pool's own rule; every other
    record and pool is read as the runner does."""
    if not isinstance(pool, SeatPool) or record_id not in pool.seats:
        return await OPENED(context, pool, record_id, owner)
    seat = pool.seats[record_id]
    if seat is None:
        return False
    version, value = seat
    use = Use(owner, False, pool.sealed_for, version)
    return operator._published(pool, orders.SHARED_PREFIX + record_id, Entry((0, 0, version, 0), value), use, None)


setattr(operator, SEAM, _seated)


def window(used: float, resets: float | None) -> dict[str, Any]:
    return {"utilization": used, "resets_at": None if resets is None else time_text(resets)}


def usage_document(five: float = 10.0, five_resets: float | None = AT + HOUR, seven: float = 5.0) -> dict[str, Any]:
    """An OAuth usage document: the five-hour window `five` % until `five_resets` (rounded to the minute by the
    parser: use whole minutes), the weekly one `seven` %."""
    return {
        "five_hour": window(five, five_resets),
        "seven_day": window(seven, AT + 7 * 24 * HOUR),
        "limits": [],
    }


class Quotas(UsageDouble):
    """The usage endpoint for several tokens: `documents[token]` is that subscription's answer (a document, or an
    `Answer` with another status); an unknown token is refused (`401`)."""

    def __init__(self, *, offset: int = 0) -> None:
        super().__init__("unused", offset=offset)
        self.documents: dict[str, Any] = {}

    def __enter__(self) -> Quotas:
        super().__enter__()
        return self

    def answer(self, path: str, headers: Mapping[str, str]) -> Answer:
        given = headers.get("authorization", "").removeprefix("Bearer ")
        found = self.documents.get(given)
        if path != USAGE_PATH or found is None:
            return Answer(401, b'{"error":{"type":"authentication_error"}}')
        if isinstance(found, Answer):
            return found
        return Answer(200, json.dumps(found).encode())


@dataclass
class Wall:
    now: float = T0

    def __call__(self) -> float:
        return self.now


@dataclass
class FKit:
    env: Env
    kit: Kit
    guest: PromptGuest
    deliverer: Deliverer
    pool: SeatPool
    clock: Clock
    wall: Wall
    quotas: Quotas
    lines: list[str] = field(default_factory=list)

    @property
    def context(self) -> Any:
        return self.env.context

    def log(self) -> str:
        return "\n".join([*self.kit.lines, *self.lines, self.env.context.log.getvalue()])

    async def start(self, n: int = 1, **overrides: Any) -> Any:
        return await Starter(self.kit.session_env).start(desired(n, **overrides))

    async def state(self, sid: str, state: str) -> None:
        async with self.env.pool.connection() as conn:
            await records.update(conn, sid, state=state)

    async def stored(self, sid: str) -> records.LocalSession:
        return await self.kit.stored(sid)

    def emit(
        self, status: int, sid: str | None = None, model: str = OPUS, refusal: str | None = None, *, own: bool = False
    ) -> None:
        """The gateway's `usage` record of one request the upstream answered with `status` (`refusal`: the gateway's
        reading of the answer, `model_not_in_plan`); `own`: the gateway answered the request itself
        (`gateway_refusal`)."""
        zero = dict.fromkeys(("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"), 0)
        body: dict[str, Any] = {
            "request_id": "req_1",
            "model": model,
            **zero,
            "thinking_tokens": 0,
            "context_window_tokens": 0,
            "request_bytes": 10,
            "response_bytes": 20,
            "status": status,
        }
        if refusal is not None:
            body["refusal"] = refusal
        if own:
            body["gateway_refusal"] = True
        self.guest.emit(sid or session_id(), "usage", body)

    async def consume(self) -> None:
        """The journal of the VM through the real handlers."""
        row = await vm_records.get(self.env.pool, "vm-00000001")
        assert row is not None
        reader = VmJournal(self.kit.session_env, row, handlers=registry.journal_handlers())
        stopping = asyncio.Event()
        task = asyncio.ensure_future(reader.run(stopping))
        last = self.guest.records[-1].seq
        for _ in range(6000):
            if self.guest.acked >= last or task.done():
                break
            await asyncio.sleep(0.005)
        stopping.set()
        await task

    async def guest_knows(self, *changes: guest_features.Change) -> None:
        """The guest of the kit's VM has exactly the named contract `changes` (none by default)."""
        async with self.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.golden SET guest_changes = %s", ([change.name for change in changes],))

    async def limits(self) -> int:
        """The rows of `runner.access_limit`: this device writes none (ADR-818 section 10)."""
        rows = await self.env.rows("SELECT count(*) FROM runner.access_limit")
        return int(rows[0][0])

    async def pause_row(self, sid: str) -> pauses.Pause | None:
        async with self.env.pool.connection() as conn:
            return await pauses.get(conn, sid)

    def credentials(self) -> list[tuple[str, dict[str, Any]]]:
        return [value for name, value in self.guest.calls if name == "put_credential"]

    def set_desired(self, state: dict[str, Any]) -> None:
        self.kit.session_env.desired = state

    def replace(self, name: str, value: str) -> None:
        """The shared subscription `name` was renewed: the next version of its record holds the token `value`."""
        seat = self.pool.seats[entry_id(name)]
        version = 1 if seat is None else seat[0]
        self.pool.seats[entry_id(name)] = (version + 1, value)

    def close(self, name: str) -> None:
        """The record of the shared subscription `name` does not open on this device any more."""
        self.pool.seats[entry_id(name)] = None


def entry(n: int = 1, *, own_to_dfx: bool = False, to_platform: bool = True, consent: bool = False, **over: Any) -> Any:
    """The session as the device state lists it, with the owner's fallback settings and the task's consent."""
    return {
        **wire(desired(n, **over)),
        "fallback": {"own_to_dfx": own_to_dfx, "operator_to_platform": to_platform},
        "model_consent": consent,
    }


def state(*entries: Any, api: bool = True, **extra: Any) -> dict[str, Any]:
    """The device state of a hub that decides the model access (`subscriptions.api` 6) unless `subscriptions` says
    otherwise; `api`: it takes the items of the model fallback."""
    extra.setdefault("subscriptions", {"api": orders.API, "shared": LISTED, "duplicates": []})
    found: dict[str, Any] = {"sessions": list(entries), **extra}
    if api:
        found["model_fallback"] = {"api": 1}
    return found


def order(seq: int = 1, kind: str | None = "subscription", source: str | None = "own", **more: Any) -> dict[str, Any]:
    """An access order as the hub sends it; `former`: what the session ran on before it (`cause.former`)."""
    reason, former = more.pop("reason", None), more.pop("former", None)
    cause = {"trigger": "start", "reason": reason} | ({} if former is None else {"former": former})
    found = {"seq": seq, "kind": kind, "wait": None, "cause": cause, **more}
    if source is not None:
        found["source"] = source
    return found


def on_file(name: str, seq: int = 1, **more: Any) -> dict[str, Any]:
    """An order of an older hub for the token file `name`, which this runner refuses (`missing`, ADR-538)."""
    return order(seq, "subscription", "file", file=name, **more)


def on_entry(name: str, seq: int = 1, **more: Any) -> dict[str, Any]:
    """An order for the organization's shared subscription `name` of the kit."""
    return order(seq, "subscription", "shared", subscription_id=entry_id(name), **more)


def on_platform(seq: int = 1, **more: Any) -> dict[str, Any]:
    """An order for DFX platform access."""
    return order(seq, "platform", None, **more)


def listed(n: int, given: dict[str, Any] | None, **over: Any) -> dict[str, Any]:
    """The session's entry of the device state with its order."""
    return {**entry(n, **over), "access": given}


@asynccontextmanager
async def fallback_kit(
    env: Env,
    *,
    pooled: bool = True,
    own: bool = True,
    desired_state: Mapping[str, Any] | None = None,
    **options: Any,
) -> AsyncIterator[FKit]:
    """The kit (module docstring). `pooled`: the daemon has its pool with the subscriptions `a` and `b`."""
    if own:
        store_record(env, "claude_subscription", subscription_body())
    clock = Clock()
    seats = {entry_id("a"): (1, token(1)), entry_id("b"): (1, token(2)), entry_id(BROKEN): None}
    pool = SeatPool(clock=clock, seats=dict(seats))
    lines: list[str] = []
    if pooled:
        pool.log = lines.append
        setattr(env.context, operator.ATTRIBUTE, pool)
    guest = PromptGuest()
    found = await model_kit(env, guest=guest, desired_state=dict(desired_state or state()), **options)
    attach(found)
    wall = Wall()
    found.session_env.wall = wall
    found.session_env.amenders = list(model_request.AMENDERS)
    deliverer = install(env.context, Deliverer(found.session_env, idle_seconds=3600.0))
    with Quotas() as quotas:
        env.context.config.anthropic_usage_url = quotas.url + USAGE_PATH
        quotas.documents[TOKEN] = usage_document()
        for n in (1, 2):
            quotas.documents[token(n)] = usage_document()
        yield FKit(env, found, guest, deliverer, pool, clock, wall, quotas, lines)


__all__ = [
    "AT",
    "BROKEN",
    "ENTRY_A",
    "ENTRY_B",
    "HOUR",
    "LISTED",
    "T0",
    "FKit",
    "SeatPool",
    "entry",
    "entry_id",
    "entry_name",
    "fallback_kit",
    "listed",
    "on_entry",
    "on_file",
    "on_platform",
    "order",
    "session_id",
    "state",
    "usage_document",
]
