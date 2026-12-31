"""The redelivery of the deliveries the ledger found missing, and the read of the content of those that did not come:
step 5 of a pass (ADR-2032 S1c, `ledger.pass_hook`).

A redelivery is a write at GitHub (`POST /app/hook/deliveries/{id}/attempts`), so every part
of it is bounded, and it runs only where nothing else decides the gap: while the switch `github_delivery_redelivery`
is on, in a pass whose walk ended (no saved cursor, no failed or held list request) and with no import of the hook
pending, since a gap an import closes is never asked (`ledger._redeliver`, which guards it: a failure is logged and
counted `error` and never stops the comparison).

1. **Unrecorded asks first.** An ask is counted before its request leaves and its answer recorded after; a pass that
   ended between the two leaves the ask pending, and the next pass records it `unrecorded` (`askstore.recover_pending`).
   The gaps whose asks a version before step 7 spent are made due for step 7 before the asks (`askstore.arm_spent`).
   This version leaves none, so once a pass armed fewer than `store.BATCH` the process never looks for them again for
   that hook (`ARMED`); a restart of the hub looks once more.
2. **Only where the webhook posts to this hub.** The App's webhook's address is read at most once in
   `ADDRESS_SECONDS` (`GET /app/hook/config`, under the App's budget like every request of the ledger) and compared
   with this hub's public webhook address; a webhook that posts elsewhere is `foreign_address` on the hook's row and
   in the route, and nothing is asked for it. Without a read yet nothing is asked.
   A failed read counts as a read for that bound: `address_at` is the last read, `address_state`
   its result, None after a failed read.
   A read that a busy provider or the source's own hold kept from leaving (`UNSENT_CODES`) is no read: it is not
   recorded, and the next pass reads again; a refused or unverified provider still counts as a failed read.
   Only a read within `ADDRESS_SECONDS` that found this hub's address lets a pass ask: after a
   failed read, and once a reading is older than `ADDRESS_SECONDS` while no new one can be made,
   nothing is asked.
   No read starts after the pass's deadline or below the budget floor (without a reading of the App's budget the
   ledger's own bound takes the floor's place here and before each ask, `ledger.OWN_PER_HOUR`).
3. **No ask while the hook is held** (`ask_hold_until`, below).
4. **Which gaps.** A `failed` or `unstored` gap is due when it opens. A `signature` gap is due only once the hook
   accepted a delivery sent after it (`accepted_at`: the newest delivery the hub stored that GitHub lists accepted, kept
   on the hook's row) and, if it was asked before, one accepted after its last ask and not before the wait of that ask
   (`WAITS`); GitHub signs a redelivery with the hook's current secret, so before that it would be refused again
   (`askstore.arm_signature`, once per accepted delivery: `armed_through`). An asked `signature` gap is due again only
   that way, never by its wait alone, so a second wrong secret spends no ask. A gap of S1a's version has no attempt and
   is never asked.
   A new `signature` gap clears `armed_through` (`store.open_gaps`), so a refused delivery GitHub
   lists only after an arm is made due through the accepted delivery the hook already knows.
5. **The ask.** In the order the gaps became due, each in one lease-checked transaction before the request
   (`askstore.take`): the gap's ask (due again after `WAITS[asks]` - 2 minutes, 15 minutes, 2 hours, 12 hours, about
   14.3 hours in all, inside GitHub's three days -, a `signature` gap through step 4; after `askstore.MAX_ASKS` = 5
   never asked again but due for step 7) and its identity's ask in the rolling hour. Then the request, then its answer
   (`askstore.answered`).
   The request leaves only before the pass's deadline and while the reading that found this hub's address is
   younger than `ADDRESS_SECONDS`; an ask taken after either ended is taken back (`not_sent`) and nothing leaves.
6. **GitHub's answer** (`listing.asked`). `asked` (`202`), `refused` (another `4XX`) and a request without an answer
   (`no_answer`: `SENT_CODES`, GitHub may have executed it) keep the gap's ask; `gone` (`404`, `422`) closes the gap
   `expired`. `rate_limited`, `unauthorized`, `forbidden` (a `403` that is no rate limit) and `server_error` (`5XX`)
   are the hook's (`HOOK_OUTCOMES`): the gap's ask is taken back, the pass asks nothing more, and the hook is held -
   until GitHub's `Retry-After` or reset where it names one, else `HOLD_SECONDS` doubling with each hold in a row up to
   `MAX_HOLD_SECONDS` - so nothing is asked every pass. A request the source did not send (its own hold, a refused,
   unverified or busy provider) is counted `not_sent`, its ask taken back, and ends the pass's asks.
   The identity's hour keeps that ask, so a provider busy in every pass costs at most one ask a pass, 120 of the 240 of
   an hour, and never stops the redelivery of a provider that is free again.
   An ask GitHub accepts clears the hook's holds in a row, also for an answer of the hook later in the same pass.
   The provider of DFX Agent admits each request under its lock right before it is sent, never while it is refused or
   unverified, also for a source kept across its refusal, and never while another thread holds that lock - a
   verification or a token mint during its GitHub requests, or briefly any other use of the provider, such as a kept
   token's lookup (`provider_busy`, `DfxAppProvider._admit_verified`).
   The hub's log names the code of each `no_answer` and `not_sent`, `deadline` and `address_expired` for an ask the
   step itself did not send; an `unrecorded` ask has no recorded cause beyond the pass that ended.
7. **The content, once the asks are spent** (ADR-2032, amendment of 2026-12-31). A gap still open `CONTENT_SECONDS`
   after its last ask - by then a walk compared what that ask brought, a final refusal included (`ledger`, step 3) - is
   due once more, and the hub reads the delivery with its content from GitHub's record instead of asking for it (`GET
   /app/hook/deliveries/{id}` of the gap's attempt). `contents.take_in` stores it through the checks of the webhook
   route or closes the gap for what GitHub answered; its docstring says what proves such a delivery and which hook
   speaks for it (`PROVEN`, filled by the walk that precedes these steps in every pass). A read is due in
   the order of step 5 and bounded like an ask: the same address, deadline and budget floor, the same hook's hold
   (`HOOK_OUTCOMES` hold it, and the pass ends), and one of the identity's `PER_PASS` and `PER_HOUR`, counted before
   its request (`askstore.take_content`). It writes nothing at GitHub and moves none of the gap's asks. A read
   without a usable answer (`no_answer`, an answer of the hook) leaves the gap due again `CONTENT_AGAIN_SECONDS` later,
   until it expires with GitHub's three days, so a gap costs at most about 60 reads. `no_answer` is also an answer that
   cannot be read (`invalid_answer`: not GitHub's form, larger than the client takes, or a status that says nothing of
   the delivery, such as `422`): only GitHub's clear word that it has the delivery no more (`CONTENT_GONE`, or a
   well-formed answer without a payload) gives it up. A read that did not leave (`not_sent`) is taken back as an ask is
   in step 6: the gap is due again at once, the identity's hour keeps the count, and the pass asks nothing more.
   Before any read the pass looks for the hook that speaks for a content (`_speaker`). None speaks while the process met
   no accepted delivery, while the hook's row knows a newer one than the process met itself (`accepted_at`, which every
   hub process moves), or once the proven hook is retired: then the pass sends no read and counts none against a bound,
   each gap due for one stays due and is counted `no_hook` once a pass (at most `SPENT_ROWS`), and the redeliveries of
   the other gaps go on.

**The bounds, per identity GitHub counts the asks against** (`Source.identity`, the App's JWT `app:<App ID>`): GitHub's
secondary limits for content writes are 80 a minute and 500 an hour per identity, shared by every write of that
identity. The App's JWT writes nothing else that counts as content: `PER_PASS` = 4 a pass (8 a minute) and `PER_HOUR`
= 240 in the estimated rolling hour. The pass bound counts across the hooks of one run of the job (`Spent`); the hour
bound is kept in the database per identity (`gh_redelivery_budget`: this hour of the hub's clock and the hour before,
the estimated rolling hour the sum of this hour and the share of the hour before still inside it, rounded up), checked
in the same statement that counts the ask. The estimate counts the hour before as if its asks were spread evenly, so a
real 60 minutes can hold more than `PER_HOUR`: a clock hour holds at most 240 and the next one admits by its minute `x`
at most `240 - a * (60 - x) / 60` (`a` the hour before's asks), so any 60 minutes hold at most `240 + a * x / 60`, fewer
than 480 (2 x `PER_HOUR`). At one run of the job every 30 seconds (8 a minute) the 240 of an hour take its last 30
minutes, and the worst case is 360 (1.5 x `PER_HOUR`): 240 from minute 30 to 60, then 120 in the first half of the next
hour. Both stay below GitHub's 500 an hour (`PER_HOUR <= 500 / 2`, pinned by the tests). So the plan's 90 seconds of
section 5.2 hold for the first 4 missing deliveries of an App's webhook in a pass, and a burst of `n` takes
`ceil(n / 4)` passes while the hour has room: 240 in the first half hour, then 240 an hour, so the 2 000 a walk still
redelivers (above `ledger.MAX_MISSING` the owner is imported instead) take about 8.3 hours, and 5 000 are an import,
never asks.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.deliveryledger import askstore, contents, listing, store

LOG = logging.getLogger("agent_hub.deliveryledger")
WAITS = (120, 900, 7200, 43200)
"""Seconds before a gap is asked again after its 1st, 2nd, 3rd and 4th ask (module docstring, step 5)."""
PER_PASS = 4
"""Asks of one identity in one run of the job at most (module docstring)."""
PER_HOUR = 240
"""Asks of one identity in the estimated rolling hour at most; a real 60 minutes can hold up to 1.5 times this at a
run every 30 seconds and always fewer than twice this (module docstring)."""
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
UNSENT_CODES = ("provider_busy", "throttled")
"""Failures of a request before it left: another thread held the provider's lock, or the source's own hold held it
(module docstring, step 2)."""
ASK_OUTCOMES = (*listing.ASKED, "no_answer", "unrecorded", "not_sent", "error")
"""Every outcome the textfile counts for a redelivery, from zero on."""
CONTENT_SECONDS = 900
"""How long after its last ask the content of a gap is read (module docstring, step 7): longer than GitHub may take to
list what the ask brought (`ledger.LATE_SECONDS`)."""
CONTENT_AGAIN_SECONDS = 3600
"""How long after a read of its content that brought no answer a gap is due for the next one."""
CONTENT_GONE = (404, 410)
"""GitHub's statuses to a read that say it has the delivery no more (module docstring, step 7)."""
CONTENT_OUTCOMES = (*contents.OUTCOMES, *HOOK_OUTCOMES, "no_answer", "not_sent")
"""Every outcome the textfile counts for a read of a lost delivery's content, from zero on."""
SPENT_ROWS = 2000
"""The oldest open gaps of each reason a pass looks through for spent asks (`askstore.arm_spent`), and the gaps without
a hook that speaks for them it counts at most (`askstore.unread`)."""
ARMED: set[str] = set()
"""The hooks for which this process found no more gaps of the version before step 7 (module docstring, step 1)."""
PROVEN: dict[str, tuple[datetime, UUID]] = {}
"""Per hook of the ledger the hub's hook that speaks for its contents, with the time GitHub sent the delivery that
proves it (`prove`); kept in the process, so a restart begins without it and the first walk fills it again."""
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


def prove(hook: str, at: datetime, verified: UUID) -> None:
    """GitHub's list of `hook` names a delivery sent at `at` that the hub accepted with the signature of its hook
    `verified`: that one speaks for the contents of `hook` until a newer delivery names another (`PROVEN`; `contents`
    says why this is a proof)."""
    known = PROVEN.get(hook)
    if known is None or at > known[0]:
        PROVEN[hook] = (at, verified)


def hour_of(at: datetime) -> datetime:
    """The start of the hour of the hub's clock `at` lies in."""
    return at.replace(minute=0, second=0, microsecond=0)


def rest_of(at: datetime) -> float:
    """The share of the hour before `at`'s hour that is still inside the rolling hour ending at `at`."""
    return 1.0 - (at - hour_of(at)).total_seconds() / 3600


def next_ask(asks: int, now: datetime) -> datetime:
    """When a gap asked `asks` times before this ask is due again: `WAITS[asks]` after `now`, after its
    `askstore.MAX_ASKS`-th ask `CONTENT_SECONDS` later for the read of its content (module docstring, step 7)."""
    wait = CONTENT_SECONDS if asks + 1 >= askstore.MAX_ASKS else WAITS[asks]
    return now + timedelta(seconds=wait)


def hold_until(answer: listing.Answered | None, holds: int, now: datetime) -> datetime:
    """Until when a hook is held after an answer that is the hook's, its `holds`-th hold in a row before (module
    docstring, step 6)."""
    longest = now + timedelta(seconds=MAX_HOLD_SECONDS)
    if answer is not None and answer.retry_at is not None and answer.retry_at > now.timestamp():
        if answer.retry_at >= longest.timestamp():
            return longest  # bounded before the conversion: a time no date holds is the longest hold
        return datetime.fromtimestamp(answer.retry_at, now.tzinfo)
    return min(now + timedelta(seconds=HOLD_SECONDS * 2 ** min(holds, 12)), longest)


def _later(first: datetime | None, second: datetime | None) -> datetime | None:
    return second if first is None else first if second is None else max(first, second)


def _ours_until(run: Any, claimed: store.Claimed, address: str | None) -> datetime | None:
    """Step 2: until when the hook's webhook is known to post to this hub, None when it is not; read
    again when the last read, failed or not, is older than `ADDRESS_SECONDS`; an older reading, a
    failed read and a read the deadline or the budget floor prevents let nothing be asked.
    A read a busy provider or the source's own hold kept from leaving is not recorded (`UNSENT_CODES`)."""
    now = run.now_of()
    if address is None:
        return None
    if claimed.address_at is not None and now - claimed.address_at < timedelta(seconds=ADDRESS_SECONDS):
        return claimed.address_at + timedelta(seconds=ADDRESS_SECONDS) if claimed.address_state == OURS else None
    if run.late() or run.budget() == "low":
        return None
    state: str | None
    run.sending()
    try:
        found = run.source.address()
    except listing.Failed as failure:
        LOG.warning("deliveryledger.compare hook=%s address not read (%s)", run.hook, failure.code)
        if failure.code in UNSENT_CODES:
            return None  # nothing left: no read is recorded, so the next pass reads again
        state = None
    else:
        state = OURS if found == address else FOREIGN
    read_at = run.now_of()
    with run.write() as connection:
        askstore.note_address(connection, run.hook, state, read_at)
    if state == FOREIGN:
        LOG.warning("deliveryledger.compare hook=%s posts elsewhere, no redelivery", run.hook)
    return read_at + timedelta(seconds=ADDRESS_SECONDS) if state == OURS else None


def _arm(run: Any, claimed: store.Claimed, accepted: datetime) -> None:
    """Step 4: make the `signature` gaps sent and asked before `accepted` due, `store.BATCH` a
    statement while the deadline has not passed, once per accepted delivery (`armed_through`) and
    again after a pass opened a `signature` gap (`store.open_gaps` clears `armed_through`, which
    `claimed` read before)."""
    armed_through = claimed.armed_through
    if not run.opened_signature and armed_through is not None and accepted <= armed_through:
        return
    while not run.late():
        with run.write() as connection:
            made_due: int = askstore.arm_signature(connection, run.hook, accepted, run.now_of(), WAITS)
            if made_due < store.BATCH:
                askstore.note_armed(connection, run.hook, accepted, run.now_of())
                return


def _send(run: Any, gap: askstore.Due) -> tuple[listing.Answered | None, str]:
    """The request of one ask: GitHub's answer and its outcome; no answer is `no_answer` after the request may have
    left (`SENT_CODES`) and `not_sent` otherwise."""
    run.sending()
    try:
        answer = run.source.redeliver(gap.attempt_id)
    except listing.Failed as failure:
        if failure.code in SENT_CODES:
            LOG.warning("deliveryledger.compare hook=%s redelivery without answer (%s)", run.hook, failure.code)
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
    if closed:  # `gone`: GitHub has neither the attempt nor its content any more
        contents.read_again(run, gap)


def _may_ask(run: Any, claimed: store.Claimed, address: str | None) -> datetime | None:
    """Steps 1 to 3: record the asks a pass left pending, then until when this pass may ask (None: not at all)."""
    with run.write() as connection:
        run.count("asked", "unrecorded", askstore.recover_pending(connection, run.hook))
    if run.stopped or run.walk_open or run.import_pending:
        return None
    if claimed.ask_hold_until is not None and claimed.ask_hold_until > run.now_of():
        return None
    return _ours_until(run, claimed, address)


def _arm_spent(run: Any) -> None:
    """Step 1: make the gaps whose asks the version before step 7 spent due for step 7, until a pass of this process
    armed fewer than `store.BATCH` of the hook; from then on it costs no statement."""
    if run.hook in ARMED:
        return
    with run.write() as connection:
        armed = askstore.arm_spent(connection, run.hook, run.now_of(), wait=CONTENT_SECONDS, most=SPENT_ROWS)
    if armed < store.BATCH:
        ARMED.add(run.hook)


def ask(run: Any, claimed: store.Claimed, *, address: str | None, spent: Spent) -> None:
    """Step 5 of a pass (module docstring) for the pass `run` of `ledger.pass_hook`, which started from `claimed`. The
    gaps of the version before step 7 are looked for only until none is left (`_arm_spent`), once more after a
    restart."""
    until = _may_ask(run, claimed, address)
    if until is None:
        return
    accepted = _later(claimed.accepted_at, run.accepted_at)
    if accepted is not None:
        _arm(run, claimed, accepted)
    _arm_spent(run)
    _asks(run, claimed, spent, until)


def _next(gap: askstore.Due, now: datetime) -> datetime | None:
    """When the gap asked now is due again: after its wait, a `signature` gap only through the arm (step 4) until its
    asks are spent."""
    waits = gap.reason == "signature" and gap.asks + 1 < askstore.MAX_ASKS
    return None if waits else next_ask(gap.asks, now)


def _ended(run: Any, until: datetime) -> str | None:
    """Why a taken ask may no longer leave: `deadline` after the pass's deadline, `address_expired` once `until`, the
    end of the reading that found this hub's address, passed; None while it may leave."""
    if run.late():
        return "deadline"
    return "address_expired" if run.now_of() >= until else None


def _said(answer: listing.Answered, body: bytes) -> tuple[str, listing.Content | None]:
    """What GitHub's answer to a read says (step 7): an outcome of `HOOK_OUTCOMES`, or `answered` with the content, None
    where GitHub has it no more; `listing.Failed` (`invalid_answer`) for an answer that says neither."""
    outcome = listing.asked(answer)
    if outcome in HOOK_OUTCOMES:
        return outcome, None
    if answer.status in CONTENT_GONE:
        return "answered", None
    if outcome != "asked":
        raise listing.Failed("invalid_answer")
    return "answered", listing.content_of(body)


def _fetch(run: Any, gap: askstore.Due) -> tuple[listing.Answered | None, str, listing.Content | None]:
    """The request of one read of a gap's content (step 7): GitHub's answer, its outcome - `answered` with or without a
    content, an outcome of `HOOK_OUTCOMES`, `no_answer` (also an answer that cannot be read) or `not_sent` - and the
    content."""
    run.sending()
    try:
        answer, body = run.source.content(gap.attempt_id)
        outcome, content = _said(answer, body)
    except listing.Failed as failure:
        LOG.warning("deliveryledger.compare hook=%s content not read (%s)", run.hook, failure.code)
        return None, "no_answer" if failure.code in SENT_CODES else "not_sent", None
    return answer, outcome, content


def _read_back(run: Any, gap: askstore.Due) -> None:
    """Take back a counted read that did not leave, as `_record` takes back an ask (step 7)."""
    with run.write() as connection:
        askstore.content_back(connection, run.hook, gap, run.now_of())
    run.count("contents", "not_sent")


def _speaker(run: Any, claimed: store.Claimed) -> UUID | None:
    """The hub's hook that speaks for the contents of this pass (step 7): the proven one while it is active and no
    process saw a newer accepted delivery than the one that proves it here; None without one."""
    proven, accepted = PROVEN.get(run.hook), _later(claimed.accepted_at, run.accepted_at)
    if proven is None or (accepted is not None and accepted > proven[0]):
        return None
    return proven[1] if contents.speaks(run, proven[1]) is not None else None


def _unspoken(run: Any) -> None:
    """Count the gaps due for the read of their content in a pass without a hook that speaks for them (step 7)."""
    with run.write() as connection:
        waiting = askstore.unread(connection, run.hook, run.now_of(), SPENT_ROWS)
    run.count("contents", contents.NO_HOOK, waiting)


def _read(run: Any, gap: askstore.Due, hook_id: UUID, *, holds: int) -> int | None:
    """Step 7 for one gap whose read is counted: the request and what it brought, judged for the hook `hook_id`. The
    hook's holds in a row afterwards, None when the pass asks nothing more."""
    answer, outcome, content = _fetch(run, gap)
    if outcome == "answered":
        run.count("contents", contents.take_in(run, gap, content, hook_id))
        return 0  # an answer ends the holds in a row
    if outcome == "not_sent":
        _read_back(run, gap)
        return None
    run.count("contents", outcome)
    if outcome in HOOK_OUTCOMES:
        now = run.now_of()
        hold = hold_until(answer, holds, now)
        with run.write() as connection:
            askstore.note_hold(connection, run.hook, hold, now)
        LOG.warning("deliveryledger.compare hook=%s content %s, held until %s", run.hook, outcome, hold)
    return holds if outcome == "no_answer" else None


def _taken(run: Any, gap: askstore.Due, now: datetime) -> bool:
    """Count the request for `gap` before it leaves: an ask (`askstore.take`) or, once its asks are spent, the read of
    its content (`askstore.take_content`)."""
    bounds: dict[str, Any]
    bounds = {"identity": run.source.identity, "bound": PER_HOUR, "hour": hour_of(now), "rest": rest_of(now)}
    with run.write() as connection:
        if gap.asks >= askstore.MAX_ASKS:
            again = now + timedelta(seconds=CONTENT_AGAIN_SECONDS)
            return bool(askstore.take_content(connection, run.hook, gap, next_at=again, now=now, **bounds))
        return bool(askstore.take(connection, run.hook, gap, next_at=_next(gap, now), now=now, **bounds))


def _next_due(run: Any, *, contents_too: bool) -> tuple[askstore.Due, datetime] | None:
    """The gap that is due first, its request counted, and when; None without one or without room for its request.
    Without `contents_too` a gap due for the read of its content is passed over."""
    with run.write() as connection:
        found = askstore.due(connection, run.hook, run.now_of(), 1, contents=contents_too)
    if not found or run.budget() == "low":
        return None  # below the floor, or without a reading at the ledger's own bound (`ledger` docstring)
    now = run.now_of()
    try:
        return (found[0], now) if _taken(run, found[0], now) else None
    except askstore.NoRoom:
        return None


def _redeliver(run: Any, gap: askstore.Due, *, holds: int, sent_at: datetime) -> int | None:
    """Steps 5 and 6 for one gap whose ask is counted: the request and its record. The hook's holds in a row
    afterwards, None when the pass asks nothing more."""
    answer, outcome = _send(run, gap)
    _record(run, gap, answer, outcome, holds=holds, sent_at=sent_at)
    if outcome in HOOK_OUTCOMES or outcome == "not_sent":
        return None
    return 0 if outcome == "asked" else holds  # an accepted ask clears the holds in a row (`askstore.ANSWER_HOOK`)


def _unsent(run: Any, gap: askstore.Due, ended: str, *, holds: int, now: datetime) -> None:
    """A counted request that may no longer leave (`_ended`) is taken back: an ask (`_record`) or the read of a content
    (`_read_back`); both are due again at once and keep their count in the identity's hour."""
    if gap.asks >= askstore.MAX_ASKS:
        LOG.warning("deliveryledger.compare hook=%s content not read (%s)", run.hook, ended)
        _read_back(run, gap)
        return
    LOG.warning("deliveryledger.compare hook=%s redelivery not sent (%s)", run.hook, ended)
    _record(run, gap, None, "not_sent", holds=holds, sent_at=now)


def _asks(run: Any, claimed: store.Claimed, spent: Spent, until: datetime) -> None:
    """The loop of steps 5 and 7: the due gaps in their order while the pass's and the hour's bounds have room; a
    request leaves only before the pass's deadline and before `until`, the end of the reading that found this hub's
    address."""
    identity = run.source.identity
    holds: int | None = claimed.ask_holds
    speaker = _speaker(run, claimed)
    if speaker is None:
        _unspoken(run)
    while holds is not None and not run.late() and spent.used(identity) < PER_PASS:
        found = _next_due(run, contents_too=speaker is not None)
        if found is None:
            return
        gap, now = found
        ended = _ended(run, until)
        if ended is not None:
            _unsent(run, gap, ended, holds=holds, now=now)
            return
        spent.add(identity)
        if speaker is not None and gap.asks >= askstore.MAX_ASKS:
            holds = _read(run, gap, speaker, holds=holds)
        else:
            holds = _redeliver(run, gap, holds=holds, sent_at=now)
