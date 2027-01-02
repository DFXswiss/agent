"""The platform's own logins of the subscriptions one poller attends (05-runner.md section 10.6a, `login.unattended`),
alike for both agent programs: `subscription.SubscriptionPoller` (the first program's primary records),
`further.FurtherPoller` (its further ones) and `program_renewal.ProgramRenewer` (every record of the second program)
take this class.

- `can_sign_in`: the platform holds a mailbox to sign the record in with (read once per version and `POLL_S`);
- `start`: a login in the background, one per record at a time, and none before `RETRY_S` of the blocker of the last
  one of the same record version ended, nor for a version whose own login worked: its new version is read first;
- `own_login`: that login with its failure kept as soon as it ends, before the next round takes it;
- `ended`: the outcome of a login that ended is taken once: renewed, or the blocker of the version it started for;
- `login_refused`: the usage endpoint refused the login right after an own one worked: that is a failure of it;
- `restore`: the failure of the last login as the store keeps it (`runner.login_refusal`, `refusals`), read once per
  record after a start of the daemon, so a restart brings no login forward;
- `blocker`: the blocker of the last login of this record version;
- `stop`: cancels every running login (daemon shutdown).

A central executor (`unattended.starts_none`: by its host or its certificate) starts no own login: a login runs in a
work VM of a runner device (owner decision of 2027-01-02). A record that needs a login is reported with the blocker
`manual` there, with or without a mailbox, so its owner is told at once and logs it in; no mailbox would change that.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from agent_runner.credentials import subscriptions
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.login import unattended
from agent_runner.quota import refusals
from agent_runner.quota.reader import POLL_S

RETRY_S = {unattended.HUMAN_CHECK: 6 * 3600.0, unattended.LOGIN_FAILED: 3600.0, unattended.MAILBOX_MISSING: 3600.0}
"""Blocker of a failed own login -> seconds until the platform tries again (a check for humans waits for its owner)."""
MANUAL = "manual"
"""The blocker of a record only a person logs in (`need.BLOCKERS`)."""


@dataclass(frozen=True)
class Ended:
    """How an own login of the platform ended (`OwnLogins.own_login`)."""

    outcome: str
    retry_at: float
    """When a failed one may be tried again; without a meaning for one that worked."""
    kept: bool
    """The store holds the failure."""


class OwnLogins:
    """The methods over the fields below, which each poller declares (module docstring)."""

    context: Any
    mailboxes: dict[str, tuple[int, bool, float]]
    """Record ID -> (version, the platform can sign in with a mailbox, when that was read)."""
    logins: dict[str, tuple[int, asyncio.Task[Ended]]]
    """Record ID -> (version, the platform's own login running for it)."""
    broken: dict[str, Ended]
    """Record ID -> the end of its login in `logins` that gave no result (`login_ended`)."""
    failed: dict[str, tuple[int, str, float]]
    """Record ID -> (version, blocker of the platform's last own login, when it may be tried again); kept through a
    restart in `runner.login_refusal` (`refusals.Known.failed`)."""
    relogged: dict[str, int]
    """Record ID -> the version its last own login started for, while the endpoint has not taken the new token yet."""
    restored: dict[str, bool]
    """Record ID -> its kept failure was read since the start of the daemon."""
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
        """The platform holds a mailbox to sign the record in with (read once per version and `POLL_S`). Where no own
        login starts no mailbox is asked for: what stops the platform there is `manual` (`blocker`)."""
        if unattended.starts_none(self.context):
            return True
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
        """Start the record's own login unless one runs, the last one of this version waits or this device starts none
        (module docstring)."""
        if unattended.starts_none(self.context):
            return
        if item.id in self.logins or self.relogged.get(item.id) == item.version:
            return
        known = self.failed.get(item.id)
        if known is None or known[0] != item.version or now >= known[2]:
            task = asyncio.create_task(self.own_login(item, now, self.began))
            self.logins[item.id] = (item.version, task)
            task.add_done_callback(functools.partial(self.login_ended, item.id, now, self.began))

    async def own_login(self, item: subscriptions.Subscription, now: float, began: float) -> Ended:
        """The platform's own login of the record, started in the round of `now`, which began at `began` of `clock`. A
        failure is kept before the task ends, so a restart before the next round (`ended`) starts no second login. Its
        next try counts from the end of this one and is set once: here, or by `login_ended` without an outcome."""
        try:
            outcome = str(await self.login(self.context, item))
        except Exception:
            outcome = unattended.LOGIN_FAILED
        ended = now + self.clock() - began
        if outcome == unattended.RENEWED:
            return Ended(outcome, ended, kept=True)
        retry_at = ended + RETRY_S.get(outcome, RETRY_S[unattended.LOGIN_FAILED])
        try:
            await refusals.own_login_failed(self.context, item.id, item.version, outcome, retry_at)
        except Exception as exc:  # `ended` writes the same again
            self.line(f"own_login_not_kept id={item.id} error={type(exc).__name__}")
            return Ended(outcome, retry_at, kept=False)
        return Ended(outcome, retry_at, kept=True)

    def login_ended(self, record_id: str, now: float, began: float, task: asyncio.Task[Ended]) -> None:
        """The end of an own login that gave no result, because it was cancelled or broke: it counts as failed, and its
        next try from now, whenever a round takes the outcome and however often the write of it fails."""
        running = self.logins.get(record_id)
        if running is None or running[1] is not task or not (task.cancelled() or task.exception() is not None):
            return
        failed = unattended.LOGIN_FAILED
        self.broken[record_id] = Ended(failed, now + self.clock() - began + RETRY_S[failed], kept=False)

    async def restore(self, item: subscriptions.Subscription) -> None:
        """The failure of the platform's last own login as the store keeps it, read once per record after a start."""
        if item.id in self.restored:
            return
        known = await refusals.known(self.context, item.id)
        self.restored[item.id] = True
        if known.failed is not None:
            self.failed.setdefault(item.id, known.failed)

    async def ended(self, item: subscriptions.Subscription, now: float) -> bool:
        """Take the outcome of the record's own login; False while none ended (module docstring). The login stays in
        `logins` until its outcome is stored, so a write that fails here is tried again with a later round."""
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
        if found.outcome == unattended.RENEWED:
            await refusals.own_login_worked(self.context, item.id)
            self.failed.pop(item.id, None)
            self.relogged[item.id] = version
        else:
            if not found.kept:
                await refusals.own_login_failed(self.context, item.id, version, found.outcome, found.retry_at)
            self.failed[item.id] = (version, found.outcome, found.retry_at)
            self.line(f"own_login_failed id={item.id} blocker={found.outcome}")
        del self.logins[item.id]
        self.broken.pop(item.id, None)
        return True

    async def login_refused(self, item: subscriptions.Subscription, now: float, renewed: int | None) -> None:
        """The endpoint refused the token of this version. Right after an own login that is the failure of that login:
        the next one waits for its time (`RETRY_S`) instead of starting with every refusal. An own login is stored as
        the version after the one it started for (`unattended._store`), and the renewal after its first `401` as the
        next one, which is `renewed` (`refusals.Known.renewed`, read before the refusal settled). Any later version
        counts as another login, whose refusal is no failure of the own one, also when it was stored before the outcome
        of that one was taken (`ended`). That includes the owner's edit of the record (name, note, use) right after the
        own login: the refusal is then not counted as that login's failure, so the next own login may start without the
        wait."""
        started = self.relogged.pop(item.id, None)
        if started is None or item.version > started + (2 if renewed == item.version else 1):
            return
        blocker, retry_at = unattended.LOGIN_FAILED, now + RETRY_S[unattended.LOGIN_FAILED]
        self.failed[item.id] = (item.version, blocker, retry_at)
        await refusals.own_login_failed(self.context, item.id, item.version, blocker, retry_at)
        self.line(f"own_login_refused id={item.id}")

    def blocker(self, item: subscriptions.Subscription) -> str | None:
        """The blocker of the platform's last own login of this record version, None without one; `manual` where no own
        login starts (module docstring)."""
        if unattended.starts_none(self.context):
            return MANUAL
        known = self.failed.get(item.id)
        return known[1] if known is not None and known[0] == item.version else None

    async def stop(self) -> None:
        """Cancel every running own login (daemon shutdown)."""
        for _version, task in self.logins.values():
            task.cancel()
        for _version, task in list(self.logins.values()):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
