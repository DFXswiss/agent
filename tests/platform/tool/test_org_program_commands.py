"""ADR-1882, amendment of 2026-12-25, the agent tool's side: an organization's several subscriptions of the second agent
program are listed, added, logged in, renamed, logged out, moved, moved back and removed by the commands of the first
program's ones. The in-memory hub and its account are those of `test_orgsubs`, with the routes by ID added here; the
keys are real, so a written record opens with the organization's key only."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import cli, credentials, creds, orgsubs, subscriptions
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_runner.crypto.credential import open_credential
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.ids import uuid7

from .test_orgsubs import (  # noqa: F401 - `account` is the fixture
    PROGRAM,
    Account,
    Json,
    _expiry,
    _held,
    _jwt,
    _own_program,
    _program,
    _program_args,
    _with_key,
    account,
)

CONTEXT: Any = SimpleNamespace(environ={}, read_stdin=lambda: "")


def _body(email: str | None, *, account_id: str = "acc", **words: str) -> Json:
    token = "pasted-token" if email is None else _jwt({"email": email})
    login = {"token": token, "refresh_token": "r", "account_id": account_id, "kind": "oauth_login"}
    return {**login, "expires_at": _expiry(6 * 3600), **words}


class Routes:
    """`GET`, `PUT` and `DELETE /v1/subscriptions/{id}` for the organization's second-program records, in front of the
    hub of `test_orgsubs`; every other route is that hub's."""

    def __init__(self, found: Account) -> None:
        self.account, self.hub, self.inner = found, found.hub, found.hub.call
        self.primary: str | None = None
        self.puts: list[Json] = []
        self.refusal: PlatformError | None = None
        found.hub.call = self.call  # type: ignore[method-assign]

    def hold(self, body: Json, *, primary: bool = False) -> str:
        record = _program(self.account, plain=body_json(body))
        rid = str(record["header"]["id"])
        self.hub.program[rid] = record
        if primary:
            self.primary = rid
        return rid

    def opened(self, rid: str) -> Json:
        key = self.account.ok[1]
        return dict(json.loads(open_credential(key, self.hub.program[rid], self.account.signer.sig_public())))

    def call(self, method: str, path: str, body: Any = None) -> Json:
        rid = path.rsplit("/", 1)[1]
        if method == "POST" and self.refusal is not None:
            raise self.refusal
        if path == f"/v1/subscriptions/{rid}" and (rid in self.hub.program or method == "DELETE"):
            if method == "GET":
                primary = rid == self.primary
                return {"owner_id": self.account.org, "primary": primary, "record": self.hub.program[rid]}
            if method == "DELETE":
                if self.hub.program.pop(rid, None) is None:
                    raise PlatformError("hub_refused", hub_error="not_found")
                return {}
            assert body["expected_version"] == self.hub.program[rid]["header"]["version"]
            self.puts.append(body)
            self.hub.program[rid] = body["record"]
            return {"version": body["record"]["header"]["version"]}
        self.hub.program_rows = [
            {"kind": PROGRAM, "record": record, "primary": found == self.primary, "state": None, "need": None}
            for found, record in sorted(self.hub.program.items(), key=lambda item: item[0] != self.primary)
        ]
        return self.inner(method, path, body)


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


def test_every_record_is_listed_with_its_name_and_a_second_login_of_an_account_is_marked(routes: Routes) -> None:
    further = routes.hold(_body("second@example.com", name="Seat 2", note="reviews"))
    twin = routes.hold(_body("First@example.com"))
    colleague = routes.hold(_body("third@example.com"))  # the same team account, another person: a quota of its own
    first = routes.hold(_body("first@example.com"), primary=True)
    unnamed = [routes.hold(_body(None)), routes.hold(_body(None))]  # no address: compared with none
    answer = _run(routes.account, "org", "--org", routes.account.org)
    listed = {row["id"]: row for row in answer["program_subscriptions"]}
    assert next(iter(listed)) == first
    assert set(listed) == {first, further, twin, colleague, *unnamed}
    assert listed[first]["primary"] is True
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
    assert all("use" not in put for put in routes.puts)  # a use is the first program's
    listed = {row["id"]: row for row in _run(found, "org", "--org", found.org)["program_subscriptions"]}
    assert (listed[rid]["status"], listed[rid]["title"]) == ("not_logged_in", "seat@example.com")
    # a use is the first program's alone
    assert _reason(found, "use", "--id", rid, "--measure") == ("invalid_argument", "first_program_only")
    removed = _run(found, "remove", "--id", rid)
    assert (removed["status"], removed["revoke_at"]) == ("removed", subscriptions.PROGRAM_REVOKE_AT)
    assert list(routes.hub.program) == [other]
    assert _run(found, "remove", "--id", rid)["status"] == "removed"  # a repeat is no failure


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
    broken = _program(routes.account, author="bob")  # one that does not open is compared with none
    routes.hub.program[broken["header"]["id"]] = broken
    found = routes.account
    _own(routes, "Seat@example.com")
    [planned] = _run(found, "transfer", "--org", found.org, "--program", "--dry-run")["subscriptions"]
    assert planned["same_account_as"] == held
    with pytest.raises(PlatformError) as refused:
        orgsubs.transfer(found, _program_args(found), CONTEXT)  # type: ignore[arg-type]
    assert (refused.value.fields["reason"], refused.value.fields["subscription_id"]) == ("same_account", held)
    assert routes.hub.jobs == {}
    # the same address in another account of the provider has a quota of its own
    _own(routes, "seat@example.com", account_id="another")
    assert _run(found, "transfer", "--org", found.org, "--program")["moved"][0]["state"] == "done"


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

    def submit(_account: Any, target: Any, _kind: str, body: Json, *, org: Any = None, slot: Any = None) -> Json:
        found.append((dict(body), org, slot))
        return {"id": "r1", "kind": "program.login", "device": target[0], "keys": target[1]}

    monkeypatch.setattr(creds, "multi_agent_on", lambda _account: True)
    monkeypatch.setattr(creds, "org_serving_device", lambda *_args: ("d1", ("kem", "sig"), []))
    monkeypatch.setattr(creds, "submit", submit)
    monkeypatch.setattr(creds, "show_in_browser", lambda *_args: None)
    step = {"step": "authorize", "url": "https://example.com/device", "user_code": "ABCD-1234"}
    monkeypatch.setattr(creds, "wait", lambda *_args: step)
    return found


def test_a_new_login_names_its_id_once_the_organization_holds_one(
    routes: Routes, sent: list[tuple[Json, str | None, str | None]]
) -> None:
    found = routes.account
    argv = ("add", "--for-org", found.org, "--program")
    # the first one is the plain login of the primary record, which every device takes
    first = _run(found, *argv)
    assert sent.pop() == ({"kind": PROGRAM, "owner": found.org}, found.org, None)
    assert first["next"] == "agent-platform program login --request r1 --wait 120"
    routes.hold(_body("first@example.com"), primary=True)
    second = _run(found, *argv)
    rid = second["subscription_id"]
    assert sent.pop() == ({"kind": PROGRAM, "owner": found.org, "subscription_id": rid}, found.org, rid)
    named = _run(found, *argv, "--name", "Seat 3", "--note", "reviews")
    body, _org, slot = sent.pop()
    assert (body["name"], body["note"], slot) == ("Seat 3", "reviews", named["subscription_id"])
    assert named["subscription_id"] != rid
    assert _reason(found, *argv, "--automatic") == ("invalid_argument", "program_options")
    assert _reason(found, "add", "--program") == ("invalid_argument", "program_org")
    assert sent == []


def test_a_record_is_logged_in_again_by_its_id(
    routes: Routes, sent: list[tuple[Json, str | None, str | None]]
) -> None:
    """The primary record without words of its own as before, so an older device still takes it; one with a name and
    every further one by its ID, which keeps them."""
    found = routes.account
    plain = routes.hold(_body("first@example.com"), primary=True)
    assert _run(found, "login", "--id", plain)["subscription_id"] == plain
    assert sent.pop() == ({"kind": PROGRAM, "owner": found.org}, found.org, None)
    named = routes.hold(_body("first@example.com", name="Main"), primary=True)
    further = routes.hold(_body("second@example.com"))
    for rid in (named, further):
        assert _run(found, "login", "--id", rid)["subscription_id"] == rid
        assert sent.pop() == ({"kind": PROGRAM, "owner": found.org, "subscription_id": rid}, found.org, rid)
    assert _reason(found, "login", "--id", further, "--automatic") == ("invalid_argument", "program_options")


@pytest.mark.parametrize(
    ("hub_error", "detail", "reason"),
    [
        ("peer_outdated", {"devices": [uuid7()]}, "program_device_outdated"),
        ("request_invalid", {"pointers": ["/slot"]}, "program_further_off"),
        ("size_exceeded", {"reason": "second_program_full"}, "second_program_full"),
    ],
)
def test_a_refused_login_says_why(
    routes: Routes,
    sent: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    hub_error: str,
    detail: Json,
    reason: str,
) -> None:
    def refuse(*_args: Any, **_options: Any) -> Json:
        error = PlatformError("hub_refused", hub_error=hub_error)
        error.detail = detail
        raise error

    monkeypatch.setattr(creds, "submit", refuse)
    argv = ("add", "--for-org", routes.account.org, "--program", "--name", "Seat")
    assert _reason(routes.account, *argv) == ("hub_refused", reason)
    assert sent == []


def test_a_new_first_program_subscription_belongs_to_the_organization(
    routes: Routes, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[Any] = []

    def run(_account: Any, _args: Any, _context: Any, record_id: str, entry: Json, *, org: str | None = None) -> Json:
        started.append((entry["name"], org))
        return {"subscription_id": record_id}

    monkeypatch.setattr(subscriptions, "_run_login", run)
    _run(routes.account, "add", "--for-org", routes.account.org, "--name", "Team")
    _run(routes.account, "add", "--name", "Mine")
    assert started == [("Team", routes.account.org), ("Mine", None)]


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
    ],
)
def test_the_body_check_takes_the_words_of_a_record(body: Json, valid: bool) -> None:
    assert credentials.valid_program_subscription(body) is valid
