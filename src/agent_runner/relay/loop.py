"""The central executor's side of the model relay (ADR-538 section 3a, steps 2, 3, 6 and 7 of the session's path).

One `Relay` per central executor (`CENTRAL_EXECUTOR=on` with `RELAY_URL` and `RELAY_LISTEN`); its `run_pass(desired)`
runs after every desired state and every `PASS_S` seconds:

1. **The hub's list** (`book.listed`): the live sessions on platform devices the hub lists to this executor.
2. **End** every grant of this executor whose session is no longer listed, whose boot key is no longer the session's,
   or for which the hub lists another grant (`grants.end`): its token is refused from then on.
3. **Issue** a grant for every listed session the hub lists without a grant for its current boot key and for which
   this executor holds none yet (`grants.issue`), keep its digest (`grants.store`) and post the sealed items
   (`POST /v1/device/relay-grants`); an item the hub refuses is ended at once.
4. **Resolve** the credential of each session's current order (`resolve`, through the `Resolver` of the executor:
   the owner's record, the further subscription with its sealed use, the operator's pool, the platform key). A
   check that fails is reported once per order as `access_refused {session_id, seq, reason}` and the session is served
   nothing until the next order; the relay takes no other access.
5. **Replace** the book the HTTP threads read (`book.Book.replace`).
6. **Report** what the HTTP threads observed (`book.Reports`): `access_observation` (the body of
   `model.orders.observation`, also with `retry_after`) and, at most once per access per `WINDOW_S`, a `quota`
   reading of the windows an answer carried.

The loop decides nothing: which access a session runs on is the hub's order, which grant counts is the hub's list.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from agent_runner.crypto.errors import CryptoError
from agent_runner.model import orders
from agent_runner.relay import book as books
from agent_runner.relay import families, grants

TARGET = "/v1/device/relay-grants"
PASS_S = 30.0
WINDOW_S = 60.0
ORDER_INVALID = orders.ORDER_INVALID
UPSTREAM_UNSET = "upstream_unset"


class Resolver(Protocol):
    """How the central executor opens the credential of an order (module docstring, step 4)."""

    def upstream(self, injection: families.Injection) -> str | None: ...

    async def secret(self, listed: books.Listed, injection: families.Injection) -> families.Secret | str: ...


class Hub(Protocol):
    async def request(self, method: str, target: str, body: Mapping[str, Any]) -> Any: ...


class Store(Protocol):
    """The executor's store: a transaction that yields a connection (grants, outbox)."""

    def transaction(self) -> Any: ...


Enqueue = Callable[[Any, str, Mapping[str, Any]], Awaitable[Any]]


async def resolve(item: books.Listed, grant_id: str, resolver: Resolver) -> books.Served:
    """What the relay serves the session `item` with its grant `grant_id` (module docstring, step 4)."""
    family = families.FAMILIES[item.family]
    access = item.access or {}
    subscription = access.get("subscription_id")
    served = books.Served(
        session_id=item.session_id,
        grant_id=grant_id,
        family=family,
        seq=item.seq,
        kind=item.kind,
        owner_id=item.owner_id,
        subscription_id=subscription if isinstance(subscription, str) else None,
    )
    if item.kind is None or item.seq is None:
        return _with(served, refusal=books.NO_ACCESS)
    injection = family.kinds.get(item.kind)
    if injection is None:
        return _with(served, refusal=ORDER_INVALID)
    upstream = resolver.upstream(injection)
    if upstream is None:
        return _with(served, refusal=UPSTREAM_UNSET)
    found = await resolver.secret(item, injection)
    if isinstance(found, str):
        return _with(served, refusal=found)
    owner = found.fields.get("owner_id")
    return _with(
        served,
        injection=injection,
        secret=found,
        upstream=upstream,
        owner_id=owner if isinstance(owner, str) else item.owner_id,
    )


def _with(served: books.Served, **changes: Any) -> books.Served:
    values = {name: getattr(served, name) for name in served.__dataclass_fields__}
    values.update(changes)
    return books.Served(**values)


def quota_body(observation: books.Observation) -> dict[str, Any] | None:
    """The `quota` reading of the windows an answer carried; None when it carried none or the access is no
    subscription (an API key and the platform key have no windows)."""
    if not observation.windows or observation.kind != "subscription" or not observation.owner_id:
        return None
    body: dict[str, Any] = {
        "owner_id": observation.owner_id,
        "windows": [dict(window) for window in observation.windows],
        "fetched_at": observation.at,
    }
    if observation.subscription_id is not None:
        body["subscription_id"] = observation.subscription_id
    return body


@dataclass
class Relay:
    """The loop's state (module docstring)."""

    executor: str
    relay_url: str
    resolver: Resolver
    hub: Hub
    store: Store
    enqueue: Enqueue
    book: books.Book = field(default_factory=books.Book)
    reports: books.Reports = field(default_factory=books.Reports)
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    clock: Callable[[], float] = lambda: 0.0
    log: Callable[[str], None] = lambda _text: None
    refused: dict[str, int] = field(default_factory=dict)
    """The order `seq` whose refusal was reported, by session (once per order)."""
    windows: dict[str, float] = field(default_factory=dict)
    """The clock of the last `quota` reading sent, by access key."""

    async def run_pass(self, desired: Mapping[str, Any] | None) -> None:
        listed = books.listed(desired)
        now = self.now()
        async with self.store.transaction() as conn:
            rows = await grants.load(conn)
            live: dict[str, tuple[str, str, bytes]] = {}
            for grant_id, session_id, boot_key, token_digest in rows:
                item = listed.get(session_id)
                if (
                    item is None
                    or item.boot_key != boot_key
                    or (item.grant_id is not None and item.grant_id != grant_id)
                ):
                    await grants.end(conn, grant_id, now)
                    self.log(f"relay.grant_ended grant_id={grant_id} session_id={session_id}")
                    continue
                live[grant_id] = (session_id, boot_key, token_digest)
        stored = await self._issue(listed, live, now)
        served: dict[str, books.Served] = {}
        for grant_id, (session_id, _boot_key, _digest) in live.items():
            item = listed[session_id]
            # the hub's newest grant for the session's key: the one it lists, or the one it stored in this pass
            if item.grant_id != grant_id and not (item.grant_id is None and grant_id in stored):
                continue  # issued earlier and not (yet) the one the hub lists
            served[session_id] = await resolve(item, grant_id, self.resolver)
        await self._report_refusals(served)
        self.book.replace({value[2]: (grant_id, value[0]) for grant_id, value in live.items()}, served)
        await self.flush()

    async def _issue(
        self, listed: Mapping[str, books.Listed], live: dict[str, tuple[str, str, bytes]], now: datetime
    ) -> set[str]:
        """Issue, keep and post the grants the hub's list asks for (module docstring, step 3); the IDs the hub
        stored."""
        held = {(session_id, boot_key) for session_id, boot_key, _digest in live.values()}
        issued = []
        for item in listed.values():
            if item.grant_id is not None or (item.session_id, item.boot_key) in held:
                continue
            try:
                grant = grants.issue(
                    session_id=item.session_id,
                    device_id=item.device_id,
                    executor=self.executor,
                    boot_key=item.boot_key,
                    family=item.family,
                    wire=families.FAMILIES[item.family].wire.name,
                    relay=self.relay_url,
                    now=now,
                )
            except CryptoError:
                # a key nothing can be sealed to (a small-order point): no grant, and the other sessions go on
                self.log(f"relay.boot_key_unusable session_id={item.session_id}")
                continue
            issued.append(grant)
        if not issued:
            return set()
        async with self.store.transaction() as conn:
            for grant in issued:
                await grants.store(conn, grant, now)
        try:
            answer = await self.hub.request("POST", TARGET, {"items": [grant.item() for grant in issued]})
        except Exception:
            # not posted: ended here, so the next pass issues anew instead of holding a grant the hub never got
            answer = None
            self.log(f"relay.grants_unposted count={len(issued)}")
        listed_stored = answer.get("stored") if isinstance(answer, Mapping) else None
        stored = {str(entry) for entry in listed_stored} if isinstance(listed_stored, list) else set()
        async with self.store.transaction() as conn:
            for grant in issued:
                if grant.grant_id not in stored:
                    await grants.end(conn, grant.grant_id, now)
                    self.log(f"relay.grant_refused grant_id={grant.grant_id} session_id={grant.session_id}")
                else:
                    live[grant.grant_id] = (grant.session_id, grant.boot_key, grant.token_digest)
                    self.log(f"relay.grant_issued grant_id={grant.grant_id} session_id={grant.session_id}")
        return stored

    async def _report_refusals(self, served: Mapping[str, books.Served]) -> None:
        due = [
            item
            for item in served.values()
            if item.refusal not in (None, books.NO_ACCESS, UPSTREAM_UNSET)
            and item.seq is not None
            and self.refused.get(item.session_id) != item.seq
        ]
        if not due:
            return
        async with self.store.transaction() as conn:
            for item in due:
                body = {"session_id": item.session_id, "seq": item.seq, "reason": item.refusal}
                await self.enqueue(conn, "access_refused", body)
        for item in due:
            assert item.seq is not None
            self.refused[item.session_id] = item.seq

    async def flush(self) -> None:
        """Write what the HTTP threads observed (module docstring, step 6)."""
        taken = self.reports.take()
        if not taken:
            return
        async with self.store.transaction() as conn:
            for observation in taken:
                if observation.seq is not None:
                    body = orders.observation(
                        observation.session_id, observation.seq, observation.record, observation.at, wait=True
                    )
                    if body is not None:
                        await self.enqueue(conn, "access_observation", body)
                reading = quota_body(observation)
                key = f"{observation.owner_id}:{observation.subscription_id or 'own'}"
                if reading is not None and self.clock() - self.windows.get(key, float("-inf")) >= WINDOW_S:
                    await self.enqueue(conn, "quota", reading)
                    self.windows[key] = self.clock()
