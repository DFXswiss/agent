"""The grants of placed test runs at the central model relay (ADR-2970; 05-runner.md section 10.2a, 04-crypto.md
section 4.15d).

A `test.run` that asked for model access gets a grant of its own for the lifetime of the run. It stands beside the
grants of the sessions (`grants`, `loop`) and never touches them:

- **The list** (`listed`, `central.relay.runs` of the desired state): the live runs whose VM named its key, with their
  models, their token limit and the **current** access order of their session.
- **The grant** (`issue`, `runner.run_grant`): one per attempt for good, a token of 32 random bytes sealed to the key of
  the run's VM under an `info` of its own, so neither the hub nor the runner that carries it can open it. Only its
  SHA-256 is kept. It is posted (`POST /v1/device/run-relay-grants`) until the hub answered it; a grant the hub
  refuses ends at once. A daemon that stops between the issue and the hub's answer loses the token: that run gets no
  grant and says so.
- **The end**: when the hub no longer lists the run, and `LIFETIME` after the issue in any case. An ended grant is
  refused.
- **The limits** (`Meter`, checked by `server.Relay` before a request is forwarded): only the models the run asked for -
  in the request and in every tool that names one -, no routing field that lets a provider choose another, at most
  `PARALLEL` requests at once, and none once the limit is used up. The limit is judged before a request: the requests
  under way when it is reached are finished, so a run can pass it by what these use. A request that was sent and whose
  usage is not known - no answer, one that broke off or cannot be read, a successful one that does not name its input
  tokens, or not its output tokens at its end - uses up the rest of the limit (`Call.unread`); the route that only
  counts tokens (`COUNT_ROUTE`) does not.
- **The withdrawal** (`Runs.withdrawn`): a run the hub no longer lists, or lists with another access order, loses what
  the last pass resolved for it before anything of the new pass can fail; `server.Relay` looks at the book again after
  a request's body and right before it is sent. Right after that its grant ends in the store as well
  (`Runs.end_withdrawn`), before the executor asks the hub for anything, so a restart brings nothing back. While the
  store takes no write the withdrawal is kept in memory (`Runs.steady`): a run that was out of a list this daemon saw
  gets nothing back when it is listed again. Only a daemon that ends before the store took it forgets it.
- **The usage** (`Runs.flush`): every request that was sent becomes part of the outbox item `run_usage`, one per model
  and access, with what its answer said it used. Its list price is taken at its end (`Meter.finish`), before it is
  summed with others, because a model's price can rise with the length of one request (`long_context_price`); an item
  that cannot be written keeps the sum. The item names the subscription record that served the requests
  (`subscription_id`), so the hub counts them in the use of that subscription; the run itself is never told it.
- **The restart** (`Runs._reserve`, `Runs.close`): the store holds a run's whole limit as used before its grant is
  served, so a request needs no write of its own and none waits for the store. Only a daemon that stops in order writes
  what was really used, and only for a run without a request under way. After any other end - a crash, a request that
  still ran - the grant goes on with a limit that is used up, because what was sent is not known. What was used in the
  last seconds before a crash is not reported to the hub.
"""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from agent_guest import gateway as guest_gateway
from agent_guest.routing import parse_json
from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.model.served import takes_run_records
from agent_runner.model.usage import COST_BASIS
from agent_runner.relay import book as books
from agent_runner.relay import families, grants, wires

TARGET = "/v1/device/run-relay-grants"
INFO = grants.P + b"run-grant\0"
VERSION = 1
LIFETIME = timedelta(minutes=90)
"""The longest a grant lives, whatever the hub lists: the longest a test VM lives."""
PARALLEL = 4
POSTS = 100
"""The grants of one request (`contracts/api/device-run-relay-grants-post.request.json`)."""
MAX_MODELS = 4
MAX_TOKENS = 20_000_000
KEY = "run:"
"""The prefix of a run's key in the relay's book, which no session ID has."""

NOT_LISTED = "model_not_listed"
USED_UP = "token_limit_reached"
BUSY = "too_many_requests"
BODY = "request_body"
COUNT_ROUTE = "/v1/messages/count_tokens"
"""The wire's route that only counts the tokens of a request."""
ERROR = 400
"""The first status of an error answer."""

COUNTS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "thinking_tokens")
METERED = {
    "input_tokens": "input_tokens",
    "output_tokens": "output_tokens",
    "cache_read_input_tokens": "cache_read_tokens",
    "cache_creation_input_tokens": "cache_write_tokens",
}
"""The counters of an answer and those of the outbox item."""


def origin_of(access: Mapping[str, Any] | None, secret: families.Secret | None = None) -> str:
    """Whose access a request used, as the usage of a session names it (`agent_runner.billing.state.origin`): the
    platform key, the owner's own record - also a further one that person uses for the own sessions, which its opened
    `secret` says (`families.Secret.own`) -, else a subscription the organization serves (`operator`)."""
    found = access or {}
    if found.get("kind") == "platform":
        return "platform"
    return "own" if found.get("source") == "own" or (secret is not None and secret.own) else "operator"


@dataclass(frozen=True)
class Listed:
    """One run of the hub's list (`central.relay.runs[]`)."""

    placement_id: str
    run_key: str
    models: tuple[str, ...]
    max_tokens: int
    session: books.Listed
    """The run's session as the resolver of the credentials reads it (`loop.Resolver`): owner, organization, family and
    current access order."""


def _record_id(value: str | None) -> str | None:
    """The subscription record that serves an access, None for none (`books.Served.record_id`)."""
    return value if value is not None and books.UUID_RE.fullmatch(value) else None


def _ask(value: object) -> tuple[tuple[str, ...], int] | None:
    """The models and the limit of a listed run; None out of form."""
    if not isinstance(value, Mapping):
        return None
    models, limit = value.get("models"), value.get("max_tokens")
    if not isinstance(models, list) or not 1 <= len(models) <= MAX_MODELS:
        return None
    if not all(isinstance(model, str) and wires.MODEL_RE.fullmatch(model) for model in models):
        return None
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_TOKENS:
        return None
    return tuple(models), limit


def _item(value: object) -> Listed | None:
    if not isinstance(value, Mapping):
        return None
    placement, key, family, access = (value.get(name) for name in ("placement_id", "run_key", "family", "access"))
    ids = [value.get(name) for name in ("placement_id", "session_id", "org_id", "owner_id")]
    grant_id, ask = value.get("grant_id"), _ask(value.get("model"))
    if not all(isinstance(item, str) and books.UUID_RE.fullmatch(item) for item in ids) or ask is None:
        return None
    if not isinstance(key, str) or not books.KEY_RE.fullmatch(key):
        return None
    found = families.FAMILIES.get(family) if isinstance(family, str) else None
    if found is None or found.wire is not wires.ANTHROPIC_MESSAGES:
        return None
    if (access is not None and not isinstance(access, Mapping)) or (
        grant_id is not None and not (isinstance(grant_id, str) and books.UUID_RE.fullmatch(grant_id))
    ):
        return None
    session = books.Listed(str(ids[1]), "", str(ids[2]), str(ids[3]), key, found.name, access, grant_id)
    return Listed(str(placement), key, *ask, session)


def listed(desired: Mapping[str, Any] | None) -> dict[str, Listed]:
    """The runs the hub lists to this executor, by attempt; an item out of form is left out, and an older hub lists
    none."""
    central = None if desired is None else desired.get("central")
    relay = central.get("relay") if isinstance(central, Mapping) else None
    values = relay.get("runs") if isinstance(relay, Mapping) else None
    found = {}
    for value in values if isinstance(values, list) else []:
        item = _item(value)
        if item is not None:
            found[item.placement_id] = item
    return found


@dataclass(frozen=True)
class Access:
    """The access a request was sent on: the kind of the order, whose it is (`origin_of`) and the subscription record
    that served it, None without one."""

    kind: str
    origin: str
    record: str | None = None


@dataclass
class Used:
    """What the answers of one model on one access used since the last item."""

    requests: int = 0
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(COUNTS, 0))
    provider_cost: float = 0.0
    at: str = ""
    list_cost: int = 0
    """The sum of the list prices of the single requests in micro-USD (`Meter.finish`), never a price of the sums."""

    def add(self, other: Used) -> None:
        self.requests += other.requests
        for name in COUNTS:
            self.counts[name] += other.counts[name]
        self.provider_cost += other.provider_cost
        self.list_cost += other.list_cost
        self.at = max(self.at, other.at)


def tokens_of(used: Used) -> int:
    """The tokens that count against a run's limit: input, output, cache read and cache write."""
    return sum(used.counts[name] for name in COUNTS if name != "thinking_tokens")


Cost = Callable[[str, Mapping[str, int]], int]
"""The list price in micro-USD of one request by its model and its tokens (`agent_runner.model.catalog`)."""


class Meter:
    """The limits of one run and what it used, shared by the HTTP threads and the loop (module docstring)."""

    def __init__(self, models: tuple[str, ...], max_tokens: int, *, used: int, until: datetime, cost: Cost) -> None:
        self.models = frozenset(models)
        self.max_tokens = max_tokens
        self.until = until
        self.cost = cost
        self._lock = threading.Lock()
        self._used = used
        self._running = 0
        self._closed = False
        self._pending: dict[tuple[str, Access], Used] = {}

    def begin(self, model: str, now: datetime) -> str | None:
        """Take a slot for a request of `model`; the reason it is refused, None when it may go."""
        if model not in self.models:
            return NOT_LISTED
        with self._lock:
            if now >= self.until:
                return books.GRANT_ENDED
            if self._used >= self.max_tokens:
                return USED_UP
            if self._closed or self._running >= PARALLEL:  # a daemon that stops: another try finds the next one
                return BUSY
            self._running += 1
            return None

    def finish(self, model: str, access: Access, used: Used | None, *, unread: bool = False) -> None:
        """Give the slot back, count what the answer to this one request used and price it; None: the request never
        reached the provider."""
        with self._lock:
            self._running -= 1
            if used is not None:
                self._used = self.max_tokens if unread else self._used + tokens_of(used)
                priced = replace(used, list_cost=self.cost(model, used.counts))
                self._pending.setdefault((model, access), Used()).add(priced)

    def close(self) -> int | None:
        """Let no request begin any more; what the run used, None while one is under way (what it uses is not known)."""
        with self._lock:
            self._closed = True
            return None if self._running else self._used

    def take(self) -> dict[tuple[str, Access], Used]:
        with self._lock:
            taken, self._pending = self._pending, {}
            return taken

    def restore(self, taken: Mapping[tuple[str, Access], Used]) -> None:
        """Put back what `take` gave when it could not be written."""
        with self._lock:
            for key, used in taken.items():
                self._pending.setdefault(key, Used()).add(used)

    @property
    def used(self) -> int:
        with self._lock:
            return self._used

    @property
    def idle(self) -> bool:
        """No request runs and nothing waits to be written."""
        with self._lock:
            return self._running == 0 and not self._pending


def model_in(body: bytes) -> str | None:
    """The one model a request of a run asks for; None for a body that is no strict JSON object, names no model, holds
    a routing field, or has a tool that names another model than the request's own (a provider reads such a model as
    well, and it would pass the check)."""
    try:
        data = parse_json(body)
    except ValueError:
        return None
    if not isinstance(data, dict) or guest_gateway.ROUTING_FIELDS & set(data):
        return None
    model, tools = data.get("model"), data.get("tools")
    if not isinstance(model, str) or not wires.MODEL_RE.fullmatch(model):
        return None
    for tool in tools if isinstance(tools, list) else []:
        if isinstance(tool, dict) and tool.get("model", model) != model:
            return None
    return model


START, DELTA, STOP = "message_start", "message_delta", "message_stop"
METERING = (START, DELTA, STOP)
"""The events of a stream that say what it used, and its last one."""


@dataclass
class Reading(guest_gateway.UsageMeter):
    """The guest gateway's own reading of an answer, which also knows whether the answer said what it used in the end:
    the guest's reading passes over what it cannot read, and here that is unknown usage (`unread`)."""

    said: bool = False
    """The answer named its output tokens: a JSON answer in its `usage`, a stream in the `usage` of its last
    `message_delta` (its `message_start` names only what is known before the answer, and a later `message_delta`
    replaces what an earlier one said)."""
    ended: bool = False
    """The stream came to its `message_stop`: no later `message_delta` is missing."""

    @property
    def known(self) -> bool:
        """What the answer used is known to its end: also its input tokens, wherever it named them. The counters of the
        cache may be missing or null, which says that there were none."""
        read = self.said and "input_tokens" in self.tokens and not self.unread
        return read and (self.ended or not self.streaming)

    def _event(self, name: bytes, data: bytes | None) -> None:
        if not any(kind.encode() in name or kind.encode() in (data or b"") for kind in METERING):
            return
        try:
            event = parse_json(data or b"")
        except ValueError:
            event = None
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            self.unread = True
            return
        self._usage_event(event)

    def _message(self, message: object) -> None:
        super()._message(message)
        if not self.streaming:
            self._judge(message)

    def _usage_event(self, event: object) -> None:
        super()._usage_event(event)
        kind = event.get("type") if isinstance(event, dict) else None
        if kind == DELTA:
            self._judge(event)
        if kind in METERING:
            self.ended = kind == STOP

    def _usage(self, usage: object) -> None:
        super()._usage(usage)
        if usage is None:
            return
        values = [(name, usage.get(name)) for name in METERED] if isinstance(usage, dict) else [("", False)]
        if any(value is not None and not self._took(name, value) for name, value in values):
            self.unread = True

    def _took(self, name: str, value: object) -> bool:
        """The counter was read: the guest's reading leaves out what is no count or too large for one."""
        return type(value) is int and self.tokens.get(name) == value

    def _judge(self, holder: object) -> None:
        usage = holder.get("usage") if isinstance(holder, dict) else None
        self.said = isinstance(usage, dict) and self._took("output_tokens", usage.get("output_tokens"))


@dataclass
class Call:
    """One request of a run on its way through the relay (`server.Relay`): what it is counted with at its end, however
    it ends."""

    access: Access
    """The access it is sent on; the last look before it is sent names it (`server.Relay._forward_run`)."""
    free: bool = False
    """The route counts tokens and uses none (`COUNT_ROUTE`): its answer names no usage, and none is missing."""
    sent: bool = False
    """The whole request went to the provider: from here on it may have used tokens, whatever comes back."""
    status: int | None = None
    """The status of the provider's answer; None while there is none."""
    reading: Reading | None = None

    def used(self, at: str) -> Used | None:
        """What the request used as far as its answer said; None: it never went to the provider."""
        if not self.sent:
            return None
        counts = dict.fromkeys(COUNTS, 0)
        if self.reading is None:
            return Used(1, counts, 0.0, at)
        for name, counter in METERED.items():
            counts[counter] = self.reading.tokens.get(name, 0)
        counts["thinking_tokens"] = self.reading.thinking
        return Used(1, counts, self.reading.cost or 0.0, at)

    @property
    def unread(self) -> bool:
        """What the request used is not known: no answer came, a part of it could not be read, or a successful one did
        not say it to its end (`Reading.known`). An error answer uses nothing."""
        if not self.sent or self.free:
            return False
        if self.status is None or self.reading is None:
            return True
        return self.status < ERROR and not self.reading.known


@dataclass(frozen=True, repr=False)
class Issued:
    """A grant just issued; its token exists only in `sealed`."""

    grant_id: str
    placement_id: str
    run_key: str
    token_digest: bytes
    sealed: str

    def __repr__(self) -> str:
        return f"Issued(grant_id={self.grant_id!r}, placement_id={self.placement_id!r})"

    def item(self) -> dict[str, str]:
        """The item of `POST /v1/device/run-relay-grants`."""
        return {
            "placement_id": self.placement_id,
            "grant_id": self.grant_id,
            "run_key": self.run_key,
            "sealed": self.sealed,
        }


def info(placement_id: str) -> bytes:
    """The HPKE `info` of the grant of an attempt."""
    return INFO + placement_id.encode("ascii")


def issue(run: Listed, *, executor: str, relay: str, now: datetime) -> Issued:
    """A new grant of the run, sealed to its VM's key."""
    token, grant_id = secrets.token_bytes(grants.TOKEN_BYTES), uuid7()
    document = {
        "executor": executor,
        "grant_id": grant_id,
        "issued_at": grants.time_text(now),
        "placement_id": run.placement_id,
        "relay": relay,
        "token": b64u_encode(token),
        "v": VERSION,
        "wire": wires.ANTHROPIC_MESSAGES.name,
    }
    plaintext = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    sealed = hpke.seal(b64u_decode(run.run_key, 32), info(run.placement_id), plaintext)
    return Issued(grant_id, run.placement_id, run.run_key, grants.digest(token), b64u_encode(sealed))


INSERT = (
    "INSERT INTO runner.run_grant (grant_id, placement_id, run_key, token_digest, issued_at)"
    " VALUES (%s, %s, %s, %s, %s)"
)
END = "UPDATE runner.run_grant SET ended_at = %s WHERE grant_id = %s AND ended_at IS NULL"
WITHDRAW = (
    "UPDATE runner.run_grant g SET ended_at = %s WHERE g.ended_at IS NULL AND NOT EXISTS ("
    "SELECT 1 FROM unnest(%s::uuid[], %s::text[]) AS s (placement_id, run_key)"
    " WHERE s.placement_id = g.placement_id AND s.run_key = g.run_key)"
    " RETURNING g.grant_id::text, g.placement_id::text"
)
"""End every grant but those of the given attempts with their keys (`Runs.end_withdrawn`)."""
RESERVE = "UPDATE runner.run_grant SET used_tokens = GREATEST(used_tokens, %s) WHERE grant_id = %s"
"""The whole limit counts as used while the grant is served (`Runs._reserve`)."""
KEEP = "UPDATE runner.run_grant SET used_tokens = %s WHERE placement_id = %s"
"""What was really used takes the place of the reservation (`Runs.close`)."""
LOAD = (
    "SELECT placement_id::text, grant_id::text, run_key, token_digest, used_tokens, issued_at, ended_at IS NOT NULL"
    " FROM runner.run_grant WHERE ended_at IS NULL OR placement_id = ANY(%s::uuid[])"
)


@dataclass(frozen=True)
class Held:
    """A grant of this executor as its store keeps it."""

    grant_id: str
    run_key: str
    token_digest: bytes
    used: int
    issued_at: datetime
    ended: bool


def _access_of(run: Listed) -> tuple[Any, ...]:
    """What the credential of a run follows from: its session's family and owner, and the access its order names. The
    order's number, its wait and its cause change no credential."""
    session, order = run.session, run.session.access or {}
    named = tuple(order.get(name) for name in ("kind", "source", "subscription_id"))
    return (session.family, session.owner_id, session.org_id, *named)


Resolve = Callable[[books.Listed, str], Awaitable[books.Served]]
Entries = tuple[dict[bytes, tuple[str, str]], dict[str, books.Served]]
"""What the relay's book takes: the grants by their digest, and what is served by its key."""


@dataclass
class Runs:
    """The loop's state for runs (module docstring); one per `loop.Relay`."""

    executor: str
    relay_url: str
    hub: Any
    store: Any
    enqueue: Callable[[Any, str, Mapping[str, Any]], Awaitable[Any]]
    cost: Cost
    """What the meters price each request with (`Meter.finish`)."""
    log: Callable[[str], None] = lambda _text: None
    meters: dict[str, Meter] = field(default_factory=dict)
    unposted: dict[str, Issued] = field(default_factory=dict)
    """The grants the hub has not answered yet, by attempt: posted again with the same ID."""
    known: dict[str, Listed] = field(default_factory=dict)
    """The runs as the last whole pass read them, by attempt: what its entries were resolved for (`withdrawn`)."""
    steady: frozenset[tuple[str, str]] | None = None
    """The attempts, each with its key, that every list named since the store last took the withdrawals
    (`end_withdrawn`, `_settle`); None: there was no list since. A stored grant of any other attempt was withdrawn
    meanwhile and ends, also when the newest list names its attempt again. Kept as what stayed, not as what went, so it
    also holds for grants stored before a restart."""
    names_records: bool = False
    """The hub of the newest desired state takes the record in `run_usage` (`served.takes_run_records`). Asked when an
    item is written, not when its access was resolved: the hub may have changed between."""

    def told(self, desired: Mapping[str, Any] | None) -> None:
        """A pass begins with `desired`, also one without a list of the hub."""
        self.names_records = takes_run_records(desired)

    def withdrawn(self, desired: Mapping[str, Any], entries: Entries) -> Entries:
        """`entries`, the last pass's, without what `desired` takes away (module docstring): a run it no longer lists,
        or lists with another key, is gone with its grant, and one whose access is another keeps its grant and is
        served nothing until its new access is resolved. In memory, so nothing here can fail or wait."""
        now, digests, served = listed(desired), dict(entries[0]), dict(entries[1])
        named = frozenset((placement, run.run_key) for placement, run in now.items())
        self.steady = steady = named if self.steady is None else self.steady & named
        self.unposted = {key: grant for key, grant in self.unposted.items() if (key, grant.run_key) in steady}
        for digest, (_grant_id, key) in entries[0].items():
            placement = key.removeprefix(KEY)
            run, before = now.get(placement), self.known.get(placement)
            if run is None or before is None or run.run_key != before.run_key:
                del digests[digest], served[key]
            elif _access_of(run) != _access_of(before):
                served[key] = replace(served[key], injection=None, secret=None, upstream=None, refusal=books.NO_ACCESS)
        return digests, served

    async def end_withdrawn(self, now: datetime) -> None:
        """End in the store what the lists withdrew (`steady`), so a restart brings none of it back either. The relay's
        book lost it before (`withdrawn`), so no request waits for this. When the store takes no write, `steady` stays
        for the next try."""
        if self.steady is None:
            return
        kept = sorted(self.steady)
        async with self.store.transaction() as conn:
            values = (now, [placement for placement, _key in kept], [key for _placement, key in kept])
            ended = await (await conn.execute(WITHDRAW, values)).fetchall()
        self.steady = None  # committed
        for grant_id, placement in ended:
            self.log(f"relay.run_grant_ended grant_id={grant_id} placement_id={placement}")

    async def run_pass(self, desired: Mapping[str, Any], resolve: Resolve, now: datetime) -> Entries:
        """End, issue and post the grants of the runs the hub lists, and what the book serves of them."""
        runs = listed(desired)
        held = await self._settle(runs, now)
        await self._issue(runs, held, now)
        await self._post(now, held)
        await self._reserve(runs, held)
        found: Entries = ({}, {})
        for placement, grant in held.items():
            if grant.ended:
                continue
            run, meter = runs[placement], self.meters[placement]
            served = await resolve(run.session, grant.grant_id)
            found[0][grant.token_digest] = (grant.grant_id, KEY + placement)
            # without the order's number: what an answer says of the access is reported by the session's own requests
            access = Access(
                str(run.session.kind), origin_of(run.session.access, served.secret), _record_id(served.record_id)
            )
            # nor with the record: a run's program calls the relay itself, without a gateway that would keep it back;
            # the hub learns it from the item `run_usage` alone
            found[1][KEY + placement] = replace(served, seq=None, record_id=None, run=meter, run_access=access)
        live = {placement for placement, grant in held.items() if not grant.ended}
        self.meters = {key: meter for key, meter in self.meters.items() if key in live or not meter.idle}
        self.known = runs
        return found

    async def _settle(self, runs: Mapping[str, Listed], now: datetime) -> dict[str, Held]:
        """The grants of the listed runs, ended ones included; every other grant, every one too old and every one that
        was withdrawn and has not ended in the store yet (`steady`) ends."""
        held: dict[str, Held] = {}
        steady = self.steady
        async with self.store.transaction() as conn:
            cursor = await conn.execute(LOAD, (sorted(runs),))
            for placement, grant_id, key, digest, used, issued_at, ended in await cursor.fetchall():
                grant = Held(grant_id, key, bytes(digest), int(used), issued_at, ended)
                over = placement not in runs or runs[placement].run_key != key or issued_at + LIFETIME <= now
                over = over or (steady is not None and (placement, key) not in steady)
                if over and not ended:
                    await conn.execute(END, (now, grant_id))
                    self.log(f"relay.run_grant_ended grant_id={grant_id} placement_id={placement}")
                    grant = replace(grant, ended=True)
                if over:
                    self.unposted.pop(placement, None)
                if placement in runs:
                    held[placement] = grant
        self.steady = None  # committed: what was withdrawn has ended in the store
        return held

    async def _reserve(self, runs: Mapping[str, Listed], held: Mapping[str, Held]) -> None:
        """Book the whole limit of every grant this daemon begins to serve, before the relay's book names it, and give
        it its meter with what was used before (module docstring, "The restart"). The meter is kept as soon as the
        reservation is written: a pass that fails later finds it, and never reads the reservation as usage."""
        begun = [(runs[key], grant) for key, grant in held.items() if not grant.ended and key not in self.meters]
        if not begun:
            return
        async with self.store.transaction() as conn:
            for run, grant in begun:
                await conn.execute(RESERVE, (run.max_tokens, grant.grant_id))
        for run, grant in begun:
            until = grant.issued_at + LIFETIME
            self.meters[run.placement_id] = Meter(
                run.models, run.max_tokens, used=grant.used, until=until, cost=self.cost
            )

    async def close(self) -> None:
        """The daemon stops in order: refuse every new request, write what the runs used, and put the real count in the
        place of the reservation of each run without a request under way. Whatever cannot be written stays reserved."""
        closed = [(meter.close(), placement) for placement, meter in self.meters.items()]
        await self.flush()
        counts = [(used, placement) for used, placement in closed if used is not None]
        if not counts:
            return
        try:
            async with self.store.transaction() as conn:
                for values in counts:
                    await conn.execute(KEEP, values)
        except Exception as exc:
            self.log(f"relay.run_counts_unwritten count={len(counts)} error={type(exc).__name__}")

    async def _issue(self, runs: Mapping[str, Listed], held: dict[str, Held], now: datetime) -> None:
        """A grant for every listed run that never had one."""
        issued = []
        for placement, run in runs.items():
            if placement in held or run.session.grant_id is not None:
                continue
            try:
                issued.append(issue(run, executor=self.executor, relay=self.relay_url, now=now))
            except CryptoError:  # a key nothing can be sealed to: this run gets no grant, the others go on
                self.log(f"relay.run_key_unusable placement_id={placement}")
        if not issued:
            return
        async with self.store.transaction() as conn:
            for grant in issued:
                values = (grant.grant_id, grant.placement_id, grant.run_key, grant.token_digest, now)
                await conn.execute(INSERT, values)
        for grant in issued:
            self.unposted[grant.placement_id] = grant
            held[grant.placement_id] = Held(grant.grant_id, grant.run_key, grant.token_digest, 0, now, ended=False)
            self.log(f"relay.run_grant_issued grant_id={grant.grant_id} placement_id={grant.placement_id}")

    async def _post(self, now: datetime, held: dict[str, Held]) -> None:
        """Post the grants the hub has not answered; one it refuses ends."""
        waiting = list(self.unposted.values())[:POSTS]
        if not waiting:
            return
        try:
            answer = await self.hub.request("POST", TARGET, {"items": [grant.item() for grant in waiting]})
        except Exception as exc:
            self.log(f"relay.run_grants_unposted count={len(waiting)} error={type(exc).__name__}")
            return  # the hub may hold them: the next pass posts the same grants again
        found = answer.get("stored") if isinstance(answer, Mapping) else None
        stored: list[Any] = found if isinstance(found, list) else []
        for grant in waiting:
            del self.unposted[grant.placement_id]
            if grant.grant_id in stored:
                continue
            async with self.store.transaction() as conn:
                await conn.execute(END, (now, grant.grant_id))
            held[grant.placement_id] = replace(held[grant.placement_id], ended=True)
            self.log(f"relay.run_grant_refused grant_id={grant.grant_id} placement_id={grant.placement_id}")

    async def flush(self) -> None:
        """Write what the runs used (module docstring); what cannot be written waits for the next flush and holds
        neither the other runs nor the reports of the sessions back."""
        for placement, meter in list(self.meters.items()):
            taken = meter.take()
            if not taken:
                continue
            try:
                async with self.store.transaction() as conn:
                    for (model, access), used in taken.items():
                        await self.enqueue(conn, "run_usage", self._body(placement, model, access, used))
            except BaseException as exc:
                meter.restore(taken)
                if not isinstance(exc, Exception):
                    raise
                self.log(f"relay.run_usage_unwritten placement_id={placement} error={type(exc).__name__}")

    def _body(self, placement: str, model: str, access: Access, used: Used) -> dict[str, Any]:
        basis = COST_BASIS[access.kind]
        cost = round(used.provider_cost * 1_000_000) if basis == "provider" else used.list_cost
        body = {
            "placement_id": placement,
            "model": model,
            "delta": {"requests": used.requests, **used.counts, "cost_micro_usd": cost},
            "cost_basis": basis,
            "access_origin": access.origin,
            "at": used.at,
        }
        return {**body, "subscription_id": access.record} if access.record and self.names_records else body
