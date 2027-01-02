"""Mailbox automation of the subscription logins of both agent programs (05-runner.md section 11.3, ADR-011, ADR-100).

Instead of relaying the authorize URL to the user, the runner drives the provider's pages itself in the login's own
browser sandbox (`agent_runner.login.sandbox`: a login VM, or a browser process) and reads the sign-in mail from the
subscription's mailbox. Every page is recognised by its structure (`agent_runner.login.pages`, never by the
double's markers) and handled once, then the automation waits for a different page (`page_timeout` per step):

- `challenge` - a check for humans: handed to the owner (`human`, `HumanCheck` of `requests.py`); it returns when the
  check is gone, else the automation gives up (`human_check`). Never circumvented. The owner may send the address
  from within the check, so while the mail is still awaited the mailbox's turn and the time of the mail start with
  it;
- `email` - the address is typed and the continue button pressed - progress `email_entered`;
- `check_email` - the mailbox is polled every `mail_poll` seconds until `mail_wait` (`mailcode`: INBOX only, a sender
  address at exactly the domain `mail_from`, received after the address was sent): the sign-in link is opened (progress
  `magic_link_received`), else - when the page has a code input - the code of the mail is typed
  (`mail_code_received`);
- `register` - a new account: the name and date of birth of `plan.account` are filled, only the boxes whose consent
  the owner gave are ticked (`account_missing`, `consent_missing` otherwise) - progress `registered`;
- `authorize` - the allow button; `code` - progress `authorized`, the code is read;
- `password` - the button that has a code sent by mail instead is pressed: the platform holds no password;
- `error`, or no known page in time - `unknown_page`.

A **device-code login** (`confirm`, the second agent program; ADR-1882 amendment of 2026-12-27 "one login") opens the
address its program shows and has two steps of its own; everything else is the same code:

- `device_code` - the program's one-time code is typed (`DeviceCode.code`); the consent page after it is `authorize`;
- the login is through when the program ends by itself (`DeviceCode.ended`), whatever page is shown then - progress
  `authorized`;
- `device_off` - the account does not allow device-code logins: `device_code_off`. Its holder, or the administrator of
  its workspace, allows them once in the provider's settings; the platform never changes a security setting of an
  account.

Its sign-in mail comes from `program_mail_from` and carries a code only: no link of a mail is ever opened for it.

Every failure raises `AutomationFailed` with the reason the response names (`REASONS`); the caller falls back to the
relay. The magic link, the codes, the account data and the mailbox password are never logged.
"""

from __future__ import annotations

import asyncio
import imaplib
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from agent_cli.account_login import Mailbox
from agent_cli.store import StoreError
from agent_runner.login import mailcode
from agent_runner.login.pages import CLASSIFY, Page, parse
from agent_runner.login.relay import LoginOptions
from agent_runner.login.sandbox import Sandbox, SandboxError
from agent_runner.requests.service import RequestClosed

CODE_RE = re.compile(r"^[!-~]{1,512}$")
HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
EMAIL_RE = re.compile(r"^[!-?A-~]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63}){0,8}$")
"""Host and address patterns of `contracts/credentials/mailbox.json`."""
MAX_EMAIL = 254
MAGIC_PATH = "/magic-link#"
MAGIC_TOKEN = r"[A-Za-z0-9_:=+/.~%-]+"
REASONS = frozenset(
    {
        "disabled",
        "no_sandbox",
        "human_check",
        "consent_missing",
        "account_missing",
        "unknown_page",
        "mail_timeout",
        "browser_failed",
        "device_code_off",
    }
)
"""The `reason` values of the fall-back response (`contracts/requests/claude.login.response.json`,
`program.login.response.json`, which alone has `device_code_off`)."""
MAX_STEPS = 16
_MAIL_LOCKS: dict[tuple[int, str, int, str], asyncio.Lock] = {}
"""One lock per mailbox: logins that share a mailbox (aliases) take turns from the address entered to `mail_turn_hold`
after the mail read, so none takes the sign-in mail of another (ADR-100 section 2)."""


def mail_lock(mailbox: Mailbox) -> asyncio.Lock:
    key = (id(asyncio.get_running_loop()), mailbox.host.lower(), mailbox.port, mailbox.user.lower())
    return _MAIL_LOCKS.setdefault(key, asyncio.Lock())


TRANSIENT = frozenset({"unknown"})

Progress = Callable[[str], Awaitable[None]]
Human = Callable[[Sandbox, Page], Awaitable[None]]


class AutomationFailed(Exception):
    """The automation cannot go on (`reason`, a short word for the log; never a secret)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason

    @property
    def answer(self) -> str:
        """The reason as the response names it."""
        return self.reason if self.reason in REASONS else "browser_failed"


class Withheld(Exception):
    """The consents of a new account may no longer be submitted (`Plan.allowed`): the login ends with `code`, and
    nothing falls back to the relay."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Plan:
    """What an automatic login signs in with: the mailbox, the address and the data of a new account."""

    mailbox: Mailbox
    email: str
    account: Mapping[str, Any] | None = None
    allowed: Callable[[], Awaitable[None]] | None = None
    """Asked directly before the consents of `account` are submitted, when they count only while a right holds (an
    agent's, ADR-5431 section 2): it returns when the right holds now and raises `Withheld` otherwise."""


@dataclass(frozen=True)
class DeviceCode:
    """What a device-code login adds: the code its program shows and whether the program has ended."""

    code: str
    ended: Callable[[], bool]


class Ended(Exception):
    """The program of a device-code login ended: nothing is left to do in the browser."""


def mailbox_fields(body: Mapping[str, Any]) -> tuple[Mailbox, str] | None:
    """The IMAP mailbox and the address of a mailbox body (`credentials/mailbox.json`); None when malformed."""
    names = ("imap_host", "imap_port", "imap_user", "imap_password", "email")
    host, port, user, password, email = (body.get(name) for name in names)
    if not (
        isinstance(host, str)
        and HOST_RE.fullmatch(host)
        and isinstance(port, int)
        and not isinstance(port, bool)
        and 1 <= port <= 65535
        and isinstance(user, str)
        and user
        and isinstance(password, str)
        and password
        and isinstance(email, str)
        and len(email) <= MAX_EMAIL
        and EMAIL_RE.fullmatch(email)
    ):
        return None
    return Mailbox(host=host, user=user, password=password, port=port), email


def magic_pattern(url: str) -> re.Pattern[str]:
    """The magic link of the authorize URL's origin (`<origin>/magic-link#<token>`)."""
    parts = urlsplit(url)
    return re.compile(re.escape(f"{parts.scheme}://{parts.netloc}{MAGIC_PATH}") + MAGIC_TOKEN)


def target(mark: str) -> str:
    return f"[data-agent-login='{mark}']"


async def classify(sandbox: Sandbox) -> Page:
    """The current page; a page the sandbox cannot read now (navigating) is `unknown`."""
    try:
        return parse(await sandbox.evaluate(CLASSIFY))
    except SandboxError:
        return parse("")


class Driver:
    def __init__(
        self,
        sandbox: Sandbox,
        plan: Plan,
        *,
        url: str,
        opts: LoginOptions,
        progress: Progress,
        human: Human,
        end: float,
        clock: Callable[[], float],
        device: DeviceCode | None = None,
    ) -> None:
        self.device = device
        self.sandbox = sandbox
        self.plan = plan
        self.url = url
        self.opts = opts
        self.progress = progress
        self.human = human
        self.end = end
        self.clock = clock
        self.since: float | None = None
        self.loop = asyncio.get_running_loop()
        self.lock = mail_lock(plan.mailbox)
        self.holding = False
        self.turn_ends = float("-inf")
        """The loop time before which a release of the turn waits (`release`)."""
        self.read = False
        """Whether the awaited mail was read (and no address entered since): a later check needs no turn."""

    async def next_page(self, leave: str | None) -> Page:
        """The first page that is neither transient nor `leave`, within `page_timeout` (else `unknown_page`)."""
        deadline = min(self.loop.time() + self.opts.page_timeout, self.end)
        while True:
            if self.device is not None and self.device.ended():
                raise Ended
            page = await classify(self.sandbox)
            if page.kind not in TRANSIENT and page.kind != leave:
                return page
            if self.loop.time() >= deadline:
                raise AutomationFailed("unknown_page")
            await asyncio.sleep(self.opts.page_poll)

    async def run(self) -> str:
        try:
            return await self._run()
        except Ended:
            await self.progress("authorized")
            return ""
        finally:
            self.release()

    def release(self) -> None:
        """Give the mailbox's turn up; after a mail was read only `mail_turn_hold` later (`check_email`), so the next
        login's mail window starts after the mail this login took."""
        if self.holding:
            self.holding = False
            wait = self.turn_ends - self.loop.time()
            if wait > 0:
                self.loop.call_later(wait, self.lock.release)
            else:
                self.lock.release()

    async def _run(self) -> str:
        await self.sandbox.goto(self.url)
        await self.progress("browser_started")
        page = await self.next_page(None)
        for _step in range(MAX_STEPS):
            if page.kind == "code":
                return await self.code(page)
            handler = {
                "challenge": self.challenge,
                "email": self.email,
                "check_email": self.check_email,
                "register": self.register,
                "authorize": self.authorize,
                "password": self.password,
                "device_code": self.device_code,
            }.get(page.kind)
            if page.kind == "device_off":
                raise AutomationFailed("device_code_off")
            if handler is None:
                raise AutomationFailed("unknown_page")
            await handler(page)
            page = await self.next_page(page.kind)
        raise AutomationFailed("unknown_page")

    async def hold(self) -> None:
        """Take the mailbox's turn (`mail_lock`) unless this login holds it; `mail_timeout` when it does not come."""
        if not self.holding:
            try:
                await asyncio.wait_for(self.lock.acquire(), timeout=max(self.end - self.loop.time(), 0.0))
            except TimeoutError:
                raise AutomationFailed("mail_timeout") from None
            self.holding = True

    async def challenge(self, page: Page) -> None:
        # The owner may send the address from within the check (a widget on the e-mail page): the mail of this login
        # is then sent before the check ends, so its turn and its time start with the check. A check after the mail
        # was read (on the authorize page, say) takes no turn: the turn runs from the address to the mail read.
        if not self.read:
            await self.hold()
            if self.since is None:
                self.since = self.clock()
        await self.human(self.sandbox, page)

    async def email(self, page: Page) -> None:
        await self.hold()
        self.read = False
        await self.sandbox.type(target("email"), self.plan.email)
        self.since = self.clock()
        await self.sandbox.click(target("continue"))
        await self.progress("email_entered")

    async def _mail(self, with_code: bool) -> tuple[str, str] | None:
        mailbox, opts = self.plan.mailbox, self.opts
        since = self.since if self.since is not None else self.clock()
        try:
            if self.device is not None:
                code = None
                if with_code:
                    code = await asyncio.to_thread(
                        mailcode.newest_code_of,
                        mailbox,
                        since,
                        senders=opts.program_mail_from,
                        imap_factory=opts.imap_factory,
                    )
                return None if code is None else ("code", code)
            link = await asyncio.to_thread(
                mailcode.newest_link,
                mailbox,
                since,
                pattern=magic_pattern(self.url),
                mail_from=opts.mail_from,
                imap_factory=opts.imap_factory,
            )
            if link is not None:
                return "link", link
            if with_code:
                code = await asyncio.to_thread(
                    mailcode.newest_code, mailbox, since, mail_from=opts.mail_from, imap_factory=opts.imap_factory
                )
                if code is not None:
                    return "code", code
        except (imaplib.IMAP4.error, OSError, StoreError):
            return None
        return None

    async def check_email(self, page: Page) -> None:
        with_code = "mail-code" in page.marks
        if self.device is not None and not with_code:  # only a code is read from its mail, never a link
            raise AutomationFailed("unknown_page")
        if self.since is None:
            self.since = self.clock()
        while True:
            found = await self._mail(with_code)
            if found is not None:
                break
            if self.loop.time() + self.opts.mail_poll > self.end:
                raise AutomationFailed("mail_timeout")
            await asyncio.sleep(self.opts.mail_poll)
        kind, value = found
        self.read = True
        self.turn_ends = self.loop.time() + self.opts.mail_turn_hold
        self.release()
        if kind == "link":
            await self.progress("magic_link_received")
            await self.sandbox.goto(value)
            return
        await self.progress("mail_code_received")
        await self.sandbox.type(target("mail-code"), value)
        if "submit" in page.marks:
            await self.sandbox.click(target("submit"))

    async def register(self, page: Page) -> None:
        account = self.plan.account
        if account is None:
            raise AutomationFailed("account_missing")
        birth = account.get("birth_date")
        parts = ("birth-day", "birth-month", "birth-year")
        needs_birth = "birth" in page.marks or any(part in page.marks for part in parts)
        if needs_birth and not isinstance(birth, str):
            raise AutomationFailed("account_missing")
        consents = set(account.get("consents") or ())
        if page.implied and "terms" not in consents:  # the button itself accepts the terms
            raise AutomationFailed("consent_missing")
        if any(box.required and box.kind not in consents for box in page.boxes):
            raise AutomationFailed("consent_missing")
        # a box is ticked exactly when its consent was given: a pre-ticked one without consent is unticked
        boxes = [box for box in page.boxes if box.checked != (box.kind in consents)]
        if "name" in page.marks:
            await self.sandbox.type(target("name"), str(account["name"]))
        if isinstance(birth, str):
            year, month, day = birth.split("-")
            if "birth" in page.marks:
                await self.sandbox.type(target("birth"), birth)
            for part, value in zip(parts, (day, month, year), strict=True):
                if part in page.marks:
                    await self.sandbox.type(target(part), value)
        if self.plan.allowed is not None:
            # the right the consents count by holds at the moment they are given, not only when the plan was made
            await self.plan.allowed()
        for box in boxes:
            await self.sandbox.click(target(box.mark))
        await self.sandbox.click(target("submit"))
        await self.progress("registered")

    async def authorize(self, page: Page) -> None:
        await self.sandbox.click(target("authorize"))

    async def password(self, page: Page) -> None:
        await self.hold()
        self.read = False
        self.since = self.clock()
        await self.sandbox.click(target("use-code"))

    async def device_code(self, page: Page) -> None:
        if self.device is None:
            raise AutomationFailed("unknown_page")
        code = self.device.code
        if "device-code" in page.marks:
            await self.sandbox.type(target("device-code"), code)
        else:  # one input per character, without the dash between the halves
            letters = code.replace("-", "")
            cells = [mark for mark in page.marks if mark.startswith("device-code-")]
            if len(cells) != len(letters):
                raise AutomationFailed("unknown_page")
            for index, letter in enumerate(letters):
                await self.sandbox.type(target(f"device-code-{index}"), letter)
        if "submit" in page.marks:
            await self.sandbox.click(target("submit"))

    async def code(self, page: Page) -> str:
        await self.progress("authorized")
        if page.code is None or not CODE_RE.fullmatch(page.code):
            raise AutomationFailed("code_form")
        return page.code


async def authorize(
    url: str,
    plan: Plan,
    *,
    sandbox: Sandbox,
    opts: LoginOptions,
    progress: Progress,
    human: Human,
    budget: float,
    clock: Callable[[], float],
) -> str:
    """Drive the pages in `sandbox` (module docstring); the authorization code. `budget` bounds the whole run in
    seconds, `clock` is the wall clock the mail's date is compared with."""
    return await _drive(
        url,
        plan,
        device=None,
        sandbox=sandbox,
        opts=opts,
        progress=progress,
        human=human,
        budget=budget,
        clock=clock,
    )


async def confirm(
    url: str,
    plan: Plan,
    *,
    device: DeviceCode,
    sandbox: Sandbox,
    opts: LoginOptions,
    progress: Progress,
    human: Human,
    budget: float,
    clock: Callable[[], float],
) -> str:
    """Drive the pages of a device-code login until its program ends (module docstring), as `authorize`; no code comes
    back."""
    return await _drive(
        url,
        plan,
        device=device,
        sandbox=sandbox,
        opts=opts,
        progress=progress,
        human=human,
        budget=budget,
        clock=clock,
    )


async def _drive(
    url: str,
    plan: Plan,
    *,
    device: DeviceCode | None,
    sandbox: Sandbox,
    opts: LoginOptions,
    progress: Progress,
    human: Human,
    budget: float,
    clock: Callable[[], float],
) -> str:
    end = asyncio.get_running_loop().time() + min(budget, opts.mail_wait)
    driver = Driver(
        sandbox, plan, url=url, opts=opts, progress=progress, human=human, end=end, clock=clock, device=device
    )
    try:
        return await driver.run()
    except SandboxError as error:
        raise AutomationFailed(error.reason) from None
    except (AutomationFailed, RequestClosed, Withheld):
        raise
    except Exception as exc:
        raise AutomationFailed(type(exc).__name__) from None
