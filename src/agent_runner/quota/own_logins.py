"""The platform's own logins of the subscriptions one poller attends (05-runner.md section 10.6a, `login.unattended`),
alike for both agent programs: `further.FurtherPoller` (the first program's further subscriptions) and
`program_renewal.ProgramRenewer` (every record of the second program) take this class.

- `can_sign_in`: the platform holds a mailbox to sign the record in with (read once per version and `POLL_S`);
- `start`: a login in the background, one per record at a time, and none before `RETRY_S` of the blocker of the last
  one of the same record version ended;
- `own_login`: that login with its failure kept as soon as it ends, before the next round takes it;
- `ended`: the outcome of a login that ended is taken once: renewed, or the blocker of the version it started for;
- `restore`: the failure of the last login as the store keeps it (`runner.login_refusal`, `refusals`), read once per
  record after a start of the daemon, so a restart brings no login forward;
- `blocker`: the blocker of the last login of this record version;
- `stop`: cancels every running login (daemon shutdown).
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from agent_runner.credentials import subscriptions
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.login import unattended
from agent_runner.quota import refusals
from agent_runner.quota.subscription import POLL_S

RETRY_S = {unattended.HUMAN_CHECK: 6 * 3600.0, unattended.LOGIN_FAILED: 3600.0, unattended.MAILBOX_MISSING: 3600.0}
"""Blocker of a failed own login -> seconds until the platform tries again (a check for humans waits for its owner)."""


class OwnLogins:
    """The methods over the fields below, which each poller declares (module docstring)."""

    context: Any
    mailboxes: dict[str, tuple[int, bool, float]]
    """Record ID -> (version, the platform can sign in with a mailbox, when that was read)."""
    logins: dict[str, tuple[int, asyncio.Task[str]]]
    """Record ID -> (version, the platform's own login running for it)."""
    failed: dict[str, tuple[int, str, float]]
    """Record ID -> (version, blocker of the platform's last own login, when it may be tried again); kept through a
    restart in `runner.login_refusal` (`refusals.Known.failed`)."""
    restored: dict[str, bool]
    """Record ID -> its kept failure was read since the start of the daemon."""
    login: Any
    """The platform's own login (`login.unattended.login`; tests replace it)."""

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
        """Start the record's own login unless one runs or the last one of this version waits (module docstring)."""
        if item.id in self.logins:
            return
        known = self.failed.get(item.id)
        if known is None or known[0] != item.version or now >= known[2]:
            self.logins[item.id] = (item.version, asyncio.create_task(self.own_login(item, now)))

    async def own_login(self, item: subscriptions.Subscription, now: float) -> str:
        """The platform's own login of the record, started in the round of `now`; its outcome. A failure is kept before
        the task ends, so a restart before the next round (`ended`) starts no second login: its next try counts from the
        end of this one."""
        clock = asyncio.get_running_loop().time
        began = clock()
        try:
            outcome = str(await self.login(self.context, item))
        except Exception:
            outcome = unattended.LOGIN_FAILED
        if outcome != unattended.RENEWED:
            retry_at = now + clock() - began + RETRY_S.get(outcome, RETRY_S[unattended.LOGIN_FAILED])
            try:
                await refusals.own_login_failed(self.context, item.id, item.version, outcome, retry_at)
            except Exception as exc:  # the next round writes it again, with the same blocker
                self.line(f"own_login_not_kept id={item.id} error={type(exc).__name__}")
        return outcome

    async def restore(self, item: subscriptions.Subscription) -> None:
        """The failure of the platform's last own login as the store keeps it, read once per record after a start."""
        if item.id in self.restored:
            return
        known = await refusals.known(self.context, item.id)
        self.restored[item.id] = True
        if known.failed is not None:
            self.failed.setdefault(item.id, known.failed)

    async def ended(self, item: subscriptions.Subscription, now: float) -> bool:
        """Take the outcome of the record's own login; False while none ended (module docstring)."""
        running = self.logins.get(item.id)
        if running is None or not running[1].done():
            return False
        del self.logins[item.id]
        version, task = running
        outcome = unattended.LOGIN_FAILED if task.cancelled() or task.exception() is not None else task.result()
        if outcome == unattended.RENEWED:
            self.failed.pop(item.id, None)
            await refusals.own_login_worked(self.context, item.id)
        else:
            retry_at = now + RETRY_S.get(outcome, RETRY_S[unattended.LOGIN_FAILED])
            self.failed[item.id] = (version, outcome, retry_at)
            await refusals.own_login_failed(self.context, item.id, version, outcome, retry_at)
            self.line(f"own_login_failed id={item.id} blocker={outcome}")
        return True

    def blocker(self, item: subscriptions.Subscription) -> str | None:
        """The blocker of the platform's last own login of this record version, None without one."""
        known = self.failed.get(item.id)
        return known[1] if known is not None and known[0] == item.version else None

    async def stop(self) -> None:
        """Cancel every running own login (daemon shutdown)."""
        for _version, task in self.logins.values():
            task.cancel()
        for _version, task in list(self.logins.values()):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
