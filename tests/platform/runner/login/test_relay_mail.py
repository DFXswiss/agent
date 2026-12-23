"""U-RUN-login, the relay's fall-back of 2026-12-22: when the device's browser does not get through (the provider keeps
refusing it, or the person gives the automation up), the person signs in in their own browser - and needs neither the
subscription's mailbox nor its password: the device reads the sign-in mail from the mailbox of the automatic login's
plan and answers `{step: "mail", link}`, the person opens that link in the same browser, authorizes and pastes the
code. The login is stored only for the subscription's address; another account (the person's own one in that browser)
ends `token_invalid` and stores nothing. A manual login reads no mailbox (E-62/E-78), and a client that does not know
the step (no `extended`) gets none."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_doubles.login_cli import codes
from agent_doubles.login_cli.authpage import Scenario
from agent_runner.login import mailcode

from ..credentials.kit import ALICE
from ..credentials.subscription_kit import SubscriptionHub, subscription_body
from .conftest import FAST, USER, Browser, Login, Run, code_for, full_argv, mailbox_body, run_request

RECORD = "01930099-0000-7000-8000-0000000000c7"
OPTS = dataclasses.replace(FAST, page_timeout=1.5, mail_wait=20.0, mail_poll=0.2)
OPTS_HOLD = dataclasses.replace(OPTS, page_timeout=10.0, mail_turn_hold=6.0)
"""The production order of the turn: held longer after a read than the mail's date slack (5 s)."""
AUTOMATIC = {"mode": "automatic", "extended": True, "subscription_id": RECORD}
REFUSED = Scenario(junk=True, fault="email_page")
"""The device's browser does not get through: the automation falls back to the relay at once."""


def _asks_for_the_mail(login: Login, url: str) -> Browser:
    """The person opens the authorization link in their own browser and continues with the address shown there: the
    provider sends the sign-in mail to the subscription's mailbox, which the person cannot read."""
    browser = Browser(login.ca)
    page = browser.open(url)
    assert page.kind == "email", page.text
    page = browser.open(login.auth.page_url + "/login", {"email": USER, **page.forms.fields})
    assert page.kind == "check-email", page.text
    return browser


def _opens_the_link(login: Login, browser: Browser, link: str) -> str:
    """The person opens the link the device showed in the same browser, authorizes and copies the code."""
    page = browser.open(login.auth.page_url + "/magic-link/verify", {"token": link.split("#", 1)[1]})
    assert page.kind == "authorize", page.text
    page = browser.open(login.auth.page_url + "/oauth/authorize", {**page.forms.fields, "decision": "authorize"})
    assert page.kind == "code", page.text
    assert page.forms.code is not None
    return page.forms.code


def _install(login: Login, hubs: list[SubscriptionHub]) -> Callable[[Any], None]:
    def install(env: Any) -> None:
        hubs.append(SubscriptionHub(env.hub).install())
        hubs[0].add(subscription_body(email=USER, mailbox=mailbox_body(login)), owner=ALICE, record_id=RECORD)

    return install


async def _until(run: Run, step: str, *, watching: bool = True) -> dict[str, Any]:
    """The newest answer of the root with `step` (without `watching`: not the announcement of the watch), waited for at
    most a minute."""
    loop = asyncio.get_running_loop()
    end = loop.time() + 60
    while True:
        found = [body for body in run.bodies() if body["step"] == step and (watching or "watching" not in body)]
        if found:
            return found[-1]
        assert loop.time() < end, run.bodies()
        await asyncio.sleep(0.05)


async def _fell_back(run: Run, login: Login, scenario: Scenario | None = None) -> dict[str, Any]:
    """The relay's link after the automation fell back - when the device's browser meets a check for humans, the person
    gives it up ("Sign in myself", `{relay: true}`) as on the web -; the person's own browser then gets the provider's
    pages."""
    loop = asyncio.get_running_loop()
    end = loop.time() + 60
    relayed = False
    while not any(body["step"] == "authorize" for body in run.bodies()):
        if not relayed and any(body["step"] == "verify" for body in run.bodies()):
            await run.follow({"relay": True})
            relayed = True
        assert loop.time() < end, run.bodies()
        await asyncio.sleep(0.05)
    authorize = await _until(run, "authorize")
    assert authorize["automation"] == "failed"
    login.auth.set_scenario(scenario or Scenario())
    return authorize


async def _until_mail(run: Run) -> dict[str, Any]:
    """The mail the device read; the device announced the watch after the link and before the mail."""
    found = await _until(run, "mail", watching=False)
    steps = [body for body in run.bodies() if body["step"] in ("authorize", "mail")]
    announced = steps.index({"step": "mail", "watching": True})
    assert steps[announced - 1]["step"] == "authorize"
    assert steps[announced + 1] == found
    return found


def _run(
    store_dsn: str,
    tmp_path: Path,
    login: Login,
    check: Callable[[Run], Any],
    *,
    body: dict[str, Any] | None = None,
    argv: tuple[str, ...] = (),
    automation: bool = True,
    opts: Any = OPTS,
) -> None:
    hubs: list[SubscriptionHub] = []
    run_request(
        store_dsn,
        tmp_path,
        "claude.login",
        body or AUTOMATIC,
        check,
        config={"subscription_login_argv": full_argv(login, *argv)},
        automation=automation,
        opts=opts,
        before=_install(login, hubs),
    )


def test_the_device_reads_the_sign_in_mail_for_the_person_who_needs_no_mailbox(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]
) -> None:
    """End to end for an admitted person: the automation does not get through, the relay link goes out, the person asks
    for the mail in their own browser, the device answers its link, the person authorizes with it and pastes the code:
    the subscription is stored with its token and its address."""
    login = doubles(REFUSED)
    hubs: list[SubscriptionHub] = []

    async def check(run: Run) -> None:
        authorize = await _fell_back(run, login)
        browser = await asyncio.to_thread(_asks_for_the_mail, login, authorize["url"])
        mail = await _until_mail(run)
        assert set(mail) == {"step", "link"}
        pasted = await asyncio.to_thread(_opens_the_link, login, browser, mail["link"])
        follow = await run.follow({"code": pasted})
        await run.settle()
        assert run.bodies(follow) == [{"step": "done", "email": USER}]
        stored = hubs[0].opened(RECORD)
        assert (stored["email"], stored["kind"]) == (USER, "oauth_login")
        assert stored["token"] == codes.access_token(codes.DEFAULT_SEED, 1)
        log = run.env.log()
        assert "runner.login relay_mail kind=link" in log
        run.secrets_absent("mailbox-password", stored["token"])
        assert mail["link"] not in log  # the link goes to the person only, never into the log

    run_request(
        store_dsn,
        tmp_path,
        "claude.login",
        AUTOMATIC,
        check,
        config={"subscription_login_argv": full_argv(login)},
        automation=True,
        opts=OPTS,
        before=_install(login, hubs),
    )


def test_a_manual_login_reads_no_mailbox(store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]) -> None:
    """2026-12-23 (Review 2, E-62/E-78): the relay of a manual login gives the device no new mailbox read, also for a
    subscription with its own mailbox: it announces no watch and hands on no mail."""
    login = doubles()

    async def check(run: Run) -> None:
        first = await _until(run, "authorize")
        await asyncio.to_thread(_asks_for_the_mail, login, first["url"])
        await asyncio.sleep(1.0)  # five rounds of `mail_poll`
        assert [body["step"] for body in run.bodies()] == ["authorize"]
        assert "relay_mail" not in run.env.log()
        await run.follow({"code": "abandoned#state"})
        await run.settle()

    _run(store_dsn, tmp_path, login, check, body={"mode": "manual", "extended": True, "subscription_id": RECORD})


def test_another_account_in_the_persons_browser_is_not_stored(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]
) -> None:
    """The person's browser was signed in with another account (their own): the program reports that one, the login
    ends `token_invalid` and the subscription stays as it was."""
    login = doubles(REFUSED)
    hubs: list[SubscriptionHub] = []

    async def check(run: Run) -> None:
        authorize = await _fell_back(run, login)
        browser = await asyncio.to_thread(_asks_for_the_mail, login, authorize["url"])
        mail = await _until_mail(run)
        follow = await run.follow({"code": await asyncio.to_thread(_opens_the_link, login, browser, mail["link"])})
        await run.settle()
        assert run.bodies(follow) == [{"step": "failed", "code": "token_invalid"}]
        assert hubs[0].puts == []

    run_request(
        store_dsn,
        tmp_path,
        "claude.login",
        AUTOMATIC,
        check,
        config={"subscription_login_argv": full_argv(login, "--variant", "other-account")},
        automation=True,
        opts=OPTS,
        before=_install(login, hubs),
    )


def test_a_device_without_the_mailbox_automation_reads_no_mailbox_and_promises_nothing(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]
) -> None:
    """The watch belongs to the mailbox automation of §11.3 (E-62: a device with `LOGIN_AUTOMATION` off reads no
    subscription's mailbox): such a device relays as before and announces no watch, so the web promises no mail."""
    login = doubles()

    async def check(run: Run) -> None:
        first = await _until(run, "authorize")
        assert first["reason"] == "disabled"
        await asyncio.to_thread(_asks_for_the_mail, login, first["url"])
        await asyncio.sleep(1.0)  # five rounds of `mail_poll`
        assert [body["step"] for body in run.bodies()] == ["authorize"]
        assert "relay_mail" not in run.env.log()
        await run.follow({"code": "abandoned#state"})
        await run.settle()

    _run(store_dsn, tmp_path, login, check, automation=False)


def test_an_unreadable_mailbox_is_logged_once_and_read_again(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mailbox cannot be read for a while (IMAP down): the watch logs it once, reads again every `mail_poll` and
    hands the link on once the mailbox answers."""
    login = doubles(REFUSED)
    hubs: list[SubscriptionHub] = []
    real = mailcode.newest_link
    fails = [3]

    def flaky(*args: Any, **kwargs: Any) -> str | None:
        if kwargs.get("recipient") is not None and fails[0] > 0:  # only the watch's reads, not the automation's
            fails[0] -= 1
            raise OSError("connection refused")
        return real(*args, **kwargs)

    monkeypatch.setattr(mailcode, "newest_link", flaky)

    async def check(run: Run) -> None:
        authorize = await _fell_back(run, login)
        browser = await asyncio.to_thread(_asks_for_the_mail, login, authorize["url"])
        mail = await _until_mail(run)
        assert run.env.log().count("runner.login relay_mail_unreadable") == 1
        follow = await run.follow({"code": await asyncio.to_thread(_opens_the_link, login, browser, mail["link"])})
        await run.settle()
        assert run.bodies(follow) == [{"step": "done", "email": USER}]

    run_request(
        store_dsn,
        tmp_path,
        "claude.login",
        AUTOMATIC,
        check,
        config={"subscription_login_argv": full_argv(login)},
        automation=True,
        opts=OPTS,
        before=_install(login, hubs),
    )


def test_a_mail_without_a_link_hands_on_its_code(store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]) -> None:
    """The provider's mail carries only a code (no sign-in link): the device answers `mail {code}`, the code the
    person types on the provider's page."""
    login = doubles(Scenario(junk=True, fault="email_page", link=False))

    async def check(run: Run) -> None:
        authorize = await _fell_back(run, login, Scenario(link=False))
        await asyncio.to_thread(_asks_for_the_mail, login, authorize["url"])
        mail = await _until_mail(run)
        assert set(mail) == {"step", "code"}
        assert mail["code"] in login.auth.run.mail_codes  # the code of the mail the provider sent
        assert "runner.login relay_mail kind=code" in run.env.log()
        assert mail["code"] not in run.env.log()
        await run.follow({"code": "abandoned#state"})
        await run.settle()

    _run(store_dsn, tmp_path, login, check)


def test_a_failing_watch_never_ends_the_relay(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure of the watch other than an unreadable mailbox is logged and ends only the watch: the person's code
    still finishes the login (Review 1 of 2026-12-22: a refused answer of the watch ended the login unhandled)."""
    login = doubles(REFUSED)
    real = mailcode.newest_link

    def broken(*args: Any, **kwargs: Any) -> str | None:
        if kwargs.get("recipient") is not None:  # only the watch's reads
            raise RuntimeError("broken")
        return real(*args, **kwargs)

    monkeypatch.setattr(mailcode, "newest_link", broken)  # `requests` reads it through the module

    async def check(run: Run) -> None:
        authorize = await _fell_back(run, login)
        await asyncio.sleep(0.5)
        assert "runner.login relay_mail_failed reason=RuntimeError" in run.env.log()
        # the person is told that the device no longer reads for them (2026-12-23, Review 2)
        mails = [body for body in run.bodies() if body["step"] == "mail"]
        assert mails == [{"step": "mail", "watching": True}, {"step": "mail", "watching": False}]
        follow = await run.follow({"code": await asyncio.to_thread(code_for, login, authorize["url"])})
        await run.settle()
        assert run.bodies(follow) == [{"step": "done", "email": USER}]

    _run(store_dsn, tmp_path, login, check)


def test_a_mail_another_login_took_before_the_turn_is_never_handed_on(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]
) -> None:
    """Review 2 of 2026-12-22: the automation read its own sign-in mail and fell back right after it (the address has
    no account and the request no account data, `account_missing`). The watch gets the mailbox's turn only
    `mail_turn_hold` after that read and reads only mails received after it: the link the device's browser already used
    is never handed to the person."""
    login = doubles(Scenario(new_accounts=(USER,)))

    async def check(run: Run) -> None:
        authorize = await _until(run, "authorize")
        assert authorize["reason"] == "account_missing"
        assert "magic_link_received" in [body.get("stage") for body in run.bodies()]
        await _until(run, "mail")  # the watch holds the turn and announced itself
        await asyncio.sleep(2.0)  # ten rounds of `mail_poll`
        assert [body for body in run.bodies() if body["step"] == "mail"] == [{"step": "mail", "watching": True}]
        assert "relay_mail kind" not in run.env.log()
        await run.follow({"code": "abandoned#state"})
        await run.settle()

    _run(store_dsn, tmp_path, login, check, opts=OPTS_HOLD)


def test_a_client_without_the_step_gets_no_mail(store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]) -> None:
    """Without `extended` the relay runs as before: no `mail` answer (an older client would not know it)."""
    login = doubles(REFUSED)

    async def check(run: Run) -> None:
        authorize = await _fell_back(run, login)
        await asyncio.to_thread(_asks_for_the_mail, login, authorize["url"])
        await asyncio.sleep(1.0)  # five rounds of `mail_poll`
        assert "mail" not in [body["step"] for body in run.bodies()]
        assert "relay_mail" not in run.env.log()
        await run.follow({"code": "abandoned#state"})
        await run.settle()

    _run(store_dsn, tmp_path, login, check, body={"mode": "automatic", "subscription_id": RECORD})
