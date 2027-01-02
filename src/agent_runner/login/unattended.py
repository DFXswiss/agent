"""The platform's own login of a subscription with a mailbox, alike for both agent programs (05-runner.md section
11.7; 2026-12-01: "Abos mit hinterlegtem Postfach erneuert sie automatisch").

The device that measures the owner (`quota.subscription.SubscriptionPoller` for the first program's primary record,
`quota.further.FurtherPoller` for its further ones, `quota.program_renewal.ProgramRenewer` for every record of the
second program) logs a subscription in again by itself, without a request and without a person, when it is not
measurable or will not be soon (`quota.need`) and the platform can sign in: the record holds its own mailbox (KOR-73,
ADR-100 section 1), else the owner holds the single mailbox of section 11.3. `login(context, item)` runs the full login
of section 11.6 (`SUBSCRIPTION_LOGIN_ARGV`, `--email` with the address the record or the mailbox names) and drives the
provider's pages with the mailbox automation (`login.automation`) in the login's own sandbox, as an `automatic`
`claude.login` would. A record of the second program runs that program's login (`program_login.ProgramLogin`) and has
it confirmed (`automation.confirm`), as an `automatic` `program.login` would:

- the code goes to the program at once; the login it stored is written as the record's next version
  (`credentials.program_records.store_login` without a request, for both programs and for a primary record as for a
  further one: the measuring device may write the record, ADR-092 section 2) - name, note, use and mailbox stay,
  `relogin` goes; a login for which the program reports no address or another address than the one the login signed in
  with is not written (`token_invalid`, `full_login.read_login`, `ProgramLogin.finish`), and neither is one of another
  account than the record's former login (`program_account.other_account`, compared with the record as it stands when
  the login is stored); the address is sealed beside the record in the same request (`credentials.addresses`, ADR-1892
  section 6e);
- the write is bound to the record's ID and to the version and signature the login began with
  (`subscriptions.check_started`, compared once more by the hub, `cache.send_expecting`): a record logged out, deleted -
  also one created again under its ID - or changed meanwhile stays as it is (`store_refused`), and the next round judges
  it anew;
- the address is the one the record or its token names (`program_account.address_of`). Where neither does and the
  record had a login, only the record's own mailbox may sign it in: the owner's single one could be another account's,
  so nothing starts (`mailbox_missing`) and a person logs it in;
- a check for humans is never answered here: the login gives up at once (`human_check`) and the owner is asked
  (`quota.need`); the owner's own next login (`claude.login`, `extended`) starts a new check and shows it;
- any other failure (`LOGIN_AUTOMATION` off, no sandbox, a page that is not as expected, no mail in time, the program
  failed, the write refused) is `login_failed`; a missing mailbox is `mailbox_missing` before anything starts;
- a login runs in an ordinary work VM of the device (ADR-100 section 3, owner decision of 2027-01-02). The central
  executor runs no login (`starts_none`): it starts none of its own, and a person logs the record in
  (`quota.own_logins`, blocker `manual`).

Several records may be due at once, and each login holds a browser of its own, so each waits for a place like a login a
person asked for (`login.slots`). Which of them run the hub decides, and there a renewal comes after those.

`login` answers `renewed` or the blocker. It logs `runner.unattended started|renewed|failed id=… reason=…`, never a
token, code, URL, address or password. The temporary directory and the sandbox are removed on every path.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any

from agent_runner import config as runner_config
from agent_runner.central import role
from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.credentials.subscriptions import Subscription
from agent_runner.crypto.ids import uuid7
from agent_runner.login import automation, slots
from agent_runner.login.automation import AutomationFailed, DeviceCode, Plan, mailbox_fields
from agent_runner.login.pages import Page
from agent_runner.login.program_login import ProgramLogin
from agent_runner.login.relay import LoginFailed, LoginSession, options
from agent_runner.login.requests import _sandbox
from agent_runner.login.sandbox import Sandbox, SandboxError
from agent_runner.quota import program_account
from agent_runner.subscription_kinds import BY_KIND
from agent_runner.sync.http import HubRefusal, HubTransportError

RENEWED, HUMAN_CHECK, LOGIN_FAILED, MAILBOX_MISSING = "renewed", "human_check", "login_failed", "mailbox_missing"


class Job:
    """The login's stand-in for a request flow (what `login.requests._sandbox` reads: context, ID and owner)."""

    def __init__(self, context: Any, owner: str) -> None:
        self.context = context
        self.id = uuid7()
        self.user = owner


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.unattended {text}\n")
    context.log.flush()


async def mailbox_of(context: Any, item: Subscription) -> Plan | None:
    """The mailbox the login signs in with and the address (the record's own, else the mailbox's); None without a
    mailbox, also when the owner's single one is the only one and nobody knows which account the record's former login
    was of (module docstring). `CredentialUnavailable` when the record does not open."""
    async with subscriptions.opened(context, item) as body:
        box = body.get("mailbox")
        own = mailbox_fields(box) if isinstance(box, dict) else None
        email = program_account.address_of(body)
        login = program_account.was_logged_in(body)
    hint = email if email is not None and automation.EMAIL_RE.fullmatch(email) else None
    if own is None:
        if hint is None and login:
            return None
        try:
            async with cache.opened(context, item.owner, "mailbox") as single:
                own = mailbox_fields(single)
        except CredentialUnavailable:
            own = None
    if own is None:
        return None
    mailbox, address = own
    return Plan(mailbox, hint or address)


async def _refuse(_sandbox: Sandbox, _page: Page) -> None:
    """A check for humans: only the owner passes it (module docstring)."""
    raise AutomationFailed(HUMAN_CHECK)


async def _quiet(_stage: str) -> None:
    return None


def starts_none(context: Any) -> bool:
    """The platform starts no login of its own on this device: no login runs on a central executor (module docstring) -
    its Linux host (`container_host`), or any device a central certificate its own check confirms names
    (`central.role.current`), whatever its system."""
    return bool(getattr(context.config, "container_host", False)) or role.current(context)


async def login(context: Any, item: Subscription) -> str:
    """Log the record in again (module docstring); `renewed` or the blocker."""
    if starts_none(context):
        _line(context, f"failed id={item.id} reason=no_work_vms")
        return LOGIN_FAILED
    try:
        plan = await mailbox_of(context, item)
    except CredentialUnavailable as exc:
        _line(context, f"failed id={item.id} reason={exc.reason}")
        return LOGIN_FAILED
    if plan is None:
        _line(context, f"failed id={item.id} reason={MAILBOX_MISSING}")
        return MAILBOX_MISSING
    if not context.config.login_automation:
        _line(context, f"failed id={item.id} reason=disabled")
        return LOGIN_FAILED

    outcome = await _run(context, item, plan)
    _line(context, f"renewed id={item.id}" if outcome == RENEWED else f"failed id={item.id} reason={outcome}")
    return RENEWED if outcome == RENEWED else HUMAN_CHECK if outcome == HUMAN_CHECK else LOGIN_FAILED


async def _drive(
    context: Any,
    item: Subscription,
    job: Job,
    drive: Callable[..., Awaitable[str]],
    *,
    url: str,
    plan: Plan,
    workdir: Path,
) -> str:
    """Run `drive` (`automation.authorize` or `automation.confirm`) in the login's own sandbox."""
    opts = options(context)
    try:
        sandbox = await _sandbox(job, url, workdir, opts)
    except SandboxError as error:
        raise AutomationFailed(error.reason) from None
    try:
        return await drive(
            url,
            plan,
            sandbox=sandbox,
            opts=opts,
            progress=_quiet,
            human=_refuse,
            budget=opts.mail_wait,
            clock=time.time,
        )
    finally:
        try:
            await sandbox.close()
        except Exception as error:  # a failed teardown is logged and swept (VMs), never the end of the login
            _line(context, f"sandbox_close_failed id={item.id} error={type(error).__name__}")


async def _store(context: Any, item: Subscription, fields: Mapping[str, object]) -> None:
    """The login as the record's next version, whichever program it is of and whether the record is the primary one."""
    how: dict[str, Any] = {"kind": item.kind, "same_account": True, "started": item.state}
    await program_records.store_login(context, item.owner, item.id, fields, None, **how)


async def _first(context: Any, item: Subscription, job: Job, plan: Plan) -> None:
    """The login of a record of the first program, stored as its next version."""
    opts, config = options(context), context.config
    argv = (*config.subscription_login_argv, "--email", plan.email)
    session = LoginSession(config.tmp_dir, job.id, argv, context.host.env.get("PATH", ""), full=True)
    try:
        url = await session.start(opts)
        code = await _drive(context, item, job, automation.authorize, url=url, plan=plan, workdir=session.workdir)
        done = await session.finish_full(code, opts, plan.email)
        fields = done.body()
        try:
            await _store(context, item, fields)
        finally:
            fields.clear()
    finally:
        session.close()


async def _second(context: Any, item: Subscription, job: Job, plan: Plan) -> None:
    """The login of a record of the second program, stored as its next version."""
    opts = options(context)
    argv = runner_config.PROGRAM_LOGIN_ARGV  # fixed in the code, no device setting
    login = ProgramLogin(context.config.tmp_dir, job.id, argv, context.host.env.get("PATH", ""))
    try:
        url, code = await login.start(opts.url_wait)
        confirm = partial(automation.confirm, device=DeviceCode(code, login.ended))
        await _drive(context, item, job, confirm, url=url, plan=plan, workdir=login.workdir)
        fields = await login.finish(opts.token_wait, time.time(), plan.email)
        try:
            await _store(context, item, fields)
        finally:
            fields.clear()
    finally:
        login.close()


LOGINS = {"claude": _first, "openai": _second}
"""The login of a record per provider family (`agent_runner.subscription_kinds`)."""


async def _run(context: Any, item: Subscription, plan: Plan) -> str:
    """The login itself; `renewed` or the short reason of its failure."""
    job = Job(context, item.owner)
    sign_in = slots.SignIn(job.id, slots.RENEWAL, lambda text: _line(context, f"{text} id={item.id}"))
    try:
        async with slots.place(context, sign_in):
            _line(context, f"started id={item.id}")
            await LOGINS[BY_KIND[item.kind].family](context, item, job, plan)
    except AutomationFailed as failed:
        return failed.answer
    except LoginFailed as failed:
        return failed.code
    except CredentialUnavailable as exc:
        return "token_invalid" if exc.code == subscriptions.OTHER_ACCOUNT else f"store_{exc.reason}"
    except (HubRefusal, HubTransportError) as exc:
        return f"store_{type(exc).__name__}"
    from agent_runner.quota import after_login  # noqa: PLC0415 - the quota task imports this area

    after_login.soon(context, item.owner)
    return RENEWED
