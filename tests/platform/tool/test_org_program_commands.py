"""ADR-1882, amendment of 2026-12-25, the agent tool's side: an organization's several subscriptions of the second agent
program are listed, added, logged in, renamed, logged out, moved, moved back and removed by the commands of the first
program's ones; a second login of one account is taken back and marked alike for both programs. The in-memory hub and
its account are those of `test_orgsubs`, with the routes by ID added here; the keys are real, so a written record opens
with the organization's key only."""

from __future__ import annotations

import json
import stat
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qsl

import pytest

from agent_platform import (
    cli,
    credentials,
    creds,
    devicereq,
    kas_mailbox,
    orgsubs,
    signinpage,
    sublist,
    subscriptions,
)
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_runner.crypto.credential import open_credential
from agent_runner.crypto.encoding import body_json, format_time
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.request import open_request
from tests.platform.kind_cases import own_mailboxes

from .fakes import onelist
from .test_orgsubs import (  # noqa: F401 - `account` is the fixture
    KIND,
    PROGRAM,
    TS,
    Account,
    Json,
    _held,
    _jwt,
    _own_program,
    _program,
    _program_args,
    _with_key,
    account,
)

CONTEXT: Any = SimpleNamespace(environ={}, read_stdin=lambda: "")
TEAM = "01930001-0000-7000-8000-0000000000aa"
BOX: Json = {
    "imap_host": "imap.example.com",
    "imap_port": 993,
    "imap_user": "team",
    "imap_password": "mail-password",
    "email": "team@example.com",
}


def _body(email: str | None, *, account_id: str = "acc", **words: str) -> Json:
    token = "pasted-token" if email is None else _jwt({"email": email})
    login = {"token": token, "refresh_token": "r", "account_id": account_id, "kind": "oauth_login"}
    return {**login, "expires_at": format_time(datetime.now(UTC) + timedelta(hours=6)), **words}


def _of(kind: str, email: str | None, **words: Any) -> Json:
    """A login of `kind` that names `email` (None: no address)."""
    return _body(email, **words) if kind == PROGRAM else {"token": "t", "kind": "oauth_login", "email": email, **words}


BOTH_KINDS = pytest.mark.parametrize("kind", [KIND, PROGRAM])


class Routes:
    """`GET`, `PUT` and `DELETE /v1/subscriptions/{id}` for the organization's records of either program, in front of
    the hub of `test_orgsubs`; every other route is that hub's."""

    def __init__(self, found: Account) -> None:
        self.account, self.hub, self.inner = found, found.hub, found.hub.call
        self.primary: str | None = None
        self.puts: list[Json] = []
        self.refusal: PlatformError | None = None
        self.removed_kind: str | None = PROGRAM
        self.hidden = False
        self.knows_signature = True  # False: a hub before `expected_sig`
        self.meanwhile: Callable[[], object] | None = None  # runs once before the next write (another writer)
        self.unlisted: set[str] = set()  # in the sealed records, not in the list: no outcome of a measurement yet
        self.logins: dict[str, str] = {}  # the record each `program.login` wrote, as the hub names it
        found.hub.call = self.call  # type: ignore[method-assign]

    def hold(self, body: Json, *, primary: bool = False, version: int = 1, ts: str = TS, kind: str = PROGRAM) -> str:
        record = _program(self.account, kind=kind, plain=body_json(body), version=version, ts=ts)
        return self.keep(record, primary=primary)

    def keep(self, record: Json, *, primary: bool = False) -> str:
        """The organization holds `record`; only the second program has a primary one."""
        rid = str(record["header"]["id"])
        if record["header"]["kind"] == KIND:
            self.hub.records[rid], self.hub.owners[rid] = record, self.account.org
            return rid
        self.hub.program[rid] = record
        if primary:
            self.primary = rid
        return rid

    def ids(self) -> set[str]:
        return {*self.hub.program, *self.hub.records}

    def _held(self, rid: str) -> dict[str, Json]:
        return self.hub.records if rid in self.hub.records else self.hub.program

    def opened(self, rid: str) -> Json:
        key = self.account.ok[1]
        return dict(json.loads(open_credential(key, self._held(rid)[rid], self.account.signer.sig_public())))

    def _compared(self, rid: object, version: object, sig: object) -> None:
        """The hub's comparison of the other record a write or a removal names."""
        other = self._held(str(rid)).get(str(rid))
        if other is None or (str(other["header"]["version"]), other["sig"]) != (str(version), sig):
            raise PlatformError("hub_refused", hub_error="version_conflict")

    def _remove(self, held: dict[str, Json], rid: str, only: dict[str, str]) -> Json:
        removed = held.get(rid)
        if removed is None:
            raise PlatformError("hub_refused", hub_error="not_found")
        if "compared_id" in only:
            self._compared(*(only.pop(f"compared_{name}") for name in ("id", "version", "sig")))
        if only not in ({}, {"version": str(removed["header"]["version"]), "sig": removed["sig"]}):
            raise PlatformError("hub_refused", hub_error="version_conflict")
        del held[rid]
        self.hub.owners.pop(rid, None)
        kind = KIND if held is self.hub.records else self.removed_kind
        return {} if kind is None else {"kind": kind}

    def _put(self, held: dict[str, Json], rid: str, body: Json) -> Json:
        # a field an older hub does not know: it points at the body
        names = {*(["compared"] if self.hub.older else []), *([] if self.knows_signature else ["expected_sig"])}
        if body.keys() & names:
            unknown = PlatformError("hub_refused", hub_error="request_invalid")
            unknown.detail = {"pointers": [""]}
            raise unknown
        stored = held[rid]
        sig = body.get("expected_sig", stored["sig"])
        if (body["expected_version"], sig) != (stored["header"]["version"], stored["sig"]):
            raise PlatformError("hub_refused", hub_error="version_conflict")
        if "compared" in body:
            self._compared(*(body["compared"][name] for name in ("id", "version", "sig")))
        self.puts.append(body)
        held[rid] = body["record"]
        return {"version": body["record"]["header"]["version"]}

    def call(self, method: str, path: str, body: Any = None) -> Json:
        only: dict[str, str] = {}
        if method in ("DELETE", "PUT") and self.meanwhile is not None:
            meanwhile, self.meanwhile = self.meanwhile, None
            meanwhile()
        if method == "DELETE" and "?" in path:  # the removal of one state alone, which an older hub refuses
            if self.hub.older:
                raise onelist.refusal()
            path, query = path.split("?")
            only = dict(parse_qsl(query))
        rid = path.rsplit("/", 1)[1]
        if method == "POST" and self.refusal is not None:
            raise self.refusal
        if path.startswith("/v1/device-requests/"):
            return {"subscription_id": self.logins.get(rid)}
        if self.hidden and method == "GET" and path == f"/v1/subscriptions/{rid}":
            raise PlatformError("hub_refused", hub_error="not_found")
        changed = method == "DELETE" or (method == "PUT" and rid in self.hub.records)
        if path == f"/v1/subscriptions/{rid}" and (rid in self.hub.program or changed):
            held = self._held(rid)
            if method == "GET":
                primary = rid == self.primary
                return {"owner_id": self.account.org, "primary": primary, "record": self.hub.program[rid]}
            return self._remove(held, rid, only) if method == "DELETE" else self._put(held, rid, body)
        self.hub.program_rows = [
            {"kind": PROGRAM, "record": record, "primary": found == self.primary, "state": None, "need": None}
            for found, record in sorted(self.hub.program.items(), key=lambda item: item[0] != self.primary)
        ]
        answer = self.inner(method, path, body)
        if "kas" in answer:  # the one list; a hub before it waits for no outcome
            answer["subscriptions"] = [row for row in answer["subscriptions"] if row["id"] not in self.unlisted]
        return answer


@pytest.fixture
def routes(account: Account) -> Routes:  # noqa: F811
    _with_key(account)
    return Routes(account)


def _run(found: Account, *argv: str) -> Json:
    args = cli.build_parser().parse_args(["subscriptions", *argv])
    commands: dict[str, Any] = {
        name: getattr(subscriptions, name) for name in ("add", "login", "rename", "note", "logout", "remove", "use")
    }
    commands.update(org=orgsubs.org_list, transfer=orgsubs.transfer)
    return dict(commands[argv[0]](found, args, CONTEXT))


def _reason(found: Account, *argv: str) -> tuple[str, object]:
    with pytest.raises(PlatformError) as refused:
        _run(found, *argv)
    reason = refused.value.fields.get("reason")
    assert (refused.value.code, str(reason)) in NEXT_FOR_REASON  # every refusal says what to do
    return refused.value.code, reason


@BOTH_KINDS
def test_every_record_is_listed_with_its_name_and_a_second_login_of_an_account_is_marked(
    routes: Routes, kind: str
) -> None:
    # the newest change is listed first
    first = routes.hold(_of(kind, "first@example.com"), kind=kind, primary=True, ts=LATER)
    further = routes.hold(_of(kind, "second@example.com", name="Seat 2", note="reviews"), kind=kind)
    twin = routes.hold(_of(kind, "First@example.com"), kind=kind)
    # the same team account, another person: a quota of its own
    colleague = routes.hold(_of(kind, "third@example.com"), kind=kind)
    unnamed = [routes.hold(_of(kind, None), kind=kind) for _ in range(2)]  # no address: compared with none
    answer = _run(routes.account, "org", "--org", routes.account.org)
    listed = {row["id"]: row for row in answer["subscriptions"]}
    assert next(iter(listed)) == first
    assert set(listed) == {first, further, twin, colleague, *unnamed}
    assert listed[first]["primary"] is (kind == PROGRAM)
    shown = {key: listed[further][key] for key in ("title", "name", "note", "status", "primary", "state", "need")}
    assert shown == {
        "title": "second@example.com",
        "name": "Seat 2",
        "note": "reviews",
        "status": "logged_in",
        "primary": False,
        "state": None,
        "need": None,
    }
    assert {rid for rid, row in listed.items() if "same_account_as" in row} == {twin}
    assert listed[twin]["same_account_as"] == first
    assert "refresh_token" not in json.dumps(listed)


@pytest.mark.parametrize("primary", [True, False])
def test_an_admin_renames_notes_logs_out_and_removes_a_record(routes: Routes, primary: bool) -> None:
    rid = routes.hold(_body("seat@example.com"), primary=primary)
    other = routes.hold(_body("other@example.com"))
    found = routes.account
    assert _run(found, "rename", "--id", rid, "--name", "Seat")["version"] == 2
    _run(found, "note", "--id", rid, "--note", "for reviews")
    assert {name: routes.opened(rid)[name] for name in ("name", "note", "refresh_token")} == {
        "name": "Seat",
        "note": "for reviews",
        "refresh_token": "r",
    }
    out = _run(found, "logout", "--id", rid)
    assert (out["status"], out["revoke_at"]) == ("not_logged_in", subscriptions.PROGRAM_REVOKE_AT)
    kept = routes.opened(rid)
    assert kept == {"name": "Seat", "note": "for reviews", "relogin": "logged_out", "email": "seat@example.com"}
    assert credentials.valid_program_subscription(kept)
    assert all("use" not in put for put in routes.puts)  # a record without a use serves its organization
    listed = {row["id"]: row for row in _run(found, "org", "--org", found.org)["subscriptions"]}
    assert (listed[rid]["status"], listed[rid]["title"]) == ("not_logged_in", "seat@example.com")
    # the use is sealed and sent as its mirror, also the empty one; every later write keeps both
    for argv, wanted in ((("--org", found.org), [found.org]), (("--measure",), [])):
        assert _run(found, "use", "--id", rid, *argv)["use"] == {"pool": False, "orgs": wanted}
        assert routes.opened(rid)["use"] == routes.puts[-1]["use"] == {"pool": False, "orgs": wanted}
    _run(found, "rename", "--id", rid, "--name", "Kept")
    assert routes.puts[-1]["use"] == {"pool": False, "orgs": []}
    _run(found, "logout", "--id", rid)
    assert routes.opened(rid)["use"] == {"pool": False, "orgs": []}
    removed = _run(found, "remove", "--id", rid)
    assert (removed["status"], removed["revoke_at"]) == ("removed", subscriptions.PROGRAM_REVOKE_AT)
    assert list(routes.hub.program) == [other]
    # a repeat finds nothing to remove and says so (ADR-4749)
    with pytest.raises(PlatformError) as gone:
        _run(found, "remove", "--id", rid)
    assert (gone.value.code, gone.value.fields["subscription_id"]) == ("not_found", rid)


@BOTH_KINDS
def test_a_hub_that_does_not_compare_the_signature_changes_no_record(routes: Routes, kind: str) -> None:
    """A record removed and created again under its ID has the same version: without the signature a change could
    replace the login of another account, so nothing is sent without it."""
    rid = routes.hold(_of(kind, "seat@example.com"), kind=kind)
    before = routes._held(rid)[rid]
    routes.knows_signature = False
    for argv in (("rename", "--id", rid, "--name", "Seat"), ("logout", "--id", rid), ("use", "--id", rid, "--measure")):
        assert _reason(routes.account, *argv) == ("hub_refused", sublist.SIGNATURE_OUTDATED)
    assert (routes._held(rid)[rid], routes.puts) == (before, [])


@pytest.mark.parametrize("primary", [True, False])
def test_the_takeover_of_mailboxes_from_the_mail_provider_takes_the_records(routes: Routes, primary: bool) -> None:
    """`subscriptions mailbox --from-kas` for either program (the owner's order of 2026-12-27): a record is matched by
    the address its login names and stays a candidate until it has a mailbox."""
    found: Any = routes.account
    rid = routes.hold(_body("Seat@example.com"), primary=primary)
    [entry] = [item for item in kas_mailbox._org_entries(found, found.org) if item["id"] == rid]
    assert (entry["id"], entry["email"], entry["mailbox"]) == (rid, "Seat@example.com", None)
    assert kas_mailbox._skip(entry) is None
    assert kas_mailbox._still_candidate(found, entry, found.org) is None
    subscriptions.change(found, rid, lambda body: body.update(mailbox=dict(BOX)), owner=found.org)
    assert routes.opened(rid)["mailbox"] == BOX
    [boxed] = [item for item in kas_mailbox._org_entries(found, found.org) if item["id"] == rid]
    assert kas_mailbox._skip(boxed) == "mailbox_present"
    assert kas_mailbox._still_candidate(found, entry, found.org) is not None
    _run(found, "logout", "--id", rid)
    assert routes.opened(rid)["mailbox"] == BOX  # the login's end changes nothing of it


@BOTH_KINDS
def test_the_takeover_reads_a_record_with_any_stored_mailbox(routes: Routes, kind: str) -> None:
    """None of them stops the others of the organization as a record that does not open; one this version cannot write
    is no candidate."""
    found: Any = routes.account
    boxed = {routes.hold(_of(kind, "boxed@example.com", mailbox=box), kind=kind) for box in own_mailboxes().values()}
    later = {"pool": False, "orgs": [], "added_later": 1}
    grown = routes.hold(_of(kind, "later@example.com", use=later), kind=kind)
    seat = routes.hold(_of(kind, "seat@example.com"), kind=kind)
    skipped = {entry["id"]: kas_mailbox._skip(entry) for entry in kas_mailbox._org_entries(found, found.org)}
    assert skipped == {**dict.fromkeys(boxed, "mailbox_present"), grown: "shown_only", seat: None}


@pytest.mark.parametrize("kind", [PROGRAM, None])
def test_the_removal_names_the_page_of_the_kind_the_hub_removed(routes: Routes, kind: str | None) -> None:
    """While `multi_agent` is off the hub does not show the record, but names the kind it removed; an older hub names
    none, and no page is named rather than the wrong one."""
    rid = routes.hold(_body("seat@example.com"))
    routes.hidden, routes.removed_kind = True, kind
    removed = _run(routes.account, "remove", "--id", rid)
    assert removed.get("revoke_at") == (subscriptions.PROGRAM_REVOKE_AT if kind else None)
    assert routes.hub.program == {}


def _own(routes: Routes, email: str, **options: str) -> str:
    record = _own_program(routes.account, _body(email, **options))
    routes.hub.own_program = record
    return str(record["header"]["id"])


def test_a_login_moves_beside_the_others_and_comes_back(routes: Routes) -> None:
    primary = routes.hold(_body("first@example.com"), primary=True)
    further = routes.hold(_body("second@example.com"))
    rid = _own(routes, "mine@example.com")
    found = routes.account
    moved = _run(found, "transfer", "--org", found.org, "--program")
    assert [(item["id"], item["state"]) for item in moved["moved"]] == [(rid, "done")]
    assert set(routes.hub.program) == {primary, further, rid}
    assert _held(found) is None
    back = _run(found, "transfer", "--org", found.org, "--back", "--job", moved["transfer"]["id"])
    assert [(item["id"], item["state"]) for item in back["moved"]] == [(rid, "done")]
    assert set(routes.hub.program) == {primary, further}
    own = _held(found)
    assert own is not None
    assert (own["header"]["id"], own["header"]["owner"]) == (rid, found.user_id)


def test_a_login_of_an_account_the_organization_holds_is_not_moved(routes: Routes) -> None:
    held = routes.hold(_body("seat@example.com"))
    found = routes.account
    _own(routes, "Seat@example.com")
    [planned] = _run(found, "transfer", "--org", found.org, "--program", "--dry-run")["subscriptions"]
    assert (planned["same_account_as"], "not_compared" in planned) == (held, False)
    with pytest.raises(PlatformError) as refused:
        orgsubs.transfer(found, _program_args(found), CONTEXT)  # type: ignore[arg-type]
    assert (refused.value.fields["reason"], refused.value.fields["subscription_id"]) == ("same_account", held)
    assert routes.hub.jobs == {}
    # the same address in another account of the provider has a quota of its own
    _own(routes, "seat@example.com", account_id="another")
    moved = _run(found, "transfer", "--org", found.org, "--program")
    assert (moved["moved"][0]["state"], "not_compared" in moved) == ("done", False)


def _kept(email: str) -> Json:
    """A login whose token cannot be decoded, so its record's stored address counts."""
    return {**_body(None), "email": email}


@pytest.mark.parametrize("side", ["own", "held", "none"])
def test_a_move_refused_by_a_stored_address_names_the_reason(routes: Routes, side: str) -> None:
    """Review 2 of #2748: the stored address of either login decides the comparison only with its reason."""
    found = routes.account
    held = routes.hold(_kept("seat@example.com") if side == "held" else _body("seat@example.com"))
    own = _kept("seat@example.com") if side == "own" else _body("seat@example.com")
    routes.hub.own_program = _own_program(found, own)
    reason = None if side == "none" else "token_unreadable"
    [planned] = _run(found, "transfer", "--org", found.org, "--program", "--dry-run")["subscriptions"]
    assert (planned["same_account_as"], planned.get("address_fallback")) == (held, reason)
    with pytest.raises(PlatformError) as refused:
        _run(found, "transfer", "--org", found.org, "--program")
    assert (refused.value.fields["reason"], refused.value.fields.get("address_fallback")) == ("same_account", reason)


NO_MATCH = {
    "own": (_kept("mine@example.com"), _body("seat@example.com"), "token_unreadable"),
    "held": (_body("mine@example.com"), _kept("seat@example.com"), "token_unreadable"),
    "none": (_body("mine@example.com"), _body("seat@example.com"), None),
    "account": (_kept("mine@example.com"), _body("seat@example.com", account_id="another"), None),
    "no_address": (_kept("mine@example.com"), _body(None), None),
}
"""Two logins that are not of one account by case, the own or new one first, and the reason their answer names: none
when the tokens named the addresses (`none`) or no address decided it (`account`, `no_address`)."""


@pytest.mark.parametrize("case", NO_MATCH)
def test_a_move_a_stored_address_lets_pass_names_the_reason(routes: Routes, case: str) -> None:
    """Review 2 of #3011: the dry run, the answer and a failure of the job name a stored address that decided "not the
    same account" as they name one that decided a match."""
    found = routes.account
    own, held, reason = NO_MATCH[case]
    routes.hold(held)
    routes.hub.own_program = _own_program(found, own)
    rid = str(routes.hub.own_program["header"]["id"])
    argv = ("transfer", "--org", found.org, "--program")
    [planned] = _run(found, *argv, "--dry-run")["subscriptions"]
    assert ("same_account_as" in planned, planned.get("address_fallback")) == (False, reason)
    routes.hub.fail_item = rid
    with pytest.raises(PlatformError) as stopped:
        _run(found, *argv)
    assert stopped.value.fields.get("address_fallback") == reason
    routes.hub.program.pop(rid, None)
    routes.hub.jobs.clear()
    routes.hub.own_program = _own_program(found, own)
    moved = _run(found, *argv)
    assert (moved["moved"][0]["state"], moved.get("address_fallback")) == ("done", reason)
    assert ("address_fallback" in moved) == ("address_fallback" in planned) == (reason is not None)
    assert "pasted-token" not in json.dumps([planned, moved])


def test_a_match_names_its_own_reason_not_the_one_of_an_earlier_comparison(routes: Routes) -> None:
    """The reason belongs to the comparison that decided the answer: a stored address that said no before the match
    did not decide it."""
    found = routes.account
    routes.hold(_kept("other@example.com"), primary=True)  # compared first
    held = routes.hold(_body("seat@example.com"))
    _own(routes, "seat@example.com")
    [planned] = _run(found, "transfer", "--org", found.org, "--program", "--dry-run")["subscriptions"]
    assert (planned["same_account_as"], "address_fallback" in planned) == (held, False)


@pytest.mark.parametrize("side", ["earlier", "later", "both", "logged_out", "none"])
def test_the_list_names_the_reason_when_a_stored_address_decided_the_comparison(routes: Routes, side: str) -> None:
    """Review 1 of #3011: `same_account_as` of an entry carries the reason of either login's stored address; the login
    of the earlier row that decided it is named by its own entry as before."""
    stored, read = _kept("seat@example.com"), _body("Seat@example.com")
    logged_out: Json = {"relogin": "logged_out", "email": "seat@example.com"}
    bodies = {"earlier": (stored, read), "later": (read, stored), "both": (stored, stored), "none": (read, read)}
    first, second = bodies.get(side, (logged_out, read))
    earlier = routes.hold(first, primary=True, ts=LATER)  # the newest change is listed first
    later = routes.hold(second)
    other = routes.hold(_body("other@example.com"))
    found = routes.account
    listed = {row["id"]: row for row in _run(found, "org", "--org", found.org)["subscriptions"]}
    reason = "token_unreadable" if side in ("earlier", "later", "both") else None
    assert (listed[later]["same_account_as"], listed[later].get("address_fallback")) == (earlier, reason)
    assert ("address_fallback" in listed[later]) == (reason is not None)
    own = "token_unreadable" if side in ("earlier", "both") else None
    assert ("same_account_as" in listed[earlier], listed[earlier].get("address_fallback")) == (False, own)
    assert not {"same_account_as", "address_fallback"} & set(listed[other])
    assert "pasted-token" not in json.dumps(listed)


def test_a_logout_that_keeps_a_stored_address_names_the_reason(routes: Routes) -> None:
    found = routes.account
    kept, named = routes.hold(_kept("kept@example.com")), routes.hold(_body("seat@example.com"))
    assert _run(found, "logout", "--id", kept)["address_fallback"] == "token_unreadable"
    assert routes.opened(kept) == {"relogin": "logged_out", "email": "kept@example.com"}
    assert "address_fallback" not in _run(found, "logout", "--id", named)
    # logged out already: the record is the only source, so there is no fallback
    assert "address_fallback" not in _run(found, "logout", "--id", kept)


def _skipped(rid: str, code: str, kind: str = PROGRAM) -> Json:
    """The entry of `not_compared` for the record."""
    return {"id": rid, "provider": subscriptions.PROVIDERS[kind], "unverifiable": code}


def _unreadable(routes: Routes, kind: str = PROGRAM) -> tuple[str, Json]:
    """A record of the organization that does not open here, and its entry in `not_compared`."""
    rid = routes.keep(_program(routes.account, kind=kind, author="bob"))
    return rid, _skipped(rid, "author_not_writer", kind)


def test_a_move_names_the_records_it_was_not_compared_with(routes: Routes) -> None:
    """ADR-1882 point 8: a record that does not open here may be of the same account, so the dry run, the answer and a
    failure of the job name it instead of passing over it."""
    found = routes.account
    held = routes.hold(_body("seat@example.com"))
    _rid, skipped = _unreadable(routes)
    argv = ("transfer", "--org", found.org, "--program")
    _own(routes, "seat@example.com")
    [planned] = _run(found, *argv, "--dry-run")["subscriptions"]
    assert (planned["same_account_as"], planned["not_compared"]) == (held, [skipped])  # both are said
    rid = _own(routes, "mine@example.com")
    [planned] = _run(found, *argv, "--dry-run")["subscriptions"]
    assert ("same_account_as" in planned, planned["not_compared"]) == (False, [skipped])
    routes.hub.fail_item = rid
    with pytest.raises(PlatformError) as stopped:
        _run(found, *argv)
    [job] = routes.hub.jobs
    assert (stopped.value.fields["transfer_id"], stopped.value.fields["not_compared"]) == (job, [skipped])
    assert _run(found, "transfer", "--org", found.org, "--job", job)["moved"][0]["state"] == "done"
    routes.hub.program.pop(rid)
    routes.hub.jobs.clear()
    _own(routes, "mine@example.com")
    moved = _run(found, *argv)
    assert (moved["moved"][0]["state"], moved["not_compared"]) == ("done", [skipped])
    # a login that names no address can be compared with none, so every one is named
    routes.hub.own_program = _own_program(found, _body(None))
    [planned] = _run(found, *argv, "--dry-run")["subscriptions"]
    unknown = {item["id"]: item["unverifiable"] for item in planned["not_compared"]}
    moved_one = moved["moved"][0]["id"]
    assert unknown == {held: "no_address", moved_one: "no_address", skipped["id"]: "author_not_writer"}
    assert "same_account_as" not in planned


def test_without_the_organizations_key_no_record_is_compared_and_each_is_named(routes: Routes) -> None:
    held = {routes.hold(_body("seat@example.com")), routes.hold(_body("other@example.com"))}
    _own(routes, "seat@example.com")
    found = routes.account
    found.ok = {}
    [planned] = _run(found, "transfer", "--org", found.org, "--program", "--dry-run")["subscriptions"]
    assert "same_account_as" not in planned
    assert {(item["id"], item["unverifiable"]) for item in planned["not_compared"]} == {
        (rid, "org_key_missing") for rid in held
    }


@pytest.mark.parametrize(
    ("hub_error", "detail", "reason"),
    [
        ("conflict", {"reason": "exists"}, "program_exists"),
        ("size_exceeded", {"reason": "second_program_full"}, "second_program_full"),
        ("size_exceeded", {"reason": "first_program_full"}, "first_program_full"),
    ],
)
def test_a_refused_move_says_why(routes: Routes, hub_error: str, detail: Json, reason: str) -> None:
    _own(routes, "mine@example.com")
    routes.refusal = PlatformError("hub_refused", hub_error=hub_error)
    routes.refusal.detail = detail
    org = routes.account.org
    assert _reason(routes.account, "transfer", "--org", org, "--program") == ("hub_refused", reason)


# --- logins --------------------------------------------------------------------------------------------------------


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Json, str | None, str | None]]:
    """The logins sent: the sealed body, the organization and the slot; each answers the address to open."""
    found: list[tuple[Json, str | None, str | None]] = []

    def submit(_account: Any, target: Any, kind: str, body: Json, *, org: Any = None, slot: Any = None) -> Json:
        found.append((dict(body), org, slot))
        return {"id": "r1", "kind": kind, "device": target[0], "keys": target[1]}

    monkeypatch.setattr(creds, "multi_agent_on", lambda _account: True)
    for serving in ("serving_device", "org_serving_device"):
        monkeypatch.setattr(devicereq, serving, lambda *args: ("d1", ("kem", "sig"), able(args[-1])))
    monkeypatch.setattr(subscriptions, "submit", submit)
    monkeypatch.setattr(signinpage, "show_in_browser", lambda *_args: None)
    step = {"step": "authorize", "url": "https://example.com/device", "user_code": "ABCD-1234"}
    monkeypatch.setattr(subscriptions, "wait", lambda *_args: step)
    return found


def able(purpose: str) -> list[str]:
    """What the chosen device can do: one from before the options for a plain login, else one that takes them."""
    plain = purpose == devicereq.PROGRAM_LOGIN_PURPOSE
    return [purpose] if plain else [devicereq.PROGRAM_LOGIN_PURPOSE, devicereq.PROGRAM_PARALLEL, purpose]


def test_a_new_login_names_its_id_whether_the_organization_holds_one_or_not(
    routes: Routes, sent: list[tuple[Json, str | None, str | None]]
) -> None:
    """Without the ID the login would be the primary record's, also one created since the list was read."""
    found = routes.account
    argv = ("add", "--for-org", found.org, "--program")
    for held in (False, True):
        if held:
            routes.hold(_body("first@example.com"), primary=True)
        added = _run(found, *argv)
        rid = added["subscription_id"]
        assert sent.pop() == ({"kind": PROGRAM, "owner": found.org, "subscription_id": rid}, found.org, rid)
        assert added["org_id"] == found.org
        assert added["next"] == (
            "the user opens https://example.com/device, enters the code ABCD-1234 and approves; then "
            "`agent-platform subscriptions login --request r1 --wait 120`"
        )
    named = _run(found, *argv, "--name", "Seat 3", "--note", "reviews")
    body, _org, slot = sent.pop()
    assert (body["name"], body["note"], slot) == ("Seat 3", "reviews", named["subscription_id"])
    assert named["subscription_id"] != rid
    options = ("--automatic", "--email", "seat@example.com", "--org", TEAM)
    automatic = _run(found, *argv, *options)
    rid = automatic["subscription_id"]
    root = {"kind": PROGRAM, "owner": found.org, "subscription_id": rid, "mode": "automatic", "extended": True}
    assert sent.pop() == ({**root, "email": "seat@example.com"}, found.org, rid)
    assert f"subscriptions use --id {rid} --org {TEAM}" in automatic["then"]
    assert sent == []


def test_the_page_of_a_login_is_answered_to_an_agent_that_asks_for_it(
    routes: Routes,
    sent: list[tuple[Json, str | None, str | None]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """ADR-4749 D15: the address and the code of the provider's page reach the agent in the answer (`--show-page`) or a
    file only it reads (`--out`), and nowhere else: no browser is started, nothing goes to standard error, and no text
    of the answer carries them."""
    found = routes.account
    opened: list[Any] = []
    monkeypatch.setattr(signinpage, "show_in_browser", lambda *args: opened.append(args))
    argv = ("add", "--for-org", found.org, "--program")
    address, code = "https://example.com/device", "ABCD-1234"
    shown = _run(found, *argv, "--show-page")
    assert (shown["step"], shown["address"], shown["code"]) == ("authorize", address, code)
    assert shown["secret_fields"] == ["address", "code"]
    assert shown["waiting_for"] == signinpage.WAITING["authorize"]
    texts = json.dumps({name: value for name, value in shown.items() if name not in ("address", "code")})
    assert address not in texts
    assert code not in texts
    assert "subscriptions login --request r1 --wait 120" in shown["next"]
    out = tmp_path / "page.json"
    filed = _run(found, *argv, "--out", str(out))
    assert address not in json.dumps(filed)
    assert code not in json.dumps(filed)
    assert filed["page"] == {"path": str(out), "fields": ["address", "code"]}
    assert json.loads(out.read_text(encoding="utf-8")) == {"address": address, "code": code}
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert opened == []
    printed = capsys.readouterr()
    assert address not in printed.err
    assert code not in printed.err
    assert code not in printed.out
    # both forms at once are refused before anything is sent
    del sent[:]
    assert _reason(found, *argv, "--show-page", "--out", str(out)) == ("invalid_argument", "page")
    assert sent == []
    # without either option on a person's computer the page opens in its browser, as before
    person = _run(found, *argv)
    assert (person["url"], person["user_code"]) == (address, code)
    assert [(call[1], call[2]) for call in opened] == [(address, f"enter the code {code} at")]


def test_an_address_of_a_login_by_hand_is_refused_before_it_is_sent(
    routes: Routes, sent: list[tuple[Json, str | None, str | None]]
) -> None:
    """The login of the second program names its account itself; `--automatic` takes the address."""
    found = routes.account
    further = routes.hold(_body("second@example.com"))
    email = ("--email", "seat@example.com")
    new = ("add", "--for-org", found.org, "--program")
    for argv in (new, ("login", "--id", further)):
        assert _reason(found, *argv, *email) == ("invalid_argument", "email")
        assert sent == []
        _run(found, *argv, *email, "--automatic")
        assert sent.pop()[0]["email"] == "seat@example.com"


def test_a_record_is_logged_in_again_by_its_id(
    routes: Routes, sent: list[tuple[Json, str | None, str | None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The primary record without words of its own without its ID; one with a name and every further one by its ID,
    which keeps them. Every one goes to a device that takes the options: another client can store a mailbox after this
    one read the record, and an older device would store the login without it."""
    found = routes.account
    asked: list[str] = []

    def serving(*args: Any) -> tuple[str, tuple[str, str], list[str]]:
        asked.append(args[-1])
        return "d1", ("kem", "sig"), able(args[-1])

    monkeypatch.setattr(devicereq, "org_serving_device", serving)
    plain = routes.hold(_body("first@example.com"), primary=True)
    assert _run(found, "login", "--id", plain)["subscription_id"] == plain
    assert sent.pop() == ({"kind": PROGRAM, "owner": found.org}, found.org, None)
    named = routes.hold(_body("first@example.com", name="Main"), primary=True)
    further = routes.hold(_body("second@example.com"))
    boxed = routes.hold({**_body("third@example.com"), "mailbox": BOX})
    broken = routes.keep(_program(found, author="bob"))  # sealed under another key and author
    root = {"kind": PROGRAM, "owner": found.org, "extended": True}
    # with an option also the plain primary record goes by its ID
    automatic = (plain, "automatic", ("--automatic",))
    for rid, mode, argv in (*((rid, "manual", ()) for rid in (named, further, boxed, broken)), automatic):
        assert _run(found, "login", "--id", rid, *argv)["subscription_id"] == rid
        assert sent.pop() == ({**root, "subscription_id": rid, "mode": mode}, found.org, rid)
    assert set(asked) == {devicereq.PROGRAM_PARALLEL}


@BOTH_KINDS
def test_a_login_of_another_account_names_the_way_out(kind: str) -> None:
    """The device answers `token_invalid` when another account was confirmed: only the login of a stored subscription
    names its own account as the way out; every other request keeps its answer."""
    login = devicereq.PROGRAM_LOGIN if kind == PROGRAM else "claude.login"
    cases = (
        (login, True, "login_not_stored", "subscription's own account"),
        (login, False, "login_not_usable", "the account it is meant for"),
        ("github.connect", False, None, ""),
    )
    for asked, stored, reason, way in cases:
        prepared = {"id": "r1", "kind": asked, "device": "d1", "stored": stored}
        with pytest.raises(PlatformError) as refused:
            devicereq.finish(prepared, {"step": "failed", "code": "token_invalid"})
        found = refused.value
        assert (found.code, found.fields["failure"], found.fields.get("reason")) == (
            "device_request_failed",
            "token_invalid",
            reason,
        )
        assert way in str(found.to_json()["next"])


FULL_REASON = {KIND: "first_program_full", PROGRAM: "second_program_full"}


@pytest.mark.parametrize("of_org", [False, True], ids=["person", "organization"])
@pytest.mark.parametrize(
    "refusal",
    [
        (PROGRAM, "peer_outdated", {"devices": [uuid7()]}, "program_device_outdated"),
        (PROGRAM, "request_invalid", {"pointers": ["/slot"]}, "program_further_off"),
        *((kind, "size_exceeded", {"reason": reason}, reason) for kind, reason in FULL_REASON.items()),
    ],
    ids=["device", "slot", "full-claude", "full-openai"],
)
def test_a_refused_login_says_why(
    routes: Routes,
    sent: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    refusal: tuple[str, str, Json, str],
    of_org: bool,
) -> None:
    kind, hub_error, detail, reason = refusal

    def refuse(*_args: Any, **_options: Any) -> Json:
        error = PlatformError("hub_refused", hub_error=hub_error)
        error.detail = detail
        raise error

    monkeypatch.setattr(subscriptions, "submit", refuse)
    owner = ("--for-org", routes.account.org) if of_org else ()
    program = ("--program",) if kind == PROGRAM else ()
    assert _reason(routes.account, "add", *owner, *program, "--name", "Seat") == ("hub_refused", reason)
    assert sent == []
    if reason != "program_device_outdated":
        # the hub names no owner: the text blames neither, and names the list of each
        text = NEXT_FOR_REASON["hub_refused", reason]
        assert "The organization already" not in text
        assert "`agent-platform subscriptions list`" in text
        assert "`agent-platform subscriptions org --org <org_id>`" in text


def test_the_limit_reads_alike_for_both_providers() -> None:
    first, second = (NEXT_FOR_REASON["hub_refused", FULL_REASON[kind]] for kind in (KIND, PROGRAM))
    assert first.replace("Claude", "ChatGPT") == second


EARLIER = "2026-01-01T00:00:00.000Z"
LATER = "2026-12-22T12:00:00.000Z"


@pytest.fixture
def done(monkeypatch: pytest.MonkeyPatch, sent: list[Any]) -> None:
    """Every login ends at once, also the one a follow-up asks for."""
    prepared = {"id": "r1", "device": "d1", "keys": ("kem", "sig")}
    for module in (creds, subscriptions):
        monkeypatch.setattr(module, "wait", lambda *_args: {"step": "done"})

    def resume(found: Account, _request: str, kinds: tuple[str, ...], *, org: str | None = None) -> Json:
        return {**prepared, "kind": kinds[0], "org": org or found.org, "sent": sent}

    monkeypatch.setattr(creds, "resume", resume)


def _followed(found: Account, kind: str = PROGRAM) -> Json:
    """The follow-up of a login of `kind` by the command of its program."""
    program, follow = ("program", creds.program_login) if kind == PROGRAM else ("claude", creds.claude_login)
    args = cli.build_parser().parse_args([program, "login", "--request", uuid7()])
    return follow(found, args, CONTEXT)  # type: ignore[arg-type]


def _add(found: Account, kind: str) -> Json:
    flag = ("--program",) if kind == PROGRAM else ()
    return _run(found, "add", "--for-org", found.org, *flag, "--name", "Seat")


def _refused_twin(call: Any) -> tuple[object, object]:
    with pytest.raises(PlatformError) as refused:
        call()
    fields = refused.value.fields
    assert (refused.value.code, fields["reason"]) == ("invalid_argument", "same_account_login")
    assert ("invalid_argument", "same_account_login") in NEXT_FOR_REASON
    return fields["subscription_id"], fields["revoke_at"]


@BOTH_KINDS
def test_a_login_of_an_account_the_organization_has_is_taken_back(routes: Routes, done: None, kind: str) -> None:
    """ADR-1882 point 8: the account of a login is known once it ended, so the admin's client compares it then. A new
    record is removed again; the login of the account that was written before stays, also when its own follow-up is
    repeated."""
    found = routes.account
    older = routes.hold(_of(kind, "seat@example.com"), kind=kind, primary=True, ts=EARLIER)
    # the same address at the other provider is another account
    other = KIND if kind == PROGRAM else PROGRAM
    elsewhere = routes.hold(_of(other, "seat@example.com"), kind=other, ts=EARLIER)
    broken, skipped = _unreadable(routes, kind)
    new = routes.hold(_of(kind, "Seat@example.com", name="Twin"), kind=kind)
    routes.logins["r1"] = new
    assert _refused_twin(lambda: _followed(found, kind)) == (older, subscriptions.REVOKE_PAGES[kind])
    assert routes.ids() == {older, elsewhere, broken, *_left(routes, new)}
    writes = len(routes.puts)
    routes.hold(_of(kind, "seat@example.com"), kind=kind)  # a later twin nobody followed to its end
    routes.logins["r1"] = older
    ended = _followed(found, kind)
    assert (ended["step"], ended["not_compared"]) == ("done", [skipped])
    assert len(routes.puts) == writes


def _left(routes: Routes, new: str) -> set[str]:
    """What is left of a new record that was taken back: nothing, but at a hub that cannot remove one state alone
    (`sublist.older`) the record without its login."""
    if not routes.hub.older:
        assert routes.puts == []
        return set()
    assert "token" not in routes.opened(new)
    return {new}


@BOTH_KINDS
@pytest.mark.parametrize("version", [1, 2])
def test_a_login_written_after_the_comparison_is_never_taken_back(
    routes: Routes, done: None, kind: str, version: int
) -> None:
    """Between the comparison and the way back another writer reached the record: only the compared version, with its
    signature and its owner, is removed or logged out, and the record is compared again."""
    found = routes.account
    older = routes.hold(_of(kind, "seat@example.com"), kind=kind, ts=EARLIER)
    twin = _of(kind, "seat@example.com")

    def held(body: Json, number: int) -> Json:
        return _program(found, kind=kind, plain=body_json(body), version=number, rid=new, ts=TS)

    new = routes.logins["r1"] = routes.hold(twin, kind=kind, version=version)
    # a login of another account, as the next version, and as the same version of a record created again
    for number in (version + 1, version):
        routes.keep(held(twin, version))
        newer = held(_of(kind, "other@example.com", name="Newer"), number)
        routes.meanwhile = partial(routes.keep, newer)
        assert _followed(found, kind)["step"] == "done"
        assert routes._held(new)[new] is newer
    # a new name alone: the same login, taken back in its newest version with that name
    routes.keep(held(twin, version))
    routes.meanwhile = lambda: routes.keep(held({**twin, "name": "Named"}, version + 1))
    assert _refused_twin(lambda: _followed(found, kind))[0] == older
    assert (routes.opened(new)["name"], "token" in routes.opened(new)) == ("Named", False)
    # one that changes every time is left alone, and the check says so
    routes.keep(held(twin, version))
    numbers = iter(range(version + 1, version + 20))

    def again() -> None:
        routes.keep(held(twin, next(numbers)))
        routes.meanwhile = again

    routes.meanwhile = again
    with pytest.raises(PlatformError) as refused:
        _followed(found, kind)
    assert (refused.value.code, refused.value.fields["hub_error"]) == ("hub_refused", "version_conflict")
    assert "token" in routes.opened(new)


@BOTH_KINDS
def test_a_login_that_went_after_the_comparison_leaves_nothing_to_compare(
    routes: Routes, done: None, kind: str
) -> None:
    found = routes.account
    older = routes.hold(_of(kind, "seat@example.com"), kind=kind, ts=EARLIER)
    new = routes.logins["r1"] = routes.hold(_of(kind, "seat@example.com"), kind=kind)
    seen, compared = sublist.seen(routes._held(new)[new]), sublist.seen(routes._held(older)[older])
    assert seen is not None
    assert compared is not None
    caller: Any = found
    # moved to another owner meanwhile: never logged out there
    if kind == KIND:
        routes.hub.owners[new] = found.user_id
        with pytest.raises(PlatformError) as moved:
            subscriptions.change(caller, new, lambda body: None, owner=found.org, only=seen)
        assert moved.value.fields["reason"] == "owner_changed"
        assert not orgsubs._taken_back(caller, found.org, new, (2, seen[1]), (older, compared))
        routes.hub.owners[new] = found.org
    del routes._held(new)[new]
    assert not orgsubs._taken_back(caller, found.org, new, (2, seen[1]), (older, compared))
    assert routes.ids() == {older}


CHANGED_SINCE = [
    pytest.param(form, kind, change, read, id=f"{form}-{kind}-{change}-{'before' if read else 'after'}_the_read")
    for form in onelist.FORMS
    for kind in (KIND, PROGRAM)
    for change in ("other_account", "gone", "owner")
    for read in (True, False)
    if (read or form != "older-hub") and (change != "owner" or (kind == KIND and read))
]
"""The changes that are found: an older hub compares the record itself alone, so there only one before the client's own
last read of the other record; the owner is in the client's read of the first program's record alone."""


@pytest.mark.parametrize(("account", "kind", "change", "read"), CHANGED_SINCE, indirect=["account"])
def test_a_login_stays_when_the_compared_record_changed_since(
    routes: Routes, done: None, monkeypatch: pytest.MonkeyPatch, kind: str, *, change: str, read: bool
) -> None:
    """The other record is logged in to another account, or goes, between the comparison and the way back: its account
    has no second login any more. An older hub compares the record itself alone, so there only a change before the
    client's own last read of the other one is found."""
    found = routes.account
    other = routes.hold(_of(kind, "seat@example.com"), kind=kind, ts=EARLIER)
    new = routes.logins["r1"] = routes.hold(_of(kind, "seat@example.com"), kind=kind)
    again = _program(found, kind=kind, plain=body_json(_of(kind, "other@example.com")), rid=other, ts=EARLIER)
    taken_back = orgsubs._taken_back

    def changed() -> None:
        if change == "gone":
            routes._remove(routes._held(other), other, {})
        elif change == "owner":
            routes.hub.owners[other] = found.user_id
        else:
            routes.keep(again)

    def late(*args: Any) -> bool:
        if read:
            changed()
        else:
            routes.meanwhile = changed
        monkeypatch.setattr(orgsubs, "_taken_back", taken_back)
        return taken_back(*args)

    monkeypatch.setattr(orgsubs, "_taken_back", late)
    assert _followed(found, kind)["step"] == "done"
    assert "token" in routes.opened(new)
    assert routes.puts == []


@BOTH_KINDS
def test_of_two_logins_of_one_millisecond_the_smaller_id_stays(routes: Routes, done: None, kind: str) -> None:
    """Whoever follows whichever of them: two clients never take back both."""
    first, second = sorted(routes.hold(_of(kind, "seat@example.com"), kind=kind) for _ in range(2))
    routes.logins["r1"] = first
    assert _followed(routes.account, kind)["step"] == "done"
    routes.logins["r1"] = second
    assert _refused_twin(lambda: _followed(routes.account, kind))[0] == first
    assert routes.ids() == {first, *_left(routes, second)}


def test_another_refusal_of_the_way_back_is_passed_on(
    routes: Routes, done: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes.hold(_body("seat@example.com"), primary=True, ts=EARLIER)
    new = routes.logins["r1"] = routes.hold(_body("seat@example.com"))

    def refuse(*_args: Any, **_options: Any) -> object:
        raise PlatformError("hub_refused", hub_error="forbidden")

    monkeypatch.setattr(sublist, "discard", refuse)
    with pytest.raises(PlatformError) as refused:
        _followed(routes.account)
    assert refused.value.fields["hub_error"] == "forbidden"
    assert new in routes.ids()


def test_a_login_the_list_does_not_name_yet_is_compared_all_the_same(routes: Routes, done: None) -> None:
    """ADR-1892 section 6d: the list names a record from the outcome of its first measurement on, its sealed records
    hold it from its creation."""
    older = routes.hold(_body("seat@example.com"), primary=True, ts=EARLIER)
    new = routes.hold(_body("seat@example.com", name="Twin"))
    routes.unlisted = {new}
    routes.logins["r1"] = new
    assert _refused_twin(lambda: _followed(routes.account))[0] == older
    assert set(routes.hub.program) == {older, *_left(routes, new)}


def test_a_rotation_seals_a_record_the_list_does_not_name_yet_again(routes: Routes) -> None:
    """The hub refuses a rotation without every record of the organization, also one that waits for its first outcome or
    its address (ADR-1892 sections 6d and 6e)."""
    listed, waiting = routes.hold(_body("seat@example.com"), primary=True), routes.hold(_body("new@example.com"))
    routes.unlisted = {waiting}
    shown = [row["id"] for row in _run(routes.account, "org", "--org", routes.account.org)["subscriptions"]]
    # both were changed at the same time, so the ID decides their place in the one order (`sublist._newest_first`)
    assert shown == (sorted([listed, waiting], reverse=True) if routes.hub.older else [listed])
    rotated = orgsubs.org_rotate(routes.account, SimpleNamespace(org=routes.account.org), CONTEXT)  # type: ignore[arg-type]
    assert rotated["records"] == 2
    assert {rid: record["header"]["epoch"] for rid, record in routes.hub.program.items()} == {listed: 2, waiting: 2}


@pytest.mark.parametrize("side", ["new", "older", "none"])
def test_a_login_taken_back_by_a_stored_address_names_the_reason(routes: Routes, done: None, side: str) -> None:
    """Review 2 of #2748: as for a move, the refusal names why a stored address decided it."""
    older = _kept("seat@example.com") if side == "older" else _body("seat@example.com")
    routes.hold(older, primary=True, ts=EARLIER)
    routes.logins["r1"] = routes.hold(_kept("seat@example.com") if side == "new" else _body("seat@example.com"))
    with pytest.raises(PlatformError) as refused:
        _followed(routes.account)
    assert refused.value.fields["reason"] == "same_account_login"
    assert refused.value.fields.get("address_fallback") == (None if side == "none" else "token_unreadable")


@pytest.mark.parametrize("case", NO_MATCH)
def test_a_login_a_stored_address_lets_stay_names_the_reason(routes: Routes, done: None, case: str) -> None:
    """Review 2 of #3011: a login that stays names a stored address that decided it, beside `not_compared`; one written
    since is not compared, so its stored address decides nothing."""
    new, older, reason = NO_MATCH[case]
    held = routes.hold(older, primary=True, ts=EARLIER)
    unnamed = [_skipped(held, "no_address")] if case == "no_address" else []
    routes.logins["r1"] = routes.hold(new)
    ended = _followed(routes.account)
    assert (ended["step"], ended.get("address_fallback")) == ("done", reason)
    assert ("address_fallback" in ended, ended.get("not_compared", [])) == (reason is not None, unnamed)
    _broken, skipped = _unreadable(routes)
    ended = _followed(routes.account)
    assert (ended.get("address_fallback"), ended["not_compared"]) == (reason, [skipped, *unnamed])
    assert "pasted-token" not in json.dumps(ended)
    routes.logins["r1"] = next(iter(routes.hub.program))  # the older one: nothing was written before it
    assert "address_fallback" not in _followed(routes.account)


@BOTH_KINDS
def test_a_login_names_the_records_it_was_not_compared_with(routes: Routes, done: None, kind: str) -> None:
    """The login stays and the result names the record that does not open here and the one without an address; a login
    whose own record does not open was compared with none and is named itself; one that names no address is never taken
    for a second login of an account."""
    found = routes.account
    other = routes.hold(_of(kind, "other@example.com"), kind=kind, primary=True, ts=EARLIER)
    seat = routes.hold(_of(kind, "seat@example.com"), kind=kind)
    routes.logins["r1"] = seat
    assert "not_compared" not in _followed(found, kind)
    broken, skipped = _unreadable(routes, kind)
    unnamed = [routes.hold(_of(kind, None), kind=kind, ts=ts) for ts in (EARLIER, TS)]
    ended = _add(found, kind)
    assert (ended["step"], ended["not_compared"][0]) == ("done", skipped)
    assert _by_id(ended) == {broken: "author_not_writer", **dict.fromkeys(unnamed, "no_address")}
    routes.logins["r1"] = unnamed[1]
    ended = _followed(found, kind)
    assert (ended["step"], "address_fallback" in ended) == ("done", False)
    assert _by_id(ended) == {broken: "author_not_writer", **dict.fromkeys((other, seat, unnamed[0]), "no_address")}
    routes.logins["r1"] = broken
    assert _followed(found, kind)["not_compared"] == [skipped]
    assert routes.ids() == {other, seat, broken, *unnamed}


def _by_id(ended: Json) -> dict[str, str]:
    return {item["id"]: item["unverifiable"] for item in ended["not_compared"]}


@BOTH_KINDS
def test_both_logins_stay_when_the_other_one_was_written_since(routes: Routes, done: None, kind: str) -> None:
    """A renewal or a new name signs the time of a record again: the check takes nothing back then, and the list marks
    the second login of the account."""
    found = routes.account
    known = routes.hold(_of(kind, "seat@example.com"), kind=kind, primary=True, ts=EARLIER)
    new = routes.hold(_of(kind, "seat@example.com"), kind=kind)
    _run(found, "rename", "--id", known, "--name", "Main")
    routes.logins["r1"] = new
    assert _followed(found, kind)["step"] == "done"
    listed = {row["id"]: row for row in _run(found, "org", "--org", found.org)["subscriptions"]}
    assert listed[new]["same_account_as"] == known


@BOTH_KINDS
def test_a_new_login_of_a_known_record_is_logged_out_again(routes: Routes, done: None, kind: str) -> None:
    """The record existed before, so it stays with its name and note, without the login and without its address."""
    found = routes.account
    older = routes.hold(_of(kind, "seat@example.com"), kind=kind, ts=EARLIER)
    words = {"name": "Main", "note": "reviews", "use": {"pool": False, "orgs": [found.org]}}
    login = {**_of(kind, "seat@example.com"), **words}
    known = routes.hold(login, kind=kind, primary=True, version=2)
    routes.logins["r1"] = known
    assert _refused_twin(lambda: _run(found, "login", "--id", known)) == (older, subscriptions.REVOKE_PAGES[kind])
    # a record of the first program always says how it is logged in and its address
    logged_out = {"relogin": "logged_out"} if kind == PROGRAM else {"kind": "oauth_login", "email": None}
    assert routes.opened(known) == {**words, **logged_out}
    _unreadable(routes, kind)
    ended = _followed(found, kind)  # logged out, it holds no account to compare
    assert (ended["step"], "not_compared" in ended) == ("done", False)


@BOTH_KINDS
def test_a_login_of_its_own_account_stays(routes: Routes, done: None, kind: str) -> None:
    routes.hold(_of(kind, "other@example.com"), kind=kind, primary=True, ts=EARLIER)
    ended = {"relogin": "logged_out"} if kind == PROGRAM else {"kind": "oauth_login"}
    routes.hold({**ended, "email": "seat@example.com"}, kind=kind, ts=EARLIER)  # holds no login
    routes.logins["r1"] = routes.hold(_of(kind, "seat@example.com"), kind=kind)
    assert _add(routes.account, kind)["step"] == "done"
    assert len(routes.ids()) == 3


def test_a_new_subscription_belongs_to_the_organization_or_the_person(
    routes: Routes, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[Any] = []

    def run(_account: Any, _args: Any, _context: Any, record_id: str, entry: Json, *, org: str | None = None) -> Json:
        started.append((entry["name"], entry["kind"], org))
        return {"subscription_id": record_id}

    monkeypatch.setattr(subscriptions, "_run_login", run)
    _run(routes.account, "add", "--for-org", routes.account.org, "--name", "Team")
    _run(routes.account, "add", "--name", "Mine")
    _run(routes.account, "add", "--program", "--name", "Mine too")
    assert started == [
        ("Team", "claude_subscription", routes.account.org),
        ("Mine", "claude_subscription", None),
        ("Mine too", PROGRAM, None),
    ]


def test_the_login_of_a_new_first_program_subscription_names_the_organization_and_writes_no_record(
    routes: Routes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The way of `add --for-org` with a mailbox of its own to the hub: only the login goes out, sealed to the device.
    It names the organization and brings the mailbox and the words of the record, which the device stores once the login
    completed (ADR-1892 section 6e). Replaced are only the choice of the device and the wait for its answer."""
    found, inner = routes.account, routes.call
    device, device_id = v.identity("device"), v.pid("device")
    logins: list[Json] = []

    def call(method: str, path: str, body: Any = None) -> Json:
        if (method, path) == ("POST", "/v1/device-requests"):
            logins.append(body)
            return {"request_id": body["envelope"]["header"]["id"], "state": "queued"}
        assert not (method == "PUT" and path.startswith("/v1/subscriptions/")), "a record before its login"
        return inner(method, path, body)

    def serving(_account: Any, org: str, _device: Any, purpose: str) -> tuple[str, tuple[bytes, bytes], list[str]]:
        assert org == found.org
        return device_id, (device.kem_public(), device.sig_public()), [purpose, subscriptions.PARALLEL_LOGIN]

    def sent() -> tuple[Json, Json]:
        login = logins.pop()
        return login, dict(json.loads(open_request(device.kem, login["envelope"], found.signer.sig_public())))

    monkeypatch.setattr(found.hub, "call", call)
    monkeypatch.setattr(devicereq, "org_serving_device", serving)
    monkeypatch.setattr(subscriptions, "wait", lambda *_args: {"step": "waiting"})
    context: Any = SimpleNamespace(environ={}, read_stdin=lambda: "mail-password\n")
    argv = ["subscriptions", "add", "--for-org", found.org, "--name", "Team", "--note", "reviews"]
    email = "team@example.com"
    box = ["--mailbox-host", "imap.example.com", "--mailbox-user", "team", "--mailbox-email", email]
    args = cli.build_parser().parse_args([*argv, *box, "--mailbox-password-stdin"])
    rid = subscriptions.add(found, args, context)["subscription_id"]  # type: ignore[arg-type]

    assert found.hub.records == {}
    login, body = sent()
    assert (login["org_id"], login["slot"]) == (found.org, rid)
    assert "mail-password" not in json.dumps(login)
    mailbox = {
        "imap_host": "imap.example.com",
        "imap_port": 993,
        "imap_user": "team",
        "imap_password": "mail-password",
        "email": email,
    }
    named = {"subscription_id": rid, "owner": found.org, "name": "Team", "note": "reviews", "mailbox": mailbox}
    assert body == {"mode": "automatic", "extended": True, **named}

    plain = subscriptions.add(found, cli.build_parser().parse_args(argv), context)  # type: ignore[arg-type]
    login, body = sent()
    assert (login["org_id"], body["owner"], body["subscription_id"]) == (found.org, found.org, plain["subscription_id"])
    assert (body["name"], body["note"], "mailbox" in body) == ("Team", "reviews", False)
    assert found.hub.records == {}


@pytest.mark.parametrize(
    ("body", "valid"),
    [
        ({"relogin": "logged_out", "name": "Seat", "note": "n", "email": "seat@example.com"}, True),
        ({"relogin": "gone"}, False),
        ({"relogin": "logged_out", "name": ""}, False),
        ({"relogin": "logged_out", "name": "a\nb"}, False),
        ({"relogin": "logged_out", "note": "n" * 501}, False),
        ({"relogin": "logged_out", "email": "no address"}, False),
        ({"relogin": ["logged_out"]}, False),
        ({"relogin": "logged_out", "use": {"pool": True, "orgs": [TEAM]}}, True),
        ({"relogin": "logged_out", "mailbox": BOX}, True),
        ({"token": "t", "mailbox": {**BOX, "imap_port": 0}}, False),
        ({"token": "t", "mailbox": "box"}, False),
        ({"relogin": "logged_out", "use": {"pool": False, "orgs": []}}, True),
        ({"relogin": "logged_out", "use": {"pool": False}}, False),
        ({"relogin": "logged_out", "use": {"pool": 1, "orgs": []}}, False),
        ({"relogin": "logged_out", "use": {"pool": False, "orgs": TEAM}}, False),
        ({"relogin": "logged_out", "use": {"pool": False, "orgs": [7]}}, False),
        ({"relogin": "logged_out", "use": {"pool": False, "orgs": ["team"]}}, False),
        ({"relogin": "logged_out", "use": {"pool": False, "orgs": [TEAM, TEAM]}}, False),
        ({"relogin": "logged_out", "use": {"pool": False, "orgs": [uuid7() for _ in range(51)]}}, False),
    ],
)
def test_the_body_check_takes_the_words_of_a_record(body: Json, valid: bool) -> None:
    assert credentials.valid_program_subscription(body) is valid
