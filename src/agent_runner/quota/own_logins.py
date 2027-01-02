"""The platform's own logins of the subscriptions one poller attends (05-runner.md section 10.6a, `login.unattended`),
alike for both agent programs: `subscription.SubscriptionPoller` (the first program's primary records),
`further.FurtherPoller` (its further ones) and `program_renewal.ProgramRenewer` (every record of the second program)
take this class.

**How often the platform logs in by itself** (the one place that says it):

- after a check for humans (`human_check`) never again for that record. A person logs it in with their own browser, and
  a further version alone, for example another name, changes nothing;
- after another failure (`login_failed`) again after each time of `RETRY_S`, so three tries in a row at most, then
  never; a login that worked and whose token the usage endpoint refuses is such a failure, and so is one a restart of
  the daemon broke off;
- without a mailbox (`mailbox_missing`) no login was made: that blocker holds for its version, and the mailbox is looked
  for again after the first time of `RETRY_S`;
- while `CHECKS` records of this device wait behind a check for humans, no own login of any record: each one is held
  back and reported as `manual`, so its owner is asked at once. Nothing is stored of it, since it was not tried, and it
  is looked at again every `POLL_S`: once fewer records wait, it gets its own tries. An own login that worked since the
  start of the daemon lifts this bound: the provider then lets this device in.

A failure is over, and the next own login is free again, once the usage endpoint takes another login of the record that
needs none (`reading_settled`: a person logged the record in), and when another record takes its place, while the daemon
runs (`replaced`) or while it did not (`restore`). A person who starts an automatic login of the record (`claude.login`,
`program.login`) asks for a try of their own: it does not run here and nothing here holds it back. The renewal with a
refresh token is no login and has no such bound.

- `can_sign_in`: the platform holds a mailbox to sign the record in with (read once per version and `POLL_S`);
- `start`: a login in the background, one per record at a time, none that the bounds above hold back, and none for a
  version whose own login worked: its new version is read first;
- `own_login`: that login with its outcome kept as soon as it ends, before the next round takes it; the logins of this
  device run one after the other, so each knows how the one before ended. One that waited for its turn starts only
  while the record still holds the very login it was to replace (`withheld`): of a record that was withdrawn, replaced
  or written again meanwhile, for example without its mailbox, nothing is used any more;
- `ended`: the outcome of a login that ended is taken once: renewed, or the blocker of the version it started for;
- `login_refused`: the usage endpoint refused the login right after an own one worked: that is a failure of it;
- `restore`: what the store keeps of the last login (`runner.login_refusal`, `refusals`), read once per record after a
  start of the daemon, so a restart brings no login forward and gives no new tries;
- `blocker`, `gave_up`: the blocker of the record's last own login, and since when the platform tries none any more;
- `stop`: cancels every running login (daemon shutdown).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.credentials import subscriptions
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.login import unattended
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import need, refusals
from agent_runner.quota.reader import POLL_S

RETRY_S = (3600.0, 6 * 3600.0)
"""The seconds from the end of a failed own login to the next one, after the first and the second failure in a row."""
CHECKS = 3
"""The records of this device waiting behind a check for humans from which it logs none in by itself."""
NEVER = 32_503_680_000.0
"""The time kept for an own login that is not tried again (the year 3000)."""
MANUAL = "manual"
"""The blocker of a record the device bound holds back (`CHECKS`)."""
GONE = "gone"
"""No login was made: the record does not hold the login any more that this one was to replace, or the store could not
be asked. The next round decides anew."""
HELD = "held"
"""No login was made: the device bound holds it back (`CHECKS`)."""


@dataclass(frozen=True)
class Ended:
    """How an own login of the platform ended (`OwnLogins.own_login`)."""

    login: subscriptions.Login
    """The login it was to replace."""
    outcome: str
    """One of `unattended`, or `GONE` or `HELD`."""
    at: float
    retry_at: float
    """When a failed one may be tried again; without a meaning for one that worked."""
    kept: bool
    """The store holds the outcome; `GONE` and `HELD` are never stored."""


@dataclass
class Device:
    """What the pollers of one device share about its own logins."""

    turn: asyncio.Lock = field(default_factory=asyncio.Lock)
    worked: bool = False
    """An own login worked since the start of the daemon."""


def device(context: Any) -> Device:
    """The one of this daemon."""
    found = getattr(context, "own_logins", None)
    if not isinstance(found, Device):
        found = Device()
        context.own_logins = found
    return found


class OwnLogins:
    """The methods over the fields below, which each poller declares (module docstring)."""

    context: Any
    desired: Mapping[str, Any] | None
    mailboxes: dict[str, tuple[int, bool, float]]
    """Record ID -> (version, the platform can sign in with a mailbox, when that was read)."""
    logins: dict[str, tuple[int, asyncio.Task[Ended]]]
    """Record ID -> (version, the platform's own login running for it)."""
    broken: dict[str, Ended]
    """Record ID -> the end of its login in `logins` that gave no result (`login_ended`)."""
    failed: dict[str, tuple[int, str, float]]
    """Record ID -> (version, blocker of the platform's last own login, when it may be tried again); kept through a
    restart in `runner.login_refusal` (`refusals.Known.failed`), but for one held back (`MANUAL`)."""
    failures: dict[str, int]
    """Record ID -> its `login_failed` in a row, kept through a restart as well."""
    given_up: dict[str, float]
    """Record ID -> when its last own login ended, while the platform tries none any more."""
    relogged: dict[str, int]
    """Record ID -> the version its last own login started for, while the endpoint has not taken the new token yet; kept
    through a restart as well (`refusals.Known.worked`)."""
    restored: dict[str, bool]
    """Record ID -> what the store keeps of it was read since the start of the daemon."""
    login: Any
    """The platform's own login (`login.unattended.login`; tests replace it)."""
    clock: Callable[[], float]
    """What measures how long an own login took (tests replace it)."""
    began: float
    """The `clock` at the start of the poller's round, the moment its `now` names."""

    def line(self, text: str) -> None:
        self.context.log.write(f"runner.quota {text}\n")
        self.context.log.flush()

    async def can_sign_in(self, item: subscriptions.Subscription, now: float) -> bool:
        """The platform holds a mailbox to sign the record in with (read once per version and `POLL_S`)."""
        known = self.mailboxes.get(item.id)
        if known is not None and known[0] == item.version and now - known[2] < POLL_S:
            return known[1]
        try:
            found = await unattended.mailbox_of(self.context, item) is not None
        except CredentialUnavailable:
            found = False
        self.mailboxes[item.id] = (item.version, found, now)
        return found

    def start(self, item: subscriptions.Subscription, now: float) -> None:
        """Start the record's own login unless one runs or the last one holds it back (module docstring)."""
        if item.id in self.logins or self.relogged.get(item.id) == item.version:
            return
        blocker = self.blocker(item)
        # a row of an older release names a time for a check for humans as well
        if blocker is None or (blocker != unattended.HUMAN_CHECK and now >= self.failed[item.id][2]):
            task = asyncio.create_task(self.own_login(item, now, self.began))
            self.logins[item.id] = (item.version, task)
            task.add_done_callback(functools.partial(self.login_ended, item.login, now, self.began))

    def again_at(self, record_id: str, blocker: str, ended: float) -> float:
        """When the own login of the record that failed at `ended` may be tried again (module docstring)."""
        if blocker == unattended.MAILBOX_MISSING:
            return ended + RETRY_S[0]
        before = self.failures.get(record_id, 0)
        if blocker == unattended.HUMAN_CHECK or before >= len(RETRY_S):
            return NEVER
        return ended + RETRY_S[before]

    def failure(self, record_id: str, blocker: str, at: float, retry_at: float) -> refusals.Failure:
        """The failure of the record's own login that is not counted yet (`note_failed`), as the store keeps it."""
        count = self.failures.get(record_id, 0) + (blocker == unattended.LOGIN_FAILED)
        return refusals.Failure(blocker, retry_at, at, count)

    def note_failed(self, record_id: str, version: int, failure: refusals.Failure) -> None:
        """Know the failure of the record's own login."""
        self.failed[record_id] = (version, failure.blocker, failure.retry_at)
        self.failures[record_id] = failure.count
        if failure.retry_at >= NEVER:
            self.given_up[record_id] = failure.at
        else:
            self.given_up.pop(record_id, None)

    async def withheld(self, item: subscriptions.Subscription) -> str | None:
        """Why the login whose turn it is does not start (`GONE`, `HELD`), None when it does."""
        async with store_session(self.context.pool) as conn:
            stands = await subscriptions.stands(conn, item.owner, item.login, primary=item.primary)
        if not stands:
            self.line(f"own_login_dropped id={item.id}")
            return GONE
        if not device(self.context).worked and await refusals.checks(self.context) >= CHECKS:
            self.line(f"own_login_not_tried id={item.id}")
            return HELD
        return None

    async def own_login(self, item: subscriptions.Subscription, now: float, began: float) -> Ended:
        """The platform's own login of the record, started in the round of `now`, which began at `began` of `clock`. Its
        outcome is kept before the task ends, so a restart before the next round (`ended`) starts no second login. The
        next try counts from the end of this one and is set once: here, or by `login_ended` without an outcome. That it
        starts is kept before it does, as a failure: whatever ends the daemon during it, the try is used."""

        def moment() -> float:
            return now + self.clock() - began

        failed = unattended.LOGIN_FAILED
        shared = device(self.context)
        async with shared.turn:
            try:
                withheld = await self.withheld(item)
                if withheld is None:
                    at = moment()
                    begins = self.failure(item.id, failed, at, self.again_at(item.id, failed, at))
                    await refusals.own_login_begins(self.context, item.login, begins)
            except Exception as exc:  # a login that could not be counted is not made
                self.line(f"own_login_not_started id={item.id} error={type(exc).__name__}")
                withheld = GONE
            if withheld is not None:
                return Ended(item.login, withheld, moment(), moment() + POLL_S, kept=True)
            try:
                outcome = str(await self.login(self.context, item))
            except Exception:
                outcome = failed
            at = moment()
            shared.worked = shared.worked or outcome == unattended.RENEWED
            found = Ended(item.login, outcome, at, self.again_at(item.id, outcome, at), kept=True)
            try:
                await self.keep(found)
            except Exception as exc:  # `ended` writes the same again
                self.line(f"own_login_not_kept id={item.id} error={type(exc).__name__}")
                return Ended(found.login, outcome, at, found.retry_at, kept=False)
            return found

    async def keep(self, found: Ended) -> None:
        """Store the outcome of an own login that was made."""
        record_id = found.login[0]
        if found.outcome == unattended.RENEWED:
            await refusals.own_login_worked(self.context, found.login, self.failures.get(record_id, 0))
            return
        failure = self.failure(record_id, found.outcome, found.at, found.retry_at)
        await refusals.own_login_failed(self.context, found.login, failure)

    def login_ended(self, login: subscriptions.Login, now: float, began: float, task: asyncio.Task[Ended]) -> None:
        """The end of an own login that gave no result, because it was cancelled or broke: it counts as failed, and its
        next try from now, whenever a round takes the outcome and however often the write of it fails."""
        running = self.logins.get(login[0])
        if running is None or running[1] is not task or not (task.cancelled() or task.exception() is not None):
            return
        failed, at = unattended.LOGIN_FAILED, now + self.clock() - began
        self.broken[login[0]] = Ended(login, failed, at, self.again_at(login[0], failed, at), kept=False)

    async def restore(self, item: subscriptions.Subscription) -> None:
        """What the store keeps of the platform's last own login, read once per record after a start. What it keeps of
        another login, in whose place this one was stored while the daemon did not run, is forgotten."""
        if item.id in self.restored:
            return
        known = await refusals.known(self.context, item.id)
        if known.of_former(item.login):
            await refusals.forget(self.context, item.id)
            self.line(f"stored_again id={item.id}")
            known = refusals.Known()
        if item.id not in self.failed:
            await self.remember(item, known)
        self.restored[item.id] = True

    async def remember(self, item: subscriptions.Subscription, known: refusals.Known) -> None:
        """Take over what the store keeps (`restore`). A row of an older release has no count: a failure of it that may
        be tried again gets one try more, never a new row of them."""
        if known.failures is not None:
            self.failures[item.id] = known.failures
        if known.worked is not None:
            self.relogged[item.id] = known.worked
        if known.failed is not None:
            _version, blocker, retry_at = self.failed[item.id] = known.failed
            if blocker == unattended.LOGIN_FAILED and known.failures is None:
                self.failures[item.id] = len(RETRY_S)
            at = known.failed_at if known.failed_at is not None else retry_at
            if at < NEVER and (retry_at >= NEVER or blocker == unattended.HUMAN_CHECK):
                self.given_up[item.id] = at
        elif known.worked is None and not device(self.context).worked and await refusals.checks(self.context) >= CHECKS:
            self.failed[item.id] = (item.version, MANUAL, 0.0)  # held back before the restart as well: told so at once

    async def ended(self, item: subscriptions.Subscription, now: float) -> bool:
        """Take the outcome of the record's own login; False while none ended or nothing changed by it (module
        docstring). The login stays in `logins` until its outcome is stored, so a write that fails here is tried again
        with a later round."""
        running = self.logins.get(item.id)
        if running is None or not running[1].done():
            return False
        version, task = running
        if task.cancelled() or task.exception() is not None:
            if item.id not in self.broken:
                return False  # it ended this very moment: `login_ended` runs before the next round
            found = self.broken[item.id]
        else:
            found = task.result()
        if not found.kept:
            await self.keep(found)
        before = self.blocker(item)
        if found.outcome == unattended.RENEWED:
            self.failed.pop(item.id, None)
            self.given_up.pop(item.id, None)
            self.relogged[item.id] = version
        elif found.outcome == HELD:
            self.failed[item.id] = (version, MANUAL, found.retry_at)
        elif found.outcome != GONE:
            failure = self.failure(item.id, found.outcome, found.at, found.retry_at)
            self.note_failed(item.id, version, failure)
            self.line(f"own_login_failed id={item.id} blocker={found.outcome}")
        del self.logins[item.id]
        self.broken.pop(item.id, None)
        return found.outcome not in (GONE, HELD) or self.blocker(item) != before

    async def login_refused(self, item: subscriptions.Subscription, now: float, renewed: int | None) -> None:
        """The endpoint refused the token of this version. Right after an own login that is the failure of that login:
        the next one waits for its time (`again_at`) instead of starting with every refusal. An own login is stored as
        the version after the one it started for (`unattended._store`), and the renewal after its first `401` as the
        next one, which is `renewed` (`refusals.Known.renewed`, read before the refusal settled). Any later version
        counts as another login, whose refusal is no failure of the own one, also when it was stored before the outcome
        of that one was taken (`ended`). That includes the owner's edit of the record (name, note, use) right after the
        own login: the refusal is then not counted as that login's failure, so the next own login may start without the
        wait."""
        started = self.relogged.pop(item.id, None)
        if started is None or item.version > started + (2 if renewed == item.version else 1):
            return
        blocker = unattended.LOGIN_FAILED
        failure = self.failure(item.id, blocker, now, self.again_at(item.id, blocker, now))
        self.note_failed(item.id, item.version, failure)
        await refusals.own_login_failed(self.context, item.login, failure)
        self.line(f"own_login_refused id={item.id}")

    async def reading_settled(
        self, login: subscriptions.Login, found: need.Facts | None, now: float, *, refused: bool
    ) -> None:
        """A reading of `login` settled (`refusals.settled`). The failure of an own login for another login of the
        record is over when the endpoint did not refuse this one and it needs none (`found`), but not by an answer that
        says nothing about an own login that worked (a `403`). What the store still keeps then decides."""
        record_id = login[0]
        taken = record_id not in self.relogged
        over = not refused and taken and (found is None or need.cause(found, now, refused=False) is None)
        await refusals.settled(self.context, login, now, refused=refused, over=over, taken=taken)
        if not over or not (record_id in self.failed or record_id in self.failures):
            return
        if (await refusals.known(self.context, record_id)).failed is None:
            self.failed.pop(record_id, None)
            self.failures.pop(record_id, None)
            self.given_up.pop(record_id, None)

    def blocker(self, item: subscriptions.Subscription) -> str | None:
        """The blocker of the record's last own login, None without one; a missing mailbox counts for its version
        alone."""
        known = self.failed.get(item.id)
        if known is None or (known[1] == unattended.MAILBOX_MISSING and known[0] != item.version):
            return None
        return known[1]

    def gave_up(self, item: subscriptions.Subscription) -> float | None:
        """Since when the platform makes no own login of the record any more, towards a hub that takes it; None while it
        still does, and while the device bound alone holds it back."""
        return self.given_up.get(item.id) if need.takes_given_up(self.desired) else None

    async def stop(self) -> None:
        """Cancel every running own login (daemon shutdown)."""
        for _version, task in self.logins.values():
            task.cancel()
        for _version, task in list(self.logins.values()):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
