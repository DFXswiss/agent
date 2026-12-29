"""U-TOOL-subscriptions (owner order of 2026-12-23, ADR-1892 sections 6c and 6e): the agent tool names every
subscription by its e-mail address by the rule of the web (`agent_platform.subaddresses`): another owner's by the
address the hub returns with its row, opened with the organization's member key, else by its ID; a login of the
second provider by the address its token names. No write of a record is prepared without the address of its account, for
its owner and for the organizations whose members see it. `subscriptions addresses` stores the addresses that are due,
in requests of at most fifty, and reports every record it could not store with the reason and the next step. Every
address is invented (example.com)."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from agent_platform import subaddresses, subscriptions
from agent_platform.account import LogUnverifiable
from agent_platform.errors import PlatformError
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.state import ORG as LOG_ORG
from agent_runner.crypto.subaddress import open_address, open_owner_address, seal_address, seal_owner_address

from .fakes import onelist

ORG = "0193002d-0000-7000-8000-0000000000d1"
OTHER_ORG = "0193002d-0000-7000-8000-0000000000d2"
USER = "0193002d-0000-7000-8000-0000000000a1"
REC = "0193002d-0000-7000-8000-0000000000c1"
SECOND = "0193002d-0000-7000-8000-0000000000c2"
PROGRAM = "0193002d-0000-7000-8000-0000000000c3"
KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))
CRED_KEY = bytes(range(2, 34))
"""The caller's credential key of the epoch `CRED_EPOCH`."""
CRED_EPOCH = 2
EPOCH = 3
SIG = "A" * 86
"""The signature of an opened record (`sig`), which each write names beside its version."""
MAILBOX = {
    "imap_host": "imap.example.com",
    "imap_port": 993,
    "imap_user": "team@example.com",
    "imap_password": "x",
    "email": "team@example.com",
}
"""A mailbox of `contracts/credentials/claude_subscription.json` (`$defs/mailbox`)."""
UNREADABLE = "token_unreadable"
"""The reason of `address_fallback` (`subaddresses.TOKEN_UNREADABLE`)."""


class State:
    def __init__(self, admin: bool, epoch: int = EPOCH) -> None:
        self.admin = admin
        self._epoch = epoch

    def epoch(self, scope: str, scope_id: str) -> int:
        assert scope == LOG_ORG
        return self._epoch

    def is_admin(self, user: str) -> bool:
        return self.admin and user == USER


class Log:
    def __init__(self, admin: bool, epoch: int = EPOCH) -> None:
        self.state = State(admin, epoch)


class Account:
    """The few parts of an opened account the module reads: the member keys of the organizations in `members` at
    `EPOCH` (`ORG`; none of `OTHER_ORG`), the caller's credential keys, the verified log and the hub's answers by path,
    an organization's as the one list of both providers; every call is recorded, its path without `list=one`."""

    def __init__(self, answers: dict[str, Any] | None = None, *, admin: bool = True) -> None:
        self.user_id = USER
        self.answers = answers or {}
        self.calls: list[tuple[str, str, Any]] = []
        self.key_reads: list[str] = []
        self.members: set[str] = {ORG}
        self.admin = admin
        self.stale: set[str] = set()
        """Records whose write the hub refuses as stale (`409 version_conflict`)."""
        self.held: dict[str, int] = {}
        """The version the hub holds of a record: a write naming another one is refused as stale."""
        self.signed: dict[str, str] = {}
        """The signature the hub holds of a record: a write naming another one is refused as stale."""
        self.refusals: dict[str, PlatformError] = {}
        """Other refusals of the hub, by the path of the write."""
        self.later: dict[str, PlatformError] = {}
        """Refusals of every write of a path after its first, which the hub stored."""
        self.unlogged: dict[str, Exception] = {}
        """Organizations whose log cannot be read or verified, with the failure `org_log` raises."""
        self.epochs: dict[str, int] = {}
        """The epoch the verified log of an organization names, `EPOCH` unless named here (0: a scope it does not
        know)."""

    def keys(self, org: str) -> dict[Any, bytes]:
        self.key_reads.append(org)
        if org not in self.members:
            raise PlatformError("hub_refused", reason="unavailable")
        return {(LOG_ORG, org, EPOCH): KEY}

    def cred_keys(self) -> dict[int, bytes]:
        return {CRED_EPOCH: CRED_KEY}

    def me(self) -> dict[str, Any]:
        return {"orgs": [{"org_id": OTHER_ORG}, {"org_id": ORG}]}

    def org_log(self, org: str) -> Log:
        if org in self.unlogged:
            raise self.unlogged[org]
        return Log(self.admin, self.epochs.get(org, EPOCH))

    def org_cred_keys(self, org: str) -> dict[int, bytes]:
        return {1: b"c" * 32}

    def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        path, one = onelist.asked(path)
        earlier = [call for call in self.calls if call[:2] == (method, path)]
        self.calls.append((method, path, body))
        if method == "PUT" and earlier and path in self.later:
            raise self.later[path]
        if method == "PUT":
            record, version = path.split("/")[3], body["version"]  # type: ignore[index]
            other = self.signed.get(record, body["sig"]) != body["sig"]  # type: ignore[index]
            if other or record in self.stale or self.held.get(record, version) != version:
                raise PlatformError("hub_refused", hub_error="version_conflict")
            if path in self.refusals:
                raise self.refusals[path]
            return {"written": len(body["addresses"]), "unchanged": 0}  # type: ignore[index]
        if path not in self.answers and path.startswith(("/v1/subscriptions/", "/v1/me/credentials/")):
            raise PlatformError("hub_refused", hub_error="not_found")  # a record that is gone
        answer = dict(self.answers[path])
        if one and path.startswith("/v1/orgs/"):
            return onelist.of_org({"subscriptions": [], **answer}, ORG, sealed=True)
        return answer


def entry(record: str, *, sealed: list[dict[str, Any]], due: list[str], version: int = 1) -> dict[str, Any]:
    """An entry of `own_addresses` or `addresses` of a subscription record."""
    return {"id": record, "kind": "claude_subscription", "version": version, "sealed": sealed, "due": due}


def sealed(email: str, *, record: str = REC, key: bytes = KEY, epoch: int = EPOCH) -> dict[str, Any]:
    text = seal_address(key, org_id=ORG, epoch=EPOCH, record_id=record, email=email)
    return {"org_id": ORG, "epoch": epoch, "sealed": text}


def overview(listed: dict[str, Any], opened: dict[str, int] | None = None) -> Any:
    """`subscriptions.overview` answering the own records `listed`: each that opened (not `unverifiable`) is named in
    `versions` with the version of its verified header, 1 unless `opened` names another, and its signature `SIG`."""

    def answer(
        _account: object,
        named: bool = True,
        addresses: object = None,
        versions: dict[str, tuple[int, str]] | None = None,
    ) -> dict[str, Any]:
        assert versions is not None
        for item in listed["subscriptions"]:
            if "unverifiable" not in item:
                versions[item["id"]] = ((opened or {}).get(item["id"], 1), SIG)
        return listed

    return answer


def row(record: str) -> dict[str, Any]:
    """What every entry of the command's lists names of its record: its ID and its provider (SUB-PROVIDER)."""
    return {"id": record, "provider": "openai" if record == PROGRAM else "claude"}


def skip(record: str, reason: str, **fields: Any) -> dict[str, Any]:
    """A record the command could not store, with its reason and next step (`subaddresses.STEPS`)."""
    return {**row(record), "reason": reason, "next": subaddresses.STEPS[reason], **fields}


def puts(account: Account) -> list[tuple[str, Any]]:
    """The writes of `account` in order, by path."""
    return [(path, body) for method, path, body in account.calls if method == "PUT"]


def jwt(claims: object) -> str:
    def part(value: object) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(claims)}.sig"


# --- naming ---------------------------------------------------------------------------------------------------------


def test_a_row_of_another_owner_is_named_by_the_address_the_hub_returns_opened_with_the_member_key() -> None:
    account = Account()
    opener = subaddresses.Opener(account)
    found = subaddresses.named(opener, REC, {"sealed": sealed("seat@example.com")})
    assert found == {"title": "seat@example.com", "email": "seat@example.com"}
    # the keys of an organization are read once for every row
    subaddresses.named(opener, SECOND, {"sealed": sealed("two@example.com", record=SECOND)})
    assert account.key_reads == [ORG]


def test_an_address_that_does_not_open_names_the_subscription_by_its_id_alone() -> None:
    # ADR-1892 section 6e: no text stands in for an address
    opener = subaddresses.Opener(Account())
    values: list[object] = [
        # bound to another record, sealed with another key: it does not open
        {"sealed": sealed("seat@example.com", record=SECOND)},
        {"sealed": sealed("seat@example.com", key=OTHER_KEY)},
        # an epoch whose key the reader does not hold, an organization whose keys cannot be read
        {"sealed": sealed("seat@example.com", epoch=EPOCH + 1)},
        {"sealed": {**sealed("seat@example.com"), "org_id": OTHER_ORG}},
        # none and malformed ones
        None,
        {},
        {"sealed": None},
        {"sealed": {"org_id": ORG}},
    ]
    for value in values:
        assert subaddresses.named(opener, REC, value) == {"title": REC}, value


def test_an_own_record_by_its_address_else_by_its_id() -> None:
    assert subaddresses.own_title({"id": REC, "email": "own@example.com"}) == {"title": "own@example.com"}
    assert subaddresses.own_title({"id": REC, "email": None}) == {"title": REC}
    # a record that does not verify is never named by what it claims
    for state in ({"unverifiable": "decrypt_failed"}, {"status": "unverifiable"}):
        assert subaddresses.own_title({"id": REC, "email": "x@example.com", **state}) == {"title": REC}


def test_a_record_from_before_without_an_address_needs_a_login() -> None:
    command = "agent-platform subscriptions login --id <id>"
    row: dict[str, Any] = {"id": REC, "email": None, "status": "logged_in", "need": None}
    subaddresses.needs_login(row, command)
    assert row["status"] == "login_needed"
    # no need is made up: the hub names none of such a record
    assert (row["need"], row["next"]) == (None, command)
    # the hub's own need and another next step stay
    need = {"cause": "refused", "blocker": None}
    kept: dict[str, Any] = {"id": REC, "email": None, "status": "not_logged_in", "need": need, "next": "other"}
    subaddresses.needs_login(kept, command)
    assert (kept["status"], kept["need"], kept["next"]) == ("not_logged_in", need, "other")
    # a named record and one that does not verify are left as they are
    others: list[dict[str, Any]] = [
        {"id": REC, "email": "own@example.com", "status": "logged_in"},
        {"id": REC, "email": None, "status": "unverifiable"},
    ]
    for untouched in others:
        before = dict(untouched)
        subaddresses.needs_login(untouched, command)
        assert untouched == before


# --- what a write of a record brings (ADR-1892 section 6e) -----------------------------------------------------------


WRITE = subaddresses.SealedFor(REC, USER, CRED_EPOCH, CRED_KEY)


def own_address(sent: dict[str, Any], *, record: str = REC) -> str:
    """The address of `address`, opened with the caller's credential key."""
    assert sent["epoch"] == CRED_EPOCH
    return open_owner_address(CRED_KEY, owner_id=USER, epoch=CRED_EPOCH, record_id=record, sealed=sent["sealed"])


def test_a_write_brings_the_address_for_the_owner_and_each_organization() -> None:
    found = subaddresses.address_fields(Account(), WRITE, "own@example.com", [ORG], [OTHER_ORG, ORG])
    assert own_address(found["address"]) == "own@example.com"
    # an organization the record may be seen in whose key is not held is left out, a required one never doubled
    [item] = found["addresses"]
    assert (item["org_id"], item["epoch"], _opened(Account(), REC, item)) == (ORG, EPOCH, "own@example.com")
    # a person without an organization: the owner's own one alone
    assert set(subaddresses.address_fields(Account(), WRITE, "own@example.com")) == {"address"}


@pytest.mark.parametrize("email", [None, "", "nobody", 7])
def test_no_write_is_prepared_without_an_address(email: object) -> None:
    account = Account()
    with pytest.raises(PlatformError) as refused:
        subaddresses.address_fields(account, WRITE, email, [ORG])
    assert (refused.value.code, refused.value.fields["reason"]) == ("invalid_argument", "email_required")
    assert (account.calls, account.key_reads) == ([], [])


@pytest.mark.parametrize("case", ["no_key", "no_log", "no_epoch"])
def test_a_required_organization_without_its_current_key_refuses_the_write(case: str) -> None:
    account = Account()
    if case != "no_key":
        account.members.add(OTHER_ORG)
    if case == "no_log":
        account.unlogged[OTHER_ORG] = LogUnverifiable("hub_refused", reason="log_chain")
    if case == "no_epoch":
        account.epochs[OTHER_ORG] = 0
    with pytest.raises(PlatformError) as refused:
        subaddresses.address_fields(account, WRITE, "own@example.com", [ORG, OTHER_ORG])
    assert refused.value.fields["reason"] == "address_key_missing"
    assert refused.value.fields["org_id"] == OTHER_ORG


def test_a_write_names_at_most_fifty_organizations_the_required_ones_first() -> None:
    account = Account()
    further = [f"0193002d-0000-7000-8000-{0xE00 + index:012x}" for index in range(subaddresses.MAX_WRITE + 5)]
    account.members.update(further)
    found = subaddresses.address_fields(account, WRITE, "own@example.com", [ORG], further)["addresses"]
    assert [item["org_id"] for item in found] == [ORG, *further[: subaddresses.MAX_WRITE - 1]]


def test_the_callers_organizations_are_read_from_the_account() -> None:
    assert subaddresses.own_orgs(Account()) == [ORG, OTHER_ORG]


def test_the_hubs_refusal_of_a_write_without_an_address_is_explained() -> None:
    error = PlatformError("hub_refused", hub_error="request_invalid")
    error.detail = {"pointers": ["/address"], "reason": "address_required"}
    subaddresses.explain_required(error)
    assert error.fields["reason"] == "address_required"
    assert "stores no subscription without its account's e-mail address" in str(error.to_json()["next"])
    other = PlatformError("hub_refused", hub_error="request_invalid")
    other.detail = {"pointers": ["/slot"]}
    subaddresses.explain_required(other)
    assert "reason" not in other.fields


def test_the_stored_address_names_a_record_whose_body_names_none() -> None:
    # an earlier setup token: the owner's own stored address first, else one of an organization the caller reads
    account = Account()
    opener, owner = subaddresses.Opener(account), subaddresses.Owner(USER, account.cred_keys())
    text = seal_owner_address(CRED_KEY, owner_id=USER, epoch=CRED_EPOCH, record_id=REC, email="own@example.com")
    own = {"epoch": CRED_EPOCH, "sealed": text}
    stored = {**entry(REC, sealed=[sealed("org@example.com")], due=[]), "address": own}
    assert subaddresses.stored_address(opener, owner, stored, 1) == "own@example.com"
    assert account.key_reads == []
    for address in (None, {"epoch": CRED_EPOCH + 1, "sealed": text}, {"epoch": CRED_EPOCH, "sealed": "x"}):
        assert subaddresses.stored_address(opener, owner, {**stored, "address": address}, 1) == "org@example.com"
    assert subaddresses.stored_address(opener, owner, {**stored, "address": None, "sealed": []}, 1) is None
    # the entry of another version may name the account a login replaced
    assert subaddresses.stored_address(opener, owner, stored, 2) is None
    assert subaddresses.stored_address(opener, owner, None, 1) is None


def test_the_second_programs_address_from_its_token() -> None:
    profile = "https://api.openai.com/profile"
    assert subaddresses.token_address(jwt({profile: {"email": "gpt@example.com"}})) == "gpt@example.com"
    assert subaddresses.token_address(jwt({"email": "plain@example.com"})) == "plain@example.com"
    # the profile's address wins over a plain claim; a malformed one falls back to it
    both = {profile: {"email": "gpt@example.com"}, "email": "plain@example.com"}
    assert subaddresses.token_address(jwt(both)) == "gpt@example.com"
    assert subaddresses.token_address(jwt({profile: {"email": "no address"}, "email": "p@example.com"})) == (
        "p@example.com"
    )
    for token in (None, 7, "pasted-token", "a.b.c", jwt(["x"]), jwt({"email": "nobody"}), "a." + "x" * 16385 + ".c"):
        assert subaddresses.token_address(token) is None, token


@pytest.mark.parametrize("token", ["pasted-token", "a.b.c", jwt(["x"]), "a." + "x" * 16385 + ".c"])
def test_the_stored_address_of_an_undecodable_token_names_its_reason(token: str) -> None:
    # Review 2 of #2748: the address the record keeps replaces the one of a token that cannot be decoded, never silently
    kept = {"token": token, "email": "kept@example.com"}
    assert subaddresses.program_address(kept) == "kept@example.com"
    assert subaddresses.address_fallback(kept) == UNREADABLE
    # no address kept: there is no fallback, the record is named by its ID
    assert subaddresses.address_fallback({"token": token}) is None


def test_a_decodable_token_and_a_logged_out_login_name_no_fallback() -> None:
    readable = {"token": jwt({"email": "gpt@example.com"}), "email": "kept@example.com"}
    assert subaddresses.program_address(readable) == "gpt@example.com"
    assert subaddresses.address_fallback(readable) is None
    logged_out = {"relogin": "logged_out", "email": "kept@example.com"}
    assert subaddresses.program_address(logged_out) == "kept@example.com"
    assert subaddresses.address_fallback(logged_out) is None


@pytest.mark.parametrize("path", ["own", "org"])
@pytest.mark.parametrize("refused", [False, True])
@pytest.mark.parametrize("case", ["undecodable", "decodable", "logged_out"])
def test_the_stored_address_of_an_undecodable_token_is_written_with_its_reason(
    monkeypatch: pytest.MonkeyPatch, path: str, refused: bool, case: str
) -> None:
    # Review 2 of #2748: both writers name the reason beside what they stored or could not store, and nothing of the
    # token or the address
    bodies: dict[str, dict[str, Any]] = {
        "undecodable": {"token": "pasted-token", "email": "kept@example.com"},
        "decodable": {"token": jwt({"email": "kept@example.com"}), "email": "former@example.com"},
        "logged_out": {"relogin": "logged_out", "email": "kept@example.com"},
    }
    due = [{"id": PROGRAM, "kind": "openai_subscription", "version": 1, "sealed": [], "due": [ORG]}]
    record = {"header": {"id": PROGRAM, "owner": ORG, "kind": "openai_subscription"}, "sig": SIG}
    account = Account(
        {
            "/v1/me/subscriptions": {"own_addresses": due},
            f"/v1/orgs/{ORG}/subscriptions?records=sealed": {
                "program_records": [{"kind": "openai_subscription", "record": record}],
                "addresses": due,
            },
        }
    )
    account.stale = {PROGRAM} if refused else set()
    content = bodies[case]
    # the own record as `subscriptions list` opens it
    own = {
        "id": PROGRAM,
        "email": subaddresses.program_address(content),
        **subaddresses.fallback_field(subaddresses.address_fallback(content)),
    }
    monkeypatch.setattr(subscriptions, "overview", overview({"subscriptions": [own]}))
    monkeypatch.setattr(subscriptions, "open_own", lambda *_args, **_options: ({"version": 1}, dict(content)))
    found = subaddresses.store(account, type("Args", (), {"org": None if path == "own" else ORG})(), None)
    named = {"address_fallback": UNREADABLE} if case == "undecodable" else {}
    if refused:
        assert (found["written"], found["skipped"]) == ([], [skip(PROGRAM, "stale", orgs=[ORG], **named)])
    else:
        assert (found["written"], found["skipped"]) == ([{**row(PROGRAM), "orgs": [ORG], **named}], [])
    [(_path, sent)] = puts(account)
    assert _opened(account, PROGRAM, sent["addresses"][0]) == "kept@example.com"
    assert "pasted-token" not in json.dumps(found)
    assert "@example.com" not in json.dumps(found)


def test_usage_and_the_session_name_the_own_program_login_with_the_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    # Review 2 of #2748: `subscriptions usage`, `session show` and `task usage` name their rows by `OwnNames`
    own = {"id": PROGRAM, "email": "kept@example.com", "address_fallback": UNREADABLE}
    listed: dict[str, Any] = {"subscriptions": [own], "shared": []}
    monkeypatch.setattr(subscriptions, "overview", lambda *_args, **_options: listed)
    names = subscriptions.OwnNames(Account())  # type: ignore[arg-type]
    row = names.named({"subscription_id": PROGRAM, "owner_id": USER, "primary": True})
    assert (row["title"], row["address_fallback"]) == ("kept@example.com", UNREADABLE)


def test_a_valid_own_program_login_without_an_address_needs_a_login(monkeypatch: pytest.MonkeyPatch) -> None:
    # ADR-1892 section 6e: a verified login that names no address (a refused renewal: no token) and has none stored that
    # opens is named with the login that stores it; no address is ever ended without another one
    entries = [
        {"id": PROGRAM, "kind": "openai_subscription", "version": 2, "sealed": [sealed("gpt@example.com")], "due": []}
    ]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    listed = {"subscriptions": [{"id": PROGRAM, "email": None}]}
    monkeypatch.setattr(subscriptions, "overview", overview(listed, {PROGRAM: 2}))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found == {"org_id": None, "written": [], "skipped": [skip(PROGRAM, "needs_login")]}
    assert puts(account) == []


# --- storing ---------------------------------------------------------------------------------------------------------


def _opened(account: Account, record: str, sealed_address: dict[str, Any]) -> str:
    return open_address(KEY, org_id=ORG, epoch=EPOCH, record_id=record, sealed=sealed_address["sealed"])


def test_the_owner_stores_what_is_due_and_what_no_longer_opens_to_its_record(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [
        # due in the organization
        {"id": REC, "kind": "claude_subscription", "version": 1, "sealed": [], "due": [ORG]},
        # stored, but no longer the record's address (a login with a new account an older client did not clear)
        entry(SECOND, sealed=[sealed("old@example.com", record=SECOND)], due=[]),
        # stored and current: nothing to write
        entry("0193002d-0000-7000-8000-0000000000c4", sealed=[], due=[]),
        {"id": PROGRAM, "kind": "openai_subscription", "version": 1, "sealed": [], "due": [ORG]},
    ]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    listed = {
        "subscriptions": [
            {"id": REC, "email": "rec@example.com"},
            {"id": SECOND, "email": "new@example.com"},
            {"id": "0193002d-0000-7000-8000-0000000000c4", "email": "kept@example.com"},
            {"id": PROGRAM, "email": "gpt@example.com"},
        ]
    }
    monkeypatch.setattr(subscriptions, "overview", overview(listed))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found == {
        "org_id": None,
        "written": [{**row(REC), "orgs": [ORG]}, {**row(SECOND), "orgs": [ORG]}, {**row(PROGRAM), "orgs": [ORG]}],
        "skipped": [],
    }
    writes = {path: body for method, path, body in account.calls if method == "PUT"}
    assert list(writes) == [f"/v1/subscriptions/{record}/addresses" for record in (REC, SECOND, PROGRAM)]
    # each names the version of the record it opened
    assert {body["version"] for body in writes.values()} == {1}
    # one request per record, each address sealed for its organization, epoch and record
    for record, email in ((REC, "rec@example.com"), (SECOND, "new@example.com"), (PROGRAM, "gpt@example.com")):
        [item] = writes[f"/v1/subscriptions/{record}/addresses"]["addresses"]
        assert (item["org_id"], item["epoch"], _opened(account, record, item)) == (ORG, EPOCH, email)


def test_every_further_program_login_with_work_is_stored_by_its_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #3378, finding 5: beside the primary login every further one of the second program with work is
    stored, whatever became of the primary one; one that does not open is `unreadable`, one the overview does not name
    and the hub does not hold by its ID either is gone and has no entry, and one without work is not written. An address
    that is the record's stored one says so."""
    ids = [f"0193002d-0000-7000-8000-0000000000e{number}" for number in range(5)]
    good, moved, gone, closed, idle = ids
    program = {"kind": "openai_subscription", "version": 3}
    entries = [{**program, "id": record, "sealed": [], "due": [ORG]} for record in (PROGRAM, good)]
    entries.append({**program, "id": moved, "sealed": [sealed("old@example.com", record=moved)], "due": []})
    entries += [{**program, "id": record, "sealed": [], "due": [ORG]} for record in (gone, closed)]
    entries.append({**program, "id": idle, "sealed": [], "due": []})
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    listed = {
        "subscriptions": [
            {"id": PROGRAM, "status": "unverifiable", "code": "decrypt_failed"},
            {"id": good, "email": "good@example.com"},
            {"id": moved, "email": "moved@example.com", "address_fallback": subaddresses.TOKEN_UNREADABLE},
            {"id": closed, "status": "unverifiable", "code": "params_invalid"},
            {"id": idle, "email": "idle@example.com"},
        ]
    }
    monkeypatch.setattr(subscriptions, "overview", overview(listed, dict.fromkeys((good, moved, idle), 3)))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    named = {"provider": "openai", "orgs": [ORG]}
    fallback = subaddresses.fallback_field(subaddresses.TOKEN_UNREADABLE)
    assert found["written"] == [{"id": good, **named}, {"id": moved, **named, **fallback}]
    assert found["skipped"] == [{**skip(record, "unreadable"), "provider": "openai"} for record in (PROGRAM, closed)]
    assert [path for method, path, _body in account.calls if method == "GET" and gone in path] == [
        f"/v1/subscriptions/{gone}"
    ]
    writes = dict(puts(account))
    assert set(writes) == {f"/v1/subscriptions/{record}/addresses" for record in (good, moved)}
    for record, email in ((good, "good@example.com"), (moved, "moved@example.com")):
        write = writes[f"/v1/subscriptions/{record}/addresses"]
        assert (write["version"], write["sig"], _opened(account, record, write["addresses"][0])) == (3, SIG, email)


def test_a_record_that_does_not_open_or_lacks_a_key_is_skipped_with_its_reason_and_next_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # finding 5 of the second review of #2312: every record the command could not store is named with why and the step
    # that repairs it; a record that does not verify is never taken for one without an address
    unknown = "0193002d-0000-7000-8000-0000000000c9"
    entries = [
        entry(REC, sealed=[], due=[ORG]),
        entry(SECOND, sealed=[], due=[OTHER_ORG]),
        {"id": PROGRAM, "kind": "openai_subscription", "version": 1, "sealed": [], "due": [ORG]},
        # a kind of a newer hub: no provider is guessed for it
        {"id": unknown, "kind": "other_subscription", "version": 1, "sealed": [], "due": [ORG]},
    ]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    listed = {
        "subscriptions": [
            {"id": REC, "email": "x@example.com", "unverifiable": "decrypt_failed"},
            {"id": SECOND, "email": "two@example.com"},
            {"id": PROGRAM, "status": "unverifiable", "code": "params_invalid"},
        ]
    }
    monkeypatch.setattr(subscriptions, "overview", overview(listed))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found["written"] == []
    assert found["skipped"] == [
        skip(REC, "unreadable"),
        skip(SECOND, "no_key"),
        skip(PROGRAM, "unreadable"),
        {**skip(unknown, "unreadable"), "provider": None},
    ]
    assert puts(account) == []


def test_a_verified_record_nobody_names_is_skipped_until_a_login_names_it(monkeypatch: pytest.MonkeyPatch) -> None:
    # ADR-1892 section 6e: the hub takes no empty address, so a record from before without one is named with the login
    # that stores it
    entries = [{**entry(REC, sealed=[], due=[ORG, OTHER_ORG], version=2), "address": None, "owner_due": True}]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    monkeypatch.setattr(subscriptions, "overview", overview({"subscriptions": [{"id": REC, "email": None}]}, {REC: 2}))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found == {"org_id": None, "written": [], "skipped": [skip(REC, "needs_login")]}
    assert puts(account) == []


def test_the_owners_own_address_is_stored_with_the_organizations_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = "0193002d-0000-7000-8000-0000000000c4"
    text = seal_owner_address(CRED_KEY, owner_id=USER, epoch=CRED_EPOCH, record_id=kept, email="kept@example.com")
    due: dict[str, Any] = {"address": None, "owner_due": True}
    entries = [
        # due for the owner and an organization: one request for both
        {**entry(REC, sealed=[], due=[ORG]), **due},
        # due for the owner alone: an organization's stored one names a record whose body names none
        {**entry(SECOND, sealed=[sealed("two@example.com", record=SECOND)], due=[]), **due},
        # stored and current: nothing to write
        {**entry(kept, sealed=[], due=[]), "address": {"epoch": CRED_EPOCH, "sealed": text}, "owner_due": False},
    ]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    listed = {
        "subscriptions": [
            {"id": REC, "email": "rec@example.com"},
            {"id": SECOND, "email": None},
            {"id": kept, "email": "kept@example.com"},
        ]
    }
    monkeypatch.setattr(subscriptions, "overview", overview(listed))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found == {
        "org_id": None,
        "written": [{**row(REC), "orgs": [ORG], "own": True}, {**row(SECOND), "orgs": [], "own": True}],
        "skipped": [],
    }
    [(_first, both), (_second, alone)] = puts(account)
    assert own_address(both["address"]) == "rec@example.com"
    assert _opened(account, REC, both["addresses"][0]) == "rec@example.com"
    assert (own_address(alone["address"], record=SECOND), alone["addresses"]) == ("two@example.com", [])


@pytest.mark.parametrize("count", [subaddresses.MAX_WRITE, subaddresses.MAX_WRITE + 1, 2 * subaddresses.MAX_WRITE + 1])
def test_a_record_due_in_many_organizations_is_written_in_requests_of_at_most_fifty(
    monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    # finding 6 of the second review of #2312: every request names at most `MAX_WRITE` addresses, all of the same
    # opened record
    orgs = [f"0193002d-0000-7000-8000-{0xE00 + index:012x}" for index in range(count)]
    due = {**entry(REC, sealed=[], due=orgs, version=3), "address": None, "owner_due": True}
    account = Account({"/v1/me/subscriptions": {"own_addresses": [due]}})
    account.members.update(orgs)
    listed = {"subscriptions": [{"id": REC, "email": "rec@example.com"}]}
    monkeypatch.setattr(subscriptions, "overview", overview(listed, {REC: 3}))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found["written"] == [{**row(REC), "orgs": sorted(orgs), "own": True}]
    # the owner's own one goes with the first request only
    assert ["address" in body for _path, body in puts(account)] == [
        start == 0 for start in range(0, count, subaddresses.MAX_WRITE)
    ]
    sizes = [len(body["addresses"]) for _path, body in puts(account)]
    assert sizes == [min(subaddresses.MAX_WRITE, count - start) for start in range(0, count, subaddresses.MAX_WRITE)]
    assert {(body["version"], body["sig"]) for _path, body in puts(account)} == {(3, SIG)}
    assert [item["org_id"] for _path, body in puts(account) for item in body["addresses"]] == sorted(orgs)


RESULT: dict[str, Any] = {"subscription_id": REC, "version": 4}
"""What a caller answers of its stored write."""


def beyond(account: Account, named: dict[str, Any], *orgs: str) -> dict[str, Any]:
    """`store_beyond` after a write of version 4 that brought `named`, for `orgs`, else both organizations."""
    email = "own@example.com"
    return subaddresses.store_beyond(account, REC, (4, SIG), email, orgs=orgs or BOTH_ORGS, named=named, result=RESULT)


BOTH_ORGS = (ORG, OTHER_ORG)


def incomplete(**causes: list[str]) -> dict[str, Any]:
    """The fields of `addresses_incomplete` after that write: its result and an entry for each cause."""
    entries = [{"id": REC, "orgs": orgs, "cause": cause} for cause, orgs in causes.items()]
    return {**RESULT, "reason": "addresses_incomplete", "addresses_incomplete": entries}


def test_a_refused_address_stops_the_change_before_it_and_not_the_write_it_follows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before a record is replaced every refusal is raised; after a write another write's newer record counts only when
    the hub names nothing due of it."""
    monkeypatch.setattr(subaddresses, "MAX_WRITE", 1)
    account = Account({"/v1/me/subscriptions": {"own_addresses": [entry(REC, sealed=[], due=[], version=5)]}})
    account.stale.add(REC)
    email, own = "own@example.com", {"epoch": CRED_EPOCH, "sealed": "x"}
    with pytest.raises(PlatformError) as moved:
        subaddresses.store_sealed(account, REC, (3, SIG), email, own)
    assert moved.value.fields == {"hub_error": "version_conflict"}
    named: dict[str, Any] = {"address": own, "addresses": [{"org_id": OTHER_ORG}]}
    assert beyond(account, named) == RESULT
    assert [(body["version"], len(body["addresses"])) for _path, body in puts(account)] == [(3, 1), (4, 1)]
    # a write that ended no address and followed no step that left one out has nothing to complete
    after = (4, SIG)
    assert subaddresses.store_beyond(account, REC, after, email, orgs=[], named=named, result=RESULT) == RESULT
    assert len(puts(account)) == 2
    # one that ended them and named no organization leaves out every one
    assert beyond(account, {"address": own}) == RESULT
    assert len(puts(account)) == 3
    account.stale.clear()
    account.answers["/v1/me/subscriptions"] = {"own_addresses": [entry(REC, sealed=[], due=[ORG], version=4)]}
    account.refusals[f"/v1/subscriptions/{REC}/addresses"] = PlatformError("hub_refused", hub_error="forbidden")
    with pytest.raises(PlatformError) as refused:
        beyond(account, named)
    assert refused.value.fields == incomplete(forbidden=[ORG])


@pytest.mark.parametrize("cause", ["version_conflict", "no_key", "log_chain"])
@pytest.mark.parametrize("held", ["due", "stored", "gone", "unsaid"])
def test_what_a_write_could_not_name_is_compared_with_the_record_the_hub_holds(
    monkeypatch: pytest.MonkeyPatch, cause: str, held: str
) -> None:
    """Review 2 of #4243, finding 3: a rename or a re-seal between a write and its remaining requests, a member key that
    is not here and a log that cannot be read leave organizations without the address, and none of them is silent."""
    monkeypatch.setattr(subaddresses, "MAX_WRITE", 1)
    # the record another write stored since: its version is higher, what is due stays due
    entries = [] if held == "gone" else [entry(REC, sealed=[], due=[ORG] if held == "due" else [], version=5)]
    account = Account({"/v1/me/subscriptions": {} if held == "unsaid" else {"own_addresses": entries}})
    if cause == "version_conflict":
        account.stale.add(REC)
    elif cause == "no_key":
        account.members.clear()
    else:
        account.unlogged[ORG] = LogUnverifiable("hub_refused", reason=cause)
    named: dict[str, Any] = {
        "address": {"epoch": CRED_EPOCH, "sealed": "x"},
        "addresses": [{"org_id": OTHER_ORG, "epoch": EPOCH, "sealed": "x"}],
    }
    if held in ("stored", "gone"):
        assert beyond(account, named) == RESULT
    else:
        # an answer that does not say what is due is no word that nothing is
        with pytest.raises(PlatformError) as refused:
            beyond(account, named)
        assert refused.value.fields == incomplete(**{cause: [ORG]})
    assert len(puts(account)) == (1 if cause == "version_conflict" else 0)


@pytest.mark.parametrize("unsealed", [False, True])
def test_every_organization_left_out_has_its_own_cause(monkeypatch: pytest.MonkeyPatch, unsealed: bool) -> None:
    """Review 2 of #4258: one request is refused, one log cannot be read and one member key is not here. Each
    organization is named with its own cause, also one whose address was never sent; a request that was stored before
    the refused one keeps its organization out of the list. An address that cannot be sealed for one organization is the
    cause of that one alone: the next one still gets its address, and the others keep their own cause."""
    monkeypatch.setattr(subaddresses, "MAX_WRITE", 1)
    first, unread, keyless = (f"0193002d-0000-7000-8000-0000000000e{index}" for index in range(3))
    account = Account({"/v1/me/subscriptions": {}})
    account.members.update((first, unread))
    account.unlogged[unread] = LogUnverifiable("hub_refused", reason="log_chain")
    account.later[f"/v1/subscriptions/{REC}/addresses"] = PlatformError("hub_refused", hub_error="forbidden")
    if unsealed:

        def fails(key: bytes, *, org_id: str, **options: Any) -> str:
            if org_id == first:
                raise CryptoError("decrypt_failed")
            return seal_address(key, org_id=org_id, **options)

        monkeypatch.setattr(subaddresses, "seal_address", fails)
    with pytest.raises(PlatformError) as refused:
        beyond(account, {"address": {}}, first, ORG, unread, keyless)
    left = {"decrypt_failed": [first]} if unsealed else {"forbidden": [ORG]}
    assert refused.value.fields == incomplete(**left, log_chain=[unread], no_key=[keyless])
    sent = [item["org_id"] for _path, body in puts(account) for item in body["addresses"]]
    assert sent == ([ORG] if unsealed else [first, ORG])


@pytest.mark.parametrize("cause", ["no_key", "log_chain", None])
@pytest.mark.parametrize("due", [True, False])
def test_an_organization_left_out_below_the_limit_is_compared_as_well(cause: str | None, due: bool) -> None:
    """Review 1 of #4258: far below `MAX_WRITE` a write leaves out an organization whose member key is not here or whose
    log cannot be read, although it ended that one's stored address. It is named while the hub names it due; a write
    that named every organization asks the hub nothing."""
    entries = [entry(REC, sealed=[], due=[OTHER_ORG] if due else [], version=4)]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    if cause != "no_key":
        account.members.add(OTHER_ORG)
    if cause == "log_chain":
        account.unlogged[OTHER_ORG] = LogUnverifiable("hub_refused", reason=cause)
    named = subaddresses.address_fields(account, WRITE, "own@example.com", further=subaddresses.own_orgs(account))
    left_out = [] if cause is None else [OTHER_ORG]
    assert [item["org_id"] for item in named["addresses"]] == [org for org in (ORG, OTHER_ORG) if org not in left_out]
    if cause is not None and due:
        with pytest.raises(PlatformError) as refused:
            beyond(account, named)
        assert refused.value.fields == incomplete(**{cause: left_out})
    else:
        assert beyond(account, named) == RESULT
    asked = [] if cause is None else [("GET", "/v1/me/subscriptions")]
    assert [call[:2] for call in account.calls] == asked


@pytest.mark.parametrize("due", ["owner", "org", "both", "older-epoch", "nothing"])
def test_only_the_missing_addresses_are_added_before_a_record_is_replaced(due: str) -> None:
    """Review 2 of #4243, finding 1: no current address is written over by a login that may still be refused. One of an
    older epoch, which the hub names due, is stored again under the current one."""
    account = Account()
    text = seal_owner_address(CRED_KEY, owner_id=USER, epoch=CRED_EPOCH, record_id=REC, email="kept@example.com")
    older = due == "older-epoch"
    held = [] if due in ("org", "both") else [sealed("kept@example.com", epoch=EPOCH - 1 if older else EPOCH)]
    stored = entry(REC, sealed=held, due=[ORG] if older else [], version=3)
    owned = due in ("org", "older-epoch", "nothing")
    stored.update(address={"epoch": CRED_EPOCH, "sealed": text} if owned else None, owner_due=not owned)
    # the organization whose member key is not here is left out and named to the caller (Review 2 of #4258)
    assert subaddresses.store_missing(account, WRITE, (3, SIG), "kept@example.com", stored) == [OTHER_ORG]
    sent = [body for _path, body in puts(account)]
    assert len(sent) == (0 if due == "nothing" else 1)
    for body in sent:
        assert (body["version"], body["sig"]) == (3, SIG)
        assert ("address" in body) == (not owned)
        assert "address" not in body or own_address(body["address"]) == "kept@example.com"
        opened = [(item["org_id"], _opened(account, REC, item)) for item in body["addresses"]]
        assert opened == ([] if due == "owner" else [(ORG, "kept@example.com")])


class Changing(Account):
    """An account whose organizations change after they were read: the hub takes the addresses of `wanted` alone, by
    organization and epoch. The caller's organizations are read as `later` once a write was refused, and a log and the
    keys name the next epoch only when they are read again."""

    def __init__(self, wanted: dict[str, int], later: list[str]) -> None:
        super().__init__()
        self.wanted, self.now = wanted, later
        self.forgotten: set[str] = set()
        self.refreshed = False

    def me(self) -> dict[str, Any]:
        return {"orgs": [{"org_id": org} for org in (self.now if puts(self) else [ORG, OTHER_ORG])]}

    def forget(self, org: str) -> None:
        self.forgotten.add(org)

    def refresh_wraps(self) -> None:
        self.refreshed = True

    def org_log(self, org: str) -> Log:
        return Log(self.admin, max(self.wanted.values(), default=EPOCH) if org in self.forgotten else EPOCH)

    def keys(self, org: str) -> dict[Any, bytes]:
        return {(LOG_ORG, org, epoch): KEY for epoch in ((EPOCH, EPOCH + 1) if self.refreshed else (EPOCH,))}

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        answer = super().call(method, path, body)
        if {item["org_id"]: item["epoch"] for item in body["addresses"]} != self.wanted:
            raise PlatformError("hub_refused", hub_error="request_invalid")
        return answer


@pytest.mark.parametrize(
    ("wanted", "later"),
    [({ORG: EPOCH}, [ORG]), ({ORG: EPOCH + 1, OTHER_ORG: EPOCH + 1}, [ORG, OTHER_ORG])],
    ids=["left", "epoch-raised"],
)
def test_an_organization_that_changes_meanwhile_is_read_again_once(wanted: dict[str, int], later: list[str]) -> None:
    """Review 1 of #4243: the caller left an organization, or its epoch was raised, between the read and the write."""
    email, own = "own@example.com", {"epoch": CRED_EPOCH, "sealed": "x"}
    account = Changing(wanted, later)
    assert subaddresses.store_sealed(account, REC, (3, SIG), email, own) == []
    assert [(body["version"], body["address"]) for _path, body in puts(account)] == [(3, own), (3, own)]
    # a refusal that stays is raised after the one repetition, and another state of the record is never written again
    account = Changing({}, later)
    with pytest.raises(PlatformError) as stays:
        subaddresses.store_sealed(account, REC, (3, SIG), email, own)
    assert (stays.value.fields, len(puts(account))) == ({"hub_error": "request_invalid"}, 2)
    account = Changing(wanted, later)
    account.stale.add(REC)
    with pytest.raises(PlatformError) as moved:
        subaddresses.store_sealed(account, REC, (3, SIG), email, own)
    assert (moved.value.fields, len(puts(account))) == ({"hub_error": "version_conflict"}, 1)


@pytest.mark.parametrize(
    ("refusal", "reason", "fields"),
    [
        (PlatformError("hub_refused", hub_error="version_conflict"), "stale", {}),
        (PlatformError("hub_refused", hub_error="forbidden"), "failed", {"code": "forbidden"}),
        # Review 2 of #2372 at e7bc384: an answer without a hub code (`hub.py`) is named by its reason
        (PlatformError("hub_refused", reason="response_invalid", status=502), "failed", {"code": "response_invalid"}),
        (PlatformError("hub_unreachable"), "failed", {"code": "hub_unreachable"}),
    ],
)
def test_a_refused_later_request_keeps_the_stored_organizations_and_the_next_record_goes_on(
    monkeypatch: pytest.MonkeyPatch, refusal: PlatformError, reason: str, fields: dict[str, Any]
) -> None:
    # Review 2 of #2372 at 3cc55cd, finding 3: each request commits on its own, so a refusal of a later one never hides
    # the organizations the first one stored; the record is named in `written` with those and in `skipped` with the
    # refusal and the others, and the next record is written all the same
    orgs = sorted(f"0193002d-0000-7000-8000-{0xE00 + index:012x}" for index in range(subaddresses.MAX_WRITE + 2))
    entries = [entry(REC, sealed=[], due=orgs, version=3), entry(SECOND, sealed=[], due=[ORG], version=2)]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    account.members.update(orgs)
    account.later[f"/v1/subscriptions/{REC}/addresses"] = refusal
    listed = {"subscriptions": [{"id": REC, "email": "rec@example.com"}, {"id": SECOND, "email": "two@example.com"}]}
    monkeypatch.setattr(subscriptions, "overview", overview(listed, {REC: 3, SECOND: 2}))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    first, rest = orgs[: subaddresses.MAX_WRITE], orgs[subaddresses.MAX_WRITE :]
    assert found["written"] == [{**row(REC), "orgs": first}, {**row(SECOND), "orgs": [ORG]}]
    assert found["skipped"] == [skip(REC, reason, orgs=rest, **fields)]
    assert [(path.split("/")[3], len(body["addresses"])) for path, body in puts(account)] == [
        (REC, subaddresses.MAX_WRITE),
        (REC, 2),
        (SECOND, 1),
    ]


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (PlatformError("hub_refused", hub_error="unavailable"), "unavailable"),
        (CryptoError("log_signature"), "log_signature"),
        (KeyError(OTHER_ORG), "log_missing"),
        # Review 2 of #2372 at 1ac394b, finding 1: what `Account.org_log` really raises for a log the hub served that
        # does not verify - its code is `hub_refused`, so the code named is its reason, never `hub_refused`
        (LogUnverifiable("hub_refused", reason="log_genesis"), "log_genesis"),
        (LogUnverifiable("hub_refused", reason="log_chain"), "log_chain"),
        (LogUnverifiable("hub_refused", reason="founder_untrusted"), "founder_untrusted"),
        (LogUnverifiable("hub_refused", reason="log_signature"), "log_signature"),
        # Review 2 of #2372 at e7bc384: the plain refusals without a hub code `Account.org_log` and the hub client raise
        # (`account.unverified` for a platform log that does not verify or a page out of form, `hub.py` for an answer
        # without a hub code, a missing platform root key) are named by their reason, never `hub_refused`
        (PlatformError("hub_refused", reason="log_signature"), "log_signature"),
        (PlatformError("hub_refused", reason="response_invalid", status=502), "response_invalid"),
        (PlatformError("invalid_argument", reason="platform_root_key_missing"), "platform_root_key_missing"),
        (PlatformError("hub_unreachable"), "hub_unreachable"),
    ],
)
def test_an_organization_whose_log_is_unavailable_is_named_and_the_others_go_on(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, code: str
) -> None:
    # Review 2 of #2372 at 4ca9ea6, finding 3: the log of a due organization that cannot be read or verified never
    # aborts the command and never gives an epoch: that organization is named in `skipped` with the code and its next
    # step, the record's other organizations are written, and so are the records after it
    third, fourth = "0193002d-0000-7000-8000-0000000000c4", "0193002d-0000-7000-8000-0000000000c5"
    entries = [
        entry(REC, sealed=[], due=[ORG]),
        entry(SECOND, sealed=[], due=[ORG, OTHER_ORG]),
        entry(third, sealed=[], due=[OTHER_ORG, ORG]),
        entry(fourth, sealed=[], due=[ORG]),
    ]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    account.unlogged[OTHER_ORG] = failure
    listed = {
        "subscriptions": [
            {"id": REC, "email": "rec@example.com"},
            {"id": SECOND, "email": "two@example.com"},
            {"id": third, "email": "three@example.com"},
            {"id": fourth, "email": "four@example.com"},
        ]
    }
    monkeypatch.setattr(subscriptions, "overview", overview(listed))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found["written"] == [
        {**row(REC), "orgs": [ORG]},
        {**row(SECOND), "orgs": [ORG]},
        {**row(third), "orgs": [ORG]},
        {**row(fourth), "orgs": [ORG]},
    ]
    assert found["skipped"] == [
        skip(SECOND, "no_log", org=OTHER_ORG, code=code),
        skip(third, "no_log", org=OTHER_ORG, code=code),
    ]
    # no request names the organization whose epoch is unknown
    assert {item["org_id"] for _path, body in puts(account) for item in body["addresses"]} == {ORG}
    assert [path.split("/")[3] for path, _body in puts(account)] == [REC, SECOND, third, fourth]


def test_an_organization_whose_log_names_no_epoch_is_named_and_never_written(monkeypatch: pytest.MonkeyPatch) -> None:
    # Review 2 of #2372 at 1ac394b, finding 2: the log state answers epoch 0 for a scope it does not know; no item is
    # prepared for it - only the writable organization is sent, the other is named `no_log` with `epoch_unknown`, and
    # the next record goes on
    entries = [entry(SECOND, sealed=[], due=[ORG, OTHER_ORG]), entry(REC, sealed=[], due=[ORG])]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    account.epochs[OTHER_ORG] = 0
    listed = {"subscriptions": [{"id": SECOND, "email": "two@example.com"}, {"id": REC, "email": "rec@example.com"}]}
    monkeypatch.setattr(subscriptions, "overview", overview(listed))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found["written"] == [{**row(SECOND), "orgs": [ORG]}, {**row(REC), "orgs": [ORG]}]
    assert found["skipped"] == [skip(SECOND, "no_log", org=OTHER_ORG, code="epoch_unknown")]
    assert [path.split("/")[3] for path, _body in puts(account)] == [SECOND, REC]
    assert [(item["org_id"], item["epoch"]) for _path, body in puts(account) for item in body["addresses"]] == [
        (ORG, EPOCH),
        (ORG, EPOCH),
    ]


def test_a_record_whose_address_cannot_be_sealed_is_named_and_the_next_one_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the sibling of finding 3 of Review 2 of #2372 at 4ca9ea6: sealing runs inside the error handling, so a record that
    # cannot be sealed (here an ID that is no record's) is named `unsealed` with the code and never ends the command
    entries = [entry("no-record", sealed=[], due=[ORG]), entry(REC, sealed=[], due=[ORG])]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    listed = {"subscriptions": [{"id": "no-record", "email": "x@example.com"}, {"id": REC, "email": "rec@example.com"}]}
    monkeypatch.setattr(subscriptions, "overview", overview(listed))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found["written"] == [{**row(REC), "orgs": [ORG]}]
    assert found["skipped"] == [skip("no-record", "unsealed", code="header_invalid")]
    assert [path.split("/")[3] for path, _body in puts(account)] == [REC]


def test_a_write_of_a_version_a_login_replaced_is_named_stale_and_the_others_go_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The second review of #2312, finding 1: the hub refuses a write whose version a login replaced since the read
    # (`409 version_conflict`); the record is named `stale` (the next run reads it again) and the others are written
    entries = [entry(REC, sealed=[], due=[ORG], version=4), entry(SECOND, sealed=[], due=[ORG], version=2)]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    account.stale = {REC}
    listed = {"subscriptions": [{"id": REC, "email": "rec@example.com"}, {"id": SECOND, "email": "two@example.com"}]}
    monkeypatch.setattr(subscriptions, "overview", overview(listed, {REC: 4, SECOND: 2}))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert (found["written"], found["skipped"]) == ([{**row(SECOND), "orgs": [ORG]}], [skip(REC, "stale", orgs=[ORG])])
    assert [body["version"] for method, _path, body in account.calls if method == "PUT"] == [4, 2]
    # finding 5 of the second review of #2312: any other refusal of the hub is no stale version; the record is named
    # `failed` with the hub's code and the others are written all the same
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    account.refusals[f"/v1/subscriptions/{REC}/addresses"] = PlatformError("hub_refused", hub_error="forbidden")
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found["written"] == [{**row(SECOND), "orgs": [ORG]}]
    assert found["skipped"] == [skip(REC, "failed", code="forbidden", orgs=[ORG])]


def test_the_owners_write_names_the_opened_version_never_the_newer_one_of_the_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review 1 of #2355, finding 1: the list names version 4 while the records the command opened are older (a login
    # stored the new one between the reads); each write names the opened version and the hub refuses it
    entries = [
        entry(REC, sealed=[], due=[ORG], version=4),
        {"id": PROGRAM, "kind": "openai_subscription", "version": 4, "sealed": [], "due": [ORG]},
    ]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    account.held = {REC: 4, PROGRAM: 4}
    listed = {
        "subscriptions": [
            {"id": REC, "email": "former@example.com"},
            {"id": PROGRAM, "email": "former-gpt@example.com"},
        ]
    }
    monkeypatch.setattr(subscriptions, "overview", overview(listed, {REC: 3, PROGRAM: 2}))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found["written"] == []
    assert found["skipped"] == [skip(REC, "stale", orgs=[ORG]), skip(PROGRAM, "stale", orgs=[ORG])]
    assert [body["version"] for method, _path, body in account.calls if method == "PUT"] == [3, 2]


def test_an_admins_write_names_the_version_of_the_record_in_the_answer_never_the_newer_one_of_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review 1 of #2355, finding 1: the hub reads `records` and `addresses` of one answer in separate statements, so a
    # login between them gives the record of version 1 next to `version` 2; the write names 1 and is refused
    path = f"/v1/orgs/{ORG}/subscriptions?records=sealed"
    answer = {
        "subscriptions": [{"id": REC}],
        "records": [{"id": REC, "record": {"r": 1, "sig": SIG}}],
        "addresses": [{"id": REC, "kind": "claude_subscription", "version": 2, "sealed": [], "due": [ORG]}],
    }
    account = Account({path: answer})
    account.held = {REC: 2}
    monkeypatch.setattr(
        subscriptions,
        "open_own",
        lambda _account, _id, _found, _keys, *, org, kind: (
            {"version": 1},
            {"email": "former@example.com", "kind": "setup_token"},
        ),
    )
    found = subaddresses.store(account, type("Args", (), {"org": ORG})(), None)
    assert (found["written"], found["skipped"]) == ([], [skip(REC, "stale", orgs=[ORG])])
    assert [body["version"] for method, _path, body in account.calls if method == "PUT"] == [1]


def test_a_verified_record_without_an_address_keeps_the_stored_one_that_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    # ADR-1892 sections 6c and 6e: the measuring device asks the provider for the address of an earlier setup token,
    # whose record names none, so the stored one that opens stays; one that does not open (another record's here) names
    # nobody, so the record needs a login. A record that does not verify is never taken for one without an address, so
    # nothing of it is written (the second review of #2312, finding 3)
    kept = "0193002d-0000-7000-8000-000000000f01"
    entries = [
        entry(REC, sealed=[sealed("former@example.com", record=SECOND)], due=[], version=3),
        entry(SECOND, sealed=[sealed("kept@example.com", record=SECOND)], due=[]),
        entry(kept, sealed=[sealed("provider@example.com", record=kept)], due=[]),
    ]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    listed = {
        "subscriptions": [
            {"id": REC, "email": None},
            {"id": SECOND, "email": "kept-claim@example.com", "unverifiable": "decrypt_failed"},
            {"id": kept, "email": None},
        ]
    }
    monkeypatch.setattr(subscriptions, "overview", overview(listed, {REC: 3}))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found == {
        "org_id": None,
        "written": [],
        "skipped": [skip(REC, "needs_login"), skip(SECOND, "unreadable")],
    }
    assert puts(account) == []


def test_the_stored_address_of_another_version_is_never_taken_for_the_opened_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # a setup token of another account logged in between the two reads: the entry still holds the former address
    entries = [entry(REC, sealed=[sealed("former@example.com", record=REC)], due=[ORG], version=2)]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    listed = {"subscriptions": [{"id": REC, "email": None}]}
    monkeypatch.setattr(subscriptions, "overview", overview(listed, {REC: 3}))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert (found["written"], found["skipped"]) == ([], [skip(REC, "stale")])
    assert puts(account) == []


@pytest.mark.parametrize("case", ["named", "nameless", "after_the_read", "gone"])
def test_the_address_of_a_deleted_record_is_never_stored_for_the_one_created_again(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Between the list and the read of the record it is deleted and created again under its ID at the same version, for
    another account: only the address the hub keeps for the new record counts. One created again after the read has
    another signature than the opened one, so the hub refuses the write."""
    due: dict[str, Any] = {"address": None, "owner_due": True}
    former = {**entry(REC, sealed=[sealed("former@example.com")], due=[]), **due}
    seals = [] if case == "nameless" else [sealed("new@example.com")]
    account = Account({"/v1/me/subscriptions": {"own_addresses": [former]}})
    read = overview({"subscriptions": [{"id": REC, "email": None}]})

    def opened(*args: Any, **options: Any) -> dict[str, Any]:
        entries = [] if case == "gone" else [{**entry(REC, sealed=seals, due=[]), **due}]
        account.answers["/v1/me/subscriptions"] = {"own_addresses": entries}
        account.signed = {REC: "B" * 86 if case == "after_the_read" else SIG}
        return dict(read(*args, **options))

    monkeypatch.setattr(subscriptions, "overview", opened)
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    written = [{**row(REC), "orgs": [], "own": True}] if case == "named" else []
    skipped = {"nameless": [skip(REC, "needs_login")], "after_the_read": [skip(REC, "stale", orgs=[])]}
    assert (found["written"], found["skipped"]) == (written, skipped.get(case, []))
    sent = [own_address(body["address"]) for _path, body in puts(account)]
    assert sent == (["new@example.com"] if case in ("named", "after_the_read") else [])


def test_an_admin_stores_the_organizations_addresses_from_one_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    path = f"/v1/orgs/{ORG}/subscriptions?records=sealed"
    answer = {
        "subscriptions": [{"id": REC}, {"id": SECOND}],
        "records": [{"id": REC, "record": {"r": 1, "sig": SIG}}, {"id": SECOND, "record": {"r": 2, "sig": SIG}}],
        "addresses": [
            {"id": REC, "kind": "claude_subscription", "version": 1, "sealed": [], "due": [ORG]},
            {"id": SECOND, "kind": "claude_subscription", "version": 1, "sealed": [], "due": [ORG]},
        ],
    }
    account = Account({path: answer})

    def open_own(_account: object, record_id: str, found: dict[str, Any], _keys: object, *, org: str, kind: str) -> Any:
        assert (found["owner_id"], org, kind) == (ORG, ORG, "claude_subscription")
        if record_id == SECOND:
            raise subscriptions.Unverifiable("decrypt_failed")
        return {"version": 1}, {"email": "team@example.com", "kind": "setup_token", "mailbox": dict(MAILBOX)}

    monkeypatch.setattr(subscriptions, "open_own", open_own)
    found = subaddresses.store(account, type("Args", (), {"org": ORG})(), None)
    assert found == {
        "org_id": ORG,
        "written": [{**row(REC), "orgs": [ORG]}],
        "skipped": [skip(SECOND, "unreadable")],
    }
    # one read of the organization's list, never one per record
    assert [(method, called) for method, called, _body in account.calls] == [
        ("GET", path),
        ("PUT", f"/v1/subscriptions/{REC}/addresses"),
    ]


PROGRAM_BODIES: dict[str, dict[str, Any]] = {
    "opened": {"token": jwt({"email": "org-gpt@example.com"}), "refresh_token": "r"},
    "owner_mismatch": {"token": jwt({"email": "org-gpt@example.com"})},
    "wrong_kind": {"token": jwt({"email": "org-gpt@example.com"})},
    "unverifiable": {"token": jwt({"email": "org-gpt@example.com"})},
    # Review 2 of #2355, finding 3: bodies that do not pass `contracts/credentials/openai_subscription.json`
    "empty": {},
    "token_not_text": {"token": 5},
    "unknown_field": {"token": jwt({"email": "org-gpt@example.com"}), "address": "org-gpt@example.com"},
    # a valid login without an address (a refused renewal): it keeps the stored one that opens
    "addressless": {"relogin": "renewal_refused"},
}


@pytest.mark.parametrize("case", list(PROGRAM_BODIES))
def test_an_admin_stores_the_address_of_the_organizations_program_login_only_from_its_opened_record(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    # `_org_emails` for the second provider: a record of another owner or of another signed kind is never opened, one
    # that does not verify or whose body does not pass its contract is left out and never ends the stored address, and a
    # valid one without an address keeps it (`open_own` decides; only the cryptography below it is replaced)
    path = f"/v1/orgs/{ORG}/subscriptions?records=sealed"
    owner = OTHER_ORG if case == "owner_mismatch" else ORG
    kind = "claude_subscription" if case == "wrong_kind" else "openai_subscription"
    record = {"header": {"id": PROGRAM, "owner": owner, "kind": kind, "version": 1, "epoch": 1}, "sig": SIG}
    stored = [sealed("former-gpt@example.com", record=PROGRAM)]
    answer = {
        "subscriptions": [],
        "records": [],
        "program_records": [{"kind": "openai_subscription", "record": record}],
        "addresses": [{"id": PROGRAM, "kind": "openai_subscription", "version": 1, "sealed": stored, "due": []}],
    }
    account = Account({path: answer})
    opened: list[str] = []

    def author_key(_account: object, header: dict[str, Any], *_rest: object) -> bytes:
        opened.append(header["id"])
        if case == "unverifiable":
            raise subscriptions.Unverifiable("author_not_writer")
        return b"k"

    monkeypatch.setattr(subscriptions, "_author_key", author_key)
    monkeypatch.setattr(subscriptions, "_left_above", lambda *_args: False)
    monkeypatch.setattr(subscriptions, "verify_credential", lambda found, _key: found["header"])
    monkeypatch.setattr(subscriptions, "open_credential", lambda *_args: body_json(PROGRAM_BODIES[case]))
    found = subaddresses.store(account, type("Args", (), {"org": ORG})(), None)
    assert opened == ([] if case in ("owner_mismatch", "wrong_kind") else [PROGRAM])
    sent_bodies = [sent for _path, sent in puts(account)]
    if case == "addressless":
        assert (found["written"], found["skipped"], sent_bodies) == ([], [], [])
    elif case != "opened":
        # nothing of it is written: the stored address stays, and the record is named with why (finding 5)
        assert (found["written"], found["skipped"], sent_bodies) == ([], [skip(PROGRAM, "unreadable")], [])
    else:
        assert (found["written"], found["skipped"]) == ([{**row(PROGRAM), "orgs": [ORG]}], [])
        [sent] = sent_bodies
        assert (sent["version"], sent["sig"]) == (1, SIG)
        [item] = sent["addresses"]
        assert _opened(account, PROGRAM, item) == "org-gpt@example.com"


def test_only_an_admin_stores_an_organizations_addresses() -> None:
    account = Account(admin=False)
    with pytest.raises(PlatformError) as refused:
        subaddresses.store(account, type("Args", (), {"org": ORG})(), None)
    assert refused.value.code == "not_admin"
    assert account.calls == []
