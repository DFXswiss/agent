"""`credentials rotate` and the credential-key check after membership changes (stage a, 04-crypto.md sections 4.4,
5.10; the web client's job 5): when it is owed, what is re-encrypted, dropped or blocks, and the hub's rules for
`POST /v1/me/credentials/rotate` in the fake."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import credentials, credkey, ownlogins, subaddresses, subscriptions
from agent_platform.account import Account
from agent_platform.state import Home
from agent_runner.crypto.credential import new_header, open_credential, seal_credential
from agent_runner.crypto.encoding import b64u_encode, body_json, parse_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import Identity
from agent_runner.crypto.subaddress import open_owner_address
from agent_runner.crypto.wrap import unwrap_key
from agent_runner.model import operator
from agent_runner.quota import program_account
from agent_runner.subscription_kinds import BY_KIND, SUBSCRIPTIONS
from tests.platform.kind_cases import ROOT, body_of, each_kind, own_mailboxes

from .conftest import Tool, pair_user
from .fakes.subscriptions import add, state_of
from .hubfake import HubFake, User, now_ms_text
from .teams import assign, decertify, grant_platform_access, join, private_org, team, wg_create

API_KEY = {"key": "sk-test-" + "k" * 20}
GITHUB = {"token": "ghp_x", "login": "octo", "user_id": 7, "scopes": ["repo"], "created_at": "2026-01-01T00:00:00.000Z"}
MAILBOX = {"imap_host": "imap.test", "imap_port": 993, "imap_user": "u", "imap_password": "p", "email": "a@b.test"}
SUBSCRIPTION = {"token": "t", "email": None, "kind": "setup_token"}
# Test-only plaintext markers of the second program's subscription login, no real credentials. A stored row is a sealed
# record whose random parts (`ct`, `sig`, `salt`, `nonce`) are unpadded base64url (`A-Za-z0-9-_`); each marker holds
# `.`, `~` and `:`, which are outside that alphabet, so it can never appear in them by chance, and the rest of the row
# is fixed text that does not hold it. A two-character marker such as "t2" appeared there in about one run of 18.
STORED_TOKEN = "test-only.stored~subscription:marker-0001"
REFUSED_TOKEN = "test-only.refused~subscription:marker-0002"
REFUSED_KEY = "has space"


def _token(claims: Any) -> str:
    """A token with these claims, as the second program's login gives one; nothing verifies its signature."""
    return f"h.{b64u_encode(json.dumps(claims).encode())}.s"


NAMING_TOKEN = _token(
    {
        program_account.PROFILE_CLAIM: {"email": "seat@example.com"},
        program_account.AUTH_CLAIM: {"chatgpt_account_id": "test-account-1"},
    }
)


def seal(
    hub: HubFake,
    user: User,
    kind: str,
    body: object,
    *,
    author: str | None = None,
    signer: Identity | None = None,
    epoch: int = 1,
    key: bytes | None = None,
    ts: str | None = None,
    record_id: str | None = None,
) -> None:
    """A stored record of `user` (by default written by the user under `CK_1`, now)."""
    signed = ts or now_ms_text()
    named = record_id or uuid7()
    header = new_header(id=named, owner=user.id, kind=kind, version=1, epoch=epoch, author=author or user.id, ts=signed)
    record = seal_credential(key or user.cred_keys[1], header, body_json(body), (signer or user.identity).sig)
    hub.credentials[(user.id, kind)] = {"record": record, "version": 1}


def primary_body(kind: str) -> dict[str, Any]:
    """A login of the provider with its own mailbox, a name and a note, as the user's primary record of either kind may
    hold them."""
    body = {**body_of(kind), **body_of(kind, "own-mailbox"), "name": "Mine", "note": "for my sessions"}
    assert credentials.valid_body(kind, body)
    return body


def _fields(kind: str) -> set[str]:
    schema = json.loads((ROOT / "contracts/credentials" / f"{kind}.json").read_text(encoding="utf-8"))
    return {name for form in schema.get("anyOf", [schema]) for name in form["properties"]}


FIELDS = {entry.kind: _fields(entry.kind) for entry in SUBSCRIPTIONS}
"""Every field the contract of a kind of subscription names."""


def key_of(hub: HubFake, user: User, epoch: int) -> bytes:
    """The user's `CK` of `epoch` from its self-wrap."""
    own = next(
        w
        for w in hub.wraps
        if (w["scope"], w["scope_id"], w["epoch"], w["recipient_id"]) == ("cred", user.id, epoch, user.id)
    )
    return unwrap_key(
        user.identity.kem, scope="cred", scope_id=user.id, epoch=epoch, recipient=user.id, wrap=own["wrap"]
    )


def holders(hub: HubFake, epoch: int, devices: list[str]) -> None:
    """`GET /v1/me` names `devices` as holders of `CK_epoch`."""
    original = hub.r_me
    hub.override(
        "r_me", lambda r, b: (200, {**original(r, b)[1], "cred_holders": {"epoch": epoch, "devices": devices}})
    )


@pytest.mark.parametrize(
    ("kind", "body", "valid"),
    [
        ("anthropic_api_key", API_KEY, True),
        ("anthropic_api_key", {"key": "has space"}, False),
        ("anthropic_api_key", {"key": "k", "x": 1}, False),
        ("anthropic_api_key", ["key"], False),
        ("github", GITHUB, True),
        ("github", {**GITHUB, "login": "bad login"}, False),
        ("github", {**GITHUB, "user_id": 0}, False),
        ("github", {**GITHUB, "user_id": True}, False),
        ("github", {**GITHUB, "scopes": "repo"}, False),
        ("github", {**GITHUB, "scopes": ["Repo"]}, False),
        ("github", {**GITHUB, "created_at": "yesterday"}, False),
        ("github", {**GITHUB, "extra": 1}, False),
        ("mailbox", MAILBOX, True),
        ("mailbox", {**MAILBOX, "imap_port": 0}, False),
        ("mailbox", {**MAILBOX, "imap_password": ""}, False),
        ("mailbox", {**MAILBOX, "email": "no-at"}, False),
        ("mailbox", {**MAILBOX, "email": "a" * 250 + "@b.test"}, False),
        ("mailbox", {**MAILBOX, "imap_host": "bad host"}, False),
        ("claude_subscription", SUBSCRIPTION, True),
        ("claude_subscription", {"token": "t", "email": "a@b.test", "kind": "login_token"}, True),
        (
            "claude_subscription",
            {**SUBSCRIPTION, "kind": "login_token", "expires_at": "2026-01-01T00:00:00.000Z"},
            True,
        ),
        ("claude_subscription", {**SUBSCRIPTION, "expires_at": "x"}, False),
        ("claude_subscription", {**SUBSCRIPTION, "kind": "other"}, False),
        ("claude_subscription", {**SUBSCRIPTION, "email": "x"}, False),
        ("claude_subscription", {"token": "t", "kind": "setup_token"}, False),
        ("claude_subscription", {**SUBSCRIPTION, "extra": 1}, False),
        # a full login of a device, its record after a refused renewal, and the owner's words for it
        ("claude_subscription", {**SUBSCRIPTION, "kind": "oauth_login", "refresh_token": "r"}, True),
        ("claude_subscription", {"email": None, "kind": "oauth_login", "relogin": "renewal_refused"}, True),
        ("claude_subscription", {**SUBSCRIPTION, "name": "Mine", "note": "n", "mailbox": MAILBOX}, True),
        ("claude_subscription", {**SUBSCRIPTION, "mailbox": {**MAILBOX, "imap_port": 0}}, False),
        # the second agent program's records under `CK` (the owner decision of 2026-12-14)
        ("openai_api_key", API_KEY, True),
        ("openai_api_key", {"key": "has space"}, False),
        ("openai_subscription", {"token": "t"}, True),
        ("openai_subscription", {"token": "t", "expires_at": "2026-01-01T00:00:00.000Z"}, True),
        ("openai_subscription", {"token": "t", "expires_at": "x"}, False),
        ("openai_subscription", SUBSCRIPTION, False),  # never the first program's form
        ("openai_subscription", {"token": "has space"}, False),
        ("openai_subscription", {}, False),
        # the program's device-code login of a device, and its record after a refused renewal (no token)
        (
            "openai_subscription",
            {
                "token": "t",
                "refresh_token": "r",
                "account_id": "acc-1",
                "expires_at": "2026-01-01T00:00:00.000Z",
                "kind": "oauth_login",
            },
            True,
        ),
        ("openai_subscription", {"account_id": "acc-1", "kind": "oauth_login", "relogin": "renewal_refused"}, True),
        ("openai_subscription", {"kind": "oauth_login"}, False),
        ("openai_subscription", {"token": "t", "account_id": "a b"}, False),
        ("openai_subscription", {"token": "t", "kind": "setup_token"}, False),
    ],
)
def test_bodies(kind: str, body: object, valid: bool) -> None:
    assert credentials.valid_body(kind, body) is valid


def test_the_second_programs_credentials_are_records_under_ck(tool: Tool, hub: HubFake, account: User) -> None:
    """`credentials set-api-key --family openai` and `credentials set-subscription --family openai` store the second
    agent program's records sealed under the owner's `CK`, exactly like the first program's API key (the owner
    decision of 2026-12-14); a token out of form stores nothing."""
    key = "test-program-key-" + "q" * 20
    assert tool.run("credentials", "set-api-key", "--family", "openai", stdin=key)[1]["kind"] == "openai_api_key"
    row = hub.credentials[(account.id, "openai_api_key")]
    assert parse_json(open_credential(account.cred_keys[1], row["record"], account.identity.sig_public())) == {
        "key": key
    }
    assert (account.id, "anthropic_api_key") not in hub.credentials
    code, answer = tool.run(
        "credentials",
        "set-subscription",
        "--family",
        "openai",
        "--expires-at",
        "2026-12-31T12:00:00.000Z",
        "--email",
        "gpt@example.com",
        stdin=STORED_TOKEN,
    )
    assert (code, answer["kind"]) == (0, "openai_subscription")
    login_body = {"token": STORED_TOKEN, "expires_at": "2026-12-31T12:00:00.000Z", "email": "gpt@example.com"}
    sent = hub.addresses[(account.id, "openai_subscription")]["address"]
    record_id = hub.credentials[(account.id, "openai_subscription")]["record"]["header"]["id"]
    address = open_owner_address(
        account.cred_keys[1], owner_id=account.id, epoch=1, record_id=record_id, sealed=sent["sealed"]
    )
    assert address == "gpt@example.com"
    row = hub.credentials[(account.id, "openai_subscription")]
    assert parse_json(open_credential(account.cred_keys[1], row["record"], account.identity.sig_public())) == login_body
    # `credentials list` shows of the login its address, why that is not one of the token (which names none that can be
    # read here), where it comes from and its expiry, never the token
    code, listing = tool.run("credentials", "list")
    assert code == 0, listing
    listed = {row["kind"]: row for row in listing["credentials"]}
    assert set(listed) == {"openai_api_key", "openai_subscription"}
    login = listed["openai_subscription"]
    assert login["status"] == "verified"
    shown = {name: login[name] for name in set(login) - {"kind", "version", "epoch", "updated_at", "status", "author"}}
    assert shown == {
        "email": "gpt@example.com",
        "address_fallback": "token_unreadable",
        "origin": "pasted_token",
        "expires_at": "2026-12-31T12:00:00.000Z",
    }
    assert STORED_TOKEN not in json.dumps(listing)

    def stored() -> dict[str, str]:
        return {kind: json.dumps(hub.credentials[(account.id, kind)], sort_keys=True) for kind in listed}

    before = stored()
    # a login with an expiry out of form and a key out of form are refused and store nothing: both rows stay byte for
    # byte as they were, the login still opens to its first body, and no refused plaintext is in a row or the listing
    code, _ = tool.run(
        "credentials", "set-subscription", "--family", "openai", "--expires-at", "x", stdin=REFUSED_TOKEN
    )
    assert code != 0
    # a token that names no address needs `--email`, else nothing is sent (ADR-1892 section 6e)
    for argv, reason in (((), "email_required"), (("--email", "nobody"), "email")):
        code, answer = tool.run("credentials", "set-subscription", "--family", "openai", *argv, stdin=REFUSED_TOKEN)
        assert (code, answer["error"], answer["reason"]) == (1, "invalid_argument", reason)
    code, _ = tool.run("credentials", "set-api-key", "--family", "openai", stdin=REFUSED_KEY)
    assert code != 0
    assert stored() == before
    row = hub.credentials[(account.id, "openai_subscription")]
    assert parse_json(open_credential(account.cred_keys[1], row["record"], account.identity.sig_public())) == login_body
    code, after = tool.run("credentials", "list")
    assert (code, after) == (0, listing)
    for text in (*stored().values(), json.dumps(after)):
        assert REFUSED_TOKEN not in text
        assert REFUSED_KEY not in text


@each_kind()
def test_a_token_entered_by_hand_is_the_primary_login(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """`credentials set-subscription --family <provider>` for every provider: a token that names no address needs
    `--email`, else nothing is sent (ADR-1892 section 6e), and the stored one replaces the login under its ID."""
    family = BY_KIND[subscription_kind].family
    argv = ("credentials", "set-subscription", "--family", family)
    for named, reason in (((), "email_required"), (("--email", "nobody"), "email")):
        code, refused = tool.run(*argv, *named, stdin=STORED_TOKEN)
        assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", reason)
    named = ("--email", "seat@example.com")
    assert tool.run(*argv, *named, stdin="has space")[1]["error"] == "invalid_argument"
    assert hub.credentials == {}
    code, answer = tool.run(*argv, *named, stdin=STORED_TOKEN)
    assert (code, answer["kind"], answer["stored"], answer["version"]) == (0, subscription_kind, True, 1), answer
    record = hub.credentials[(account.id, subscription_kind)]["record"]
    body = parse_json(open_credential(account.cred_keys[1], record, account.identity.sig_public()))
    assert isinstance(body, dict)
    assert (body["token"], body["email"], "expires_at" in body) == (STORED_TOKEN, "seat@example.com", False)
    assert credentials.valid_body(subscription_kind, body)
    again = tool.run(*argv, *named, stdin=STORED_TOKEN + "b")[1]
    assert again["version"] == 2
    assert hub.credentials[(account.id, subscription_kind)]["record"]["header"]["id"] == record["header"]["id"]
    assert STORED_TOKEN not in json.dumps([answer, again])


def enter(tool: Tool, kind: str) -> tuple[int, dict[str, Any]]:
    """`credentials set-subscription` with `STORED_TOKEN` for the provider of `kind`."""
    argv = ("credentials", "set-subscription", "--family", BY_KIND[kind].family, "--email", "seat@example.com")
    code, answer = tool.run(*argv, stdin=STORED_TOKEN)
    assert STORED_TOKEN not in json.dumps(answer)
    return code, answer


def primary_of(hub: HubFake, user: User, kind: str) -> dict[str, Any]:
    """The body of the user's primary record of `kind`, written by the user."""
    record = hub.credentials[(user.id, kind)]["record"]
    body = parse_json(open_credential(user.cred_keys[1], record, user.identity.sig_public()))
    assert isinstance(body, dict)
    return body


def login_with(kind: str, **words: Any) -> dict[str, Any]:
    """A login of the provider with exactly `words` of what a new one keeps."""
    return {**{name: value for name, value in body_of(kind).items() if name not in credentials.KEPT}, **words}


def told(hub: HubFake, user: User, kind: str, *, own: bool, version: int = 2) -> dict[str, Any]:
    """The whole answer to a token entered by hand whose record serves the own sessions (`own`) or not, the same for
    every provider but for its kind. A token over the login of `login_with`, which renews itself, says that it replaced
    one; a first version replaced none."""
    record_id = hub.credentials[(user.id, kind)]["record"]["header"]["id"]
    serves = {"use": "own_sessions", "next": f"agent-platform subscriptions use --id {record_id} --org <org_id>"}
    left_out = {"own_sessions": False, "next": credentials.CHOOSE_USE}
    said = {"stored": True, "version": version, "kind": kind, "subscription_id": record_id, "email": "seat@example.com"}
    replaced = {"replaced": "oauth_login"} if version > 1 else {}
    return {"ok": True, **said, **replaced, **(serves if own else left_out)}


OTHERS = {"pool": False, "orgs": ["01930001-0000-7000-8000-0000000000aa"]}
NOBODY: dict[str, Any] = {"pool": False, "orgs": []}
KEPT_WORDS: dict[str, dict[str, Any]] = {
    # what the stored login holds beside its token; "own" stands for the user
    "nothing": {},
    "own": {"use": {"pool": False, "orgs": ["own"]}},
    "others": {"use": OTHERS},
    "pool": {"use": {"pool": True, "orgs": []}},
    "nobody": {"use": NOBODY},
    "name": {"name": "Seat"},
    "note": {"note": "reviews"},
    "mailbox": {"mailbox": MAILBOX},
    "named-own": {"name": "Seat", "note": "reviews", "mailbox": MAILBOX, "use": {"pool": False, "orgs": ["own"]}},
    "named-nobody": {"name": "Seat", "use": NOBODY},
}


@each_kind()
@pytest.mark.parametrize("due", [False, True], ids=["whole", "address-due"])
@pytest.mark.parametrize("case", KEPT_WORDS)
def test_a_token_entered_by_hand_keeps_and_names_whom_the_login_serves(  # noqa: PLR0917 - the cases
    tool: Tool,
    hub: HubFake,
    account: User,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    due: bool,
    subscription_kind: str,
) -> None:
    """The token takes over the name, the note, the use and the mailbox of the login it replaces and serves whom that
    one served (`operator.serves_owner`). One with a name or a note that serves the owner says it with a use from now
    on. One that serves nobody without a use stays without, so it serves the organization it moves to; one with neither
    words nor a use stays without as well, so an older runner does not take it for a further one.
    The answer has one shape for every provider, also when only the address is still due for an organization, whose
    `next` stays the command that stores it."""
    words = json.loads(json.dumps(KEPT_WORDS[case]).replace('"own"', json.dumps(account.id)))
    acme = team(tool, "Acme")
    held = login_with(subscription_kind, **words)
    seal(hub, account, subscription_kind, held)
    serves = operator.serves_owner(account.id, subscription_kind, held)
    key = subaddresses.Opener.key
    if due:
        monkeypatch.setattr(
            subaddresses.Opener, "key", lambda opener, org, epoch: None if org == acme else key(opener, org, epoch)
        )
    code, answer = enter(tool, subscription_kind)
    body = primary_of(hub, account, subscription_kind)
    if "use" not in words and {"name", "note"} & set(words) and serves:
        words["use"] = {"pool": False, "orgs": [account.id]}
    assert {name: body[name] for name in credentials.KEPT if name in body} == words
    assert body["token"] == STORED_TOKEN
    assert credentials.valid_body(subscription_kind, body)
    assert operator.serves_owner(account.id, subscription_kind, body) is serves
    expected = told(hub, account, subscription_kind, own=serves)
    if not due:
        assert (code, answer) == (0, expected)
        return
    assert (code, answer["reason"]) == (1, "addresses_incomplete")
    assert [item["orgs"] for item in answer["addresses_incomplete"]] == [[acme]]
    assert "subscriptions addresses" in answer["next"]
    same = {name: value for name, value in expected.items() if name not in {"ok", "next"}}
    assert {name: answer[name] for name in same} == same
    assert ("use" in answer, "own_sessions" in answer) == (serves, not serves)


@each_kind()
@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("after", ["unreadable", "replaced"])
def test_the_answer_is_about_the_login_that_was_sealed(  # noqa: PLR0917 - the cases
    tool: Tool, hub: HubFake, account: User, after: str, own: bool, subscription_kind: str
) -> None:
    """Review 2 of #4294: after the write no read decides the answer. It is the same when the record cannot be read any
    more and when another login, for whom the opposite holds, took its place at once."""
    uses = {True: {"pool": False, "orgs": [account.id]}, False: NOBODY}
    seal(hub, account, subscription_kind, login_with(subscription_kind, use=uses[own]))
    stored: list[dict[str, Any]] = []
    write = hub.r_credential_put
    path = f"/v1/me/credentials/{subscription_kind}"

    def put(request: Any, body: Any, kind: str) -> tuple[int, Any]:
        status, answer = write(request, body, kind)
        assert status == 200, answer
        stored.append(told(hub, account, kind, own=own))
        if after == "replaced":
            seal(hub, account, kind, login_with(kind, use=uses[not own]))
        else:
            hub.hooks[("GET", path)] = lambda _body, _request: (503, {"error": "unavailable"})
        return status, answer

    hub.override("r_credential_put", put)
    assert enter(tool, subscription_kind) == (0, stored[0])
    reads = [(request.method, request.path) for request in hub.requests]
    assert ("GET", path) not in reads[reads.index(("PUT", path)) :]


@each_kind()
@pytest.mark.parametrize("own", [True, False])
def test_the_answer_is_about_the_last_attempt_after_a_conflict(
    tool: Tool, hub: HubFake, account: User, own: bool, subscription_kind: str
) -> None:
    """The owner changes the use between the read and the write: the first attempt is refused, and the second one keeps
    the new use, seals it and names it."""
    uses = {True: {"pool": False, "orgs": [account.id]}, False: NOBODY}
    held = login_with(subscription_kind, use=uses[not own])
    seal(hub, account, subscription_kind, held)
    slot = (account.id, subscription_kind)
    record_id = hub.credentials[slot]["record"]["header"]["id"]
    attempts: list[Any] = []

    def conflict(body: Any, _request: Any) -> tuple[int, Any] | None:
        attempts.append(body)
        if len(attempts) > 1:
            return None
        header = new_header(
            id=record_id,
            owner=account.id,
            kind=subscription_kind,
            version=2,
            epoch=1,
            author=account.id,
            ts=now_ms_text(),
        )
        changed = body_json({**held, "use": uses[own]})
        record = seal_credential(account.cred_keys[1], header, changed, account.identity.sig)
        hub.credentials[slot] = {"record": record, "version": 2}
        return 409, {"error": "version_conflict"}

    hub.hooks[("PUT", f"/v1/me/credentials/{subscription_kind}")] = conflict
    assert enter(tool, subscription_kind) == (0, told(hub, account, subscription_kind, own=own, version=3))
    assert len(attempts) == 2
    assert primary_of(hub, account, subscription_kind)["use"] == uses[own]


# --- without a primary record: the own further record of the same account (`agent_platform.ownlogins`) ---


def pasted(
    kind: str, mark: str = "new", *, email: str = "seat@example.com", seat: str = "test-account-1"
) -> dict[str, Any]:
    """A login as a token entered by hand is sealed; the second program's token names the address and the account ID."""
    if kind == "claude_subscription":
        return {"token": f"pasted-{mark}", "email": email, "kind": "setup_token"}
    profile, auth = {"email": email}, {"chatgpt_account_id": seat}
    return {"token": _token({program_account.PROFILE_CLAIM: profile, program_account.AUTH_CLAIM: auth, "jti": mark})}


def full_login(kind: str) -> dict[str, Any]:
    """A login that renews itself, of the account of `pasted`."""
    login = login_with(kind)
    named = {"account_id": "test-account-1"} if "account_id" in login else {}
    return {**login, "token": "full-login", "email": "seat@example.com", **named}


def further(hub: HubFake, user: User, kind: str, body: dict[str, Any], *, owner: str | None = None) -> str:
    """A record beside the primary one, of the user or of `owner`: its ID."""
    seal(hub, user, kind, body)
    return add(hub, owner or user.id, hub.credentials.pop((user.id, kind))["record"])


def further_body(hub: HubFake, user: User, record_id: str) -> dict[str, Any]:
    record = state_of(hub).records[record_id]["record"]
    body = parse_json(open_credential(user.cred_keys[1], record, user.identity.sig_public()))
    assert isinstance(body, dict)
    return body


def version_of(hub: HubFake, record_id: str) -> int:
    return int(state_of(hub).records[record_id]["record"]["header"]["version"])


def paste(tool: Tool, kind: str, token: str) -> tuple[int, dict[str, Any]]:
    argv = ("credentials", "set-subscription", "--family", BY_KIND[kind].family, "--email", "seat@example.com")
    code, answer = tool.run(*argv, stdin=token)
    assert token not in json.dumps(answer)
    return code, answer


@each_kind()
@pytest.mark.parametrize("case", ["nothing", "others", "name", "named-nobody", "mailbox"])
def test_a_token_entered_by_hand_goes_into_the_own_record_of_its_account(
    tool: Tool, hub: HubFake, account: User, case: str, subscription_kind: str
) -> None:
    """Without a primary record: the further record of the account takes the token by its ID, keeps what its owner set
    and gets no use nobody chose; the answer names it. An account that is an organization's subscription as well is no
    duplicate there."""
    words, new = KEPT_WORDS[case], pasted(subscription_kind)
    other = further(hub, account, subscription_kind, pasted(subscription_kind, "other", email="other@example.com"))
    held = further(hub, account, subscription_kind, {**pasted(subscription_kind, "old"), **words})
    ref = program_account.ref_of(new)
    if ref is not None:
        hub.org_accounts.add(ref)
    code, answer = paste(tool, subscription_kind, new["token"])
    said = {"stored": True, "version": 2, "kind": subscription_kind, "email": "seat@example.com"}
    expected = {**said, **credentials.whom(held, words.get("use", NOBODY))}
    assert (code, answer | expected) == (0, answer), answer
    # its use leaves the own sessions out: what releases it to them comes before the command for an organization
    assert (answer["own_sessions"], "replaced" in answer) == (False, False)
    assert answer["next"].startswith(credentials.OWN_USE)
    assert "--own" in answer["next"]
    assert answer["next"].endswith(f"agent-platform subscriptions use --id {held} --org <org_id>")
    assert further_body(hub, account, held) == {**new, **words}
    assert version_of(hub, other) == 1
    assert (account.id, subscription_kind) not in hub.credentials
    [put] = state_of(hub).puts
    assert not {"account_ref", "address"} & set(put)


@each_kind()
@pytest.mark.parametrize("case", ["none", "other-address", "other-account", "organization"])
def test_a_token_no_own_record_holds_becomes_the_primary_login(
    tool: Tool, hub: HubFake, account: User, case: str, subscription_kind: str
) -> None:
    """Another address, or the same one with another account ID where the token names one, is another account, and an
    organization's record is never written."""
    new, old, owner = pasted(subscription_kind), pasted(subscription_kind, "old"), None
    if case == "other-address":
        old = pasted(subscription_kind, "old", email="other@example.com")
    elif case == "other-account":
        old = pasted(subscription_kind, "old", seat="test-account-2")
    elif case == "organization":
        owner = team(tool, "Acme")
    held = None if case == "none" else further(hub, account, subscription_kind, old, owner=owner)
    code, answer = paste(tool, subscription_kind, new["token"])
    assert (code, answer["stored"]) == (0, True), answer
    if case == "other-account" and program_account.account_of(new) is None:
        assert (answer["subscription_id"], version_of(hub, str(held))) == (held, 2)  # the address alone names it
        return
    assert answer == told(hub, account, subscription_kind, own=True, version=1)
    assert primary_of(hub, account, subscription_kind) == new
    assert held is None or (answer["subscription_id"] != held and version_of(hub, held) == 1)
    assert state_of(hub).puts == []


@each_kind()
@pytest.mark.parametrize("turned", [False, True])
@pytest.mark.parametrize("case", ["same-token", "same-kind"])
def test_of_two_own_records_of_the_account_one_takes_the_token(  # noqa: PLR0917 - the cases
    tool: Tool, hub: HubFake, account: User, case: str, turned: bool, subscription_kind: str
) -> None:
    """Whatever the order of the list: the record of the same token, else the pasted one before a full login."""
    new = pasted(subscription_kind)
    chosen = new if case == "same-token" else pasted(subscription_kind, "old")
    beside = pasted(subscription_kind, "beside") if case == "same-token" else full_login(subscription_kind)
    if turned:
        left, held = (further(hub, account, subscription_kind, body) for body in (beside, chosen))
    else:
        held, left = (further(hub, account, subscription_kind, body) for body in (chosen, beside))
    code, answer = paste(tool, subscription_kind, new["token"])
    assert (code, answer["subscription_id"]) == (0, held), answer
    assert (version_of(hub, held), version_of(hub, left)) == (2, 1)
    assert further_body(hub, account, held)["token"] == new["token"]
    assert further_body(hub, account, left) == beside
    assert (account.id, subscription_kind) not in hub.credentials


ANY = "any"
PRIMARY = "primary"
SAME_ADDRESS: dict[str, tuple[list[tuple[str, str]], str, object, object]] = {
    # the further records of one address as (whose login, whose use), the new token, and the record that takes it: where
    # tokens name their account ID, and where none does. "a" and "b" are account IDs, "opaque" names none.
    "exact-before-opaque": ([("opaque", "pool"), ("b", "nobody")], "b", 1, PRIMARY),
    "exact-before-other-account": ([("a", "pool"), ("b", "nobody")], "b", 1, PRIMARY),
    "exact-and-released": ([("b", "pool"), ("opaque", "nobody")], "b", 0, PRIMARY),
    "exact-twice": ([("b", "pool"), ("b", "nobody")], "b", 1, PRIMARY),
    "opaque-pool-or-nobody": ([("opaque", "pool"), ("opaque", "nobody")], "b", PRIMARY, PRIMARY),
    "opaque-others-or-nobody": ([("opaque", "others"), ("opaque", "nobody")], "b", PRIMARY, PRIMARY),
    "opaque-own-or-nobody": ([("opaque", "own"), ("opaque", "nobody")], "opaque", PRIMARY, PRIMARY),
    "opaque-twice-alike": ([("opaque", "nobody"), ("opaque", "nobody")], "b", ANY, ANY),
    "opaque-pool": ([("opaque", "pool")], "b", PRIMARY, 0),
    "opaque-others": ([("opaque", "others")], "b", PRIMARY, 0),
    "opaque-own": ([("opaque", "own")], "b", 0, 0),
    "opaque-nobody": ([("opaque", "nobody")], "b", 0, 0),
    "both-opaque-pool": ([("opaque", "pool")], "opaque", 0, 0),
    "two-accounts": ([("a", "nobody"), ("b", "nobody")], "opaque", PRIMARY, ANY),
    "account-pool": ([("b", "pool")], "opaque", PRIMARY, 0),
    "account-nobody": ([("b", "nobody")], "opaque", 0, 0),
}


@each_kind()
@pytest.mark.parametrize("turned", [False, True])
@pytest.mark.parametrize("case", SAME_ADDRESS)
def test_the_address_alone_gives_a_login_to_nobody_new(  # noqa: PLR0917 - the cases
    tool: Tool, hub: HubFake, account: User, case: str, turned: bool, subscription_kind: str
) -> None:
    """Review 2 of #4309: the exact account comes before the address alone, which decides nothing between records of
    different accounts or uses, nor for a released record of which one side alone names the account. Then the token
    becomes the primary login, as without a further record. The order of the list changes nothing."""
    records, new, naming, nameless = SAME_ADDRESS[case]

    def login_of(whose: str, mark: str) -> dict[str, Any]:
        login = pasted(subscription_kind, mark, seat=f"test-account-{whose}")
        return login if whose != "opaque" else {**login, "token": f"opaque-{mark}", "email": "seat@example.com"}

    uses = [json.loads(json.dumps(KEPT_WORDS[use]).replace('"own"', json.dumps(account.id))) for _whose, use in records]
    bodies = [{**login_of(records[at][0], str(at)), **use} for at, use in enumerate(uses)]
    order = list(range(len(bodies)))
    ids = {at: further(hub, account, subscription_kind, bodies[at]) for at in (order[::-1] if turned else order)}
    login = login_of(new, "new")
    code, answer = paste(tool, subscription_kind, login["token"])
    assert (code, answer["stored"]) == (0, True), answer
    names = program_account.account_of(pasted(subscription_kind)) is not None
    taker = naming if names else nameless
    written = [at for at, record_id in ids.items() if version_of(hub, record_id) == 2]
    if taker == PRIMARY:
        assert (written, answer["use"]) == ([], "own_sessions")
        assert primary_of(hub, account, subscription_kind) == login
        assert answer["subscription_id"] not in ids.values()
    else:
        [at] = written
        assert taker in {ANY, at}
        assert answer["subscription_id"] == ids[at]
        assert further_body(hub, account, ids[at]) == {**login, **uses[at]}
        assert (account.id, subscription_kind) not in hub.credentials
    for at, record_id in ids.items():
        assert at in written or further_body(hub, account, record_id) == bodies[at]


@each_kind()
@pytest.mark.parametrize("turned", [False, True])
@pytest.mark.parametrize("use", ["pool", "others", "nobody"])
@pytest.mark.parametrize("case", ["alone", "same-account", "same-token"])
def test_a_released_record_needs_more_than_the_address_while_an_account_is_unknown(  # noqa: PLR0917 - the cases
    tool: Tool, hub: HubFake, account: User, case: str, use: str, turned: bool, subscription_kind: str
) -> None:
    """Review 1 of #4321, finding 3: an own record that does not open may be the one of the token, so a released one
    of the address takes it only with the same token or account ID. Only the second program's token names an account
    ID, so the same account alone is no more than the address for the first one."""
    new = pasted(subscription_kind)
    if case != "same-account":  # neither side names an account ID
        new = {**new, "token": "opaque-new", "email": "seat@example.com"}
    old = {**new, "token": "opaque-old"} if case == "alone" else new
    if case == "same-account":
        old = pasted(subscription_kind, "old")
    body = {**old, **KEPT_WORDS[use]}
    closed = pasted(subscription_kind, "closed")
    first, second = (closed, body) if turned else (body, closed)
    ids = [further(hub, account, subscription_kind, item) for item in (first, second)]
    held, shut = ids[::-1] if turned else ids
    records = state_of(hub).records
    records[shut]["record"] = {**records[shut]["record"], "sig": records[held]["record"]["sig"]}  # it does not open
    code, answer = paste(tool, subscription_kind, new["token"])
    assert (code, answer["stored"]) == (0, True), answer
    named = case == "same-token" or (case == "same-account" and program_account.account_of(new) is not None)
    if named or use == "nobody":
        assert (answer["subscription_id"], version_of(hub, held)) == (held, 2)
        assert (account.id, subscription_kind) not in hub.credentials
    else:
        assert version_of(hub, held) == 1
        assert primary_of(hub, account, subscription_kind) == new


@each_kind()
@pytest.mark.parametrize("use", ["pool", "others", "nobody"])
@pytest.mark.parametrize("beside", ["same-kind", "full-login"])
def test_a_token_a_person_enters_counts_every_login_without_an_address(  # noqa: PLR0917 - the cases
    tool: Tool, hub: HubFake, account: User, beside: str, use: str, subscription_kind: str
) -> None:
    """Whatever kind of login the record of an unknown account holds, a released one takes no token by the address
    alone; only the login that is kept up to date unasked leaves another kind out (Review 1 of #4321)."""
    new = {**pasted(subscription_kind), "token": "opaque-new", "email": "seat@example.com"}
    held = further(hub, account, subscription_kind, {**new, "token": "opaque-old", **KEPT_WORDS[use]})
    login = {**new, "token": "opaque-beside"} if beside == "same-kind" else full_login(subscription_kind)
    # it names no address, as each provider's form leaves it out
    nameless = {"email": None} if "email" in body_of(subscription_kind) else {}
    unnamed = {**{name: value for name, value in login.items() if name != "email"}, **nameless}
    other = further(hub, account, subscription_kind, unnamed)
    code, answer = paste(tool, subscription_kind, new["token"])
    assert (code, answer["stored"], version_of(hub, other)) == (0, True, 1), answer
    if use == "nobody":
        assert (answer["subscription_id"], version_of(hub, held)) == (held, 2)
        assert (account.id, subscription_kind) not in hub.credentials
    else:
        assert version_of(hub, held) == 1
        assert primary_of(hub, account, subscription_kind) == new


@each_kind()
@pytest.mark.parametrize("use", ["pool", "others", "nobody"])
@pytest.mark.parametrize("case", ["opaque", "same-account", "same-token"])
def test_an_address_nobody_proves_finds_no_record(  # noqa: PLR0917 - the cases
    tool: Tool, hub: HubFake, account: User, case: str, use: str, subscription_kind: str
) -> None:
    """Review 2 of #4350: the rule of every provider. Without the word of the provider, of the token or of the person
    for the address, only the same token or the account ID the token names finds a record, whomever that one serves."""
    new = pasted(subscription_kind)
    if case == "opaque":  # neither side names an account ID
        new = {**new, "token": "opaque-new", "email": "seat@example.com"}
    old = {"opaque": {**new, "token": "opaque-old"}, "same-account": pasted(subscription_kind, "old")}.get(case, new)
    held = further(hub, account, subscription_kind, {**old, **KEPT_WORDS[use]})
    opened = Account.open(Home.from_env(tool.env))
    try:
        logins, closed = ownlogins.own_logins(opened, subscription_kind)
    finally:
        opened.close()

    def found(*, proven: bool) -> tuple[str | None, bool]:
        login, unclear = ownlogins.holding(logins, new, "seat@example.com", closed=closed, proven=proven)
        return None if login is None else login.id, unclear

    assert found(proven=True) == (held, False)
    known = case == "same-token" or (case == "same-account" and program_account.account_of(new) is not None)
    assert found(proven=False) == ((held, False) if known else (None, True))


@each_kind()
@pytest.mark.parametrize("use", ["pool", "others", "nobody"])
@pytest.mark.parametrize("proof", [None, "verified", "typed"])
def test_an_address_nobody_proves_is_never_written_into_an_own_record(  # noqa: PLR0917 - the cases
    tool: Tool, hub: HubFake, account: User, proof: str | None, use: str, subscription_kind: str
) -> None:
    """Review 2 of #4375: the rule of every provider and of every caller. The record holds the same token and names no
    address; with the one of another account the next login of that account would take its place."""
    login = {**pasted(subscription_kind), "token": "opaque-held", "email": "seat@example.com"}
    named = "email" in body_of(subscription_kind)  # else the form of the provider leaves a missing address out
    nameless = {**{key: value for key, value in login.items() if key != "email"}, **({"email": None} if named else {})}
    before = {**nameless, **KEPT_WORDS[use]}
    held = further(hub, account, subscription_kind, before)
    opened = Account.open(Home.from_env(tool.env))
    try:
        [record], closed = ownlogins.own_logins(opened, subscription_kind)
        proofs = {} if proof is None else {proof: True}
        answer = ownlogins.into(opened, subscription_kind, record, login, **{"verified": False, **proofs})
    finally:
        opened.close()
    assert (closed, answer is not None and answer["stored"]) == ([], proof is not None)
    if proof is not None:
        assert further_body(hub, account, held) == {**login, **KEPT_WORDS[use]}
        return
    said = {"stored": False, "reason": "unchanged", "email": None, **credentials.whom(held, record.use)}
    assert (answer, state_of(hub).puts, state_of(hub).address_puts) == (said, [], [])
    # a login of that address, by the word of its token or of the person, finds no record there
    code, stored = paste(tool, subscription_kind, pasted(subscription_kind)["token"])
    assert (code, stored["stored"], stored["subscription_id"] != held) == (0, True, True), stored
    assert further_body(hub, account, held) == before


@each_kind()
@pytest.mark.parametrize("due", [False, True], ids=["whole", "address-due"])
@pytest.mark.parametrize("own", [True, False])
def test_a_full_login_alone_of_its_account_takes_the_token(  # noqa: PLR0917 - the cases
    tool: Tool,
    hub: HubFake,
    account: User,
    monkeypatch: pytest.MonkeyPatch,
    own: bool,
    due: bool,
    subscription_kind: str,
) -> None:
    """The answer names that the login it replaced renewed itself, and whom the record serves, also when an organization
    did not get the address yet."""
    acme, key = team(tool, "Acme"), subaddresses.Opener.key
    use = {"pool": False, "orgs": [account.id]} if own else OTHERS
    login = {**full_login(subscription_kind), "use": use}
    if due:
        monkeypatch.setattr(
            subaddresses.Opener, "key", lambda opener, org, epoch: None if org == acme else key(opener, org, epoch)
        )
        # the same token in a record that names no address, as each provider's form leaves it out
        nameless = {"email": None} if "email" in body_of(subscription_kind) else {}
        login = {**{name: value for name, value in login.items() if name != "email"}, "token": STORED_TOKEN, **nameless}
    held = further(hub, account, subscription_kind, login)
    token = STORED_TOKEN if due else pasted(subscription_kind)["token"]
    code, answer = paste(tool, subscription_kind, token)
    body = further_body(hub, account, held)
    assert (body["token"], body["use"], "refresh_token" in body) == (token, use, False)
    shown = {"pool": False, "own": True, "orgs": []} if own else use
    expected = {"stored": True, "version": 2, "replaced": "oauth_login", **credentials.whom(held, shown)}
    if due:
        assert (code, answer["reason"]) == (1, "addresses_incomplete")
        assert "subscriptions addresses" in answer["next"]
        expected["next"] = answer["next"]
    assert answer | expected == answer
    assert ("own_sessions" in answer, code) == (not own, int(due))


@each_kind()
@pytest.mark.parametrize("primary", [True, False])
def test_only_a_login_that_renewed_itself_is_named_as_replaced(
    tool: Tool, hub: HubFake, account: User, primary: bool, subscription_kind: str
) -> None:
    """A login the provider refused to renew holds no refresh token any more, so nothing is lost with it."""
    ended = {**full_login(subscription_kind), "relogin": "renewal_refused"}
    del ended["token"], ended["refresh_token"]
    if primary:
        seal(hub, account, subscription_kind, ended)
    else:
        further(hub, account, subscription_kind, ended)
    code, answer = paste(tool, subscription_kind, pasted(subscription_kind)["token"])
    assert (code, answer["stored"], answer["version"], "replaced" in answer) == (0, True, 2, False), answer


@each_kind()
def test_the_replaced_login_is_the_one_of_the_last_attempt(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """Another device logs in between the read and the write: the token replaced its full login, not the pasted one the
    first attempt read."""
    slot = (account.id, subscription_kind)
    seal(hub, account, subscription_kind, pasted(subscription_kind, "old"))
    record_id = hub.credentials[slot]["record"]["header"]["id"]
    attempts: list[Any] = []

    def conflict(body: Any, _request: Any) -> tuple[int, Any] | None:
        attempts.append(body)
        if len(attempts) > 1:
            return None
        header = new_header(
            id=record_id,
            owner=account.id,
            kind=subscription_kind,
            version=2,
            epoch=1,
            author=account.id,
            ts=now_ms_text(),
        )
        changed = body_json(full_login(subscription_kind))
        record = seal_credential(account.cred_keys[1], header, changed, account.identity.sig)
        hub.credentials[slot] = {"record": record, "version": 2}
        return 409, {"error": "version_conflict"}

    hub.hooks[("PUT", f"/v1/me/credentials/{subscription_kind}")] = conflict
    code, answer = paste(tool, subscription_kind, pasted(subscription_kind)["token"])
    assert (code, answer["version"], answer.get("replaced"), len(attempts)) == (0, 3, "oauth_login", 2), answer


@each_kind()
@pytest.mark.parametrize("rounds", [1, ownlogins.COMPARISONS])
def test_an_own_record_that_changes_is_compared_again(
    tool: Tool, hub: HubFake, account: User, rounds: int, subscription_kind: str
) -> None:
    """A write the hub refuses for another version is compared from the start; one that keeps changing ends with the
    conflict, and nothing is stored beside it."""
    held, new = further(hub, account, subscription_kind, pasted(subscription_kind, "old")), pasted(subscription_kind)
    state_of(hub).conflicts = 2 * rounds  # a change asks twice
    code, answer = paste(tool, subscription_kind, new["token"])
    if rounds < ownlogins.COMPARISONS:
        assert (code, answer["subscription_id"], version_of(hub, held)) == (0, held, 2), answer
    else:
        assert (code, answer["error"], answer["hub_error"]) == (1, "hub_refused", "version_conflict")
        assert version_of(hub, held) == 1
    assert (account.id, subscription_kind) not in hub.credentials


@each_kind()
@pytest.mark.parametrize("due", [False, True], ids=["whole", "address-due"])
def test_an_own_record_without_an_address_gets_the_one_given(  # noqa: PLR0917 - the cases
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, due: bool, subscription_kind: str
) -> None:
    """The same token once more, now with its address: the answer names the record and its provider, also when an
    organization did not get the address yet."""
    acme, key = team(tool, "Acme"), subaddresses.Opener.key
    if due:
        monkeypatch.setattr(
            subaddresses.Opener, "key", lambda opener, org, epoch: None if org == acme else key(opener, org, epoch)
        )
    login = {**pasted(subscription_kind), "token": STORED_TOKEN}
    nameless = {**login, "email": None} if "email" in login else login
    held = further(hub, account, subscription_kind, nameless)
    code, answer = paste(tool, subscription_kind, STORED_TOKEN)
    assert further_body(hub, account, held) == {**login, "email": "seat@example.com"}
    named = {"stored": True, "version": 2, "kind": subscription_kind, "email": "seat@example.com", "use": NOBODY}
    assert answer | {**named, "subscription_id": held} == answer
    assert (code, answer.get("reason")) == ((1, "addresses_incomplete") if due else (0, None))
    assert (account.id, subscription_kind) not in hub.credentials


def test_a_token_that_names_no_expiry_takes_none(tool: Tool, hub: HubFake, account: User) -> None:
    argv = ("credentials", "set-subscription", "--family", "claude", "--email", "seat@example.com")
    code, refused = tool.run(*argv, "--expires-at", "2026-12-31T12:00:00.000Z", stdin=STORED_TOKEN)
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "token_expiry")
    assert "without `--expires-at`" in refused["next"]
    assert hub.credentials == {}


@pytest.mark.parametrize("token", [None, STORED_TOKEN])
def test_a_pasted_login_names_its_account(tool: Tool, hub: HubFake, account: User, token: str | None) -> None:
    """The hub refuses a login of the second program whose account a subscription of the user's organization holds, as
    it does for the first program; a token that names no account is stored without one (`account_ref`)."""
    pasted = NAMING_TOKEN if token is None else token
    ref = program_account.ref_of({"token": pasted})
    assert (ref is None) is (token is not None)
    # one that names no address needs `--email` (ADR-1892 section 6e), which names no account
    named = () if token is None else ("--email", "seat@example.com")
    argv = ("credentials", "set-subscription", "--family", "openai", *named)
    assert tool.run(*argv, stdin=pasted)[0] == 0
    assert hub.account_refs[(account.id, "openai_subscription")] == ref
    if ref is not None:
        before = hub.credentials[(account.id, "openai_subscription")]
        hub.org_accounts.add(ref)
        refused = tool.run(*argv, stdin=pasted)[1]
        assert refused["error"] == "subscription_duplicate_account"
        assert hub.credentials[(account.id, "openai_subscription")] == before


def test_an_older_hub_stores_the_pasted_login_without_its_account(tool: Tool, hub: HubFake, account: User) -> None:
    """A hub from before 2026-12-27 takes `account_ref` for the first program alone (`params_invalid`)."""
    sent: list[Any] = []

    def older(body: Any, _request: Any) -> tuple[int, Any] | None:
        sent.append(body)
        return (400, {"error": "params_invalid"}) if "account_ref" in body else None

    hub.hooks[("PUT", "/v1/me/credentials/openai_subscription")] = older
    argv = ("credentials", "set-subscription", "--family", "openai")
    assert tool.run(*argv, stdin=NAMING_TOKEN)[0] == 0
    assert ["account_ref" in body for body in sent] == [True, False]
    assert (account.id, "openai_subscription") in hub.credentials
    # any other refusal is passed on after one request
    sent.clear()

    def refusing(body: Any, _request: Any) -> tuple[int, Any]:
        sent.append(body)
        return 403, {"error": "forbidden"}

    hub.hooks[("PUT", "/v1/me/credentials/openai_subscription")] = refusing
    assert tool.run(*argv, stdin=NAMING_TOKEN)[1]["hub_error"] == "forbidden"
    assert len(sent) == 1


def test_rotation_owed() -> None:
    now = datetime.now(UTC)

    def lost(at: datetime) -> list[credkey.Loss]:
        return [credkey.Loss(at, "d at")]

    assert credkey.rotation_owed([], None, now) is False
    assert credkey.rotation_owed(lost(now), None, now) is True
    assert credkey.rotation_owed(lost(now - timedelta(days=1)), now + timedelta(hours=1), now) is True
    assert credkey.rotation_owed(lost(now - timedelta(days=1)), now, now) is False
    assert credkey.rotation_owed(lost(now - timedelta(seconds=10)), now, now) is True
    # a loss a rotation handled is not owed again (even within the margin)
    assert credkey.rotation_owed(lost(now - timedelta(seconds=10)), now, now, ["d at"]) is False


def test_every_replaced_agent_handled_is_kept() -> None:
    """`resigned_for` has no cap: a replaced agent stays in the logs, so one dropped would be owed at every command."""
    saved: list[dict[str, Any]] = []
    account: Any = SimpleNamespace(state={"resigned_for": ["a0", 7]}, home=SimpleNamespace(save=saved.append))
    agents = [f"a{n}" for n in range(credkey.HANDLED_MAX + 10)]
    credkey.remember_resigned(account, agents)
    assert credkey.resigned_for(account) == agents
    assert saved == [account.state]
    account.state["resigned_for"] = "x"
    assert credkey.resigned_for(account) == []


@each_kind()
def test_the_list_shows_the_login_of_either_program_alike(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """A full login with a mailbox of its own, a name and a note opens, and is shown by its address, origin and expiry
    without a secret; one that ended keeps its address."""
    login = {**primary_body(subscription_kind), "email": "mine@example.com", "expires_at": "2026-12-31T12:00:00.000Z"}
    seal(hub, account, subscription_kind, login)
    code, listing = tool.run("credentials", "list")
    assert code == 0, listing
    [row] = listing["credentials"]
    assert (row["kind"], row["status"]) == (subscription_kind, "verified")
    assert (row["email"], row["origin"], row["expires_at"]) == ("mine@example.com", "oauth_login", login["expires_at"])
    for secret in (login["token"], login["refresh_token"], login["mailbox"]["imap_password"]):
        assert secret not in json.dumps(listing)
    ended = {name: value for name, value in login.items() if name not in {"token", "refresh_token", "expires_at"}}
    seal(hub, account, subscription_kind, {**ended, "relogin": "renewal_refused"})
    [row] = tool.run("credentials", "list")[1]["credentials"]
    assert (row["status"], row["email"], row["expires_at"]) == ("verified", "mine@example.com", None)


@each_kind()
def test_force_rotates_and_reencrypts(tool: Tool, hub: HubFake, account: User, subscription_kind: str) -> None:
    login = primary_body(subscription_kind)
    seal(hub, account, "anthropic_api_key", API_KEY)
    seal(hub, account, subscription_kind, login)
    seal(hub, account, "mailbox", MAILBOX)
    not_owed = {"ok": True, "status": "not_owed", "lost_devices": [], "vault_resealed": 0}
    assert tool.run("credentials", "rotate")[1] == not_owed
    code, rotated = tool.run("credentials", "rotate", "--force")
    assert code == 0, rotated
    assert (rotated["status"], rotated["epoch"], rotated["records"], rotated["recipients"]) == ("rotated", 2, 3, 1)
    assert account.cred_epoch == 2
    key = key_of(hub, account, 2)
    for kind, body in (("anthropic_api_key", API_KEY), (subscription_kind, login), ("mailbox", MAILBOX)):
        row = hub.credentials[(account.id, kind)]
        assert (row["version"], row["record"]["header"]["epoch"]) == (2, 2)
        assert parse_json(open_credential(key, row["record"], account.identity.sig_public())) == body
    assert "k" * 20 not in json.dumps(rotated)
    # the tool now writes under the new key
    assert tool.run("credentials", "set-api-key", stdin="sk-new-key")[1]["stored"] is True
    assert hub.credentials[(account.id, "anthropic_api_key")]["record"]["header"]["epoch"] == 2


@each_kind()
def test_the_rotation_signs_no_subscription_before_the_version_it_replaces(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """Review 1 of #4265: a subscription of a clock that ran ahead keeps its time; every other kind has the own one."""
    ahead, past = "2999-01-01T00:00:00.000Z", "2026-01-01T00:00:00.000Z"
    login = primary_body(subscription_kind)

    def signed(kind: str) -> tuple[int, str]:
        header = hub.credentials[(account.id, kind)]["record"]["header"]
        return header["version"], header["ts"]

    seal(hub, account, subscription_kind, login, ts=ahead)
    seal(hub, account, "mailbox", MAILBOX, ts=ahead)
    code, rotated = tool.run("credentials", "rotate", "--force")
    assert (code, rotated["status"], rotated["records"]) == (0, "rotated", 2), rotated
    assert signed(subscription_kind) == (2, ahead)
    assert signed("mailbox") <= (2, now_ms_text())
    # the same with a version of the past: the own time
    seal(hub, account, subscription_kind, login, epoch=2, key=key_of(hub, account, 2), ts=past)
    assert tool.run("credentials", "rotate", "--force")[1]["status"] == "rotated"
    assert (2, past) < signed(subscription_kind) <= (2, now_ms_text())


TELEGRAM_BOT = {
    "token": "123456789:FAKE-test-token-not-real-000000000000",
    "bot_id": 123456789,
    "bot_username": "my_orchestrator_bot",
    "accounts": [{"user_id": 555, "chat_id": 555, "linked_at": "2026-12-07T12:00:00.000Z"}],
    "notice_confirmed_at": "2026-12-07T12:00:00.000Z",
}


def test_a_telegram_bot_record_a_device_wrote_is_reencrypted(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-706 section 3: the device that links a Telegram account writes the `telegram_bot` record's next version.
    A rotation of `CK` re-encrypts it as every record of an author the reader admits, with its body (the token and the
    linked accounts) unchanged and the user as author; the token appears in no answer."""
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    device, _ = assign(tool, hub, wg)
    seal(hub, account, "telegram_bot", TELEGRAM_BOT, author=device, signer=hub.platform_devices[device])
    code, rotated = tool.run("credentials", "rotate", "--force")
    assert code == 0, rotated
    assert (rotated["records"], rotated["dropped"]) == (1, [])
    row = hub.credentials[(account.id, "telegram_bot")]
    assert (row["version"], row["record"]["header"]["epoch"], row["record"]["header"]["author"]) == (2, 2, account.id)
    opened = open_credential(key_of(hub, account, 2), row["record"], account.identity.sig_public())
    assert parse_json(opened) == TELEGRAM_BOT
    assert "FAKE-test-token-not-real" not in json.dumps(rotated)


def test_device_records_are_reencrypted_or_dropped(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    device, _ = assign(tool, hub, wg)
    signer = hub.platform_devices[device]
    seal(hub, account, "github", GITHUB, author=device, signer=signer)
    rotated = tool.run("credentials", "rotate", "--force")[1]
    assert (rotated["records"], rotated["dropped"], rotated["recipients"]) == (1, [], 2)
    row = hub.credentials[(account.id, "github")]["record"]
    assert (row["header"]["author"], row["header"]["epoch"]) == (account.id, 2)
    assert {w["recipient_id"] for w in hub.wraps if w["scope"] == "cred" and w["epoch"] == 2} == {account.id, device}
    # a record the device wrote under CK_2 before it lost access is deleted, not re-signed
    seal(hub, account, "mailbox", MAILBOX, author=device, signer=signer, epoch=2, key=key_of(hub, account, 2))
    unassigned = tool.run("device", "unassign", "--wg", wg, "--device", device)[1]
    credentials = unassigned["credentials"]
    assert (credentials["status"], credentials["dropped"], credentials["records"]) == ("rotated", ["mailbox"], 1)
    assert (account.id, "mailbox") not in hub.credentials
    assert not any(w["recipient_id"] == device and w["epoch"] == 3 for w in hub.wraps)


@each_kind()
def test_unreadable_records_block_the_rotation(tool: Tool, hub: HubFake, account: User, subscription_kind: str) -> None:
    seal(hub, account, "anthropic_api_key", {"key": "has space"})
    code, blocked = tool.run("credentials", "rotate", "--force")
    assert (code, blocked["error"], blocked["kinds"]) == (1, "credentials_blocked", ["anthropic_api_key"])
    seal(hub, account, "anthropic_api_key", API_KEY, epoch=5, key=b"k" * 32)
    seal(hub, account, "mailbox", MAILBOX, author=uuid7(), signer=Identity.generate())
    hub.credentials[(account.id, "github")] = {
        "record": {"header": {"author": account.id, "owner": uuid7(), "kind": "github", "epoch": 1}},
        "version": 1,
    }
    seal(hub, account, subscription_kind, primary_body(subscription_kind))
    blocked = tool.run("credentials", "rotate", "--force")[1]
    assert blocked["kinds"] == ["github", "anthropic_api_key", "mailbox"]
    assert account.cred_epoch == 1
    assert len([key for key in hub.credentials if key[0] == account.id]) == 4


@each_kind()
def test_a_login_with_an_added_field_is_rotated_unchanged(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """A field a later version added blocks no rotation and is sealed again with the rest; a login with a field of
    another kind's contract, or a value its own does not allow, still blocks it."""
    login = primary_body(subscription_kind)
    [other] = [entry.kind for entry in SUBSCRIPTIONS if entry.kind != subscription_kind]
    named = {name for item in SUBSCRIPTIONS for name in FIELDS[item.kind]}
    assert named == subscriptions.NAMED_FIELDS
    foreign = min(FIELDS[other] - FIELDS[subscription_kind])
    for body in ({**login, foreign: "x"}, {**login, "token": 5}):
        seal(hub, account, subscription_kind, body)
        blocked = tool.run("credentials", "rotate", "--force")[1]
        assert (blocked["error"], blocked["kinds"]) == ("credentials_blocked", [subscription_kind])
    grown = {**login, "mailbox": {**login["mailbox"], "added_later": 1}, "added_later": {"any": ["value"]}}
    seal(hub, account, subscription_kind, grown)
    code, rotated = tool.run("credentials", "rotate", "--force")
    assert (code, rotated["status"], rotated["records"]) == (0, "rotated", 1)
    record = hub.credentials[(account.id, subscription_kind)]["record"]
    assert parse_json(open_credential(key_of(hub, account, 2), record, account.identity.sig_public())) == grown


@each_kind()
@pytest.mark.parametrize("name", sorted(own_mailboxes()))
def test_a_login_with_any_stored_mailbox_is_rotated_unchanged(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str, name: str
) -> None:
    login = {**primary_body(subscription_kind), "mailbox": own_mailboxes()[name]}
    seal(hub, account, subscription_kind, login)
    code, rotated = tool.run("credentials", "rotate", "--force")
    assert (code, rotated.get("status"), rotated.get("records")) == (0, "rotated", 1)
    record = hub.credentials[(account.id, subscription_kind)]["record"]
    assert parse_json(open_credential(key_of(hub, account, 2), record, account.identity.sig_public())) == login


def test_holder_losses(tool: Tool, hub: HubFake, account: User) -> None:
    stranger = uuid7()
    seal(hub, account, "mailbox", MAILBOX, author=stranger, signer=Identity.generate())
    holders(hub, 7, [stranger])  # holders of another epoch are ignored
    assert tool.run("credentials", "rotate")[1]["status"] == "not_owed"
    hub.restore("r_me")
    holders(hub, 1, [stranger, account.id])
    rotated = tool.run("credentials", "rotate")[1]
    assert (rotated["status"], rotated["lost_devices"], rotated["dropped"]) == ("rotated", [stranger], ["mailbox"])


def test_epoch_start_unknown_or_in_the_future_fails_closed(tool: Tool, hub: HubFake, account: User) -> None:
    own = next(w for w in hub.wraps if w["scope"] == "cred")
    hub.wraps.append(dict(own))  # a second self-wrap of the same epoch
    hub.wraps.append({**own, "epoch": 3, "sig": own["sig"][::-1]})  # does not verify: not a key
    holders(hub, 1, [uuid7()])
    original = hub.r_wraps

    def created(at: str) -> None:
        hub.override(
            "r_wraps", lambda r, b: (200, {"wraps": [{**w, "created_at": at} for w in original(r, b)[1]["wraps"]]})
        )

    created("garbage")
    assert tool.run("credentials", "rotate")[1]["status"] == "rotated"
    created((datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z"))
    hub.restore("r_me")
    holders(hub, 2, [uuid7()])
    assert tool.run("credentials", "rotate")[1]["epoch"] == 3


def test_leaving_rotates_the_leavers_key(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = team(tool)
    grant_platform_access(hub, org)
    wg = wg_create(tool, org)
    bob_tool, bob = join(hub, tool, org, tmp_path, "Bob", "--wg", f"{wg}:read")
    device, _ = assign(tool, hub, wg)
    bob_tool.run("status")  # the catch-up gives the device Bob's key: one that never got it owes nothing (ADR-5858)
    left = bob_tool.run("org", "leave", "--org", org)[1]
    credentials = left["credentials"]
    assert (credentials["status"], credentials["lost_devices"], credentials["recipients"]) == ("rotated", [device], 1)
    assert bob.cred_epoch == 2


def test_without_a_credential_key(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user(cred=False)
    pair_user(tool, hub, user)
    assert tool.run("credentials", "rotate")[1]["status"] == "not_owed"
    assert tool.run("credentials", "rotate", "--force")[1]["reason"] == "cred_key_missing"


@each_kind()
def test_a_login_stored_again_during_the_rotation_is_kept(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """Deleted and stored again while the rotation runs, a record has the same ID and version and another signature: the
    hub refuses the first request, and the second one carries the login that is stored now."""
    seal(hub, account, subscription_kind, primary_body(subscription_kind))
    first = hub.credentials[(account.id, subscription_kind)]["record"]
    again = {**primary_body(subscription_kind), "email": "again@example.com"}
    sent: list[Any] = []

    def stored_again(body: Any, request: Any) -> None:
        sent.append(body["replaced"])
        if len(sent) == 1:
            seal(hub, account, subscription_kind, again, record_id=first["header"]["id"])

    hub.hooks[("POST", "/v1/me/credentials/rotate")] = stored_again
    assert tool.run("credentials", "rotate", "--force")[1]["epoch"] == 2
    row = hub.credentials[(account.id, subscription_kind)]
    assert parse_json(open_credential(key_of(hub, account, 2), row["record"], account.identity.sig_public())) == again
    assert sent[0] == [{"id": first["header"]["id"], "sig": first["sig"]}]
    assert [item["id"] for item in sent[1]] == [first["header"]["id"]]
    assert sent[1][0]["sig"] != first["sig"]


def test_a_hub_that_compares_no_signature_still_rotates(tool: Tool, hub: HubFake, account: User) -> None:
    seal(hub, account, "anthropic_api_key", API_KEY)
    sent: list[set[str]] = []

    def older(body: Any, request: Any) -> tuple[int, Any] | None:
        sent.append(set(body))
        return (400, {"error": "request_invalid", "detail": {"pointers": [""]}}) if "replaced" in body else None

    hub.hooks[("POST", "/v1/me/credentials/rotate")] = older
    assert tool.run("credentials", "rotate", "--force")[1]["epoch"] == 2
    known = {"epoch", "wraps", "records"}
    assert sent == [{*known, "replaced"}, known]


def test_version_conflict_is_retried_once(tool: Tool, hub: HubFake, account: User) -> None:
    calls: list[int] = []

    def conflict(body: Any, request: Any) -> tuple[int, Any] | None:
        calls.append(1)
        return (409, {"error": "version_conflict"}) if len(calls) == 1 else None

    hub.hooks[("POST", "/v1/me/credentials/rotate")] = conflict
    assert tool.run("credentials", "rotate", "--force")[1]["epoch"] == 2
    hub.hooks[("POST", "/v1/me/credentials/rotate")] = lambda b, r: (409, {"error": "version_conflict"})
    assert tool.run("credentials", "rotate", "--force")[1]["hub_error"] == "version_conflict"


def test_hub_answers(tool: Tool, hub: HubFake, account: User) -> None:
    hub.hooks[("GET", "/v1/me/credentials")] = lambda b, r: (200, {"credentials": [{"kind": "other"}]})
    assert tool.run("credentials", "rotate", "--force")[1]["reason"] == "response_invalid"
    # listed, but gone when fetched (deleted meanwhile): skipped
    hub.hooks[("GET", "/v1/me/credentials")] = lambda b, r: (200, {"credentials": [{"kind": "github"}]})
    assert tool.run("credentials", "rotate", "--force")[1]["records"] == 0
    hub.hooks[("GET", "/v1/me/credentials/github")] = lambda b, r: (200, {"record": None})
    assert tool.run("credentials", "rotate", "--force")[1]["records"] == 0
    hub.hooks[("GET", "/v1/me/credentials/github")] = lambda b, r: (503, {"error": "unavailable"})
    assert tool.run("credentials", "rotate", "--force")[1]["hub_error"] == "unavailable"
    hub.hooks.clear()
    original = hub.r_me
    for found in (None, {"epoch": "1", "devices": []}, {"epoch": 1, "devices": [5]}):
        hub.override("r_me", lambda r, b, found=found: (200, {**original(r, b)[1], "cred_holders": found}))
        assert tool.run("credentials", "rotate")[1]["status"] == "not_owed"


def test_dropping_tolerates_a_missing_record_and_reports_other_failures(
    tool: Tool, hub: HubFake, account: User
) -> None:
    stranger = uuid7()
    holders(hub, 1, [stranger])
    seal(hub, account, "mailbox", MAILBOX, author=stranger, signer=Identity.generate())
    hub.hooks[("DELETE", "/v1/me/credentials/mailbox")] = lambda b, r: (503, {"error": "unavailable"})
    assert tool.run("credentials", "rotate")[1]["hub_error"] == "unavailable"
    assert account.cred_epoch == 1
    del hub.hooks[("DELETE", "/v1/me/credentials/mailbox")]
    original = hub.r_credential_get

    def gone_after_reading(request: Any, body: Any, kind: str) -> tuple[int, Any]:
        answer = original(request, body, kind)
        hub.credentials.pop((account.id, kind), None)
        return answer

    hub.override("r_credential_get", gone_after_reading)
    rotated = tool.run("credentials", "rotate")[1]
    assert (rotated["status"], rotated["dropped"]) == ("rotated", ["mailbox"])


def test_orgs_that_do_not_verify_entitle_nobody(tool: Tool, hub: HubFake, account: User) -> None:
    target = private_org(hub, account)
    original = hub.r_log

    def forged(request: Any, body: Any, org: str) -> tuple[int, Any]:
        status, answer = original(request, body, org)
        return status, {**answer, "head": {"seq": 99, "hash": "x"}} if org == target else answer

    hub.override("r_log", forged)
    assert tool.run("credentials", "rotate", "--force")[1]["recipients"] == 1
    hub.hooks[("GET", f"/v1/orgs/{target}/log")] = lambda b, r: (401, {"error": "key_unknown"})
    assert tool.run("credentials", "rotate", "--force")[1]["error"] == "not_paired"


@pytest.mark.parametrize(("status", "code"), [(403, "forbidden"), (500, "unavailable")])
def test_a_refused_org_log_makes_the_check_wait(
    tool: Tool, hub: HubFake, account: User, status: int, code: str
) -> None:
    """Only a log that does not verify entitles nobody; a refusal says nothing about the log: no holder loss, no
    record dropped, `--force` fails."""
    target = private_org(hub, account)
    stranger = uuid7()
    holders(hub, 1, [stranger])
    seal(hub, account, "mailbox", MAILBOX, author=stranger, signer=Identity.generate())
    hub.hooks[("GET", f"/v1/orgs/{target}/log")] = lambda b, r: (status, {"error": code})
    exit_code, waiting = tool.run("credentials", "rotate")
    assert (exit_code, waiting["error"], waiting["status"]) == (1, "partly_refused", "not_owed")
    assert (waiting["reason"], waiting["orgs"]) == ("org_log_unavailable", [target])
    assert (waiting["lost_devices"], waiting["vault_resealed"]) == ([], 0)
    assert {(item["org_id"], item["hub_error"]) for item in waiting["refused"]} == {(target, code)}
    assert tool.run("credentials", "rotate", "--force")[1]["hub_error"] == code
    assert (account.id, "mailbox") in hub.credentials
    assert account.cred_epoch == 1
    del hub.hooks[("GET", f"/v1/orgs/{target}/log")]
    rotated = tool.run("credentials", "rotate")[1]
    assert (rotated["status"], rotated["dropped"]) == ("rotated", ["mailbox"])


def test_hub_refuses_a_wrong_rotation(tool: Tool, hub: HubFake, account: User) -> None:
    """The fake's own rules (as the hub's), through the generic call with hand-made bodies."""
    seal(hub, account, "anthropic_api_key", API_KEY)
    mine = {"scope": "cred", "scope_id": account.id, "epoch": 2}
    for body, code in (
        ({"epoch": 2, "wraps": [], "records": []}, "request_invalid"),
        ({"epoch": 5, "wraps": [mine], "records": []}, "version_conflict"),
        (
            {"epoch": 2, "wraps": [{**mine, "scope": "org", "recipient_id": account.id}], "records": []},
            "request_invalid",
        ),
        ({"epoch": 2, "wraps": [{**mine, "recipient_id": "x"}], "records": []}, "request_invalid"),
        ({"epoch": 2, "wraps": [{**mine, "recipient_id": account.id}], "records": []}, "version_conflict"),
    ):
        answer = tool.run("api", "POST", "/v1/me/credentials/rotate", "--body", json.dumps(body))[1]
        assert answer["hub_error"] == code, body


def test_healed_and_decertified_losses(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    device, seq = assign(tool, hub, wg)
    assert tool.run("device", "unassign", "--wg", wg, "--device", device)[1]["credentials"]["epoch"] == 2
    assign(tool, hub, wg, device, seq)
    # the device reads again: the earlier loss is healed
    assert tool.run("credentials", "rotate")[1]["status"] == "not_owed"
    decertify(hub, device)
    rotated = tool.run("credentials", "rotate")[1]
    assert (rotated["status"], rotated["lost_devices"], rotated["recipients"]) == ("rotated", [device], 1)
