"""U-RUN-login (subscriptions, KOR-69, ADR-090 section 2; KOR-71, ADR-092 section 1): `claude.login` with
`subscription_id` runs the full login (`SUBSCRIPTION_LOGIN_ARGV`, the double's `auth login`) and fills that further
subscription with the access and refresh token, expiry, scopes and plan the program stored in its file (name and note
from the request, the record's own kept otherwise), never the primary record; the keychain is refused through the
private `security`; a login without `user:profile` ends `scope_missing`; the record's address is handed to the program
as `--email`; malformed subscription fields end `upstream_error` before the login program starts; `email` replaces the
mailbox's address of an automatic login. What is no step of the first program's own terminal runs for both providers
(`conftest.Provider`): the record a login fills, the address it signs in with, the refused bodies, the check for
humans. A login over a stored one keeps its owner's words for both providers."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_doubles.login_cli import codes
from agent_doubles.login_cli.authpage import CHALLENGE_BOX, Scenario
from agent_runner.quota import after_login

from ..credentials.kit import ALICE, Env, opened_addresses
from ..credentials.subscription_kit import SubscriptionHub, subscription_body
from ..sync.fakehub import SCHEMAS
from .conftest import (
    FAST,
    FIRST,
    SECOND,
    USER,
    Login,
    Provider,
    Run,
    code_for,
    confirm_by_hand,
    full_argv,
    mailbox_body,
    run_request,
    script_argv,
)

RECORD = "01930099-0000-7000-8000-0000000000b1"
BOX: dict[str, object] = {
    "imap_host": "imap.example.com",
    "imap_port": 993,
    "imap_user": "sub@example.com",
    "imap_password": "mailbox-password",
    "email": "sub@example.com",
}


@pytest.fixture(autouse=True)
def read(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The owners whose first reading a login asked for (`quota.after_login`)."""
    found: list[str] = []
    monkeypatch.setattr(after_login, "soon", lambda _context, owner: found.append(owner))
    return found


PLAN = {
    "refresh_token": codes.refresh_token(codes.DEFAULT_SEED, 1),
    "scopes": sorted(codes.FULL_SCOPE.split()),
    "subscription_type": "max",
    "rate_limit_tier": "default_claude_max_20x",
}
"""What the first program's full login stores besides its token."""


def test_a_login_fills_the_named_subscription(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], read: list[str], provider: Provider
) -> None:
    login = doubles()

    async def check(run: Run) -> None:
        hub = SubscriptionHub(run.env.hub).install()
        first = await run.wait_bodies(1)
        assert first == [provider.asked(first[0])]
        await provider.by_hand(run, login, first[0])
        assert read == [ALICE]  # the login brings the first reading with it
        plan = {} if provider.device_code else PLAN
        stored = hub.opened(RECORD)
        assert stored["expires_at"] > "2026"
        assert stored == {
            "expires_at": stored["expires_at"],
            **plan,
            **provider.tokens(),
            "email": USER,
            "kind": "oauth_login",
            "name": "Team 2",
            "note": "for the reviews",
        }
        assert SCHEMAS.errors(f"credentials/{provider.record}.json", stored) == []
        assert [opened_addresses(body) for body in hub.puts] == [(USER, {})]  # the address goes with the record
        assert (ALICE, provider.record) not in run.env.hub.records  # the primary record is untouched
        assert "login_hint" not in first[0]["url"]  # no address known yet
        run.secrets_absent(stored["token"], stored["refresh_token"], codes.auth_code(codes.DEFAULT_SEED, 1))

    body = provider.root(mode="manual", subscription_id=RECORD, name="Team 2", note="for the reviews")
    run_request(store_dsn, tmp_path, provider.request, body, check, **provider.further(login))


PLACES = pytest.mark.parametrize("primary", [True, False], ids=["primary", "by-id"])
"""The record a login fills: the owner's primary one, which a request without an ID means, or the one its ID names."""


def held_login(
    store_dsn: str,
    tmp_path: Path,
    login: Login,
    provider: Provider,
    held: dict[str, Any],
    check: Callable[[Run, SubscriptionHub], Any],
    *,
    primary: bool,
    named: bool,
) -> None:
    """A person's login on the device over the stored record `held`, by its ID (`named`) or without one."""
    hubs: list[SubscriptionHub] = []

    def install(env: Env) -> None:
        hubs.append(SubscriptionHub(env.hub).install())
        hubs[0].add(held, owner=ALICE, kind=provider.record, primary=primary, record_id=RECORD)

    # the first program's token of a login without an ID names no address, so its request does
    options = {"subscription_id": RECORD} if named else {} if provider.device_code else {"email": USER}
    program = provider.further(login) if named else provider.primary(login)
    body = provider.root(mode="manual", **options)
    run_request(
        store_dsn, tmp_path, provider.request, body, lambda run: check(run, hubs[0]), **program, before=install
    )


@PLACES
def test_a_login_over_a_stored_login_keeps_its_owners_words(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider, primary: bool
) -> None:
    """A person logs an own, named and annotated subscription with a mailbox in again on the device, with a request
    that names none of the three (as an older client's never does): the new login is stored over the old one, and the
    owner's words and the address stay."""
    login = doubles()
    words = {"name": "Team 2", "note": "for the reviews", "mailbox": mailbox_body(login)}

    async def check(run: Run, hub: SubscriptionHub) -> None:
        first = await run.wait_bodies(1)
        await provider.by_hand(run, login, first[0])
        stored = hub.opened(RECORD)
        assert (hub.served[RECORD].primary, hub.served[RECORD].record["header"]["version"]) == (primary, 2)
        assert stored["token"] == provider.tokens()["token"]
        assert {name: stored[name] for name in (*words, "email")} == {**words, "email": USER}
        assert SCHEMAS.errors(f"credentials/{provider.record}.json", stored) == []

    held = subscription_body("old", email=USER, **words)
    held_login(store_dsn, tmp_path, login, provider, held, check, primary=primary, named=not primary)


def test_a_login_never_replaces_the_record_that_took_the_place_of_its_own(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    """The owner stores another primary record while the finished login is written: that record stays."""
    login = doubles()

    async def check(run: Run, hub: SubscriptionHub) -> None:
        first = await run.wait_bodies(1)
        stores, placed = run.env.hub.put, []

        def put(owner: str, kind: str, sent: Any) -> tuple[int, dict[str, Any]]:
            if not placed:
                del hub.served[RECORD]
                placed.append(hub.add(subscription_body("other"), owner=ALICE, kind=provider.record, primary=True))
            return stores(owner, kind, sent)

        run.env.hub.put = put  # type: ignore[method-assign]
        answered = None
        if provider.device_code:
            await asyncio.to_thread(confirm_by_hand, login, first[0]["url"], first[0]["user_code"])
        else:
            answered = await run.follow({"code": await asyncio.to_thread(code_for, login, first[0]["url"])})
        await run.settle()
        assert run.bodies(answered)[-1] == {"step": "failed", "code": "upstream_error"}
        assert hub.opened(placed[0], author="alice")["token"] == "other"
        assert run.env.hub.records[(ALICE, provider.record)]["header"]["id"] == placed[0]

    held = subscription_body("old", email=USER)
    held_login(store_dsn, tmp_path, login, provider, held, check, primary=True, named=False)


WRONG_CODE = Path(__file__).parent / "fixtures" / "auth-login-2.1.355-wrong-code.json"
REPLAY = (
    "import json, sys; r = json.load(open(sys.argv[1], encoding='utf-8')); s, o = r['stream'], r['offset_code_typed']; "
    "sys.stdout.write(s[:o]); sys.stdout.flush(); sys.stdin.readline(); "
    "sys.stdout.write(s[o:]); sys.stdout.flush(); sys.exit(r['exit_status'])"
)
"""The pinned program's full login with a wrong code, replayed byte for byte from its raw recording: everything up to
the input field, then - once a line was typed - its refusal and its exit status."""


def test_a_refused_code_of_the_real_full_login_ends_code_invalid(store_dsn: str, tmp_path: Path) -> None:
    """CLI-355 decision 7: the full login ends a refused code at once with its own text, not with `OAuth error`; the
    relay answers `code_invalid`, as for `claude setup-token`, and stores nothing."""

    async def check(run: Run) -> None:
        hub = SubscriptionHub(run.env.hub).install()
        first = await run.wait_bodies(1)
        assert first[0]["url"] == "https://claude.ai/oauth/authorize?REDACTEDSHORTCODE"
        follow = await run.follow({"code": "wrongcode#wrongstate"})
        await run.settle()
        assert run.bodies(follow) == [{"step": "failed", "code": "code_invalid"}]
        assert hub.puts == []

    argv = script_argv(REPLAY, str(WRONG_CODE))
    body = {"mode": "manual", "subscription_id": RECORD}
    run_request(store_dsn, tmp_path, "claude.login", body, check, config={"subscription_login_argv": argv})


FULL_THEN = (
    "import sys; "
    'print("If the browser didn\'t open, visit:", flush=True); '
    "print('https://auth.example/oauth/authorize?x=1', flush=True); "
    "print('Paste code here if prompted >', flush=True); "
    "sys.stdin.readline(); "
    "print(\"Couldn't log in: Couldn't save your login. If your Mac's keychain is locked, unlock it and log in "
    'again.", flush=True); sys.exit(1)'
)
"""A full login whose save failed after the code: the text of the real program for a failed keychain lookup (the login
double's `auth login` with a failing lookup shows the same, `doubles/login_cli/test_full_login.py`; through the relay
its private `security` answers lookups with 44, so the double cannot fail there and a one-off stands for it)."""


def test_a_failed_save_of_the_full_login_stays_login_cli_failed(
    store_dsn: str, tmp_path: Path, read: list[str]
) -> None:
    """The other arm of CLI-355 decision 7: a full login that ends non-zero without the refusal text is no refused code;
    the relay answers `login_cli_failed` and stores nothing."""

    async def check(run: Run) -> None:
        hub = SubscriptionHub(run.env.hub).install()
        first = await run.wait_bodies(1)
        assert first[0]["url"] == "https://auth.example/oauth/authorize?x=1"
        follow = await run.follow({"code": "some#code"})
        await run.settle()
        assert run.bodies(follow) == [{"step": "failed", "code": "login_cli_failed"}]
        assert (hub.puts, read) == ([], [])

    body = {"mode": "manual", "subscription_id": RECORD}
    argv = script_argv(FULL_THEN)
    run_request(store_dsn, tmp_path, "claude.login", body, check, config={"subscription_login_argv": argv})


def test_a_technical_failure_of_the_full_login_stays_login_cli_failed(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]
) -> None:
    """The login double's full login against a token endpoint that answers the code exchange with a server error (the
    auth-page double's fault ``token``): the double ends without the refusal text, so the relay answers
    `login_cli_failed`, not `code_invalid`, and stores nothing (CLI-355 follow-up)."""
    login = doubles(Scenario(fault="token"))

    async def check(run: Run) -> None:
        hub = SubscriptionHub(run.env.hub).install()
        first = await run.wait_bodies(1)
        pasted = await asyncio.to_thread(code_for, login, first[0]["url"])
        follow = await run.follow({"code": pasted})
        await run.settle()
        assert run.bodies(follow) == [{"step": "failed", "code": "login_cli_failed"}]
        assert hub.puts == []

    body = {"mode": "manual", "subscription_id": RECORD}
    run_request(store_dsn, tmp_path, "claude.login", body, check, config={"subscription_login_argv": full_argv(login)})


COLLIDING = """
import io, json, sys, urllib.error
from email.message import Message
from agent_doubles.login_cli import cli

body = json.dumps({"error": "server_error", "error_description": sys.argv[1]}).encode()


def urlopen(request, **_kwargs):
    raise urllib.error.HTTPError(request.full_url, 500, "refused", Message(), io.BytesIO(body))


argv = ["auth", "login", "--claudeai", "--auth-url", "https://127.0.0.1:9", "--seed", "s", "--prompt-delay", "0"]
sys.exit(cli.main(argv, urlopen=urlopen))
"""
"""The login double's own full login whose token endpoint answers the code exchange with a server error and the
description in the first argument (`urlopen` injected, as the double's tests do in process)."""


@pytest.mark.parametrize(
    "description",
    ["OAuth error: That code wasn't accepted", "That code wasn't accepted. It may be incomplete"],
    ids=["oauth-error", "refusal-text"],
)
def test_a_description_that_holds_a_relay_label_stays_login_cli_failed(
    store_dsn: str, tmp_path: Path, description: str
) -> None:
    """A server error whose description would match `setup_token.ERROR_LABEL`, or with the prefix the full login's
    `full_login.REFUSED_LABEL`: the double shows its own reason, so the relay answers `login_cli_failed`, not
    `code_invalid`, and stores nothing (CLI-355 follow-up)."""

    async def check(run: Run) -> None:
        hub = SubscriptionHub(run.env.hub).install()
        await run.wait_bodies(1)
        follow = await run.follow({"code": f"some-code#{codes.oauth_state('s')}"})
        await run.settle()
        assert run.bodies(follow) == [{"step": "failed", "code": "login_cli_failed"}]
        assert hub.puts == []

    body = {"mode": "manual", "subscription_id": RECORD}
    argv = script_argv(COLLIDING, description)
    run_request(store_dsn, tmp_path, "claude.login", body, check, config={"subscription_login_argv": argv})


def test_a_new_login_signs_in_with_the_address_the_record_holds_and_needs_the_profile_scope(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]
) -> None:
    login = doubles()

    async def check(run: Run) -> None:
        hub = SubscriptionHub(run.env.hub).install()
        hub.add(subscription_body(email="team@example.com", name="Team"), owner=ALICE, record_id=RECORD)
        first = await run.wait_bodies(1)
        assert "login_hint=team%40example.com" in first[0]["url"]
        follow = await run.follow({"code": await asyncio.to_thread(code_for, login, first[0]["url"])})
        await run.settle()
        assert run.bodies(follow) == [{"step": "failed", "code": "scope_missing"}]
        assert hub.puts == []  # the record stays as it was

    argv = full_argv(login, "--variant", "no-profile")
    body = {"mode": "manual", "subscription_id": RECORD}
    run_request(store_dsn, tmp_path, "claude.login", body, check, config={"subscription_login_argv": argv})


def test_a_login_by_the_id_of_the_primary_record_is_stored_as_that_record(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    login = doubles()

    async def check(run: Run, hub: SubscriptionHub) -> None:
        first = await run.wait_bodies(1)
        await provider.by_hand(run, login, first[0])
        assert (hub.served[RECORD].primary, hub.served[RECORD].record["header"]["version"]) == (True, 2)
        assert hub.opened(RECORD)["name"] == "Own"
        assert hub.puts == []  # nothing on the endpoint of the further records

    held = subscription_body("old", email=USER, name="Own")
    held_login(store_dsn, tmp_path, login, provider, held, check, primary=True, named=True)


@pytest.mark.parametrize(
    "body",
    [
        {"mode": "manual", "subscription_id": "not-a-uuid"},
        {"mode": "manual", "subscription_id": 7},
        {"mode": "manual", "name": ""},
        {"mode": "manual", "name": "a\nb"},
        {"mode": "manual", "note": "n" * 501},
        {"mode": "manual", "email": "no-at-sign"},
        {"mode": "manual", "email": 5},
        {"mode": "automatic", "email": "no-at-sign"},
        {"mode": "automatic", "email": 5},
        {"mode": "manual", "account": {"name": "Ada"}},
        {"mode": "automatic", "account": "Ada"},
        {"mode": "automatic", "account": {"name": ""}},
        {"mode": "automatic", "account": {"name": "Ada", "phone": "1"}},
        {"mode": "automatic", "account": {"name": "Ada", "consents": ["payment"]}},
        {"mode": "automatic", "account": {"name": "Ada", "consents": ["age", "age"]}},
        {"mode": "automatic", "account": {"name": "Ada", "consents": "age"}},
        {"mode": "automatic", "account": {"name": "Ada", "birth_date": "1990-13-01"}},
        {"mode": "automatic", "account": {"name": "Ada", "birth_date": 1990}},
        {"mode": "automatic", "extended": False},
        {"mode": "manual", "subscription_id": RECORD, "mailbox": BOX},
        {"mode": "automatic", "mailbox": BOX},  # only a further subscription has a mailbox of its own
        {"mode": "automatic", "subscription_id": RECORD, "mailbox": "sub@example.com"},
        {"mode": "automatic", "subscription_id": RECORD, "mailbox": {**BOX, "folder": "INBOX"}},
        {"mode": "automatic", "subscription_id": RECORD, "mailbox": {**BOX, "imap_port": "993"}},
        {
            "mode": "automatic",
            "subscription_id": RECORD,
            "mailbox": {name: value for name, value in BOX.items() if name != "email"},
        },
    ],
)
def test_malformed_subscription_fields_end_upstream_error(
    store_dsn: str, tmp_path: Path, provider: Provider, body: dict[str, object]
) -> None:
    async def check(run: Run) -> None:
        await run.settle()
        assert run.bodies() == [{"step": "failed", "code": "upstream_error"}]
        assert not run.tmp_dir.exists()

    run_request(store_dsn, tmp_path, provider.request, provider.root(**body), check)


def test_an_automatic_login_signs_in_with_the_given_address(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    login = doubles(Scenario(junk=True, fault="email_page"))

    async def check(run: Run) -> None:
        hub = SubscriptionHub(run.env.hub).install()
        bodies = await run.wait_bodies(3, seconds=60)
        assert bodies[-1]["automation"] == "failed"
        login.auth.set_scenario(Scenario())
        await provider.by_hand(run, login, bodies[-1])
        assert hub.opened(RECORD)["email"] == USER  # the relay finished it: the address the program reports

    body = provider.root(mode="automatic", subscription_id=RECORD, email="alias+2@example.com")
    opts = dataclasses.replace(FAST, page_timeout=1.5, mail_wait=1.0, mail_poll=0.2)
    run_request(
        store_dsn,
        tmp_path,
        provider.request,
        body,
        check,
        **provider.further(login),
        automation=True,
        records={"mailbox": mailbox_body(login)},
        opts=opts,
    )


@pytest.mark.parametrize("variant", [(), ("--variant", "other-account")])
def test_a_new_subscription_brings_its_mailbox_and_exists_only_once_its_login_completed(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], variant: tuple[str, ...]
) -> None:
    """ADR-1892 section 6e: no client writes the record before the login. The mailbox comes with the request, signs in
    and is stored with the login and the address the program reports; a login that fails leaves nothing behind."""
    login = doubles()
    hubs: list[SubscriptionHub] = []
    mailbox = mailbox_body(login)

    async def check(run: Run) -> None:
        await run.settle()
        run.secrets_absent(str(mailbox["imap_password"]))
        if variant:
            assert run.bodies()[-1] == {"step": "failed", "code": "token_invalid"}
            assert (hubs[0].puts, hubs[0].served) == ([], {})
            return
        assert run.bodies()[-1] == {"step": "done", "email": USER}
        stored = hubs[0].opened(RECORD)
        assert (stored["name"], stored["note"], stored["mailbox"]) == ("Ada", "team", mailbox)
        assert (stored["email"], stored["token"]) == (USER, codes.access_token(codes.DEFAULT_SEED, 1))
        assert SCHEMAS.errors("credentials/claude_subscription.json", stored) == []
        assert [opened_addresses(body) for body in hubs[0].puts] == [(USER, {})]

    body = {"mode": "automatic", "subscription_id": RECORD, "name": "Ada", "note": "team", "mailbox": mailbox}
    run_request(
        store_dsn,
        tmp_path,
        "claude.login",
        body,
        check,
        config={"subscription_login_argv": full_argv(login, *variant)},
        automation=True,
        before=lambda env: hubs.append(SubscriptionHub(env.hub).install()),
    )


def test_an_automatic_login_the_program_reports_for_another_account_is_not_stored(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    """The mailbox automation signs in with the subscription's address, the program reports another account: the
    login ends `token_invalid` and the record stays as it was."""
    login = doubles()
    hubs: list[SubscriptionHub] = []

    def install(env: Any) -> None:
        hubs.append(SubscriptionHub(env.hub).install())
        held = subscription_body(email=USER, mailbox=mailbox_body(login))
        hubs[0].add(held, owner=ALICE, kind=provider.record, record_id=RECORD)

    async def check(run: Run) -> None:
        await run.settle()
        assert run.bodies()[-1] == {"step": "failed", "code": "token_invalid"}
        assert "token" in login.auth.state()["milestones"]  # the automation signed in and the program finished
        assert hubs[0].puts == []
        assert "automation_failed" not in run.env.log()

    run_request(
        store_dsn,
        tmp_path,
        provider.request,
        provider.root(mode="automatic", subscription_id=RECORD),
        check,
        **provider.further(login, "--variant", "other-account"),
        automation=True,
        before=install,
    )


GENERAL = "general@example.test"
"""The address of the owner's general mailbox: another account than the record's."""
TARGETS = pytest.mark.parametrize(
    ("provider", "named"),
    [(FIRST, True), (FIRST, False), (SECOND, True), (SECOND, False)],
    ids=["first-by-id", "first-primary", "second-by-id", "second-primary"],
)
"""The record a login is for: by its ID, or the owner's primary one, which a login without an ID names."""


def automatic(
    store_dsn: str,
    tmp_path: Path,
    login: Login,
    provider: Provider,
    held: dict[str, Any],
    *,
    check: Callable[[Run, SubscriptionHub], Any],
    named: bool = True,
    **options: Any,
) -> None:
    """An automatic login over the record `held` (by its ID, or without it the primary one) of an owner whose general
    mailbox is of `GENERAL`."""
    login.mail.add_account(GENERAL, "mailbox-password")
    hubs: list[SubscriptionHub] = []

    def install(env: Env) -> None:
        hubs.append(SubscriptionHub(env.hub).install())
        hubs[0].add(held, owner=ALICE, kind=provider.record, primary=not named, record_id=RECORD)

    async def settled(run: Run) -> None:
        await run.settle()
        await check(run, hubs[0])

    by_id = {"subscription_id": RECORD} if named else {}
    run_request(
        store_dsn,
        tmp_path,
        provider.request,
        provider.root(mode="automatic", extended=True, **by_id, **options),
        settled,
        **(provider.further(login) if named else provider.primary(login)),
        automation=True,
        records={"mailbox": {**mailbox_body(login), "imap_user": GENERAL, "email": GENERAL}},
        before=install,
    )


@TARGETS
def test_an_automatic_login_takes_the_mailbox_and_the_address_of_the_record(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider, named: bool
) -> None:
    """Two mailboxes with two addresses: the general one would log another account in over the record."""
    login = doubles()
    own = mailbox_body(login)

    async def check(run: Run, hub: SubscriptionHub) -> None:
        assert run.bodies()[-1] == {"step": "done", "email": USER}
        stored = hub.opened(RECORD)
        assert (stored["email"], stored["mailbox"]) == (USER, own)
        assert stored["token"] == provider.tokens()["token"]

    held = subscription_body(email=USER, mailbox=own)
    automatic(store_dsn, tmp_path, login, provider, held, check=check, named=named)


@TARGETS
def test_the_general_mailbox_never_logs_in_over_an_unknown_account(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider, named: bool
) -> None:
    login = doubles()

    async def check(run: Run, hub: SubscriptionHub) -> None:
        assert run.bodies() == [{"step": "failed", "code": "credential_missing"}]
        assert "runner.login account_unknown" in run.env.log()
        assert login.auth.state()["milestones"] == []  # nothing was started
        assert hub.served[RECORD].record["header"]["version"] == 1

    automatic(store_dsn, tmp_path, login, provider, subscription_body(email=None), check=check, named=named)


@TARGETS
def test_a_person_who_names_the_address_may_change_the_account(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider, named: bool
) -> None:
    login = doubles()

    async def check(run: Run, hub: SubscriptionHub) -> None:
        assert run.bodies()[-1] == {"step": "done", "email": GENERAL}
        assert hub.opened(RECORD)["email"] == GENERAL

    held = subscription_body(email="former@example.test")
    automatic(store_dsn, tmp_path, login, provider, held, check=check, named=named, email=GENERAL)


@pytest.mark.parametrize("named", [True, False])
def test_an_automatic_login_of_another_account_id_is_not_stored(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], named: bool
) -> None:
    """The second provider's record names its account beside the address (the first one's has no such field)."""
    login = doubles()

    async def check(run: Run, hub: SubscriptionHub) -> None:
        assert run.bodies()[-1] == {"step": "failed", "code": "token_invalid"}
        assert "store_failed reason=refused code=other_account" in run.env.log()
        assert hub.served[RECORD].record["header"]["version"] == 1

    held = subscription_body(email=USER, account_id="another-account", mailbox=mailbox_body(login))
    automatic(store_dsn, tmp_path, login, SECOND, held, check=check, named=named)


@pytest.mark.parametrize("unreadable", [True, False])
def test_no_address_is_handed_on_when_the_record_cannot_be_read_or_holds_none(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], unreadable: bool
) -> None:
    login = doubles()

    async def check(run: Run) -> None:
        hub = SubscriptionHub(run.env.hub).install()
        if unreadable:
            hub.refusals[RECORD] = (503, {"error": "unavailable"})
        else:
            hub.add(subscription_body(email=None), owner=ALICE, record_id=RECORD)
        first = await run.wait_bodies(1)
        assert "login_hint" not in first[0]["url"]
        hub.refusals.clear()
        follow = await run.follow({"code": await asyncio.to_thread(code_for, login, first[0]["url"])})
        await run.settle()
        assert run.bodies(follow) == [{"step": "done"}]
        assert hub.opened(RECORD)["email"] == USER

    body = {"mode": "manual", "subscription_id": RECORD}
    run_request(store_dsn, tmp_path, "claude.login", body, check, config={"subscription_login_argv": full_argv(login)})


def _centre(box: tuple[int, ...], image: dict[str, int]) -> dict[str, float]:
    """The owner's click into the centre of `box` (left, top, width[, height]) of the picture."""
    left, top, width, height = (*box, box[-1]) if len(box) == 3 else box
    return {"x": (left + width / 2) / image["width"], "y": (top + height / 2) / image["height"]}


def test_one_answer_of_the_owner_passes_the_check_and_the_own_mailbox_finishes_the_login(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login], provider: Provider
) -> None:
    """The production shape of 2026-12-02: the e-mail page carries a Turnstile widget. The owner ticks it in the picture
    once; the solved widget blocks nothing, so the check ends there (`verify_passed kind=email`) and the automation
    sends the address itself (2026-12-22: before, the solved widget kept the page a check, the same picture came back
    after every click, and only a second click on "Continue with email" in the picture went on). The sign-in link is
    read from the subscription's own mailbox and the login is stored with its address."""
    login = doubles(Scenario(fault="turnstile", expect=("challenge_passed", "mail_sent", "signed_in", "token")))
    hubs: list[SubscriptionHub] = []

    def install(env: Any) -> None:
        hubs.append(SubscriptionHub(env.hub).install())
        held = subscription_body(email=USER, mailbox=mailbox_body(login))
        hubs[0].add(held, owner=ALICE, kind=provider.record, record_id=RECORD)

    async def check(run: Run) -> None:
        bodies = await run.wait_bodies(2, seconds=60)
        assert [body["step"] for body in bodies] == ["progress", "verify"]
        image = run.env.hub.pictures(run.root)[-1][1]["image"]  # relayed, never in a response (ADR-100, 2026-12-12)
        assert login.auth.state()["milestones"] == ["email_page"]  # the automation passes no check by itself
        await run.follow({"click": _centre(CHALLENGE_BOX, image)})  # the owner solves the widget - that is all
        await run.settle()
        done = run.bodies()
        assert [body["stage"] for body in done if body["step"] == "progress"] == [
            "browser_started",
            "verified",
            "email_entered",
            provider.mailed,
            "authorized",
        ]
        assert [body["step"] for body in done].count("verify") == 1  # one picture, one answer
        assert done[-1] == {"step": "done", "email": USER}
        state = login.auth.state()
        assert (state["done"], state["failures"]) == (True, [])
        stored = hubs[0].opened(RECORD)
        assert (stored["email"], stored["kind"]) == (USER, "oauth_login")
        assert stored["token"] == provider.tokens()["token"]
        log = run.env.log()
        assert "runner.login verify_started" in log
        assert "runner.login verify_passed kind=email" in log
        assert "automation_failed" not in log
        run.secrets_absent(stored["token"], codes.magic_token(codes.DEFAULT_SEED, 1), "mailbox-password")

    run_request(
        store_dsn,
        tmp_path,
        provider.request,
        provider.root(mode="automatic", extended=True, subscription_id=RECORD),
        check,
        **provider.further(login),
        automation=True,
        opts=dataclasses.replace(FAST, verify_settle=0.5),
        before=install,
    )


def test_a_new_record_keeps_the_mailbox_its_login_brought_along(
    store_dsn: str, tmp_path: Path, doubles: Callable[..., Login]
) -> None:
    """`mailbox` of a `program.login`: nothing is stored before the login is through, then the record with its tokens
    and its mailbox, so the platform logs it in again by itself (`login.unattended`)."""
    login = doubles(Scenario(expect=SECOND.milestones))
    hubs: list[SubscriptionHub] = []
    box = mailbox_body(login)

    async def check(run: Run) -> None:
        await run.settle()
        assert run.bodies()[-1] == {"step": "done", "email": USER}
        stored = hubs[0].opened(RECORD)
        assert stored == {**SECOND.tokens(), "email": USER, "kind": "oauth_login", "name": "Team 2", "mailbox": box}
        assert SCHEMAS.errors("credentials/openai_subscription.json", stored) == []
        assert len(hubs[0].puts) == 1
        run.secrets_absent(stored["token"], "mailbox-password")

    body = SECOND.root(mode="automatic", extended=True, subscription_id=RECORD, name="Team 2", mailbox=box)
    run_request(
        store_dsn,
        tmp_path,
        SECOND.request,
        body,
        check,
        **SECOND.further(login),
        automation=True,
        before=lambda env: hubs.append(SubscriptionHub(env.hub).install()),
    )
