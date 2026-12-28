"""U-RUN-login (automation), for both providers (`conftest.Provider`): `claude.login` and `program.login` mode
`automatic` (05-runner.md section 11.3, ADR-100) in the process sandbox (`LOGIN_SANDBOX=process`: headless Chromium of
Playwright for Python, browsers under `PLAYWRIGHT_BROWSERS_PATH`), the auth-page double with the real page shapes, the
mail double (magic link in INBOX, or only the code; a mail of another sender or in the spam folder is never taken) and
the login-CLI double: the sign-in by link or code, the registration of a new account with the owner's consents only,
the check for humans done by the owner's click into the picture, and the fall-back to the relay with
`automation:"failed"` (and `reason` for a client with `extended`) on every other state."""

from __future__ import annotations

import base64
import dataclasses
import importlib.util
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_doubles.login_cli import codes
from agent_doubles.login_cli.authpage import Scenario, mail_code
from agent_doubles.mail.message import compose
from agent_runner.credentials import cache
from agent_runner.workvm.service import ABSENT_ATTRIBUTE

from ..credentials.kit import ALICE
from .conftest import FAST, FIRST, SECOND, USER, Login, Provider, Run, mailbox_body, run_request

AUTOMATIC = {"mode": "automatic"}
LONG_EMAIL = "a" * 64 + "@" + "b" * 190


@pytest.fixture(autouse=True)
def _playwright_installed() -> None:
    if importlib.util.find_spec("playwright") is None:
        pytest.fail("the login extra (Playwright for Python) must be installed for the RUN-13 suites")


def progress(bodies: list[dict[str, Any]]) -> list[str]:
    return [b["stage"] for b in bodies if b["step"] == "progress"]


def basic(*stages: str) -> list[str]:
    """What a client without `extended` sees of `stages` (`requests.BASIC_STAGES`)."""
    return [stage for stage in stages if stage != "mail_code_received"]


def _plant(login: Login, domain: str, token: str, *, spam: bool) -> None:
    """A mail carrying a link of the auth page's origin and a code from an address outside the sender domain `domain`,
    dated a day ahead, delivered before the login starts."""
    link = f"{login.auth.page_url}/magic-link#{token}"
    raw = compose(
        f'"{domain}" <someone@example.invalid>',
        [USER],
        "Secure link to log in to Claude",
        when=time.time() + 86_400,
        text=f"Sign in: {link}\nYour login code is 999999",
        html=f'<a href="{link}">Sign in</a> Your login code is 999999',
        spam=spam,
    )
    login.mail.store.deliver(raw, sender="someone@example.invalid", recipients=[USER])


def test_automation_signs_in_through_the_inbox_and_stores_the_subscription(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    login = doubles(Scenario(expect=provider.milestones))
    # Earlier mails of another sender, one of them in the spam folder, are never taken.
    _plant(login, provider.domain, "otherToken1", spam=True)
    _plant(login, provider.domain, "otherToken2", spam=False)

    async def check(run: Run) -> None:
        await run.settle()
        bodies = run.bodies()
        stages = basic("browser_started", "email_entered", provider.mailed, "authorized")
        assert progress(bodies) == stages
        assert bodies[-1] == {"step": "done", "email": USER}
        assert run.finals(run.root) == [False] * len(stages) + [True]
        async with cache.opened(run.env.context, ALICE, provider.record) as body:
            kept = "oauth_login" if provider.device_code else "setup_token"
            assert dict(body) == {**provider.tokens(), "email": USER, "kind": kept}
        assert login.mail.store.counts()[USER] == {"INBOX": 2, "Junk": 1}
        state = login.auth.state()
        assert (state["ok"], state["failures"]) == (True, [])
        run.secrets_absent(
            provider.tokens()["token"],
            "mailbox-password",
            codes.oauth_state(codes.DEFAULT_SEED),
            codes.auth_code(codes.DEFAULT_SEED, 1),
            codes.magic_token(codes.DEFAULT_SEED, 1),
            codes.device_code(codes.DEFAULT_SEED, 1),
            mail_code(codes.DEFAULT_SEED, 1),
        )
        assert not (run.tmp_dir / f"login-{run.root}" / "browser").exists()

    run_request(
        store_dsn,
        tmp_path,
        provider.request,
        provider.root(**AUTOMATIC),
        check,
        **provider.primary(login),
        automation=True,
        records={"mailbox": mailbox_body(login)},
    )


FAULTS = {
    "email_page": (["browser_started", "email_entered"], "human_check"),
    "no_mail": (["browser_started", "email_entered"], "mail_timeout"),
    "authorize_page": (["browser_started", "email_entered", "mailed"], "unknown_page"),
}


@pytest.mark.parametrize("fault", sorted(FAULTS))
def test_an_unexpected_page_falls_back_to_the_relay(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider, fault: str
) -> None:
    named, reason = FAULTS[fault]
    stages = basic(*(provider.mailed if stage == "mailed" else stage for stage in named))
    login = doubles(Scenario(fault=fault))

    async def check(run: Run) -> None:
        bodies = await run.wait_bodies(len(stages) + 1, seconds=60)
        assert progress(bodies) == stages
        assert bodies[-1] == provider.asked(bodies[-1], automation="failed")
        assert f"automation_failed reason={reason}" in run.env.log()
        login.auth.set_scenario(Scenario())
        await provider.by_hand(run, login, bodies[-1])
        async with cache.opened(run.env.context, ALICE, provider.record) as body:
            # the address the login was meant for: a setup token names none itself, the second program's login does
            assert body["email"] == USER

    opts = dataclasses.replace(FAST, page_timeout=1.5, mail_wait=1.0, mail_poll=0.2)
    run_request(
        store_dsn,
        tmp_path,
        provider.request,
        provider.root(**AUTOMATIC),
        check,
        **provider.primary(login),
        automation=True,
        records={"mailbox": mailbox_body(login)},
        opts=opts,
    )


def _fallback_without_browser(
    store_dsn: str, tmp_path: Path, login: Login, provider: Provider, reason: str, **kw: Any
) -> None:
    async def check(run: Run) -> None:
        bodies = await run.wait_bodies(1)
        assert bodies == [provider.asked(bodies[0], automation="failed")]
        assert f"automation_failed reason={reason}" in run.env.log()
        await provider.by_hand(run, login, bodies[0])

    root = provider.root(**AUTOMATIC)
    run_request(store_dsn, tmp_path, provider.request, root, check, **provider.primary(login), **kw)


def test_an_org_device_without_automation_uses_the_relay(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    login = doubles()
    records = {"mailbox": mailbox_body(login)}  # it still names the account's address
    _fallback_without_browser(store_dsn, tmp_path, login, provider, "disabled", automation=False, records=records)


def test_a_missing_login_extra_falls_back_to_the_relay(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    def missing() -> Callable[[], Any]:
        raise ImportError("playwright")

    login = doubles()
    opts = dataclasses.replace(FAST, playwright=missing)
    _fallback_without_browser(
        store_dsn,
        tmp_path,
        login,
        provider,
        "extra_missing",
        automation=True,
        opts=opts,
        records={"mailbox": mailbox_body(login)},
    )


NO_MAILBOX = pytest.mark.parametrize("records", [{}, {"mailbox": {"imap_host": "127.0.0.1"}}])


def _credential_missing(
    store_dsn: str, tmp_path: Path, provider: Provider, records: dict[str, Any], *, automation: bool
) -> None:
    async def check(run: Run) -> None:
        await run.settle()
        assert run.bodies() == [{"step": "failed", "code": "credential_missing"}]
        assert not run.tmp_dir.exists()

    root = provider.root(**AUTOMATIC)
    run_request(store_dsn, tmp_path, provider.request, root, check, automation=automation, records=records)


@NO_MAILBOX
def test_automation_without_a_usable_mailbox_credential_ends_credential_missing(
    store_dsn: str, tmp_path: Path, provider: Provider, records: dict[str, Any]
) -> None:
    _credential_missing(store_dsn, tmp_path, provider, records, automation=True)


@NO_MAILBOX
def test_a_setup_token_needs_the_mailbox_also_with_the_automation_switched_off(
    store_dsn: str, tmp_path: Path, records: dict[str, Any]
) -> None:
    """Without the mailbox nothing names the address (ADR-1892 section 6e); the second program's token does."""
    _credential_missing(store_dsn, tmp_path, FIRST, records, automation=False)


# --- KOR-73: extended clients, code from the mail, registration, the check for humans ----------------------------


EXTENDED = {"mode": "automatic", "extended": True}
BOX = (112, 112)
"""Centre of the double's challenge checkbox in CSS pixels (`authpage.CHALLENGE_BOX`)."""


def _auto(
    store_dsn: str, tmp_path: Path, login: Login, provider: Provider, body: dict[str, Any], *, check: Any, **kw: Any
) -> None:
    kw.setdefault("records", {"mailbox": mailbox_body(login)})
    kw.update(provider.primary(login))
    run_request(store_dsn, tmp_path, provider.request, provider.root(**body), check, automation=True, **kw)


def test_an_extended_client_learns_why_the_automation_gave_up_and_no_sandbox_means_relay(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    """`LOGIN_SANDBOX=vm` on a device without work VMs: `no_sandbox`, named only to a client with `extended`."""
    login = doubles()

    async def check(run: Run) -> None:
        bodies = await run.wait_bodies(1)
        assert bodies == [provider.asked(bodies[0], automation="failed", reason="no_sandbox")]
        late = await run.follow({"click": {"x": 0.5, "y": 0.5}})  # a late click of a check is passed over
        await provider.by_hand(run, login, bodies[0])
        assert run.bodies(late) == []

    # a device whose work VMs are not installed (`workvms_for` finds no slot account and remembers it)
    _auto(
        store_dsn,
        tmp_path,
        login,
        provider,
        EXTENDED,
        check=check,
        config={"login_sandbox": "vm"},
        before=lambda env: setattr(env.context, ABSENT_ATTRIBUTE, True),
    )


def test_the_code_of_the_mail_signs_in_when_the_mail_has_no_link(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    login = doubles(Scenario(link=False, expect=("code_entered", "authorized", "token")))

    async def check(run: Run) -> None:
        await run.settle()
        bodies = run.bodies()
        assert progress(bodies) == ["browser_started", "email_entered", "mail_code_received", "authorized"]
        assert bodies[-1] == {"step": "done", "email": USER}
        assert login.auth.state()["done"] is True

    _auto(store_dsn, tmp_path, login, provider, EXTENDED, check=check)


def test_a_client_without_extended_never_sees_the_new_stages(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    login = doubles(Scenario(link=False))

    async def check(run: Run) -> None:
        await run.settle()
        assert progress(run.bodies()) == ["browser_started", "email_entered", "authorized"]
        assert run.bodies()[-1] == {"step": "done", "email": USER}

    _auto(store_dsn, tmp_path, login, provider, AUTOMATIC, check=check)


ACCOUNT = {"name": "Ada Example", "birth_date": "1990-04-01", "consents": ["terms", "age"]}


def test_a_new_address_is_registered_with_the_given_consents_only(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    login = doubles(Scenario(new_accounts=(USER,), expect=("registered", "token")))

    async def check(run: Run) -> None:
        await run.settle()
        bodies = run.bodies()
        assert progress(bodies) == [
            "browser_started",
            "email_entered",
            provider.mailed,
            "registered",
            "authorized",
        ]
        assert bodies[-1] == {"step": "done", "email": USER}
        state = login.auth.state()
        assert state["registered"] == {USER: False}  # no marketing consent was given, none was ticked
        assert (state["done"], state["failures"]) == (True, [])
        run.secrets_absent("Ada Example", "1990-04-01")

    _auto(store_dsn, tmp_path, login, provider, {**EXTENDED, "account": ACCOUNT}, check=check)


@pytest.mark.parametrize(
    ("account", "reason"),
    [
        (None, "account_missing"),
        ({"name": "Ada Example", "consents": ["terms", "age"]}, "account_missing"),
        ({"name": "Ada Example", "birth_date": "1990-04-01", "consents": ["terms", "marketing"]}, "consent_missing"),
    ],
)
def test_a_registration_without_the_data_or_a_consent_falls_back_to_the_relay(
    store_dsn: str,
    tmp_path: Path,
    doubles: Callable[..., Login],
    provider: Provider,
    *,
    account: dict[str, Any] | None,
    reason: str,
) -> None:
    login = doubles(Scenario(new_accounts=(USER,)))

    async def check(run: Run) -> None:
        bodies = await run.wait_bodies(4, seconds=60)
        assert bodies[-1] == provider.asked(bodies[-1], automation="failed", reason=reason)
        assert login.auth.state()["registered"] == {}

    body = dict(EXTENDED) if account is None else {**EXTENDED, "account": account}
    _auto(store_dsn, tmp_path, login, provider, body, check=check)


def test_the_owner_passes_the_check_for_humans_with_a_click_into_the_picture(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    login = doubles(Scenario(fault="challenge", expect=("challenge_passed", "token")))

    async def check(run: Run) -> None:
        bodies = await run.wait_bodies(2, seconds=60)
        verify = bodies[-1]
        # the stored response names the frame only; the picture went to the hub's relay before it, sealed to the owner
        # like a response with `seq` = the frame (ADR-100 amendment of 2026-12-12: the hub stores no pictures)
        assert verify == {"step": "verify", "frame": 1}
        [(header, relayed)] = run.env.hub.pictures(run.root)
        assert (header["seq"], header["final"], relayed["frame"]) == (1, False, 1)
        image = relayed["image"]
        assert base64.b64decode(image["data"])[:2] == b"\xff\xd8"
        assert all("image" not in body for body in bodies)
        assert login.auth.state()["milestones"] == []  # nothing passes the check by itself
        await run.follow({"click": {"x": 0.01, "y": 0.01}})  # beside the box: the check stays
        await run.follow({"click": {"x": BOX[0] / image["width"], "y": BOX[1] / image["height"]}})
        await run.settle()
        done = run.bodies()
        assert "verified" in progress(done)
        assert done[-1] == {"step": "done", "email": USER}
        assert "challenge_passed" in login.auth.state()["milestones"]
        assert "runner.login verify_passed" in run.env.log()

    opts = dataclasses.replace(FAST, verify_settle=0.5)
    _auto(store_dsn, tmp_path, login, provider, EXTENDED, check=check, opts=opts)


def test_the_owner_hands_the_check_over_to_the_relay(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    login = doubles(Scenario(fault="challenge"))

    async def check(run: Run) -> None:
        await run.wait_bodies(2, seconds=60)
        await run.follow({"relay": True})
        bodies = await run.wait_bodies(3, seconds=60)
        assert bodies[-1] == provider.asked(bodies[-1], automation="failed", reason="human_check")
        login.auth.set_scenario(Scenario())
        await provider.by_hand(run, login, bodies[-1])

    _auto(store_dsn, tmp_path, login, provider, EXTENDED, check=check)


def test_without_a_click_the_check_ends_in_the_relay(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    login = doubles(Scenario(fault="challenge"))

    async def check(run: Run) -> None:
        bodies = await run.wait_bodies(3, seconds=60)
        assert [body["step"] for body in bodies] == ["progress", "verify", "authorize"]
        assert bodies[-1]["reason"] == "human_check"
        assert "automation_failed reason=human_check" in run.env.log()

    opts = dataclasses.replace(FAST, verify_wait=1.0, verify_tick=0.2)
    _auto(store_dsn, tmp_path, login, provider, EXTENDED, check=check, opts=opts)


def test_a_page_that_asks_for_a_password_is_left_for_the_code_by_mail(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    """The platform holds no password of an account: the page's own way to a code by mail is taken."""
    login = doubles(Scenario(fault="password", link=False, expect=("code_entered", "token")))

    async def check(run: Run) -> None:
        await run.settle()
        assert progress(run.bodies()) == ["browser_started", "email_entered", "mail_code_received", "authorized"]
        assert run.bodies()[-1] == {"step": "done", "email": USER}
        assert login.mail.store.counts()[USER]["INBOX"] == 1  # one mail, sent by that button

    _auto(store_dsn, tmp_path, login, provider, EXTENDED, check=check)


def test_an_account_that_allows_no_one_time_code_is_named_and_left_to_its_holder(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]
) -> None:
    """The one page only the second provider has: its account allows the login with a one-time code first, a setting its
    holder (or the workspace's administrator) turns on once. The platform changes no setting: it names the reason and
    gives the address and the code; after the setting the same login ends."""
    login = doubles(Scenario(fault="device_off"))

    async def check(run: Run) -> None:
        bodies = await run.wait_bodies(4, seconds=60)
        assert bodies[-1] == SECOND.asked(bodies[-1], automation="failed", reason="device_code_off")
        assert "authorized" not in login.auth.state()["milestones"]
        login.auth.set_scenario(Scenario())  # the holder turned the setting on
        await SECOND.by_hand(run, login, bodies[-1])

    _auto(store_dsn, tmp_path, login, SECOND, EXTENDED, check=check)
