"""The central executor's side of the model relay (ADR-538 section 3a, steps 2, 3, 6 and 7 of the session's path).

One `Relay` per central executor (`relay.tasks.executor_named`, with `RELAY_URL` and `RELAY_LISTEN`); its
`run_pass(desired)` runs after every desired state and every `PASS_S` seconds:

0. **No list, no change**: while the desired state carries no `central.relay.sessions` (none yet after a start of
   the control process, or none for this executor) the pass ends no grant and issues none; it only writes reports.
1. **The hub's list** (`book.listed`): the live sessions on platform devices the hub lists to this executor; a
   session another valid executor serves is not in it (`agent_hub.central.relay.listed`).
2. **The grant of each session** (`Relay._targets`): the grant the hub stored in an earlier pass and does not list
   yet (`pending`), else the listed grant when this executor holds it for the session's current boot key. **End**
   every other grant of this executor (`grants.end`): its token is refused from then on.
3. **Issue** a grant for every listed session without one - the hub lists none (`grant_id` null: no grant, or its
   executor failed), or it lists one this executor no longer holds (lost, or ended while the session was briefly out
   of the list) - (`grants.issue`), keep its digest (`grants.store`) and post the sealed items
   (`POST /v1/device/relay-grants`); an item the hub refuses is ended at once.
4. **Resolve** the credential of each session's current order (`resolve`, through the `Resolver` of the executor:
   the owner's record, the further subscription with its sealed use, the operator's pool, the platform key). A
   check that fails is reported once per order as `access_refused {session_id, seq, reason}` and the session is served
   nothing until the next order; the relay takes no other access.
5. **Replace** the book the HTTP threads read (`book.Book.replace`). It counts as loaded once a pass came here with the
   grants of the placed test runs read as well (`runs_read`); before, a token it does not name is not judged.
6. **Report** what the HTTP threads observed (`book.Reports`): `access_observation` (the body of
   `model.orders.observation`, also with `retry_after`) and, at most once per access per `WINDOW_S`, a `quota`
   reading of the windows an answer carried, which names the record whose token was sent (`read_copy`,
   `quota.reading`; another login that takes its place is an access of its own); observations dropped at the bound of
   `book.Reports` are logged. The memories of reported refusals and readings keep only listed sessions and readings
   younger than `WINDOW_S`.

Between steps 4 and 5 the pass takes the grants of the placed test runs that asked for model access (`runs`, ADR-2970):
listed, issued, limited and ended on their own, resolved as a session's, and put into the same book beside them. What
the desired state withdraws from them leaves the book and then the store before step 1 (`Relay.withdraw`), so no failure
of the pass keeps it, and a run listed again after a failed pass or a restart does not get it back
(`runs.Runs.end_withdrawn`).

The loop decides nothing: which access a session runs on is the hub's order, which grant counts is the hub's list.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from agent_guest.gateway_credentials import NO_SUBSCRIPTION
from agent_runner.crypto.errors import CryptoError
from agent_runner.model import orders
from agent_runner.quota import reading
from agent_runner.relay import book as books
from agent_runner.relay import families, grants
from agent_runner.relay import runs as placed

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
    # the record the secret was opened from: the one the order names, for the owner's own the one the resolver opened
    record = served.subscription_id or found.fields.get("record_id")
    if item.kind != "subscription":
        record = NO_SUBSCRIPTION
    elif not isinstance(record, str) or books.UUID_RE.fullmatch(record) is None:
        record = None
    return _with(
        served,
        injection=injection,
        secret=found,
        upstream=upstream,
        owner_id=owner if isinstance(owner, str) else item.owner_id,
        record_id=record,
    )


def _with(served: books.Served, **changes: Any) -> books.Served:
    values = {name: getattr(served, name) for name in served.__dataclass_fields__}
    values.update(changes)
    return books.Served(**values)


def quota_body(observation: books.Observation, desired: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """The `quota` reading of the windows an answer carried; None when it carried none or the access is no
    subscription (an API key and the platform key have no windows). It names the copy of the record it was made of
    towards a hub whose state `desired` takes that."""
    if not observation.windows or observation.kind != "subscription" or not observation.owner_id:
        return None
    body: dict[str, Any] = {
        "owner_id": observation.owner_id,
        "windows": [dict(window) for window in observation.windows],
        "fetched_at": observation.at,
    }
    if observation.subscription_id is not None:
        body["subscription_id"] = observation.subscription_id
    return {**body, **reading.copy_of(desired, observation.copy)}


def quota_key(observation: books.Observation) -> str:
    """The access whose readings are sent at most once per `WINDOW_S`: a late one of a former login never holds back
    the first one of the login in its place."""
    key = f"{observation.owner_id}:{observation.subscription_id or 'own'}"
    return key if observation.copy is None else f"{key}:{observation.copy['sig']}"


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
    """The order `seq` whose refusal was reported, by session (once per order); only for listed sessions."""
    windows: dict[str, float] = field(default_factory=dict)
    """The clock of the last `quota` reading sent, by access key; only readings younger than `WINDOW_S`."""
    pending: dict[str, str] = field(default_factory=dict)
    """The grant the hub stored for a session that its list does not name yet (the desired state with it follows)."""
    runs: placed.Runs | None = None
    """The grants of the placed test runs (ADR-2970); None: this relay serves sessions only."""
    run_entries: placed.Entries = field(default_factory=lambda: ({}, {}))
    runs_read: bool = False
    """`run_entries` come from a whole pass of `runs` since the start or the last `unload`."""
    desired: Mapping[str, Any] | None = None
    """The desired state of the last pass."""
    newest: Callable[[], Mapping[str, Any] | None] | None = None
    """The desired state the runner holds now; None: the one of the last pass."""

    def state(self) -> Mapping[str, Any] | None:
        """What the hub takes is asked of this one when an item is written: a pass may wait for the hub for a minute,
        and the hub may have changed meanwhile."""
        return self.desired if self.newest is None else self.newest()

    async def run_pass(self, desired: Mapping[str, Any] | None) -> None:
        self.desired = desired
        if not books.present(desired):
            # no list of the hub (no desired state yet, or none for this executor): nothing is ended or issued
            await self.flush()
            return
        await self.withdraw(desired)
        listed = books.listed(desired)
        now = self.now()
        async with self.store.transaction() as conn:
            held = {row[0]: (row[1], row[2], row[3]) for row in await grants.load(conn)}
            targets = self._targets(listed, held)
            for grant_id, (session_id, _boot_key, _digest) in held.items():
                if targets.get(session_id) != grant_id:
                    await grants.end(conn, grant_id, now)
                    self.log(f"relay.grant_ended grant_id={grant_id} session_id={session_id}")
        live = {targets[session_id]: held[targets[session_id]] for session_id in targets}
        for grant in await self._issue(listed, targets, now):
            targets[grant.session_id] = grant.grant_id
            self.pending[grant.session_id] = grant.grant_id
            live[grant.grant_id] = (grant.session_id, grant.boot_key, grant.token_digest)
        served = {
            session_id: await resolve(listed[session_id], grant_id, self.resolver)
            for session_id, grant_id in targets.items()
        }
        await self._report_refusals(served)
        run_grants, run_served = await self._run_entries(desired, now)
        session_grants = {value[2]: (grant_id, value[0]) for grant_id, value in live.items()}
        complete = self.runs is None or self.runs_read
        self.book.replace({**run_grants, **session_grants}, {**run_served, **served}, complete=complete)
        self.refused = {session_id: seq for session_id, seq in self.refused.items() if session_id in listed}
        self.windows = {key: at for key, at in self.windows.items() if self.clock() - at < WINDOW_S}
        await self.flush()

    def unload(self) -> None:
        """No certificate names this device (any more): nothing is served, and no entry of a run comes back. No grant
        ended by this, and the store keeps them all: the book is not loaded until the next complete pass."""
        self.run_entries, self.runs_read = ({}, {}), False
        self.book.unload()

    async def withdraw(self, desired: Mapping[str, Any] | None) -> None:
        """Take what `desired` withdraws from the placed test runs out of the book at once (`runs.Runs.withdrawn`),
        before a step that can fail or wait - the pass calls it first, and the task before it asks the hub for the
        secrets (`tasks.run`): neither a failure of the sessions nor one of the runs nor a hub that hangs keeps an
        authorization the hub removed. Then its grant ends in the store (`runs.Runs.end_withdrawn`); a store that fails
        keeps it out of the book all the same. A desired state without the hub's list withdraws nothing."""
        if self.runs is not None and desired is not None and books.present(desired):
            self.run_entries = self.runs.withdrawn(desired, self.run_entries)
            self.book.amend(placed.KEY, *self.run_entries)
            try:
                await self.runs.end_withdrawn(self.now())
            except Exception as exc:
                self.log(f"relay.run_withdrawal_unwritten error={type(exc).__name__}")

    async def _run_entries(self, desired: Mapping[str, Any] | None, now: datetime) -> placed.Entries:
        """What the book holds of the placed test runs (`runs`); a failure of theirs never holds the sessions back:
        the entries of the last pass stay without what this desired state withdrew (`withdraw`), each still
        bounded by its own end."""
        if self.runs is None or desired is None:
            return {}, {}

        async def served(item: books.Listed, grant_id: str) -> books.Served:
            return await resolve(item, grant_id, self.resolver)

        try:
            self.run_entries = await self.runs.run_pass(desired, served, now)
            self.runs_read = True
        except Exception as exc:
            self.log(f"relay.runs_failed error={type(exc).__name__}")
        return self.run_entries

    def _targets(
        self, listed: Mapping[str, books.Listed], held: Mapping[str, tuple[str, str, bytes]]
    ) -> dict[str, str]:
        """The grant each listed session is served with: the one the hub stored in an earlier pass and does not list
        yet (`pending`, the hub's newest), else the one the hub lists when this executor holds it for the session's
        current key. A session without one gets a new grant (`_issue`): also when the hub lists a grant this executor
        no longer holds (lost, or ended while the session was briefly out of the list)."""

        def holds(grant_id: str | None, item: books.Listed) -> bool:
            return grant_id is not None and held.get(grant_id, ("", "", b""))[:2] == (item.session_id, item.boot_key)

        found: dict[str, str] = {}
        for session_id, item in listed.items():
            waiting = self.pending.get(session_id)
            if holds(waiting, item):
                found[session_id] = str(waiting)
            elif holds(item.grant_id, item):
                found[session_id] = str(item.grant_id)
        self.pending = {
            session_id: grant_id
            for session_id, grant_id in self.pending.items()
            if found.get(session_id) == grant_id and listed[session_id].grant_id != grant_id
        }
        return found

    async def _issue(
        self, listed: Mapping[str, books.Listed], targets: Mapping[str, str], now: datetime
    ) -> list[grants.Issued]:
        """Issue, keep and post a grant for every listed session without one (module docstring, step 3); the grants
        the hub stored."""
        issued = []
        for item in listed.values():
            if item.session_id in targets:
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
            return []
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
        kept = []
        async with self.store.transaction() as conn:
            for grant in issued:
                if grant.grant_id not in stored:
                    await grants.end(conn, grant.grant_id, now)
                    self.log(f"relay.grant_refused grant_id={grant.grant_id} session_id={grant.session_id}")
                else:
                    kept.append(grant)
                    self.log(f"relay.grant_issued grant_id={grant.grant_id} session_id={grant.session_id}")
        return kept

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

    async def close(self) -> None:
        """The daemon stops, and its server takes no connection any more: keep what the runs used
        (`runs.Runs.close`)."""
        if self.runs is not None:
            await self.runs.close()

    async def flush(self) -> None:
        """Write what the HTTP threads observed (module docstring, step 6), and what the runs used."""
        if self.runs is not None:
            await self.runs.flush()
        dropped = self.reports.dropped()
        if dropped:
            self.log(f"relay.reports_dropped count={dropped}")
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
                body, key = quota_body(observation, self.state()), quota_key(observation)
                if body is not None and self.clock() - self.windows.get(key, float("-inf")) >= WINDOW_S:
                    await self.enqueue(conn, "quota", body)
                    self.windows[key] = self.clock()
