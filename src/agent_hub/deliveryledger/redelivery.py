"""The redelivery of the deliveries the ledger found missing: step 5 of a pass (ADR-2032 S1c, `ledger.pass_hook`).

A redelivery is a write at GitHub (`POST /app/hook/deliveries/{id}/attempts`, or an owner's webhook's), so every part
of it is bounded, and it runs only where nothing else decides the gap: while the switch `github_delivery_redelivery`
is on, in a pass whose walk ended (no saved cursor, no failed or held list request) and with no import of the hook
pending, since a gap an import closes is never asked (`ledger._redeliver`, which guards it: a failure is logged and
counted `error` and never stops the comparison).

1. **Unrecorded asks first.** An ask is counted before its request leaves and its answer recorded after; a pass that
   ended between the two leaves the ask pending, and the next pass records it `unrecorded` (`askstore.recover_pending`).
2. **Only where the webhook posts to this hub.** The App's webhook's address is read at most once in
   `ADDRESS_SECONDS` (`GET /app/hook/config`, under the App's budget like every request of the ledger) and compared
   with this hub's public webhook address; a webhook that posts elsewhere is `foreign_address` on the hook's row and
   in the route, and nothing is asked for it. An owner's webhook is followed only when it posts here
   (`sources.refresh`). Without a read yet nothing is asked.
3. **No ask while the hook is held** (`ask_hold_until`, below).
4. **Which gaps.** A `failed` or `unstored` gap is due when it opens. A `signature` gap is due only once the hook
   accepted a delivery sent after it (`accepted_at`: the newest delivery the hub stored that GitHub lists accepted, kept
   on the hook's row) and, if it was asked before, one accepted after its last ask and not before the wait of that ask
   (`WAITS`); GitHub signs a redelivery with the hook's current secret, so before that it would be refused again
   (`askstore.arm_signature`, once per accepted delivery: `armed_through`). An asked `signature` gap is due again only
   that way, never by its wait alone, so a second wrong secret spends no ask. A gap of S1a's version has no attempt and
   is never asked.
5. **The ask.** In the order the gaps became due, each in one lease-checked transaction before the request
   (`askstore.take`): the gap's ask (due again after `WAITS[asks]` - 2 minutes, 15 minutes, 2 hours, 12 hours, about
   14.3 hours in all, inside GitHub's three days -, a `signature` gap through step 4; after `askstore.MAX_ASKS` = 5
   never again) and its identity's ask in the rolling hour. Then the request, then its answer (`askstore.answered`).
6. **GitHub's answer** (`listing.asked`). `asked` (`202`), `refused` (another `4XX`) and a request without an answer
   (`no_answer`: `SENT_CODES`, GitHub may have executed it) keep the gap's ask; `gone` (`404`, `422`) closes the gap
   `expired`. `rate_limited`, `unauthorized`, `forbidden` (a `403` that is no rate limit) and `server_error` (`5XX`)
   are the hook's (`HOOK_OUTCOMES`): the gap's ask is taken back, the pass asks nothing more, and the hook is held -
   until GitHub's `Retry-After` or reset where it names one, else `HOLD_SECONDS` doubling with each hold in a row up to
   `MAX_HOLD_SECONDS` - so nothing is asked every pass. A request the source did not send (its own hold, an unverified
   provider) is counted `not_sent`, its ask taken back, and ends the pass's asks.

**The bounds, per identity GitHub counts the asks against** (`Source.identity`): GitHub's secondary limits for content
writes are 80 a minute and 500 an hour per identity, shared by every write of that identity. The App's JWT (`app:<App
ID>`) writes nothing else that counts as content, so its asks may take half of the hour: `PER_PASS["app"]` = 4 a pass (8
a minute) and `PER_HOUR["app"]` = 240 a rolling hour. An installation (`installation:<ID>`) is the identity of every
owner's webhook of an organization and of the hub's own writes there (merges, statuses, comments, labels), so its asks
take an eighth: `PER_PASS["installation"]` = 2 and `PER_HOUR["installation"]` = 60, summed over all its hooks. The pass
bound counts across the hooks of one run of the job (`Spent`); the hour bound is kept in the database per identity
(`gh_redelivery_budget`: this hour of the hub's clock and the hour before, the rolling hour the sum of this hour and the
share of the hour before still inside it, rounded up, so a clock hour's boundary never doubles it), checked in the same
statement that counts the ask. So the plan's 90 seconds of section 5.2 hold for the first 4 missing deliveries of an
App's webhook in a pass (2 of an organization's), and a burst of `n` takes `ceil(n / 4)` passes while the hour has room:
240 in the first half hour, then 240 an hour, so the 2 000 a walk still redelivers (above `ledger.MAX_MISSING` the owner
is imported instead) take about 8.3 hours, and 5 000 are an import, never asks.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from agent_hub.deliveryledger import askstore, listing, store

LOG = logging.getLogger("agent_hub.deliveryledger")
WAITS = (120, 900, 7200, 43200)
"""Seconds before a gap is asked again after its 1st, 2nd, 3rd and 4th ask (module docstring, step 5)."""
PER_PASS = {"app": 4, "installation": 2}
"""Asks of one identity in one run of the job at most, by the identity's kind (module docstring)."""
PER_HOUR = {"app": 240, "installation": 60}
"""Asks of one identity in a rolling hour at most, by the identity's kind (module docstring)."""
HOLD_SECONDS = 300
"""The first hold of a hook after an answer of the hook that names no time (ten passes); it doubles with each hold in a
row: 5, 10, 20, 40 minutes, then `MAX_HOLD_SECONDS`."""
MAX_HOLD_SECONDS = 3600
"""The longest hold, also of a time GitHub names."""
ADDRESS_SECONDS = 3600
"""How often the App's webhook's address is read (module docstring, step 2)."""
HOOK_OUTCOMES = ("rate_limited", "unauthorized", "forbidden", "server_error")
"""Answers that are the hook's, not the gap's (module docstring, step 6)."""
SENT_CODES = ("timeout", "unreachable", "invalid_answer")
"""Failures of a redelivery after its request may have reached GitHub: counted `no_answer`, an ask of the gap."""
ASK_OUTCOMES = (*listing.ASKED, "no_answer", "unrecorded", "not_sent", "error")
"""Every outcome the textfile counts for a redelivery, from zero on."""
OURS, FOREIGN = "ours", "foreign_address"


@dataclass
class Spent:
    """The asks of each identity in one run of the job (`PER_PASS`); safe for the hub's threads."""

    asks: dict[str, int] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def used(self, identity: str) -> int:
        with self.lock:
            return self.asks.get(identity, 0)

    def add(self, identity: str) -> None:
        with self.lock:
            self.asks[identity] = self.asks.get(identity, 0) + 1


def hour_of(at: datetime) -> datetime:
    """The start of the hour of the hub's clock `at` lies in."""
    return at.replace(minute=0, second=0, microsecond=0)


def rest_of(at: datetime) -> float:
    """The share of the hour before `at`'s hour that is still inside the rolling hour ending at `at`."""
    return 1.0 - (at - hour_of(at)).total_seconds() / 3600


def next_ask(asks: int, now: datetime) -> datetime | None:
    """When a gap asked `asks` times before this ask is due again: `WAITS[asks]` after `now`, None after its
    `askstore.MAX_ASKS`-th ask."""
    if asks + 1 >= askstore.MAX_ASKS:
        return None
    return now + timedelta(seconds=WAITS[asks])


def hold_until(answer: listing.Answered | None, holds: int, now: datetime) -> datetime:
    """Until when a hook is held after an answer that is the hook's, its `holds`-th hold in a row before (module
    docstring, step 6)."""
    longest = now + timedelta(seconds=MAX_HOLD_SECONDS)
    if answer is not None and answer.retry_at is not None:
        named = datetime.fromtimestamp(answer.retry_at, now.tzinfo)
        if named > now:
            return min(named, longest)
    return min(now + timedelta(seconds=HOLD_SECONDS * 2 ** min(holds, 12)), longest)


def kind_of(identity: str) -> str:
    """`app` or `installation`, the kind of an identity (module docstring)."""
    return identity.partition(":")[0]


def _later(first: datetime | None, second: datetime | None) -> datetime | None:
    return second if first is None else first if second is None else max(first, second)


def _ours(run: Any, claimed: store.Claimed, address: str | None) -> bool:
    """Step 2: whether the hook's webhook posts to this hub, read again when older than `ADDRESS_SECONDS`."""
    now = run.now_of()
    if address is None:
        return False
    if claimed.address_at is not None and now - claimed.address_at < timedelta(seconds=ADDRESS_SECONDS):
        return claimed.address_state == OURS
    if run.budget() == "low":
        return claimed.address_state == OURS
    try:
        found = run.source.address()
    except listing.Failed as failure:
        LOG.warning("deliveryledger.compare hook=%s address not read (%s)", run.hook, failure.code)
        return claimed.address_state == OURS
    state = OURS if found == address else FOREIGN
    with run.write() as connection:
        askstore.note_address(connection, run.hook, state, run.now_of())
    if state == FOREIGN:
        LOG.warning("deliveryledger.compare hook=%s posts elsewhere, no redelivery", run.hook)
    return state == OURS


def _arm(run: Any, claimed: store.Claimed, accepted: datetime) -> None:
    """Step 4: make the `signature` gaps sent and asked before `accepted` due, `store.BATCH` a statement while the
    deadline has not passed, once per accepted delivery (`armed_through`)."""
    if claimed.armed_through is not None and accepted <= claimed.armed_through:
        return
    while not run.late():
        with run.write() as connection:
            armed = askstore.arm_signature(connection, run.hook, accepted, run.now_of(), WAITS)
            if armed < store.BATCH:
                askstore.note_armed(connection, run.hook, accepted, run.now_of())
                return


def _send(run: Any, gap: askstore.Due) -> tuple[listing.Answered | None, str]:
    """The request of one ask: GitHub's answer and its outcome; no answer is `no_answer` after the request may have
    left (`SENT_CODES`) and `not_sent` otherwise."""
    try:
        answer = run.source.redeliver(gap.attempt_id)
    except listing.Failed as failure:
        if failure.code in SENT_CODES:
            return None, "no_answer"
        LOG.warning("deliveryledger.compare hook=%s redelivery not sent (%s)", run.hook, failure.code)
        return None, "not_sent"
    return answer, listing.asked(answer)


def _record(
    run: Any, gap: askstore.Due, answer: listing.Answered | None, outcome: str, *, holds: int, sent_at: datetime
) -> None:
    """Step 6: record the answer of one ask in its own lease-checked transaction."""
    now = run.now_of()
    hooks = outcome in HOOK_OUTCOMES
    hold = hold_until(answer, holds, now) if hooks else None
    with run.write() as connection:
        closed = askstore.answered(
            connection,
            run.hook,
            gap,
            outcome=outcome,
            status=0 if answer is None else answer.status,
            sent_at=sent_at,
            back=hooks or outcome == "not_sent",
            resume=hold or now,
            hold=hold,
            note_hook=hooks or outcome == "asked",
            log=outcome != "not_sent",
            now=now,
        )
        store.count_open(connection, run.hook, (), closed, now)
    run.count("asked", outcome)
    run.count("closed", "expired", len(closed))
    if hooks:
        LOG.warning("deliveryledger.compare hook=%s redelivery %s, held until %s", run.hook, outcome, hold)


def _may_ask(run: Any, claimed: store.Claimed, address: str | None) -> bool:
    """Steps 1 to 3: record the asks a pass left pending, then whether this pass may ask at all."""
    with run.write() as connection:
        run.count("asked", "unrecorded", askstore.recover_pending(connection, run.hook))
    if run.stopped or run.walk_open or run.import_pending:
        return False
    if claimed.ask_hold_until is not None and claimed.ask_hold_until > run.now_of():
        return False
    return _ours(run, claimed, address)


def ask(run: Any, claimed: store.Claimed, *, address: str | None, spent: Spent) -> None:
    """Step 5 of a pass (module docstring) for the pass `run` of `ledger.pass_hook`, which started from `claimed`."""
    if not _may_ask(run, claimed, address):
        return
    accepted = _later(claimed.accepted_at, run.accepted_at)
    if accepted is not None:
        _arm(run, claimed, accepted)
    _asks(run, claimed, spent)


def _next(gap: askstore.Due, now: datetime) -> datetime | None:
    """When the gap asked now is due again: after its wait, a `signature` gap only through the arm (step 4)."""
    return None if gap.reason == "signature" else next_ask(gap.asks, now)


def _asks(run: Any, claimed: store.Claimed, spent: Spent) -> None:
    """Step 5's loop: the due gaps in their order while the pass's and the hour's bounds have room."""
    identity = run.source.identity
    kind = kind_of(identity)
    sent = 0
    while not run.late() and spent.used(identity) < PER_PASS[kind]:
        with run.write() as connection:
            found = askstore.due(connection, run.hook, run.now_of(), 1)
        if not found:
            return
        gap = found[0]
        budget = run.budget()
        if budget == "low" or (budget == "unknown" and sent >= 1):
            return  # below the floor nothing; without a reading one ask a pass (`ledger` docstring)
        now = run.now_of()
        try:
            with run.write() as connection:
                taken = askstore.take(
                    connection,
                    run.hook,
                    gap,
                    identity=identity,
                    bound=PER_HOUR[kind],
                    next_at=_next(gap, now),
                    hour=hour_of(now),
                    rest=rest_of(now),
                    now=now,
                )
        except askstore.NoRoom:
            return
        if not taken:
            return
        spent.add(identity)
        sent += 1
        answer, outcome = _send(run, gap)
        _record(run, gap, answer, outcome, holds=claimed.ask_holds, sent_at=now)
        if outcome in HOOK_OUTCOMES or outcome == "not_sent":
            return
