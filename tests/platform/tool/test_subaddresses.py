"""U-TOOL-subscriptions (owner order of 2026-12-23, ADR-1892 section 6c as amended): the agent tool names every
subscription by its e-mail address by the rule of the web (`agent_platform.subaddresses`): another owner's by the
address the hub returns with its row, opened with the organization's member key, else the hub's or the reader's reason
with its ID and the repair; the own login of the second program by the address its token names. `subscriptions
addresses` stores the addresses that are due under the record version the hub named, in requests of at most fifty, ends
the stored address of a verified record that names none, and reports every record it could not store with the reason
and the next step. Every address is invented (example.com)."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from agent_platform import orgsubs, subaddresses, subscriptions
from agent_platform.errors import PlatformError
from agent_runner.crypto.log.state import ORG as LOG_ORG
from agent_runner.crypto.subaddress import open_address, seal_address

ORG = "0193002d-0000-7000-8000-0000000000d1"
OTHER_ORG = "0193002d-0000-7000-8000-0000000000d2"
USER = "0193002d-0000-7000-8000-0000000000a1"
REC = "0193002d-0000-7000-8000-0000000000c1"
SECOND = "0193002d-0000-7000-8000-0000000000c2"
PROGRAM = "0193002d-0000-7000-8000-0000000000c3"
KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))
EPOCH = 3


class State:
    def __init__(self, admin: bool) -> None:
        self.admin = admin

    def epoch(self, scope: str, scope_id: str) -> int:
        assert scope == LOG_ORG
        return EPOCH

    def is_admin(self, user: str) -> bool:
        return self.admin and user == USER


class Log:
    def __init__(self, admin: bool) -> None:
        self.state = State(admin)


class Account:
    """The few parts of an opened account the module reads: the member keys of `ORG` at `EPOCH` (none of
    `OTHER_ORG`), the verified log and the hub's answers by path; every call is recorded."""

    def __init__(self, answers: dict[str, Any] | None = None, *, admin: bool = True) -> None:
        self.user_id = USER
        self.answers = answers or {}
        self.calls: list[tuple[str, str, Any]] = []
        self.key_reads: list[str] = []
        self.admin = admin
        self.refusals: dict[str, PlatformError] = {}

    def keys(self, org: str) -> dict[Any, bytes]:
        self.key_reads.append(org)
        if org != ORG:
            raise PlatformError("hub_refused", reason="unavailable")
        return {(LOG_ORG, ORG, EPOCH): KEY}

    def org_log(self, org: str) -> Log:
        return Log(self.admin)

    def org_cred_keys(self, org: str) -> dict[int, bytes]:
        return {1: b"c" * 32}

    def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        self.calls.append((method, path, body))
        if method == "PUT":
            if path in self.refusals:
                raise self.refusals[path]
            return {"written": len(body["addresses"]), "unchanged": 0}  # type: ignore[index]
        return dict(self.answers[path])


def entry(
    record: str, sealed_addresses: list[Any], due: list[str], version: int = 1, kind: str = "claude_subscription"
) -> dict[str, Any]:
    """An entry of the writer as the hub names it (`own_addresses`, `addresses`)."""
    return {"id": record, "kind": kind, "version": version, "sealed": sealed_addresses, "due": due}


def puts(account: Account) -> list[tuple[str, Any]]:
    """The writes of `account` in order, by path."""
    return [(path, body) for method, path, body in account.calls if method == "PUT"]


def sealed(email: str, *, record: str = REC, key: bytes = KEY, epoch: int = EPOCH) -> dict[str, Any]:
    text = seal_address(key, org_id=ORG, epoch=EPOCH, record_id=record, email=email)
    return {"org_id": ORG, "epoch": epoch, "sealed": text}


def jwt(claims: object) -> str:
    def part(value: object) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(claims)}.sig"


# --- naming ---------------------------------------------------------------------------------------------------------


def test_a_row_of_another_owner_is_named_by_the_address_the_hub_returns_opened_with_the_member_key() -> None:
    account = Account()
    opener = subaddresses.Opener(account)
    found = subaddresses.named(opener, REC, {"sealed": sealed("seat@example.com"), "missing": None}, ORG)
    assert found == {"title": "seat@example.com", "email": "seat@example.com"}
    # the keys of an organization are read once for every row
    subaddresses.named(opener, SECOND, {"sealed": sealed("two@example.com", record=SECOND), "missing": None})
    assert account.key_reads == [ORG]


@pytest.mark.parametrize("reason", subaddresses.HUB_MISSING)
def test_the_hubs_reason_with_the_id_and_the_repair(reason: str) -> None:
    found = subaddresses.named(subaddresses.Opener(Account()), REC, {"sealed": None, "missing": reason}, ORG)
    assert found["address_missing"] == reason
    assert REC in found["title"]
    # the tool names its own command beside the page's step; an admin's step names the organization
    assert "agent-platform subscriptions addresses" in found["title"]
    if reason.startswith("admins"):
        assert f"--org {ORG}" in found["title"]
    # finding 4 of the second review of #2312: the pool's repair names the operator who owns the subscription, never
    # any operator
    if reason == "outside":
        assert "only the platform operator who owns this subscription" in found["title"]


def test_an_address_that_does_not_open_or_has_no_key_is_never_called_not_stored() -> None:
    opener = subaddresses.Opener(Account())
    # bound to another record: it does not open with the key (`unopened`)
    moved = {"sealed": sealed("seat@example.com", record=SECOND), "missing": None}
    assert subaddresses.named(opener, REC, moved, ORG)["address_missing"] == "unopened"
    wrong = {"sealed": sealed("seat@example.com", key=OTHER_KEY), "missing": None}
    assert subaddresses.named(opener, REC, wrong)["address_missing"] == "unopened"
    # an epoch whose key the reader does not hold, an organization whose keys cannot be read: not loaded
    stale = {"sealed": sealed("seat@example.com", epoch=EPOCH + 1), "missing": None}
    assert subaddresses.named(opener, REC, stale)["address_missing"] == "unloaded"
    elsewhere = {"sealed": {**sealed("seat@example.com"), "org_id": OTHER_ORG}, "missing": None}
    assert subaddresses.named(opener, REC, elsewhere)["address_missing"] == "unloaded"
    # an older hub sends none, a malformed one is no address either
    for value in (None, {}, {"sealed": None, "missing": "nobody"}, {"sealed": {"org_id": ORG}, "missing": None}):
        assert subaddresses.named(opener, REC, value)["address_missing"] == "unloaded", value


def test_the_sentences_name_the_id_and_a_token_files_label() -> None:
    assert subaddresses.missing("gone", REC)["title"].startswith(f"Subscription {REC} is no longer in your list")
    found = subaddresses.missing("file", "operator:seat-b", label="seat-b")
    assert found == {
        "title": "Token file seat-b (subscription operator:seat-b) - it has no address; add the subscription under"
        " “Add subscription” to show its address.",
        "address_missing": "file",
    }
    # an admin's step without a known organization names the placeholder, never another organization
    assert "--org <org_id>" in subaddresses.missing("admins", REC)["title"]


def test_an_own_record_by_its_address_or_why_it_shows_none() -> None:
    assert subaddresses.own_title({"id": REC, "email": "own@example.com"}) == {"title": "own@example.com"}
    assert subaddresses.own_title({"id": REC, "email": None})["address_missing"] == "none"
    assert subaddresses.own_title({"id": REC, "unverifiable": "decrypt_failed"})["address_missing"] == "unverifiable"
    assert subaddresses.own_title({"id": REC, "status": "unverifiable", "email": "x@example.com"})[
        "address_missing"
    ] == ("unverifiable")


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


def test_the_second_programs_own_login_is_titled_from_its_opened_record() -> None:
    assert subaddresses.program_title((PROGRAM, "gpt@example.com"), PROGRAM) == {
        "title": "gpt@example.com",
        "email": "gpt@example.com",
    }
    assert subaddresses.program_title((PROGRAM, None), PROGRAM)["address_missing"] == "program"
    assert subaddresses.program_title("unopened", PROGRAM)["address_missing"] == "unopened"
    # another login (a newer one stored meanwhile) or none: not loaded
    assert subaddresses.program_title((REC, "gpt@example.com"), PROGRAM)["address_missing"] == "unloaded"
    assert subaddresses.program_title(None, PROGRAM)["address_missing"] == "unloaded"


def test_the_own_program_login_is_opened_and_its_body_cleared(monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"token": jwt({"email": "gpt@example.com"}), "kind": "oauth"}
    monkeypatch.setattr(orgsubs, "_own_program", lambda _account: (PROGRAM, 2, body))
    assert subaddresses.own_program(Account()) == (PROGRAM, "gpt@example.com")
    assert body == {}
    monkeypatch.setattr(orgsubs, "_own_program", lambda _account: None)
    assert subaddresses.own_program(Account()) is None

    def refused(_account: object) -> None:
        raise subscriptions.Unverifiable("decrypt_failed")

    monkeypatch.setattr(orgsubs, "_own_program", refused)
    assert subaddresses.own_program(Account()) == "unopened"


# --- storing ---------------------------------------------------------------------------------------------------------


def _opened(account: Account, record: str, sealed_address: dict[str, Any]) -> str:
    return open_address(KEY, org_id=ORG, epoch=EPOCH, record_id=record, sealed=sealed_address["sealed"])


def test_the_owner_stores_what_is_due_and_what_no_longer_opens_to_its_record(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [
        # due in the organization
        entry(REC, [], [ORG], 4),
        # stored, but no longer the record's address (a login with a new account an older client did not clear)
        entry(SECOND, [sealed("old@example.com", record=SECOND)], [], 2),
        # stored and current: nothing to write
        entry("0193002d-0000-7000-8000-0000000000c4", [], []),
        entry(PROGRAM, [], [ORG], 1, "openai_subscription"),
    ]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    listed = {
        "subscriptions": [
            {"id": REC, "email": "rec@example.com"},
            {"id": SECOND, "email": "new@example.com"},
            {"id": "0193002d-0000-7000-8000-0000000000c4", "email": "kept@example.com"},
        ]
    }
    monkeypatch.setattr(subscriptions, "overview", lambda _account, named=True, addresses=None: listed)
    monkeypatch.setattr(subaddresses, "own_program", lambda _account: (PROGRAM, "gpt@example.com"))
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found == {
        "org_id": None,
        "written": [{"id": REC, "orgs": [ORG]}, {"id": SECOND, "orgs": [ORG]}, {"id": PROGRAM, "orgs": [ORG]}],
        "skipped": [],
    }
    writes = dict(puts(account))
    assert list(writes) == [f"/v1/subscriptions/{record}/addresses" for record in (REC, SECOND, PROGRAM)]
    # one request per record naming the version the list read, each address sealed for its organization, epoch and
    # record
    for record, email, version in (
        (REC, "rec@example.com", 4),
        (SECOND, "new@example.com", 2),
        (PROGRAM, "gpt@example.com", 1),
    ):
        body = writes[f"/v1/subscriptions/{record}/addresses"]
        assert body["version"] == version
        [item] = body["addresses"]
        assert (item["org_id"], item["epoch"], _opened(account, record, item)) == (ORG, EPOCH, email)


def test_a_record_that_does_not_open_or_lacks_a_key_is_skipped_with_its_reason_and_next_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entries = [
        entry(REC, [], [ORG]),
        entry(SECOND, [], [OTHER_ORG]),
        entry(PROGRAM, [], [ORG], 1, "openai_subscription"),
    ]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    # REC does not verify here; the second program's record could not be read (never taken for one naming none)
    listed = {
        "subscriptions": [
            {"id": REC, "status": "unverifiable", "email": "x@example.com"},
            {"id": SECOND, "email": "two@example.com"},
        ]
    }
    monkeypatch.setattr(subscriptions, "overview", lambda _account, named=True, addresses=None: listed)
    monkeypatch.setattr(subaddresses, "own_program", lambda _account: "unopened")
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found["written"] == []
    assert [(item["id"], item["reason"]) for item in found["skipped"]] == [
        (REC, "unreadable"),
        (SECOND, "no_key"),
        (PROGRAM, "unreadable"),
    ]
    assert all(item["next"] == subaddresses.STEPS[item["reason"]] for item in found["skipped"])
    assert puts(account) == []


def test_a_verified_record_that_names_no_address_ends_the_stored_one(monkeypatch: pytest.MonkeyPatch) -> None:
    # finding 3 of the second review of pull request 2312: a record replaced by one that names no address (a setup
    # token) never keeps the former account's address
    entries = [entry(REC, [sealed("former@example.com")], [], 6), entry(SECOND, [], [OTHER_ORG], 2)]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    listed = {"subscriptions": [{"id": REC, "email": None}, {"id": SECOND, "email": None}]}
    monkeypatch.setattr(subscriptions, "overview", lambda _account, named=True, addresses=None: listed)
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    # no member key is needed to end one: OTHER_ORG's ends as well
    assert found == {
        "org_id": None,
        "written": [{"id": REC, "ended": [ORG]}, {"id": SECOND, "ended": [OTHER_ORG]}],
        "skipped": [],
    }
    assert puts(account) == [
        (
            f"/v1/subscriptions/{REC}/addresses",
            {"version": 6, "addresses": [{"org_id": ORG, "epoch": EPOCH, "sealed": None}]},
        ),
        (
            f"/v1/subscriptions/{SECOND}/addresses",
            {"version": 2, "addresses": [{"org_id": OTHER_ORG, "epoch": EPOCH, "sealed": None}]},
        ),
    ]


def test_a_stale_or_refused_record_is_reported_and_the_others_are_written(monkeypatch: pytest.MonkeyPatch) -> None:
    third = "0193002d-0000-7000-8000-0000000000c4"
    entries = [entry(REC, [], [ORG]), entry(SECOND, [], [ORG]), entry(third, [], [ORG])]
    account = Account({"/v1/me/subscriptions": {"own_addresses": entries}})
    listed = {"subscriptions": [{"id": record, "email": "seat@example.com"} for record in (REC, SECOND, third)]}
    monkeypatch.setattr(subscriptions, "overview", lambda _account, named=True, addresses=None: listed)
    # a login stored a newer version of REC since the list was read; the hub refuses SECOND
    account.refusals[f"/v1/subscriptions/{REC}/addresses"] = PlatformError(
        "hub_refused", hub_error="version_conflict", status=409
    )
    account.refusals[f"/v1/subscriptions/{SECOND}/addresses"] = PlatformError(
        "hub_refused", hub_error="forbidden", status=403
    )
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found["written"] == [{"id": third, "orgs": [ORG]}]
    assert found["skipped"] == [
        {"id": REC, "reason": "stale", "next": subaddresses.STEPS["stale"]},
        {"id": SECOND, "reason": "failed", "next": subaddresses.STEPS["failed"], "code": "forbidden"},
    ]


@pytest.mark.parametrize(
    "count", [subaddresses.MAX_WRITE, subaddresses.MAX_WRITE + 1, 2 * subaddresses.MAX_WRITE + 1]
)
def test_a_record_due_in_many_organizations_is_written_in_requests_of_at_most_fifty(
    monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    # finding 6 of the second review of pull request 2312
    orgs = [f"0193002d-0000-7000-8000-{0xE00 + index:012x}" for index in range(count)]
    account = Account({"/v1/me/subscriptions": {"own_addresses": [entry(REC, [], orgs, 3)]}})
    listed = {"subscriptions": [{"id": REC, "email": None}]}
    monkeypatch.setattr(subscriptions, "overview", lambda _account, named=True, addresses=None: listed)
    found = subaddresses.store(account, type("Args", (), {"org": None})(), None)
    assert found["written"] == [{"id": REC, "ended": sorted(orgs)}]
    sizes = [len(body["addresses"]) for _path, body in puts(account)]
    assert sizes == [min(subaddresses.MAX_WRITE, count - start) for start in range(0, count, subaddresses.MAX_WRITE)]
    assert {body["version"] for _path, body in puts(account)} == {3}
    assert [item["org_id"] for _path, body in puts(account) for item in body["addresses"]] == sorted(orgs)


def test_an_admin_stores_the_organizations_addresses_from_one_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    path = f"/v1/orgs/{ORG}/subscriptions?records=sealed"
    answer = {
        "subscriptions": [],
        "records": [{"id": REC, "record": {"r": 1}}, {"id": SECOND, "record": {"r": 2}}],
        "addresses": [entry(REC, [], [ORG], 5), entry(SECOND, [], [ORG])],
    }
    account = Account({path: answer})

    def open_own(_account: object, record_id: str, found: dict[str, Any], _keys: object, *, org: str) -> Any:
        assert (found["owner_id"], org) == (ORG, ORG)
        if record_id == SECOND:
            raise subscriptions.Unverifiable("decrypt_failed")
        return {}, {"email": "team@example.com", "mailbox": {"password": "x"}}

    monkeypatch.setattr(subscriptions, "open_own", open_own)
    monkeypatch.setattr("agent_platform.reader.excluded", lambda _account, _log: frozenset())
    monkeypatch.setattr("agent_runner.crypto.log.wraps.cred_readers", lambda _states, _org, _excluded: frozenset())
    found = subaddresses.store(account, type("Args", (), {"org": ORG})(), None)
    assert found == {
        "org_id": ORG,
        "written": [{"id": REC, "orgs": [ORG]}],
        "skipped": [{"id": SECOND, "reason": "unreadable", "next": subaddresses.STEPS["unreadable"]}],
    }
    # one read of the organization's list, never one per record; the write names the version of the same answer
    assert [(method, called) for method, called, _body in account.calls] == [
        ("GET", path),
        ("PUT", f"/v1/subscriptions/{REC}/addresses"),
    ]
    assert account.calls[-1][2]["version"] == 5


@pytest.mark.parametrize("case", ["opened", "owner_mismatch", "unverifiable"])
def test_an_admin_stores_the_address_of_the_organizations_program_login_only_from_its_opened_record(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    # the program loop of `_org_emails`: a record of another owner is never opened, one that does not verify is left
    # out, and the opened one's body is cleared once its token named the address
    path = f"/v1/orgs/{ORG}/subscriptions?records=sealed"
    owner = OTHER_ORG if case == "owner_mismatch" else ORG
    answer = {
        "subscriptions": [],
        "records": [],
        "program_records": [{"kind": "openai_subscription", "record": {"header": {"id": PROGRAM, "owner": owner}}}],
        "addresses": [entry(PROGRAM, [], [ORG], 1, "openai_subscription")],
    }
    account = Account({path: answer})
    body = {"token": jwt({"email": "org-gpt@example.com"}), "refresh_token": "r"}
    opened: list[str] = []

    def open_record(_log: object, _readers: object, _keys: object, record: Any) -> tuple[int, dict[str, Any]]:
        opened.append(record["header"]["id"])
        if case == "unverifiable":
            raise subscriptions.Unverifiable("author_not_writer")
        return 1, body

    monkeypatch.setattr(orgsubs, "_opened_org_record", open_record)
    monkeypatch.setattr("agent_platform.reader.excluded", lambda _account, _log: frozenset())
    monkeypatch.setattr("agent_runner.crypto.log.wraps.cred_readers", lambda _states, _org, _excluded: frozenset())
    found = subaddresses.store(account, type("Args", (), {"org": ORG})(), None)
    assert opened == ([] if case == "owner_mismatch" else [PROGRAM])
    if case != "opened":
        skipped = [{"id": PROGRAM, "reason": "unreadable", "next": subaddresses.STEPS["unreadable"]}]
        assert (found["written"], found["skipped"]) == ([], skipped)
        assert [method for method, _path, _body in account.calls] == ["GET"]
        return
    assert (found["written"], found["skipped"]) == ([{"id": PROGRAM, "orgs": [ORG]}], [])
    assert body == {}
    [item] = account.calls[-1][2]["addresses"]
    assert _opened(account, PROGRAM, item) == "org-gpt@example.com"


def test_only_an_admin_stores_an_organizations_addresses() -> None:
    account = Account(admin=False)
    with pytest.raises(PlatformError) as refused:
        subaddresses.store(account, type("Args", (), {"org": ORG})(), None)
    assert refused.value.code == "not_admin"
    assert account.calls == []
