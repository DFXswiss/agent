"""Device-request handlers of the login area (`<area>/requests.py:HANDLERS`, ADR-027 section 4): `claude.login`,
`credential.check`, `mailbox.check` (05-runner.md section 11, ADR-011, `contracts/requests/`), and `program.login`, the
second agent program's subscription login (`program_login`, owner decision of 2026-12-14).

The request service (RUN-09) verifies, decrypts and routes the requests, keeps at most one flow per user and kind
(a newer request replaces the running one, which is cancelled), ends a flow after the request's 15 minutes and seals
the responses. The handlers here never log or answer a secret: no token, code, URL, password or credential body.

`claude.login` (root body `{mode: "manual"|"automatic"}`, follow-up `{code}`; KOR-69, ADR-090 section 2: the root body
may add `subscription_id` - the further subscription the login fills, a new ID creates it -, `name` and `note` (taken
for the record; an existing one keeps its own unless given) and `email` - for `automatic` the address to sign in with
instead of the mailbox's own, for `manual` the account's address; a malformed one of them is `upstream_error`). An
`automatic` one with `subscription_id` may add `mailbox`, the subscription's own (`credentials/mailbox.json`'s fields,
sealed to this device with the request like the one of `mailbox.check`): the login signs in with it, before one the
record holds, and stores it with the record. So no client writes a record before its login completed (ADR-1892
section 6e).

No login is stored without its account's address (ADR-1892 section 6e, `credentials.addresses`). A full login names it
itself, else the provider's profile is asked with the new token. A setup token has no right to that profile, so its
address is known before the program starts (`_address`): a `manual` login of the primary record without `email` is
refused with `upstream_error` and the log line `refused reason=no_address`.

With `subscription_id` the login is the full login (`SUBSCRIPTION_LOGIN_ARGV`, section 11.6, ADR-092, KOR-71): the
command gets `--email <address>` when an address is known (the automatic login's, else the given one, else the one the
record holds), the record stores `{token, refresh_token, expires_at, scopes, subscription_type?, rate_limit_tier?,
email, kind:"oauth_login"}`, and a login without `user:profile` and `user:inference` ends `scope_missing`. An automatic
login whose program reports no address or another address than the one the automation signed in with ends
`token_invalid` and stores nothing; so does one of another account than the record's former login, unless the request
named the address. A record with a login whose address nobody knows is signed in automatically only with its own
mailbox, the request's, or a given `email`, never with the owner's general mailbox (`credential_missing`).

- `manual` (setup-token relay, section 11.2): start the login command (`relay.LoginSession`), response 1
  `{step:"authorize", url}`, wait for the follow-up with the code until shortly before the request expires, type it,
  read the token, store the `claude_subscription` credential `{token, email, kind:"setup_token"}` under the owner's
  `CK` (`credentials.program_records.store_login`: as the record `subscription_id`, a further one or the primary one,
  without it as the primary one; it keeps the record's name, note, use and mailbox; a read or write lost in transport
  is sent again after `RESPOND_DELAYS`, KOR-18, so a completed login is not discarded for one lost request), final
  `{step:"done"}` to the follow-up.
- `automatic` (section 11.3): needs `LOGIN_AUTOMATION=on` (config default per device kind) and a mailbox: the
  request's, else the record's own - without `subscription_id` the owner's primary record's -, else the owner's
  `mailbox` credential (`credential_missing` without one). Progress responses, then the code is typed without a
  follow-up and the final `{step:"done", email}` names the mailbox address the subscription signed in with. When the
  automation is switched off, the extra is missing or a page is not as expected, the flow falls back to the relay with
  `{step:"authorize", url, automation:"failed"}` (the web shows `login_automation_failed`).

Failures end with `{step:"failed", code}`: `timeout`, `login_cli_failed`, `code_invalid`, `token_invalid`,
`credential_missing`, `upstream_error`, `upstream_unreachable` (`contracts/requests/objects.json`); a malformed root or
follow-up body is `upstream_error` resp. `code_invalid`. A login whose account names no address is `token_invalid`, one
whose provider gave no answer about it `upstream_unreachable` (`addresses.failure_code`). The temporary directory is
removed on every path. A failure of the login program logs the form of its screen before the code (`runner.login screen
rows=… marker=yes|no token_blocks=… prompt=yes|no error=yes|no`, KOR-21), never its text.

`credential.check` (`{kind: "anthropic_api_key"|"claude_subscription"|"openai_subscription"|"github"}`) sends one
request with the stored credential of the owner's primary record; the answers are the same for each kind:
`{step:"done", valid}` (2xx valid, a refused credential not valid), another answer `upstream_error`, a network error
`upstream_unreachable`, no usable credential `credential_missing`.

- The first program's kinds: `POST <MODEL_UPSTREAM_ANTHROPIC>/v1/messages/count_tokens` (`x-api-key`, resp.
  `authorization: Bearer` with `anthropic-beta: oauth-2025-04-20`); 401 and 403 refuse the credential. `/api/hello`
  carries no credential check, so both kinds use `count_tokens`.
- The second program's subscription: one `GET` of its usage endpoint, as the quota poller sends it
  (`quota.program_quota.Login`), the cheapest request that needs the login: it runs no model and uses nothing up.
  `program_quota.refused` says what refuses the login; a `403` of anything in front of the endpoint says nothing about
  it. The check reads the status only: it reports no quota (measuring stays with the central executor, rule E-62), and
  it renews, stores and changes no login. An access token that ran out is not valid until the central executor renewed
  it (`quota.program_renewal`).
- `github` (`agent_runner.github.account_check`, ADR-3819): the central executor asks GitHub whose token the person's
  own record holds and names that account to the hub; every other device answers `forbidden`.

`mailbox.check` (`{}`): IMAPS login with the owner's `mailbox` credential and `LIST` -> `{step:"done", valid}` (a
refused login is not valid); a connection or TLS failure `upstream_unreachable`, a failed `LIST` `upstream_error`.
With `{mailbox}` (ADR-099 section 9) the same check of that mailbox body, which the owner's client sealed into the
request (any mailbox of the store, also before it is saved); a malformed body is `upstream_error`.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import imaplib
import re
import ssl
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Protocol

import httpx

from agent_cli.account_login import Mailbox
from agent_runner.config import PROGRAM_USAGE_URL
from agent_runner.credentials import addresses, program_records, subscriptions
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused, fetch, open_record, opened
from agent_runner.errors import RunnerError
from agent_runner.github import account_check
from agent_runner.httpshare import AsyncClient
from agent_runner.login import automation, container, memory, program_login, slots
from agent_runner.login.automation import (
    CODE_RE,
    EMAIL_RE,
    MAX_EMAIL,
    AutomationFailed,
    DeviceCode,
    Plan,
    Withheld,
    mailbox_fields,
)
from agent_runner.login.full_login import FullLogin
from agent_runner.login.pages import CLASSIFY, Page, parse
from agent_runner.login.relay import LoginFailed, LoginOptions, LoginSession, options
from agent_runner.login.sandbox import (
    Picture,
    ProcessSandbox,
    Sandbox,
    SandboxError,
    load_playwright,
    use_browsers,
    vm_sandbox,
)
from agent_runner.model.provision import owner_account, owner_secret
from agent_runner.model.selection import load_catalog
from agent_runner.quota import program_account
from agent_runner.requests.service import RESPOND_DELAYS, Flow, FollowUp, RequestClosed
from agent_runner.subscription_kinds import BY_KIND, SUBSCRIPTIONS
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.vnc.screens import Offer, screens_for
from agent_runner.workvm.service import workvms_for

MODES = ("manual", "automatic")
LOGIN_FIELDS = frozenset({"mode", "subscription_id", "name", "note", "email", "account", "mailbox", "extended", "vnc"})
MAILBOX_FIELDS = frozenset({"imap_host", "imap_port", "imap_user", "imap_password", "email"})
STORED_FIELDS = ("name", "note", "mailbox")
"""The fields of a root body the subscription's record keeps."""
ACCOUNT_FIELDS = frozenset({"name", "birth_date", "consents"})
CONSENTS = frozenset({"terms", "age", "marketing"})
BIRTH_RE = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$")
BASIC_STAGES = frozenset({"browser_started", "email_entered", "magic_link_received", "authorized"})
"""The progress stages a client without `extended` knows (ADR-100 section 4)."""
VERIFY_FRAMES = 80
"""Pictures of a check for humans per login (the hub keeps at most 100 responses per request)."""
LABEL_LIMITS = {"name": 64, "note": 500}
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
CHECK_KINDS = {
    "anthropic_api_key": ("api_key", "key"),
    **{entry.kind: ("subscription", "token") for entry in SUBSCRIPTIONS},
}
"""The kinds `credential.check` takes, each with its access kind and the field of its secret."""
CHECK_MODEL = "claude-haiku-4-5"
"""Model of the `count_tokens` probe when the catalog names no default for the access kind."""
ANTHROPIC_VERSION = "2023-06-01"
OAUTH_BETA = "oauth-2025-04-20"
HTTP_TIMEOUT = 30.0
IMAP_TIMEOUT = 30.0


Failed = program_login.Failed
"""One failure of both logins, so each reads the other's checks (`program_login.wanted`)."""


class LoginJob(Protocol):
    """What the sandbox of a login reads of its flow: a request flow, or the platform's own login
    (`login.unattended.Job`)."""

    @property
    def context(self) -> Any: ...

    @property
    def id(self) -> str: ...


def _line(flow: LoginJob, text: str) -> None:
    flow.context.log.write(f"runner.login {text} request_id={flow.id}\n")
    flow.context.log.flush()


async def _fail(flow: Flow, code: str, to: FollowUp | None = None, *, shape: str | None = None) -> None:
    if shape is not None:
        _line(flow, f"screen {shape}")  # the form of the login program's screen only (KOR-21), never its text
    _line(flow, f"failed code={code}")
    await flow.respond({"step": "failed", "code": code}, final=True, to=to)


# --- claude.login --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Stored:
    """What the subscription's record already holds: its address, its own mailbox (ADR-100 section 1) and whether it has
    or had a login (`program_account.was_logged_in`; also for a record that cannot be read now)."""

    email: str | None
    mailbox: tuple[Mailbox, str] | None
    login: bool = False


async def _legacy_mailbox(flow: Flow) -> tuple[Mailbox, str] | None:
    try:
        async with opened(flow.context, flow.user, "mailbox") as body:
            return mailbox_fields(body)
    except CredentialUnavailable:
        return None


async def _mailbox(flow: Flow, stored: Stored | None = None) -> tuple[Mailbox, str]:
    """The subscription's own mailbox, else the user's single one (`Failed("credential_missing")` without either)."""
    found = stored.mailbox if stored is not None and stored.mailbox is not None else await _legacy_mailbox(flow)
    if found is None:
        raise Failed("credential_missing")
    return found


def _label(value: object, most: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= most and all(ord(char) >= 0x20 for char in value)


def _account(value: object) -> bool:
    """`account` of the root body (`contracts/requests/claude.login.request.json`)."""
    if not isinstance(value, dict) or not set(value) <= ACCOUNT_FIELDS or not _label(value.get("name"), 100):
        return False
    birth, consents = value.get("birth_date", "2000-01-01"), value.get("consents", [])
    return (
        isinstance(birth, str)
        and BIRTH_RE.fullmatch(birth) is not None
        and isinstance(consents, list)
        and len(set(consents)) == len(consents)
        and all(item in CONSENTS for item in consents)
    )


def _target(body: Mapping[str, object]) -> dict[str, object]:
    """The subscription fields of a root body (`Failed("upstream_error")` when one is malformed): `subscription_id`,
    `name`, `note`, `email`, `account`, `mailbox` and `extended` as given."""
    if not set(body) <= LOGIN_FIELDS or body.get("mode") not in MODES:
        raise Failed("upstream_error")
    found = {name: body[name] for name in sorted(LOGIN_FIELDS - {"mode"}) if name in body}
    record_id = found.get("subscription_id")
    if record_id is not None and not (isinstance(record_id, str) and UUID_RE.fullmatch(record_id)):
        raise Failed("upstream_error")
    if any(name in found and not _label(found[name], most) for name, most in LABEL_LIMITS.items()):
        raise Failed("upstream_error")
    email = found.get("email")
    automatic = body["mode"] == "automatic"
    if email is not None and not (isinstance(email, str) and len(email) <= MAX_EMAIL and EMAIL_RE.fullmatch(email)):
        raise Failed("upstream_error")
    if "account" in found and not (automatic and _account(found["account"])):
        raise Failed("upstream_error")
    if "mailbox" in found and not (automatic and record_id is not None and _own_box(found["mailbox"]) is not None):
        raise Failed("upstream_error")
    if any(name in found and found[name] is not True for name in ("extended", "vnc")):
        raise Failed("upstream_error")
    return found


def _own_box(value: object) -> tuple[Mailbox, str] | None:
    """The mailbox a root body brings for its subscription, None when it is malformed or holds another field."""
    return mailbox_fields(value) if isinstance(value, dict) and set(value) == MAILBOX_FIELDS else None


async def _record(flow: Flow, record_id: str | None, kind: str | None) -> dict[str, Any] | None:
    """The body of the record a login names, None when there is none; without an ID the owner's primary one of
    `kind`."""
    if record_id is None:
        if kind is None:
            return None
        primary = await fetch(flow.context, flow.user, kind)
        return None if primary is None else await open_record(flow.context, flow.user, kind, primary)
    found = await (
        subscriptions.fetch_named(flow.context, record_id)
        if kind is None
        else subscriptions.fetch(flow.context, record_id, kind)
    )
    if found is None or found.owner != flow.user:
        return None
    async with subscriptions.opened(flow.context, found) as body:
        return dict(body)


async def _stored(flow: Flow, record_id: object, kind: str | None) -> Stored | None:
    """The address and own mailbox of the subscription, None when there is no record, without `kind` of whichever kind
    the record is. A record that cannot be read names neither, but it may hold a login. The primary record of either
    program is a record as every other, with its ID or, as the login of the owner's primary subscription names none,
    without it."""
    try:
        body = await _record(flow, record_id if isinstance(record_id, str) else None, kind)
    except (CredentialUnavailable, RecordRefused, HubRefusal, HubTransportError):
        return Stored(None, None, login=True)
    if body is None:
        return None
    email, box = program_account.address_of(body), body.get("mailbox")
    mailbox = mailbox_fields(box) if isinstance(box, dict) else None
    login = program_account.was_logged_in(body)
    body.clear()
    return Stored(email if email is not None and EMAIL_RE.fullmatch(email) else None, mailbox, login=login)


async def _known(flow: Flow, wanted: Mapping[str, object], kind: str) -> Stored | None:
    """What a login of `kind` knows of its subscription: what the record holds (`_stored`), with the mailbox the request
    brings in place of the record's."""
    stored, given = await _stored(flow, wanted.get("subscription_id"), kind), _own_box(wanted.get("mailbox"))
    if given is None:
        return stored
    return dataclasses.replace(Stored(None, None) if stored is None else stored, mailbox=given)


class HumanCheck:
    """The check for humans of one login, done by its owner (ADR-100 section 4): the sandbox's picture goes out (when it
    changed, every `verify_tick`, at most `VERIFY_FRAMES`) through the hub's relay (`Flow.picture`), followed by the
    stored `verify {frame}` response, which carries no picture (ADR-100 amendment of 2026-12-12); a `{click}`
    follow-up of the owner's own identity is clicked at that point of the viewport, `{relay: true}` or no click within
    `verify_wait` gives up (`human_check`). Without `extended` the check is given up at once.

    With `vnc` (the root asked for it, ADR-106) the check first answers `{step: "needs_human", vnc_available}` and,
    when the sandbox has a screen, offers it to the owner (`agent_runner.vnc.screens`, kind `login`, this request) until
    the check is gone or given up. While a VNC connection is open the owner works on the screen itself: no pictures are
    sent and the check keeps waiting (`verify_wait` starts again on every look).

    The runner log names how the check ended, with the kind of the page seen last and, for a challenge, what made it
    one (`kind=… why=…`): `verify_passed` (the page left the check), `verify_timeout`, `verify_relayed`,
    `verify_frames_used`, or `verify_unknown` (the page stayed unreadable for `page_timeout`: `unknown_page`)."""

    def __init__(
        self, flow: Flow, opts: LoginOptions, *, extended: bool, progress: automation.Progress, vnc: bool = False
    ) -> None:
        self.flow = flow
        self.opts = opts
        self.extended = extended
        self.progress = progress
        self.vnc = vnc
        self.frames = 0
        self.shown: str | None = None

    async def look(self, sandbox: Sandbox) -> tuple[Page, Picture | None]:
        """The page and, from a sandbox that can (`observe`), its picture of the same moment in one call; else the
        picture is taken apart by `show` (2026-12-22: two calls through the VM's shell per round made the picture
        slow)."""
        observe = getattr(sandbox, "observe", None)
        if observe is None:
            return await automation.classify(sandbox), None
        try:
            text, picture = await observe(CLASSIFY)
        except SandboxError:
            return parse(""), None
        return parse(text), picture

    async def show(self, sandbox: Sandbox, picture: Picture | None = None) -> None:
        if picture is None:
            picture = await sandbox.picture()
        if picture is None or picture.digest == self.shown:
            return
        if self.frames >= VERIFY_FRAMES:
            _line(self.flow, f"verify_frames_used frames={self.frames}")
            raise AutomationFailed("human_check")
        self.frames += 1
        self.shown = picture.digest
        image = {"width": picture.width, "height": picture.height, "data": base64.b64encode(picture.jpeg).decode()}
        # the picture only through the hub's relay, never in a stored response (ADR-100 amendment of 2026-12-12)
        await self.flow.picture({"frame": self.frames, "image": image}, frame=self.frames)
        await self.flow.respond({"step": "verify", "frame": self.frames})

    async def click(self, sandbox: Sandbox, page: Page, follow: FollowUp) -> str:
        """Handle one follow-up: `relay`, `clicked` or `ignored` (malformed, or an agent's click)."""
        body, request = follow.request.body, follow.request
        if body == {"relay": True}:
            return "relay"
        point = body.get("click") if set(body) == {"click"} else None
        if not (isinstance(point, dict) and set(point) == {"x", "y"} and all(_fraction(point[k]) for k in point)):
            _line(self.flow, "verify_follow_up_invalid")
            return "ignored"
        if not request.person:
            # a check for humans is never answered by an agent (ADR-100 section 4); the owner, or for an
            # organization's subscription any active admin with its own identity, answers it (ADR-1892)
            _line(self.flow, "click_refused")
            return "ignored"
        await sandbox.click_at(float(point["x"]) * page.width, float(point["y"]) * page.height)
        await asyncio.sleep(self.opts.verify_settle)
        return "clicked"

    async def offer(self, sandbox: Sandbox) -> Offer | None:
        """Tell a client that asked for VNC that a human is needed, and offer the sandbox's screen when it has one."""
        if not self.vnc:
            return None
        screen = getattr(sandbox, "screen", None)
        await self.flow.respond({"step": "needs_human", "vnc_available": screen is not None})
        if screen is None:
            return None
        _line(self.flow, "vnc_offered")
        return screens_for(self.flow.context).offer("login", self.flow.id, self.flow.user, screen)

    async def __call__(self, sandbox: Sandbox, page: Page) -> None:
        if not self.extended:
            raise AutomationFailed("human_check")
        _line(self.flow, f"verify_started {_seen(page)}")
        offer = await self.offer(sandbox)
        try:
            await self.wait(sandbox, page, offer)
        finally:
            if offer is not None:
                screens_for(self.flow.context).withdraw(offer)

    async def wait(self, sandbox: Sandbox, page: Page, offer: Offer | None) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.opts.verify_wait
        await self.show(sandbox)
        seen = shown = page
        unknown_since: float | None = None
        while True:
            follow = await self.flow.wait_follow_up(min(self.opts.verify_tick, max(deadline - loop.time(), 0.0)))
            # a click is scaled to the page the owner's picture was taken of: the newest check seen
            outcome = "none" if follow is None else await self.click(sandbox, shown, follow)
            if outcome == "relay":
                _line(self.flow, f"verify_relayed {_seen(seen)}")
                raise AutomationFailed("human_check")
            watched = offer is not None and offer.viewers > 0
            if outcome == "clicked" or watched:  # only the owner gives the check its time again
                deadline = loop.time() + self.opts.verify_wait
            seen, picture = await self.look(sandbox)
            # a page that cannot be read now (it navigates, often right after the owner's answer) is no verdict: the
            # next round looks again; a page that stays unknown for `page_timeout` ends the login as `unknown_page`,
            # as `automation.next_page` does (2026-12-22)
            if seen.kind not in ("challenge", "unknown"):  # the page left the check: the login goes on with it
                _line(self.flow, f"verify_passed {_seen(seen)}")
                await self.progress("verified")
                return
            if seen.kind == "unknown":
                unknown_since = loop.time() if unknown_since is None else unknown_since
                if loop.time() - unknown_since >= self.opts.page_timeout:
                    _line(self.flow, f"verify_unknown frames={self.frames}")
                    raise AutomationFailed("unknown_page")
            else:
                unknown_since = None
            if loop.time() >= deadline:
                _line(self.flow, f"verify_timeout {_seen(seen)} frames={self.frames}")
                raise AutomationFailed("human_check")
            if seen.kind == "challenge":
                shown = seen
                if not watched:
                    await self.show(sandbox, picture)


def _seen(page: Page) -> str:
    """The page of a check for the runner log: its kind and, for a challenge, what made it one."""
    return f"kind={page.kind}" if page.why is None else f"kind={page.kind} why={page.why}"


def _fraction(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


async def _sandbox(flow: LoginJob, url: str, workdir: Path, opts: LoginOptions) -> Sandbox:
    """The login's own sandbox (`LOGIN_SANDBOX`, ADR-100 section 3)."""
    if opts.sandbox is not None:
        made: Sandbox = await opts.sandbox(flow, url, workdir)
        return made
    config = flow.context.config
    if config.login_sandbox == "process":
        starter = load_playwright(opts.playwright)
        use_browsers(config.home)
        return await ProcessSandbox.start(starter, workdir / "browser", url, opts.page_timeout)
    if config.login_sandbox == "container":  # the central executor's Linux host: one container per login
        if config.login_container_image is None:
            raise SandboxError("no_sandbox")
        if memory.low():  # the device's own last bound; how many run the hub decides (`slots`)
            raise SandboxError("memory_low")
        return await container.start(
            config.login_container_image,
            flow.id,
            workdir,
            url,
            starter=load_playwright(opts.playwright),
            timeout=opts.page_timeout,
            log=lambda text: _line(flow, text),
        )
    workvms = workvms_for(flow.context)
    if workvms is None:
        raise SandboxError("no_sandbox")
    return await vm_sandbox(workvms, flow.id, lambda text: _line(flow, text))


def sign_in(flow: Flow) -> slots.SignIn:
    """The automatic login of a request, as it asks for its place (`slots`)."""
    return slots.SignIn(flow.id, slots.REQUEST, lambda text: _line(flow, text), flow.lives_until)


async def _automate(
    flow: Flow,
    url: str,
    plan: Plan,
    opts: LoginOptions,
    workdir: Path,
    *,
    extended: bool,
    vnc: bool = False,
    device: DeviceCode | None = None,
) -> str:
    """The code from the automation (`AutomationFailed` with the reason of a fall-back); with `device`, the second
    program's login, "" once its program ended."""

    async def progress(stage: str) -> None:
        if extended or stage in BASIC_STAGES:
            await flow.respond({"step": "progress", "stage": stage})

    try:
        sandbox = await _sandbox(flow, url, workdir, opts)
    except SandboxError as error:
        raise AutomationFailed(error.reason) from None
    try:
        drive = automation.authorize if device is None else partial(automation.confirm, device=device)
        return await drive(
            url,
            plan,
            sandbox=sandbox,
            opts=opts,
            progress=progress,
            human=HumanCheck(flow, opts, extended=extended, progress=progress, vnc=vnc),
            budget=flow.remaining() - opts.code_margin,
            clock=time.time,
        )
    except Withheld as withheld:  # the right of an agent's consents ended: the login ends, no person is asked instead
        raise Failed(withheld.code) from None
    finally:
        try:
            await sandbox.close()
        except Exception as error:  # a failed teardown is logged and swept (VMs), never the end of the login
            reason = error.reason if isinstance(error, SandboxError) else type(error).__name__
            _line(flow, f"sandbox_close_failed reason={reason}")


def own_choice(email: str | None, wanted: Mapping[str, object]) -> bool:
    """The automation finished the login (`email`: the address it signed in with) and no person named that address, so
    the login may only replace one of the same account (`subscriptions.check_account`)."""
    return email is not None and "email" not in wanted


def store_code(unavailable: CredentialUnavailable) -> str:
    """The code of a login that was not stored."""
    if unavailable.code == subscriptions.OTHER_ACCOUNT:
        return "token_invalid"
    return addresses.failure_code(unavailable.reason)


async def _store(
    flow: Flow, login: str | FullLogin, email: str | None, target: Mapping[str, object], *, same_account: bool
) -> None:
    """Store the login as the record `target` names, without an ID as the owner's primary one, whose name, note, use
    and mailbox stay (`program_records.store_login`)."""
    # a full login knows the address the program reports, unless the automation signed in with its own; `email` of a
    # setup token is the automation's address or the one known before the login (`_address`)
    body: dict[str, object]
    body = login.body() if isinstance(login, FullLogin) else {"token": login, "email": None, "kind": "setup_token"}
    if email is not None:
        body["email"] = email
    body.update({name: target[name] for name in STORED_FIELDS if name in target})
    record_id = target.get("subscription_id")
    try:
        await program_records.store_login(
            flow.context,
            flow.user,
            record_id if isinstance(record_id, str) else None,
            body,
            flow.id,
            kind=subscriptions.KIND,
            same_account=same_account,
            delays=RESPOND_DELAYS,
            sleep=flow.sleep,
        )
    except CredentialUnavailable as unavailable:
        _line(flow, f"store_failed reason={unavailable.reason} code={unavailable.code}")
        raise Failed(store_code(unavailable)) from None
    except HubRefusal as refusal:
        _line(flow, f"store_failed reason=refused code={refusal.code}")
        raise Failed("upstream_error") from None
    except HubTransportError as error:
        _line(flow, f"store_failed {error.describe()}")
        raise Failed("upstream_unreachable") from None
    finally:
        body.clear()
    from agent_runner.quota import after_login  # noqa: PLC0415 - the quota task imports this area

    after_login.soon(flow.context, flow.user)


async def _signs_in(flow: Flow, wanted: Mapping[str, object], stored: Stored | None) -> tuple[Mailbox, str]:
    """The mailbox and the address an `automatic` login signs in with; `Failed("credential_missing")` without a mailbox.
    The owner's general mailbox never signs in over a login whose account nobody knows: it could be another account's
    (`program_account.was_logged_in`)."""
    mailbox, own = await _mailbox(flow, stored)
    known = wanted.get("email") or (stored.email if stored is not None else None)
    if known is None and stored is not None and stored.login and stored.mailbox is None:
        _line(flow, "account_unknown")
        raise Failed("credential_missing")
    return mailbox, str(known or own)


async def _plan(flow: Flow, wanted: Mapping[str, object], stored: Stored | None) -> Plan | None:
    """The plan of an `automatic` login (`_signs_in`), None when the automation is switched off (`disabled`)."""
    if not flow.context.config.login_automation:
        return None
    mailbox, email = await _signs_in(flow, wanted, stored)
    account = wanted.get("account")
    if isinstance(account, dict) and account.get("consents") and not flow.request.person:
        # consents are the account holder's, declared by the user - or an admin of the organization that owns the
        # subscription (ADR-1892) -, or by that person's agent with full access on the person's order (ADR-4749 D10,
        # ADR-5431: proven by this device's own verified log); from every other agent they are dropped
        if flow.full_agent():
            await _still_served(flow)
            _line(flow, f"consents_by_agent agent={flow.request.user} person={flow.request.agent_of}")
            return Plan(mailbox, email, account, partial(_consents_allowed, flow))
        _line(flow, "consents_ignored")
        account = {name: value for name, value in account.items() if name != "consents"}
    return Plan(mailbox, email, account if isinstance(account, dict) else None)


async def _consents_allowed(flow: Flow) -> None:
    """`Plan.allowed` of an agent's consents: directly before they are submitted the agent has full access by this
    device's verified log as it stands now, and the hub still serves the request (`_still_served`); `Withheld` with the
    code of the login otherwise, and nothing is submitted."""
    try:
        if not flow.full_agent():
            _line(flow, "consents_refused reason=no_full_access")
            raise Failed("forbidden")
        await _still_served(flow)
    except Failed as failed:
        raise Withheld(failed.code) from None


async def _still_served(flow: Flow) -> None:
    """Ask the hub once more whether it still serves the request before the consents of an agent are used for a new
    account, which lasts (`Flow.confirm`, ADR-4880 section 8): `Failed("forbidden")` when it does not, for example
    because the agent was revoked since the device fetched the request. Without an answer of the hub nothing is done
    either, but that is `Failed("upstream_unreachable")`, never a refusal for want of a right."""
    try:
        await flow.confirm()
    except RequestClosed as closed:
        if closed.unanswered:
            _line(flow, "consents_refused reason=hub_unanswered")
            raise Failed("upstream_unreachable") from None
        _line(flow, "consents_refused reason=closed")
        raise Failed("forbidden") from None


async def _address(
    flow: Flow, session: LoginSession, wanted: Mapping[str, object], stored: Stored | None, plan: Plan | None
) -> str | None:
    """The address a setup token is stored with, known before the login starts (module docstring); None for a full
    login, which names its own and gets the known one only as `--email`."""
    given = wanted.get("email")
    hint = plan.email if plan is not None else str(given) if given is not None else None
    if session.full:
        hint = stored.email if hint is None and stored is not None else hint
        if hint is not None:
            session.argv = (*session.argv, "--email", hint)
        return None
    if hint is None and flow.body["mode"] == "automatic":  # switched off: the address is still the one it had
        hint = (await _signs_in(flow, wanted, stored))[1]
    if hint is None:
        _line(flow, "refused reason=no_address")
        raise Failed("upstream_error")
    return hint


async def _code(flow: Flow, opts: LoginOptions) -> FollowUp:
    """The follow-up with the code; late `{click}`/`{relay}` follow-ups of a check for humans are passed over."""
    while True:
        follow = await flow.wait_follow_up(flow.remaining() - opts.code_margin)
        if follow is None:
            raise Failed("timeout")
        if set(follow.request.body) not in ({"click"}, {"relay"}):
            return follow


async def _login(flow: Flow, session: LoginSession, opts: LoginOptions) -> None:
    wanted = _target(flow.body)
    mode, extended = flow.body["mode"], wanted.get("extended") is True
    # a person's login of the primary record needs nothing of it, as the second program's (`program_login._login`)
    reads = mode == "automatic" or "subscription_id" in wanted
    stored = await _known(flow, wanted, subscriptions.KIND) if reads else None
    plan = await _plan(flow, wanted, stored) if mode == "automatic" else None
    reason = "disabled" if mode == "automatic" and plan is None else None
    if reason is not None:
        _line(flow, f"automation_failed reason={reason}")
    known = await _address(flow, session, wanted, stored, plan)
    code: str | None = None
    async with slots.place(flow.context, None if plan is None else sign_in(flow)):
        url = await session.start(opts)
        _line(flow, f"started mode={mode}")
        if plan is not None:
            try:
                vnc = wanted.get("vnc") is True
                code = await _automate(flow, url, plan, opts, session.workdir, extended=extended, vnc=vnc)
            except AutomationFailed as failed:
                _line(flow, f"automation_failed reason={failed.reason}")
                reason = failed.answer
    target: FollowUp | None = None
    email: str | None = None
    if code is None:
        answer: dict[str, object] = {"step": "authorize", "url": url}
        if mode == "automatic":
            answer["automation"] = "failed"
            if extended and reason is not None:
                answer["reason"] = reason
        await flow.respond(answer)
        target = await _code(flow, opts)
        given = target.request.body.get("code")
        if set(target.request.body) != {"code"} or not isinstance(given, str) or not CODE_RE.fullmatch(given):
            await _fail(flow, "code_invalid", target)
            return
        code = given
    else:
        assert plan is not None
        email = plan.email
    try:
        login: str | FullLogin = await (
            session.finish_full(code, opts, email) if session.full else session.finish(code, opts)
        )
        await _store(flow, login, email or known, wanted, same_account=own_choice(email, wanted))
    except LoginFailed as failed:
        await _fail(flow, failed.code, target, shape=failed.shape)
        return
    except Failed as failed:
        await _fail(flow, failed.code, target)
        return
    _line(flow, "done")
    done: dict[str, object] = {"step": "done"} if email is None else {"step": "done", "email": email}
    await flow.respond(done, final=True, to=target)


async def claude_login(flow: Flow) -> None:
    config = flow.context.config
    full = isinstance(flow.body.get("subscription_id"), str)
    argv = config.subscription_login_argv if full else config.login_argv
    session = LoginSession(config.tmp_dir, flow.id, argv, flow.context.host.env.get("PATH", ""), full=full)
    try:
        await _login(flow, session, options(flow.context))
    except LoginFailed as failed:
        await _fail(flow, failed.code, shape=failed.shape)
    except Failed as failed:
        await _fail(flow, failed.code)
    finally:
        session.close()
        if session.left:
            _line(flow, "cleanup_incomplete")


# --- credential.check ----------------------------------------------------------------------------------------------


def _check_request(kind: str, secret: str, model: str) -> tuple[dict[str, str], dict[str, Any]]:
    headers = {"anthropic-version": ANTHROPIC_VERSION, "content-type": "application/json"}
    if kind == "anthropic_api_key":
        headers["x-api-key"] = secret
    else:
        headers["authorization"] = f"Bearer {secret}"
        headers["anthropic-beta"] = OAUTH_BETA
    return headers, {"model": model, "messages": [{"role": "user", "content": "ping"}]}


def _model(config: Any, access: str) -> str:
    try:
        default = load_catalog(config.model_catalog).policy(access).default
    except RunnerError:
        default = None
    return default or CHECK_MODEL


async def _first_program(flow: Flow, kind: str, body: Mapping[str, Any]) -> tuple[httpx.Response, bool]:
    """The answer to the first program's request and whether it refuses the credential."""
    access, field = CHECK_KINDS[kind]
    config = flow.context.config
    secret = body.get(field)
    if not isinstance(secret, str) or not secret:
        raise Failed("credential_missing")
    headers, payload = _check_request(kind, secret, _model(config, access))
    try:
        async with AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=False) as client:
            answer = await client.post(
                f"{config.model_upstream_anthropic}/v1/messages/count_tokens", headers=headers, json=payload
            )
    finally:
        headers.clear()
    return answer, answer.status_code in (401, 403)


async def _second_program(_flow: Flow, kind: str, body: Mapping[str, Any]) -> tuple[httpx.Response, bool]:
    """The same for the second program's subscription: the quota poller's read of the usage endpoint (module
    docstring)."""
    from agent_runner.quota import (  # noqa: PLC0415 - they read the platform's own login, which reads this module
        program_quota,
        reader,
    )

    token, account = owner_secret(kind, body), owner_account(kind, body)
    if token is None or account is None:
        raise Failed("credential_missing")
    async with reader.default_client() as client:
        answer = await client.get(PROGRAM_USAGE_URL, headers=program_quota.Login(token, account).headers())
    return answer, program_quota.refused(answer)


CHECKS = {"claude": _first_program, "openai": _second_program}
"""The check of a subscription's login per provider family (`agent_runner.subscription_kinds`)."""


async def _probe(flow: Flow, kind: str) -> bool:
    check = CHECKS[BY_KIND[kind].family] if kind in BY_KIND else _first_program  # an API key
    try:
        async with opened(flow.context, flow.user, kind) as body:
            stored = dict(body)
    except CredentialUnavailable as unavailable:
        _line(flow, f"credential_unavailable reason={unavailable.reason}")
        raise Failed("credential_missing") from None
    try:
        answer, refused = await check(flow, kind, stored)
    except httpx.HTTPError:
        raise Failed("upstream_unreachable") from None
    finally:
        stored.clear()
    if 200 <= answer.status_code < 300:
        return True
    if refused:
        return False
    _line(flow, f"check_refused status={answer.status_code}")
    raise Failed("upstream_error")


async def credential_check(flow: Flow) -> None:
    kind = flow.body.get("kind")
    try:
        if set(flow.body) != {"kind"} or not isinstance(kind, str) or kind not in (*CHECK_KINDS, account_check.KIND):
            raise Failed("upstream_error")
        valid = await (account_check.valid(flow) if kind == account_check.KIND else _probe(flow, kind))
    except (Failed, account_check.Refused) as failed:
        await _fail(flow, failed.code)
        return
    _line(flow, f"credential_checked kind={kind} valid={str(valid).lower()}")
    await flow.respond({"step": "done", "valid": valid}, final=True)


# --- mailbox.check -------------------------------------------------------------------------------------------------


def imap_login(mailbox: Mailbox, factory: Callable[..., Any]) -> bool:
    """IMAPS login and `LIST`; False when the server refuses the login. `Failed` for a failed `LIST`; connection and TLS
    errors propagate as `OSError`."""
    conn = factory(mailbox.host, mailbox.port, ssl_context=ssl.create_default_context(), timeout=IMAP_TIMEOUT)
    try:
        try:
            conn.login(mailbox.user, mailbox.password)
        except imaplib.IMAP4.error:
            return False
        status, _ = conn.list()
        if status != "OK":
            raise Failed("upstream_error")
        return True
    finally:
        with contextlib.suppress(imaplib.IMAP4.error, OSError):
            conn.logout()


async def mailbox_check(flow: Flow) -> None:
    opts = options(flow.context)
    try:
        record_id = flow.body.get("subscription_id")
        if (
            set(flow.body) - {"mailbox", "subscription_id"}
            or len(flow.body) > 1
            or (record_id is not None and not (isinstance(record_id, str) and UUID_RE.fullmatch(record_id)))
        ):
            raise Failed("upstream_error")
        if "mailbox" in flow.body:  # a mailbox of the store, sealed to this device with the request (ADR-099 §9)
            given = mailbox_fields(flow.body["mailbox"]) if isinstance(flow.body["mailbox"], dict) else None
            if given is None:
                raise Failed("upstream_error")
            mailbox, _email = given
        elif record_id is not None:  # the own mailbox of a subscription of either kind (KOR-73, ADR-100 section 1)
            stored = await _stored(flow, record_id, None)
            if stored is None or stored.mailbox is None:
                raise Failed("credential_missing")
            mailbox = stored.mailbox[0]
        else:
            mailbox, _email = await _mailbox(flow)
        try:
            valid = await asyncio.to_thread(imap_login, mailbox, opts.imap_factory)
        except (OSError, imaplib.IMAP4.error):
            raise Failed("upstream_unreachable") from None
    except Failed as failed:
        await _fail(flow, failed.code)
        return
    _line(flow, f"mailbox_checked valid={str(valid).lower()}")
    await flow.respond({"step": "done", "valid": valid}, final=True)


HANDLERS: Mapping[str, Callable[..., Any]] = {
    "claude.login": claude_login,
    "credential.check": credential_check,
    "mailbox.check": mailbox_check,
    # the second program's subscription login, like `claude.login` (owner decision of 2026-12-14, `program_login`);
    # `model.login` stays only the central executor's (`central_models.handlers`)
    "program.login": program_login.program_login,
}
