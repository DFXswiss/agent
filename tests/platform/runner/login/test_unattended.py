"""U-RUN-login (SUB-NEED, 05-runner.md section 11.7): the platform's own login of a further subscription with a
mailbox - no request, no person. It signs in with the record's own mailbox (else the owner's single one) and the
address the record names, drives the pages with the mailbox automation in the login's own sandbox, writes the new login
as the record's next version without a request (name, note, use and mailbox stay, `relogin` goes), never answers a
check for humans (`human_check`: the owner is asked) and names every other failure `login_failed`; without a mailbox it
does not start (`mailbox_missing`). The sandbox and the temporary directory go on every path; no secret is logged.
Every test runs for a record of either program (`KINDS`): the second one's login is `program_login.ProgramLogin`,
confirmed by `automation.confirm`."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_doubles.login_cli import codes
from agent_runner.credentials.subscriptions import KIND, PROGRAM_KIND, Subscription
from agent_runner.login import automation, full_login, program_login, unattended
from agent_runner.login.automation import AutomationFailed, Plan
from agent_runner.login.full_login import FullLogin
from agent_runner.login.pages import parse
from agent_runner.login.program_login import ProgramLogin
from agent_runner.login.pty import PtyProcess
from agent_runner.login.relay import LoginFailed, LoginOptions, LoginSession
from agent_runner.login.sandbox import SandboxError
from agent_runner.quota import after_login

from ..credentials.kit import every_place
from ..credentials.subscription_kit import SubscriptionHub
from ..model.kit import ALICE, Env, model_env, store_record
from ..settle import until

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
USER_CODE = "ABCD-EFGHJ"
KINDS = (KIND, PROGRAM_KIND)
both = pytest.mark.parametrize("kind", KINDS)
"""Every test takes a record of either program."""


def new_token(kind: str, email: str = "team@example.test") -> str:
    """The token of the login the program made for `email`."""
    return NEW_TOKEN if kind == KIND else codes.device_token("renewed", 1, email)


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


class EndedProgram:
    """The second program after its confirmation: it ended with status 0."""

    async def wait_eof(self, _seconds: float) -> bool:
        return True

    async def reap(self) -> int:
        return 0

    def kill(self) -> None:
        return None


class World:
    """The seams of the login: the program, the sandbox and the page automation."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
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
        self.close_error: Exception | None = None

    def ended(self) -> None:
        """The program of the login was closed."""
        self.closed += 1
        if self.close_error is not None:
            raise self.close_error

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
                world.ended()

        return Session(tmp_dir, job_id, argv, path, full=full)

    def program(self, tmp_dir: Path, job_id: str, argv: tuple[str, ...], path: str) -> Any:
        """A `ProgramLogin` whose program is replaced; it reads the login with its own `finish`."""
        world = self
        world.argv = argv

        class Program(ProgramLogin):
            async def start(self, seconds: float) -> tuple[str, str]:
                world.started.append(job_id)
                if world.start_error is not None:
                    raise world.start_error
                self.process = cast(PtyProcess, EndedProgram())
                return "https://auth.example.test/codex/device", USER_CODE

            async def finish(self, seconds: float, now: float, email: str | None = None) -> dict[str, Any]:
                world.signed_in = email
                assert world.plan is not None
                tokens = {
                    "access_token": new_token(PROGRAM_KIND, world.reported or world.plan.email),
                    "refresh_token": "renewed-refresh-token-0123456789",
                    "account_id": "account-1",
                }
                self.home.mkdir(parents=True)
                (self.home / program_login.AUTH_FILE).write_text(json.dumps({"tokens": tokens}))
                return await super().finish(seconds, now, email)

            def close(self) -> None:
                super().close()
                world.ended()

        return Program(tmp_dir, job_id, argv, path)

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

    async def confirm(self, url: str, plan: Plan, **kwargs: Any) -> str:
        assert kwargs["device"].code == USER_CODE
        return await self.authorize(url, plan, **kwargs)


def run(dsn: str, body: Body, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str) -> None:
    world = World(kind)
    monkeypatch.setattr(unattended, "LoginSession", world.session)
    monkeypatch.setattr(unattended, "ProgramLogin", world.program)
    monkeypatch.setattr(automation, "confirm", world.confirm)
    monkeypatch.setattr(unattended, "_sandbox", world.make_sandbox)
    monkeypatch.setattr(automation, "authorize", world.authorize)

    async def main() -> None:
        async with model_env(dsn) as env:
            config = env.context.config
            config.login_automation = True
            config.tmp_dir = tmp_path / "tmp"
            config.subscription_login_argv = ("claude", "auth", "login", "--claudeai")
            env.context.host.env = {"PATH": ""}
            env.hub.renewers.add(ALICE)  # the hub names this device for the owner's renewals
            hub = SubscriptionHub(env.hub).install()
            await body(env, hub, world)

    asyncio.run(main())


def record(hub: SubscriptionHub, kind: str, *, primary: bool = False, **extra: Any) -> Subscription:
    body = {"email": "team@example.test", "kind": "oauth_login", "name": "Team", "relogin": "renewal_refused", **extra}
    found = hub.add(body, owner=ALICE, kind=kind, primary=primary)
    served = hub.served[found]
    return Subscription(found, ALICE, primary, 1, served.record)


@both
def test_a_subscription_with_its_own_mailbox_is_logged_in_again_by_the_platform(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    read: list[str] = []
    monkeypatch.setattr(after_login, "soon", lambda _context, owner: read.append(owner))

    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, kind, mailbox=MAILBOX, note="night shifts")
        assert await unattended.login(env.context, item) == unattended.RENEWED
        assert read == [ALICE]  # the login brings the first reading with it
        stored = hub.opened(item.id)
        assert stored["token"] == new_token(kind)
        assert stored["kind"] == "oauth_login"
        assert (stored["name"], stored["note"], stored["mailbox"]) == ("Team", "night shifts", MAILBOX)
        assert "relogin" not in stored  # logged in again
        assert [put.get("request_id") for put in hub.puts] == [None]  # without a request
        # the record's own address, the record's own mailbox
        assert world.argv is not None
        if kind == KIND:  # the second program takes no address: its page asks for it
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
        for secret in (new_token(kind), PASSWORD, CODE, USER_CODE):
            assert secret not in log

    run(store_dsn, body, monkeypatch, tmp_path, kind)


@both
def test_every_login_of_a_device_waits_until_the_hub_gives_it_a_place(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    """Each login holds a browser of its own, and how many run the hub decides: here one at a time. One that fails gives
    its place back."""

    def one(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        status, answer = every_place(body)
        running = [item["id"] for item in body["sign_ins"] if item["running"]] or [body["sign_ins"][0]["id"]]
        for place, item in enumerate((item for item in answer["places"] if item["id"] not in running), 1):
            item.update(admitted=False, place=place)
        return status, answer

    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        env.hub.places = lambda body: one(body) if body["sign_ins"] else every_place(body)
        items = [record(hub, kind, mailbox=MAILBOX) for _ in range(3)]
        running: list[str] = []
        most: list[int] = []

        async def pages(_kwargs: Any) -> str:
            running.append("login")
            most.append(len(running))
            # the first one runs until the two others wait: how soon they ask depends on the reads before
            await until(lambda: env.log().count("waits_for_a_place place=") == 2, "the two others wait")
            running.pop()
            if len(most) == 1:
                raise AutomationFailed("unknown_page")
            return CODE

        world.pages = pages
        found = await asyncio.gather(*(unattended.login(env.context, item) for item in items))
        assert sorted(found) == sorted([unattended.LOGIN_FAILED, unattended.RENEWED, unattended.RENEWED])
        assert most == [1, 1, 1]
        assert len(world.started) == world.closed == 3
        assert {item["kind"] for report in env.hub.place_reports for item in report["sign_ins"]} == {"renewal"}
        assert env.log().count("waits_for_a_place place=") == 2
        # a hub that gives no place at all: nothing starts
        env.hub.places = lambda _body: (404, {"error": "not_found"})
        assert await unattended.login(env.context, record(hub, kind, mailbox=MAILBOX)) == unattended.LOGIN_FAILED
        assert len(world.started) == 3
        assert "no_place code=not_found" in env.log()

    run(store_dsn, body, monkeypatch, tmp_path, kind)


@both
def test_a_login_the_program_reports_for_another_account_is_not_stored(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    read: list[str] = []
    monkeypatch.setattr(after_login, "soon", lambda _context, owner: read.append(owner))

    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, kind, mailbox=MAILBOX)
        world.reported = "other@example.test"
        assert await unattended.login(env.context, item) == unattended.LOGIN_FAILED
        assert world.signed_in == "team@example.test"
        assert (hub.puts, read) == ([], [])  # the record stays as it was
        assert f"runner.unattended failed id={item.id} reason=token_invalid" in env.log()
        assert world.closed == 1

    run(store_dsn, body, monkeypatch, tmp_path, kind)


@both
def test_a_check_for_humans_is_never_answered_by_the_platform(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, kind, mailbox=MAILBOX)

        async def challenge(kwargs: Any) -> str:
            await kwargs["human"](kwargs["sandbox"], parse('{"kind": "challenge"}'))
            return CODE  # never reached

        world.pages = challenge
        assert await unattended.login(env.context, item) == unattended.HUMAN_CHECK
        assert hub.puts == []
        assert world.sandbox.closed
        assert world.closed == 1
        assert f"runner.unattended failed id={item.id} reason=human_check" in env.log()

    run(store_dsn, body, monkeypatch, tmp_path, kind)


@both
@pytest.mark.parametrize("fails", ["page", "program"])
def test_a_check_for_humans_stays_the_outcome_whatever_fails_after_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str, fails: str
) -> None:
    """Another outcome would allow the platform another login."""

    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, kind, mailbox=MAILBOX)

        async def challenge(kwargs: Any) -> str:
            try:
                await kwargs["human"](kwargs["sandbox"], parse('{"kind": "challenge"}'))
            finally:
                if fails == "page":
                    raise AutomationFailed("page_unknown")
            return CODE  # never reached

        world.pages = challenge
        if fails == "program":
            world.close_error = OSError("the program did not end")
        assert await unattended.login(env.context, item) == unattended.HUMAN_CHECK
        assert f"runner.unattended failed id={item.id} reason=human_check" in env.log()

    run(store_dsn, body, monkeypatch, tmp_path, kind)


@both
def test_without_a_mailbox_nothing_starts_and_the_single_mailbox_of_the_owner_counts(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, kind)
        assert await unattended.login(env.context, item) == unattended.MAILBOX_MISSING
        assert world.started == []
        assert f"runner.unattended failed id={item.id} reason=mailbox_missing" in env.log()
        # the owner's single mailbox receives the mail; the address stays the record's own
        store_record(env, "mailbox", MAILBOX)
        assert await unattended.login(env.context, item) == unattended.RENEWED
        assert world.plan is not None
        assert world.plan.email == "team@example.test"

    run(store_dsn, body, monkeypatch, tmp_path, kind)


@both
def test_the_general_mailbox_never_logs_in_a_record_of_an_unknown_account(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    """The record had a login and names no address: the general mailbox could be another account's, so a person logs it
    in. One that never had a login has no account to lose."""

    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        store_record(env, "mailbox", MAILBOX)
        item = record(hub, kind, email=None)
        assert await unattended.login(env.context, item) == unattended.MAILBOX_MISSING
        assert (world.started, hub.puts) == ([], [])
        new = record(hub, kind, email=None, relogin=None)
        assert await unattended.login(env.context, new) == unattended.RENEWED
        assert world.plan is not None
        assert world.plan.email == MAILBOX["email"]

    run(store_dsn, body, monkeypatch, tmp_path, kind)


@both
def test_the_address_of_the_former_login_signs_in_also_when_only_the_token_names_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        # a login of a device from before 2026-12-27 has the address in the second program's token alone
        named: dict[str, Any] = {} if kind == KIND else {"email": None}
        item = record(hub, kind, token=new_token(kind), mailbox=MAILBOX, **named)
        assert await unattended.login(env.context, item) == unattended.RENEWED
        assert world.plan is not None
        assert (world.plan.email, world.signed_in) == ("team@example.test", "team@example.test")

    run(store_dsn, body, monkeypatch, tmp_path, kind)


@both
def test_a_record_that_became_another_accounts_meanwhile_is_not_overwritten(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, kind, mailbox=MAILBOX)

        async def replaced(_kwargs: Any) -> str:
            other = {"email": "other@example.test", "kind": "oauth_login", "token": "of-a-person"}
            hub.add(other, owner=ALICE, kind=kind, version=2, record_id=item.id)
            return CODE

        world.pages = replaced
        assert await unattended.login(env.context, item) == unattended.LOGIN_FAILED
        assert f"runner.unattended failed id={item.id} reason=store_refused" in env.log()
        assert hub.puts == []
        assert hub.served[item.id].record["header"]["version"] == 2

    run(store_dsn, body, monkeypatch, tmp_path, kind)


@pytest.mark.parametrize(
    "change", ["logout", "deletion", "logout_before_the_write", "created_again", "created_again_before_the_write"]
)
@pytest.mark.parametrize("primary", [False, True])
@both
def test_a_login_never_undoes_a_logout_or_a_deletion_made_meanwhile(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str, *, primary: bool, change: str
) -> None:
    """The owner logs the record out, deletes it, or deletes it and creates it again under its ID and version, while the
    page of the login is open, or between the last read of the record and its write: the same account, and still the
    login is not stored."""

    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, kind, primary=primary, mailbox=MAILBOX, token=new_token(kind))
        out = {"email": "team@example.test", "kind": "oauth_login", "name": "Team", "mailbox": MAILBOX}
        changes: list[Any] = []

        def changed() -> None:
            if change == "deletion":
                del hub.served[item.id]
                env.hub.records.pop((ALICE, kind), None)
            else:
                version = 1 if change.startswith("created_again") else 2
                hub.add(out, owner=ALICE, kind=kind, primary=primary, version=version, record_id=item.id)
                changes.append(hub.served[item.id].record)

        async def meanwhile(_kwargs: Any) -> str:
            if not change.endswith("_before_the_write"):
                changed()
            return CODE

        world.pages = meanwhile
        if change.endswith("_before_the_write"):
            route = env.hub.route

            def raced(method: str, target: str, sent: Any) -> Any:
                if method == "PUT" and not changes:
                    changed()
                return route(method, target, sent)

            monkeypatch.setattr(env.hub, "route", raced)
        assert await unattended.login(env.context, item) == unattended.LOGIN_FAILED
        assert f"runner.unattended failed id={item.id} reason=store_refused" in env.log()
        if change == "deletion":
            assert item.id not in hub.served
            assert (ALICE, kind) not in env.hub.records
        else:
            assert hub.served[item.id].record is changes[0]

    run(store_dsn, body, monkeypatch, tmp_path, kind)


def test_a_login_of_another_account_id_is_not_stored(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The second program's record names its account: where nobody knows the former address, the record's own mailbox
    signs in, and the account decides (the first program's record names an address alone)."""

    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, PROGRAM_KIND, email=None, account_id="account-0", mailbox=MAILBOX)
        assert await unattended.login(env.context, item) == unattended.LOGIN_FAILED
        assert world.signed_in == MAILBOX["email"]
        assert f"runner.unattended failed id={item.id} reason=token_invalid" in env.log()
        assert hub.puts == []

    run(store_dsn, body, monkeypatch, tmp_path, PROGRAM_KIND)


@both
def test_every_other_failure_is_login_failed(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, kind, mailbox=MAILBOX)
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

    run(store_dsn, body, monkeypatch, tmp_path, kind)


@both
def test_the_primary_record_is_logged_in_again_like_a_further_one(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    async def body(env: Env, hub: SubscriptionHub, world: World) -> None:
        item = record(hub, kind, primary=True, mailbox=MAILBOX)
        assert await unattended.login(env.context, item) == unattended.RENEWED
        stored = hub.opened(item.id)
        assert (stored["token"], stored["name"], stored["mailbox"]) == (new_token(kind), "Team", MAILBOX)
        assert "relogin" not in stored
        assert hub.puts == []  # on the endpoint of the primary record
        assert hub.served[item.id].record["header"]["version"] == 2
        written = env.hub.writes[-1]
        assert (written["renewal"], "address" in written) == (True, True)  # by it the hub knows a login of its own
        # one of another account is not stored, as for a further record
        world.reported = "other@example.test"
        item = record(hub, kind, primary=True, mailbox=MAILBOX)
        assert await unattended.login(env.context, item) == unattended.LOGIN_FAILED
        assert hub.served[item.id].record["header"]["version"] == 1

    run(store_dsn, body, monkeypatch, tmp_path, kind)
