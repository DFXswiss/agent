"""U-RUN-login (SUB-NEED, 05-runner.md section 11.7): the platform's own login of a further subscription with a
mailbox - no request, no person. It signs in with the record's own mailbox (else the owner's single one) and the
address the record names, drives the pages with the mailbox automation in the login's own sandbox, writes the new login
as the record's next version without a request (name, note, use and mailbox stay, `relogin` goes), never answers a
check for humans (`human_check`: the owner is asked) and names every other failure `login_failed`; without a mailbox it
does not start (`mailbox_missing`). The sandbox and the temporary directory go on every path; no secret is logged."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.credentials.subscriptions import Subscription
from agent_runner.login import automation, full_login, unattended
from agent_runner.login.automation import AutomationFailed, Plan
from agent_runner.login.full_login import FullLogin
from agent_runner.login.pages import parse
from agent_runner.login.pty import PtyProcess
from agent_runner.login.relay import LoginFailed, LoginOptions, LoginSession
from agent_runner.login.sandbox import SandboxError
from agent_runner.quota import after_login

from ..credentials.subscription_kit import SubscriptionHub
from ..model.kit import ALICE, Env, model_env, store_record

NOW = 1_795_000_000.0
PASSWORD = "mailbox-password"  # not a secret: nothing checks it here
MAILBOX = {
    "imap_host": "imap.example.test",
    "imap_port": 993,
    "imap_user": "team@example.test",
    "imap_password": PASSWORD,
    "email": "box@example.test",
}
CODE = "authorization-code#state"
NEW_TOKEN = "renewed-access-token-0123456789"
Body = Callable[[Env, SubscriptionHub, "World"], Awaitable[None]]


class Sandbox:
    def __init__(self, close_error: Exception | None = None) -> None:
        self.closed = False
        self.close_error = close_error

    async def close(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


ENDED = cast(PtyProcess, SimpleNamespace(screen=SimpleNamespace(lines=list)))
"""The program after the code: ended, with an empty screen (what `LoginSession` reads of it on a refusal)."""


def program_store(config: Path, email: str) -> None:
    """What the program stores after the code: the login and the address of its account (`full_login.read_login`)."""
    config.mkdir(parents=True, exist_ok=True)
    oauth = {
        "accessToken": NEW_TOKEN,
        "refreshToken": "renewed-refresh-token-0123456789",
        "expiresAt": int((NOW + 28_800) * 1000),
        "scopes": ["user:inference", "user:profile"],
        "subscriptionType": "max",
    }
    (config / full_login.STORE).write_text(json.dumps({full_login.STORE_KEY: oauth}))
    (config / full_login.ACCOUNT_FILE).write_text(json.dumps({"oauthAccount": {"emailAddress": email}}))


class World:
    """The seams of the login: the program, the sandbox and the page automation."""

    def __init__(self) -> None:
        self.argv: tuple[str, ...] | None = None
        self.started: list[str] = []
        self.closed = 0
        self.start_error: LoginFailed | None = None
        self.sandbox_error: SandboxError | None = None
        self.sandbox = Sandbox()
        self.pages: Callable[[Any], Awaitable[str]] | None = None
        self.plan: Plan | None = None
        self.signed_in: str | None = None
        """The address the login hands to `finish_full`: the one it signed in with."""
        self.reported: str | None = None
        """The address the program reports for its login; None: the one the automation signed in with."""
        self.job: Any = None

    def session(self, tmp_dir: Path, job_id: str, argv: tuple[str, ...], path: str, *, full: bool) -> Any:
        """A `LoginSession` whose program is replaced; it reads the login with its own `finish_full`."""
        world = self
        world.argv = argv
        assert full

        class Session(LoginSession):
            async def start(self, opts: LoginOptions) -> str:
                world.started.append(job_id)
                if world.start_error is not None:
                    raise world.start_error
                return "https://auth.example.test/authorize?x=1"

            async def _complete(self, code: str, opts: LoginOptions) -> tuple[PtyProcess, list[str]]:
                assert code == CODE
                assert world.plan is not None
                program_store(self.workdir / "config", world.reported or world.plan.email)
                return ENDED, []

            async def finish_full(self, code: str, opts: LoginOptions, email: str | None = None) -> FullLogin:
                world.signed_in = email
                return await super().finish_full(code, opts, email)

            def close(self) -> None:
                super().close()
                world.closed += 1

        return Session(tmp_dir, job_id, argv, path, full=full)

    async def make_sandbox(self, job: Any, url: str, workdir: Path, opts: LoginOptions) -> Sandbox:
        self.job = job
        if self.sandbox_error is not None:
            raise self.sandbox_error
        return self.sandbox

    async def authorize(self, url: str, plan: Plan, **kwargs: Any) -> str:
        self.plan = plan
        assert kwargs["sandbox"] is self.sandbox
        await kwargs["progress"]("browser_started")
        if self.pages is not None:
            return await self.pages(kwargs)
        return CODE


def run(dsn: str, body: Body, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    world = World()
    monkeypatch.setattr(unattended, "LoginSession", world.session)
    monkeypatch.setattr(unattended, "_sandbox", world.make_sandbox)
    monkeypatch.setattr(automation, "authorize", world.authorize)

    async def main() -> None:
        async with model_env(dsn) as env:
            config = env.context.config
            config.login_automation = True
            config.tmp_dir = tmp_path / "tmp"
            config.subscription_login_argv = ("claude", "auth", "login", "--claudeai")
            env.context.host.env = {"PATH": ""}
            hub = SubscriptionHub(env.hub).install()
            await body(env, hub, world)

    asyncio.run(main())


def record(hub: SubscriptionHub, **extra: Any) -> Subscription:
    body = {"email": "team@example.test", "kind": "oauth_login", "name": "Team", "relogin": "renewal_refused", **extra}
    found = hub.add(body, owner=ALICE)
    served = hub.served[found]
    return Subscription(found, ALICE, False, 1, served.record)


def test_a_subscription_with_its_own_mailbox_is_logged_in_again_by_the_platform(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    read: list[str] = []
    monkeypatch.setattr(after_login, "soon", lambda _context, owner: read.append(owner))

    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, mailbox=MAILBOX, note="night shifts")
        assert await unattended.login(env.context, item) == unattended.RENEWED
        assert read == [ALICE]  # the login brings the first reading with it
        stored = hub.opened(item.id)
        assert stored["token"] == NEW_TOKEN
        assert stored["kind"] == "oauth_login"
        assert (stored["name"], stored["note"], stored["mailbox"]) == ("Team", "night shifts", MAILBOX)
        assert "relogin" not in stored  # logged in again
        assert [put.get("request_id") for put in hub.puts] == [None]  # without a request
        # the record's own address, the record's own mailbox
        assert world.argv is not None
        assert world.argv[-2:] == ("--email", "team@example.test")
        assert world.plan is not None
        assert world.plan.email == "team@example.test"
        assert world.signed_in == "team@example.test"  # the login is read only for the address it signed in with
        assert world.plan.mailbox.user == MAILBOX["imap_user"]
        assert world.sandbox.closed
        assert world.closed == 1
        assert world.job.user == ALICE
        log = env.log()
        assert f"runner.unattended started id={item.id}" in log
        assert f"runner.unattended renewed id={item.id}" in log
        for secret in (NEW_TOKEN, PASSWORD, CODE):
            assert secret not in log

    run(store_dsn, body, monkeypatch, tmp_path)


def test_a_login_the_program_reports_for_another_account_is_not_stored(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    read: list[str] = []
    monkeypatch.setattr(after_login, "soon", lambda _context, owner: read.append(owner))

    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, mailbox=MAILBOX)
        world.reported = "other@example.test"
        assert await unattended.login(env.context, item) == unattended.LOGIN_FAILED
        assert world.signed_in == "team@example.test"
        assert (hub.puts, read) == ([], [])  # the record stays as it was
        assert f"runner.unattended failed id={item.id} reason=token_invalid" in env.log()
        assert world.closed == 1

    run(store_dsn, body, monkeypatch, tmp_path)


def test_a_check_for_humans_is_never_answered_by_the_platform(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, mailbox=MAILBOX)

        async def challenge(kwargs: Any) -> str:
            await kwargs["human"](kwargs["sandbox"], parse('{"kind": "challenge"}'))
            return CODE  # never reached

        world.pages = challenge
        assert await unattended.login(env.context, item) == unattended.HUMAN_CHECK
        assert hub.puts == []
        assert world.sandbox.closed
        assert world.closed == 1
        assert f"runner.unattended failed id={item.id} reason=human_check" in env.log()

    run(store_dsn, body, monkeypatch, tmp_path)


def test_without_a_mailbox_nothing_starts_and_the_single_mailbox_of_the_owner_counts(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, email=None)
        assert await unattended.login(env.context, item) == unattended.MAILBOX_MISSING
        assert world.started == []
        assert f"runner.unattended failed id={item.id} reason=mailbox_missing" in env.log()
        # the owner's single mailbox: its address signs in (the record names none)
        store_record(env, "mailbox", MAILBOX)
        assert await unattended.login(env.context, item) == unattended.RENEWED
        assert world.plan is not None
        assert world.plan.email == MAILBOX["email"]

    run(store_dsn, body, monkeypatch, tmp_path)


def test_the_single_mailbox_counts_for_an_own_login_only_when_the_record_names_its_address(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A login that serves its owner's own sessions may be of any account: without an address nothing says that the
    owner's mailbox is of that account."""

    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        store_record(env, "mailbox", MAILBOX)
        unknown = record(hub, email=None, own_sessions=True)
        assert await unattended.mailbox_of(env.context, unknown) is None
        assert await unattended.login(env.context, unknown) == unattended.MAILBOX_MISSING
        assert world.started == []
        named = await unattended.mailbox_of(env.context, record(hub, own_sessions=True))
        assert named is not None
        assert named.email == "team@example.test"
        kept = await unattended.mailbox_of(env.context, record(hub, email=None, own_sessions=True, mailbox=MAILBOX))
        assert kept is not None
        assert kept.email == MAILBOX["email"]

    run(store_dsn, body, monkeypatch, tmp_path)


def test_every_other_failure_is_login_failed(store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, mailbox=MAILBOX)
        # the automation switched off
        env.context.config.login_automation = False
        assert await unattended.login(env.context, item) == unattended.LOGIN_FAILED
        assert f"failed id={item.id} reason=disabled" in env.log()
        env.context.config.login_automation = True
        # the program failed
        world.start_error = LoginFailed("login_cli_failed")
        assert await unattended.login(env.context, item) == unattended.LOGIN_FAILED
        assert f"failed id={item.id} reason=login_cli_failed" in env.log()
        world.start_error = None
        # no sandbox
        world.sandbox_error = SandboxError("no_sandbox")
        assert await unattended.login(env.context, item) == unattended.LOGIN_FAILED
        assert f"failed id={item.id} reason=no_sandbox" in env.log()
        world.sandbox_error = None
        # a page that is not as expected; a sandbox that cannot be closed is only logged
        world.sandbox = Sandbox(close_error=RuntimeError("gone"))

        async def unknown(kwargs: Any) -> str:
            raise AutomationFailed("unknown_page")

        world.pages = unknown
        assert await unattended.login(env.context, item) == unattended.LOGIN_FAILED
        log = env.log()
        assert f"failed id={item.id} reason=unknown_page" in log
        assert f"sandbox_close_failed id={item.id} error=RuntimeError" in log
        world.pages = None
        # the write refused by the hub, or the record unreadable at the hub
        hub.put_refusals.append((403, {"error": "forbidden"}))
        assert await unattended.login(env.context, item) == unattended.LOGIN_FAILED
        assert f"failed id={item.id} reason=store_refused" in env.log()
        hub.refusals[item.id] = (403, {"error": "forbidden"})
        assert await unattended.login(env.context, item) == unattended.LOGIN_FAILED
        assert f"failed id={item.id} reason=store_HubRefusal" in env.log()
        # a record that does not open
        broken = Subscription(item.id, ALICE, False, 1, {**item.record, "ct": "AAAA"})
        assert await unattended.login(env.context, broken) == unattended.LOGIN_FAILED
        assert f"failed id={item.id} reason=invalid" in env.log()
        assert world.closed == 5  # every started login removed its directory

    run(store_dsn, body, monkeypatch, tmp_path)
