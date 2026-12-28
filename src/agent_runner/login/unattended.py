"""The platform's own login of a subscription with a mailbox (05-runner.md section 11.7; 2026-12-01:
"Abos mit hinterlegtem Postfach erneuert sie automatisch").

The device that measures the owner (`quota.further.FurtherPoller`) logs a subscription in again by itself,
without a request and without a person, when it is not measurable or will not be soon (`quota.need`) and the platform
can sign in: the record holds its own mailbox (KOR-73, ADR-100 section 1), else the owner holds the single mailbox of
section 11.3. That one signs in to a subscription that serves the owner's own sessions only when the record names its
address: such a login often names none, and the single mailbox may be of another account. `login(context, item)` runs
the full login of section 11.6 (`SUBSCRIPTION_LOGIN_ARGV`, `--email` with the address the record or the mailbox names)
and drives the provider's pages with the mailbox automation (`login.automation`) in the login's own sandbox, as an
`automatic` `claude.login` would:

- the code goes to the program at once; the login it stored is written as the record's next version
  (`credentials.subscriptions.store_login` without a request: the measuring device may write the record, ADR-092
  section 2) - name, note, use and mailbox stay, `relogin` goes; a login for which the program reports no address
  or another address than the one the login signed in with is not written (`token_invalid`, `full_login.read_login`),
  and the address is sealed beside the record in the same request (`credentials.addresses`, ADR-1892 section 6e);
- a check for humans is never answered here: the login gives up at once (`human_check`) and the owner is asked
  (`quota.need`); the owner's own next login (`claude.login`, `extended`) starts a new check and shows it;
- any other failure (`LOGIN_AUTOMATION` off, no sandbox, a page that is not as expected, no mail in time, the program
  failed, the write refused) is `login_failed`; a missing mailbox is `mailbox_missing` before anything starts.

`login` answers `renewed` or the blocker. It logs `runner.unattended started|renewed|failed id=… reason=…`, never a
token, code, URL, address or password. The temporary directory and the sandbox are removed on every path.
"""

from __future__ import annotations

import time
from typing import Any

from agent_runner.credentials import cache, subscriptions
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.credentials.subscriptions import Subscription
from agent_runner.crypto.ids import uuid7
from agent_runner.login import automation
from agent_runner.login.automation import AutomationFailed, Plan, mailbox_fields
from agent_runner.login.pages import Page
from agent_runner.login.relay import LoginFailed, LoginSession, options
from agent_runner.login.requests import _sandbox
from agent_runner.login.sandbox import Sandbox, SandboxError
from agent_runner.model import provision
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
    mailbox. `CredentialUnavailable` when the record does not open."""
    async with subscriptions.opened(context, item) as body:
        box = body.get("mailbox")
        own = mailbox_fields(box) if isinstance(box, dict) else None
        email = body.get("email")
        serves_own = not provision.further(subscriptions.KIND, body)
    hint = email if isinstance(email, str) and automation.EMAIL_RE.fullmatch(email) else None
    if own is None and hint is None and serves_own:
        return None  # nothing says that the owner's mailbox is of this account (module docstring)
    if own is None:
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


async def login(context: Any, item: Subscription) -> str:
    """Log the record in again (module docstring); `renewed` or the blocker."""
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


async def _run(context: Any, item: Subscription, plan: Plan) -> str:
    """The login itself; `renewed` or the short reason of its failure."""
    job, opts, config = Job(context, item.owner), options(context), context.config
    argv = (*config.subscription_login_argv, "--email", plan.email)
    session = LoginSession(config.tmp_dir, job.id, argv, context.host.env.get("PATH", ""), full=True)
    _line(context, f"started id={item.id}")
    try:
        url = await session.start(opts)
        try:
            sandbox = await _sandbox(job, url, session.workdir, opts)
        except SandboxError as error:
            return error.reason
        try:
            code = await automation.authorize(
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
        done = await session.finish_full(code, opts, plan.email)
        fields = done.body()
        try:
            await subscriptions.store_login(context, item.owner, item.id, fields, None)
        finally:
            fields.clear()
    except AutomationFailed as failed:
        return failed.answer
    except LoginFailed as failed:
        return failed.code
    except CredentialUnavailable as exc:
        return f"store_{exc.reason}"
    except (HubRefusal, HubTransportError) as exc:
        return f"store_{type(exc).__name__}"
    finally:
        session.close()
    from agent_runner.quota import after_login  # noqa: PLC0415 - the quota task imports this area

    after_login.soon(context, item.owner)
    return RENEWED
