"""Device requests and credential records against the hub double: `github status|connect|disconnect`, `claude login`,
`credentials list|set-mailbox|check|delete`. The device of the fake answers with sealed, signed responses; the tool
checks them like the web client."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.requests import purposes
from agent_platform import devicereq
from agent_platform.errors import PlatformError
from agent_runner.crypto.credential import new_header, seal_credential
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.entries import entry_hash
from agent_runner.subscription_kinds import BY_KIND
from agent_runner.sync import ws
from tests.platform.kind_cases import each_kind

from .conftest import Tool, make_tool, pair_user, wait_for
from .fakes.relay import opened, relay, respond
from .fakes.subscriptions import state_of
from .hubfake import HubFake, Json, User, now_ms_text
from .seeding import assign_device, default_wg, private_org

DEVICE_CODE = {
    "step": "device_code",
    "user_code": "ABCD-1234",
    "verification_uri": "https://github.com/login/device",
    "expires_in": 900,
}
LOGIN_EMAIL = ("--email", "ada@example.com")
"""The address of the account, which a manual `claude login` needs (ADR-1892 section 6e)."""
GITHUB_BODY = {"token": "gho_x", "login": "octo", "user_id": 7, "scopes": ["repo"], "created_at": now_ms_text()}


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)


def test_the_failure_codes_are_the_contracts() -> None:
    """Every failure code of `contracts/requests/objects.json` is read as a failure (also `flow_unavailable`)."""
    objects = json.loads((Path(__file__).resolve().parents[3] / "contracts/requests/objects.json").read_text())
    assert frozenset(objects["$defs"]["failure_code"]["enum"]) == devicereq.FAILURE_CODES


def device_record(hub: HubFake, user: User, author: str, kind: str, body: object, *, epoch: int = 1) -> None:
    """A credential record written by a device (or forged with another epoch)."""
    stored = hub.credentials.get((user.id, kind))
    version = 1 if stored is None else stored["version"] + 1
    fields = new_header(
        id=uuid7(), owner=user.id, kind=kind, version=version, epoch=epoch, author=author, ts=now_ms_text()
    )
    signer = hub.platform_devices[author].sig if author in hub.platform_devices else user.identity.sig
    key = user.cred_keys.get(epoch, b"k" * 32)
    hub.credentials[(user.id, kind)] = {
        "record": seal_credential(key, fields, body_json(body), signer),
        "version": version,
    }


def test_github_connect_flow(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    assert tool.run("github", "status")[1]["status"] == "disconnected"
    relay(hub).script["github.connect"] = [[(DEVICE_CODE, False)]]
    seen = len(tool.opened())
    code, started = tool.run("github", "connect", "--wait", "5")
    assert code == 0, started
    assert (started["step"], started["user_code"], started["device_id"]) == ("device_code", "ABCD-1234", device)
    assert wait_for(lambda: tool.opened()[seen:]) == [DEVICE_CODE["verification_uri"]]
    request = started["request_id"]
    assert opened(hub, request) == {}
    waiting = tool.run("github", "connect", "--request", request, "--wait", "0")[1]
    assert waiting["step"] == "device_code"
    respond(hub, request, {"step": "done", "login": "octo"}, final=True)
    device_record(hub, account, device, "github", GITHUB_BODY)
    done = tool.run("github", "connect", "--request", request, "--wait", "0")[1]
    assert (done["step"], done["login"]) == ("done", "octo")
    status = tool.run("github", "status")[1]
    assert (status["status"], status["login"], status["author"]) == ("connected", "octo", device)
    assert "token" not in json.dumps(status)
    # a token of a device flow (here the OAuth App's, KOR-65) is revoked by the devices on disconnect
    assert (status["source"], status["scopes"], status["revocable"]) == ("device_flow", ["repo"], True)
    gone = tool.run("github", "disconnect")[1]
    assert (gone["status"], gone["revoked_at_github"]) == ("disconnected", True)
    assert tool.run("github", "disconnect")[1]["error"] == "not_found"  # nothing was disconnected (ADR-4749)
    assert tool.run("github", "status")[1]["status"] == "disconnected"


def test_github_connect_with_an_existing_token(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    done = {"step": "done", "login": "octo", "scopes": ["repo", "read:org"], "source": "token"}
    relay(hub).script["github.connect"] = [[(done, True)]]
    seen = len(tool.opened())
    code, connected = tool.run("github", "connect", "--token", "-", "--wait", "5", stdin="  ghp_secret123\n")
    assert code == 0, connected
    assert (connected["step"], connected["login"], connected["scopes"], connected["source"]) == (
        "done",
        "octo",
        ["repo", "read:org"],
        "token",
    )
    # the token goes only into the request sealed to the device, trimmed like the web's field; no page is opened
    assert opened(hub, connected["request_id"]) == {"token": "ghp_secret123"}
    assert "ghp_secret123" not in json.dumps(connected)
    assert all(b"ghp_secret123" not in body for body in hub.bodies)
    assert tool.opened()[seen:] == []
    device_record(hub, account, device, "github", {**GITHUB_BODY, "token": "ghp_secret123", "source": "token"})
    status = tool.run("github", "status")[1]
    assert (status["source"], status["scopes"], status["revocable"]) == ("token", ["repo"], False)
    assert "ghp_secret123" not in json.dumps(status)
    # a token the platform did not mint stays valid at GitHub: the result names the page to revoke it
    assert tool.run("github", "disconnect")[1] == {
        "ok": True,
        "status": "disconnected",
        "revoked_at_github": False,
        "revoke_at": "https://github.com/settings/applications",
    }
    # a token of the device flow (GitHub App user token) is revoked by the devices
    device_record(hub, account, device, "github", {**GITHUB_BODY, "token": "ghu_x", "source": "device_flow"})
    assert tool.run("github", "status")[1]["revocable"] is True
    assert tool.run("github", "disconnect")[1] == {"ok": True, "status": "disconnected", "revoked_at_github": True}
    # what GitHub refused comes back as the device's failure code
    for failure in ("token_refused", "scope_missing", "sso_required"):
        relay(hub).script["github.connect"] = [[({"step": "failed", "code": failure}, True)]]
        refused = tool.run("github", "connect", "--token", "-", "--wait", "5", stdin="ghp_x")[1]
        assert (refused["error"], refused["failure"]) == ("device_request_failed", failure)
    # never from the command line, never empty, never with spaces; not together with --request
    for argv, stdin in (
        (("--token", "ghp_x"), ""),
        (("--token", "-", "--request", uuid7()), "ghp_x"),
    ):
        assert tool.run("github", "connect", *argv, stdin=stdin)[1]["error"] == "invalid_argument", argv
    for stdin in ("", "  \n", "ghp x", "x" * 4097):
        missing = tool.run("github", "connect", "--token", "-", stdin=stdin)[1]
        assert (missing["error"], missing["reason"]) == ("invalid_argument", "token_missing"), stdin


def test_flows_that_fail_or_wait(tool: Tool, hub: HubFake, account: User) -> None:
    assign_device(tool, hub, account)
    relay(hub).script["github.connect"] = [[({"step": "failed", "code": "upstream_error"}, True)]]
    failed = tool.run("github", "connect", "--wait", "5")[1]
    assert (failed["error"], failed["failure"]) == ("device_request_failed", "upstream_error")
    started = tool.run("github", "connect", "--wait", "0")[1]
    assert started["step"] == "waiting"
    request = started["request_id"]
    stored = relay(hub).requests[request]
    for state, failure in (("expired", "timeout"), ("failed", "request_failed")):
        stored["state"] = state
        assert tool.run("github", "connect", "--request", request, "--wait", "0")[1]["failure"] == failure
    stored["state"] = "delivered"
    # answers that do not verify are no answers: another device's signature, a body the contract does not allow,
    # a wrong position, a missing envelope
    other, _seq = hub.certify_device()
    respond(hub, request, {"step": "done", "login": "octo"}, sign_with=other)
    respond(hub, request, {"step": "done", "login": "not a login"})
    respond(hub, request, {"step": "failed", "code": "made_up"})
    respond(hub, request, {"step": "done", "login": "octo"})
    stored["responses"][-1]["seq"] = 99
    stored["responses"].append({"seq": 5, "created_at": now_ms_text()})
    stored["responses"].append({"seq": "x", "envelope": stored["responses"][0]["envelope"]})
    assert tool.run("github", "connect", "--request", request, "--wait", "0")[1]["step"] == "waiting"
    # the waiting loop polls until the answer is there
    relay(hub).script["github.connect"] = [[]]
    later = tool.run("github", "connect", "--wait", "0")[1]["request_id"]
    path = f"/v1/device-requests/{later}"
    calls = []

    def answer_on_second_read(body: Any, request: Any) -> None:
        calls.append(1)
        if len(calls) == 2:
            respond(hub, later, DEVICE_CODE)

    hub.hooks[("GET", path)] = answer_on_second_read
    assert tool.run("github", "connect", "--request", later, "--wait", "5")[1]["step"] == "device_code"
    for argv in (("--wait", "601"), ("--wait", "-1"), ("--request", "x")):
        assert tool.run("github", "connect", *argv)[1]["error"] == "invalid_argument", argv


def test_claude_login_goes_only_to_a_device_with_its_login_program(tool: Tool, hub: HubFake, account: User) -> None:
    """Production 2026-12-07: the login went to a device without Claude Code and failed at once with
    `login_cli_failed`. The tool sends it only to a device that can run it (`subscription_parallel`): a device whose
    login program is missing is refused with the cause - also the one the tool assigns first to a user without any
    device -, so is one that would store the login without the record's mailbox, and once the program is there and
    takes the options the login goes to it."""
    state_of(hub).announce = True
    wg = default_wg(hub, account)
    device, seq = hub.certify_device()
    hub.candidates[wg] = [{"device_id": device, "platform_seq": seq}]
    state_of(hub).cli_missing.add(device)
    relay(hub).script["claude.login"] = [[({"step": "done"}, True)]]
    code, refused = tool.run("claude", "login", *LOGIN_EMAIL, "--wait", "5")
    assert (code, refused["error"], refused["reason"]) == (1, "no_device", "login_cli_missing")
    assert "login program" in refused["next"]
    assert not relay(hub).requests  # nothing was sent to the device
    named = tool.run("claude", "login", *LOGIN_EMAIL, "--device", device, "--wait", "5")[1]
    assert (named["error"], named["reason"]) == ("no_device", "login_cli_missing")
    state_of(hub).cli_missing.clear()
    for argv in ((), ("--device", device)):
        outdated = tool.run("claude", "login", *LOGIN_EMAIL, "--wait", "5", *argv)[1]
        assert (outdated["error"], outdated["reason"]) == ("no_device", "device_outdated"), argv
    assert not relay(hub).requests
    state_of(hub).parallel.add(device)
    # a runner that takes the options and still drops the stored name, note, use and mailbox (Review 1 of #4174)
    state_of(hub).old_words.add(device)
    for argv in ((), ("--device", device)):
        older = tool.run("claude", "login", *LOGIN_EMAIL, "--wait", "5", *argv)[1]
        assert (older["error"], older["reason"]) == ("no_device", "device_outdated"), argv
    assert not relay(hub).requests
    state_of(hub).old_words.clear()
    assert tool.run("claude", "login", *LOGIN_EMAIL, "--wait", "5")[1]["step"] == "done"


def test_a_login_that_needs_a_feature_goes_to_the_first_online_device_with_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """The device the hub prefers for the purpose is passed over while it does not announce the feature."""
    first, second, third = uuid7(), uuid7(), uuid7()
    rows: list[Json] = [
        {"device_id": first, "online": True, "can": ["request", "x"], "features": []},
        {"device_id": second, "online": False, "can": ["x"], "features": ["new"]},
        {"device_id": third, "online": True, "can": ["x"], "features": ["new"]},
    ]
    keys = (b"k" * 32, b"s" * 32)
    monkeypatch.setattr(devicereq, "home_wg", lambda _account: None)
    monkeypatch.setattr(devicereq, "for_purpose", lambda *_args, **_scope: (rows, first))
    monkeypatch.setattr(devicereq, "device_keys", lambda _account, _device: keys)
    account = cast(Any, None)
    assert devicereq.serving_device(account, None, "x")[0] == first
    assert devicereq.serving_device(account, None, "x", feature="new") == (third, keys, ["x"])
    assert devicereq.serving_device(account, second, "x", feature="new")[0] == second  # named, it is still asked
    rows[2]["online"] = False
    with pytest.raises(PlatformError) as offline:
        devicereq.serving_device(account, None, "x", feature="new")
    assert offline.value.fields["reason"] == "device_offline"


def test_a_manual_claude_login_names_its_address_before_anything_is_sent(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """ADR-1892 section 6e: nothing names the account of the token a manual login makes, so it starts only with the
    address; one out of form is refused as well."""
    state_of(hub).announce = True
    assign_device(tool, hub, account)
    code, refused = tool.run("claude", "login", "--wait", "5")
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "email_required")
    assert "--email <address>" in refused["next"]
    assert tool.run("claude", "login", "--email", "nobody", "--wait", "5")[1]["reason"] == "email"
    assert not relay(hub).requests


def test_claude_login_relay(tool: Tool, hub: HubFake, account: User) -> None:
    state_of(hub).announce = True
    _org, _wg, device = assign_device(tool, hub, account)
    state_of(hub).parallel.add(device)
    authorize = {"step": "authorize", "url": "https://claude.ai/oauth/authorize?x=1"}
    relay(hub).script["claude.login"] = [[(authorize, False)], [({"step": "done", "email": "ada@example.com"}, True)]]
    seen = len(tool.opened())
    code, started = tool.run("claude", "login", *LOGIN_EMAIL, "--wait", "5")
    assert code == 0, started
    assert (started["step"], started["url"]) == ("authorize", authorize["url"])
    assert wait_for(lambda: tool.opened()[seen:]) == [authorize["url"]]
    request = started["request_id"]
    assert opened(hub, request) == {"mode": "manual", "email": "ada@example.com"}
    code, done = tool.run("claude", "login", "--request", request, "--code", "--wait", "5", stdin=" code#123 \n")
    assert code == 0, done
    assert (done["step"], done["email"]) == ("done", "ada@example.com")
    assert opened(hub, done["request_id"]) == {"code": "code#123"}
    assert relay(hub).requests[done["request_id"]]["follows"] == request
    assert tool.run("claude", "login", "--request", request, "--wait", "0")[1]["step"] == "authorize"
    # the automatic mode reports progress; a failed automation falls back to the relay
    progress = {"step": "progress", "stage": "browser_started"}
    relay(hub).script["claude.login"] = [[(progress, False)], [({**authorize, "automation": "failed"}, False)]]
    automatic = tool.run("claude", "login", "--mode", "automatic", "--wait", "0")[1]
    assert (automatic["step"], automatic["stage"]) == ("progress", "browser_started")
    assert opened(hub, automatic["request_id"]) == {"mode": "automatic", "extended": True}
    fallback = tool.run("claude", "login", *LOGIN_EMAIL, "--device", device, "--wait", "5")[1]
    assert fallback["automation"] == "failed"
    relay(hub).script["claude.login"] = [[({"step": "done"}, True)], [({"step": "done", "email": "bad"}, True)]]
    assert "email" not in tool.run("claude", "login", *LOGIN_EMAIL, "--wait", "5")[1]
    assert tool.run("claude", "login", *LOGIN_EMAIL, "--wait", "0")[1]["step"] == "waiting"
    for argv, stdin in (
        (("--code",), "x"),
        (("--request", request, "--code"), " "),
        (("--request", request, "--code"), "a b"),
    ):
        assert tool.run("claude", "login", *argv, stdin=stdin)[1]["error"] == "invalid_argument", argv
    github = tool.run("github", "connect", "--wait", "0")[1]["request_id"]
    assert tool.run("claude", "login", "--request", github)[1]["reason"] == "request_kind"


PROGRAM_AUTHORIZE = {"step": "authorize", "url": "https://auth.example.com/codex/device", "user_code": "ABCD-1234"}


LOGIN_PURPOSES = {
    "claude": (purposes.SUBSCRIPTION_LOGIN, "subscription_parallel", "subscription_screen"),
    "openai": (devicereq.PROGRAM_LOGIN_PURPOSE, devicereq.PROGRAM_PARALLEL, devicereq.PROGRAM_SCREEN),
}


@each_kind()
def test_a_device_without_the_login_program_of_a_kind_names_that_cause(
    subscription_kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the runner itself announces (`agent_runner.sync.ws.features`) and the hub makes of it: a device that lacks
    the login program of one kind alone serves none of its purposes and the refusal names the missing program, for every
    kind; with the program it serves them, and an older device that announces nothing of it needs a newer release."""
    from agent_runner import config  # noqa: PLC0415

    programs = {"claude": tmp_path / "first", "openai": tmp_path / "second"}
    for path in programs.values():
        path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        path.chmod(0o755)
    monkeypatch.setattr(config, "PROGRAM_LOGIN_ARGV", (str(programs["openai"]), "login"))
    context = SimpleNamespace(config=SimpleNamespace(login_argv=(str(programs["claude"]), "setup-token")))
    family = BY_KIND[subscription_kind].family

    def reason(features: list[str], purpose: str) -> str:
        served = purposes.can(features, hosts_logins=True)
        rows = [{"device_id": "a", "features": features, "can": served}]
        return "" if purpose in served else devicereq.serving_reason(rows, purpose, None, None, serves=False)

    whole = list(ws.features(context))
    assert [reason(whole, purpose) for purpose in LOGIN_PURPOSES[family]] == ["", "", ""]
    programs[family].unlink()
    lacking = list(ws.features(context))
    assert [reason(lacking, purpose) for purpose in LOGIN_PURPOSES[family]] == ["login_cli_missing"] * 3
    older = [name for name in lacking if not name.startswith("login.") and name not in ws.LOGIN_FEATURES]
    assert [reason(older, purpose) for purpose in LOGIN_PURPOSES[family]] == ["device_outdated"] * 3


def test_program_login_on_a_device(tool: Tool, hub: HubFake, account: User) -> None:
    """The second agent program's subscription login (`program.login`, the owner decision of 2026-12-14), only to a
    device that runs it (`program_login`: it announced `login.program`): the request names the kind of its
    subscription, the address is opened in the browser with the code to confirm there, and the device stores the
    record itself; nothing goes back from the tool. Answers outside the contract are no answers."""
    hub.features = {"multi_agent": True}
    state_of(hub).announce = True
    _org, _wg, device = assign_device(tool, hub, account)
    relay(hub).script["program.login"] = [[(PROGRAM_AUTHORIZE, False)]]
    # an older device, which announces nothing of this login, is no choice - also when named, and needs a newer release
    for argv in ((), ("--device", device)):
        code, refused = tool.run("program", "login", "--wait", "5", *argv)
        assert (code, refused["error"], refused["reason"]) == (1, "no_device", "device_outdated"), argv
    state_of(hub).cli_missing.add(device)
    assert tool.run("program", "login", "--wait", "5")[1]["reason"] == "login_cli_missing"
    state_of(hub).cli_missing.clear()
    # a device that knows this login and lacks its program alone: the same cause, also when named
    state_of(hub).options.add(device)
    for argv in ((), ("--device", device)):
        refused = tool.run("program", "login", "--wait", "5", *argv)[1]
        assert (refused["error"], refused["reason"]) == ("no_device", "login_cli_missing"), argv
        assert "no login and no mailbox check of this subscription" in refused["next"]
        assert "§1" in refused["next"]
        assert "never Codex (§4, `program_login_cli`)" in refused["next"]
    state_of(hub).options.clear()
    state_of(hub).programs.add(device)
    # one without the options drops a mailbox of the stored login, also one this client never read
    assert tool.run("program", "login", "--wait", "5")[1]["reason"] == "device_outdated"
    assert not relay(hub).requests  # nothing was sent to the device
    state_of(hub).options.add(device)
    seen = len(tool.opened())
    code, started = tool.run("program", "login", "--wait", "5")
    assert code == 0, started
    assert (started["step"], started["url"], started["user_code"], started["device_id"]) == (
        "authorize",
        PROGRAM_AUTHORIZE["url"],
        "ABCD-1234",
        device,
    )
    assert wait_for(lambda: tool.opened()[seen:]) == [PROGRAM_AUTHORIZE["url"]]
    request = started["request_id"]
    assert opened(hub, request) == {"kind": "openai_subscription"}
    assert relay(hub).requests[request]["kind"] == "program.login"
    assert tool.run("program", "login", "--request", request, "--wait", "0")[1]["step"] == "authorize"
    respond(hub, request, {"step": "done", "token": "never"}, final=True)  # a body the contract does not allow
    assert tool.run("program", "login", "--request", request, "--wait", "0")[1]["step"] == "authorize"
    respond(hub, request, {"step": "done"}, final=True)
    done = tool.run("program", "login", "--request", request, "--wait", "0")[1]
    assert (done["step"], done["request_id"]) == ("done", request)
    # an address without a code; a failure of the device; answers outside the contract
    plain = {"step": "authorize", "url": "https://auth.example.com/codex/device"}
    relay(hub).script["program.login"] = [[(plain, False)]]
    seen = len(tool.opened())
    assert "user_code" not in tool.run("program", "login", "--wait", "5")[1]
    assert wait_for(lambda: tool.opened()[seen:]) == [plain["url"]]
    relay(hub).script["program.login"] = [[({"step": "failed", "code": "login_cli_failed"}, True)]]
    failed = tool.run("program", "login", "--wait", "5")[1]
    assert (failed["error"], failed["failure"]) == ("device_request_failed", "login_cli_failed")
    for body in (
        {**plain, "url": "http://localhost/x"},
        {**plain, "user_code": "a b"},
        {**plain, "extra": 1},
        {**plain, "automation": "done"},
        {"step": "progress", "stage": "another"},
    ):
        relay(hub).script["program.login"] = [[(body, False)]]
        assert tool.run("program", "login", "--wait", "0")[1]["step"] == "waiting", body
    # another kind's request is not continued as this login
    github = tool.run("github", "connect", "--wait", "0")[1]["request_id"]
    assert tool.run("program", "login", "--request", github)[1]["reason"] == "request_kind"


@each_kind()
def test_a_login_says_when_the_kept_use_leaves_the_own_sessions_out(
    subscription_kind: str, tool: Tool, hub: HubFake, account: User
) -> None:
    """Follow-up to #4174: a device keeps the record's use at a login, and no runner gives the own sessions a login
    whose use does not name the user. So a login without an ID that ends well says it for either program, with what the
    user does then; one without a use, or with one that names the user, says nothing. Without a use a name or a note
    leaves the own sessions out of the first program's alone (`operator.serves_owner` of the runner)."""
    hub.features = {"multi_agent": True}
    state_of(hub).announce = True
    org, _wg, device = assign_device(tool, hub, account)
    state_of(hub).programs.add(device)
    state_of(hub).options.add(device)
    state_of(hub).parallel.add(device)
    first = BY_KIND[subscription_kind].family == "claude"
    command = ("claude", "login", *LOGIN_EMAIL) if first else ("program", "login")
    login: Json = {"token": "t", "refresh_token": "r", "kind": "oauth_login", "email": "ada@example.com"}
    if not first:
        login["account_id"] = "acc"
    uses: list[tuple[Json, bool]] = [
        ({}, False),
        ({"use": {"pool": False, "orgs": sorted([org, account.id])}}, False),
        ({"use": {"pool": False, "orgs": [org]}}, True),
        ({"use": {"pool": True, "orgs": []}}, True),
        ({"use": {"pool": False, "orgs": []}}, True),
        ({"name": "Seat"}, first),
        ({"note": "reviews"}, first),
        ({"name": "Seat", "use": {"pool": False, "orgs": [account.id]}}, False),
    ]
    for use, left_out in uses:
        device_record(hub, account, device, subscription_kind, {**login, **use})
        relay(hub).script[f"{command[0]}.login"] = [[({"step": "done"}, True)]]
        code, done = tool.run(*command, "--wait", "5")
        assert (code, done["step"]) == (0, "done"), done
        assert done.get("own_sessions") is (False if left_out else None), use
        assert ("`agent-platform subscriptions use --id <id> --own`" in (done.get("next") or "")) is left_out, use


def test_a_program_login_by_hand_never_loses_the_mailbox_of_the_record(tool: Tool, hub: HubFake, account: User) -> None:
    """Review 2 of #3379, with runners of both versions: one that takes no options stores the login without the
    record's mailbox, so it gets no login of a stored record, whether this client read a mailbox in it or not; one that
    takes them gets the same plain body."""
    hub.features = {"multi_agent": True}
    state_of(hub).announce = True
    _org, _wg, device = assign_device(tool, hub, account)
    state_of(hub).programs.add(device)
    relay(hub).script["program.login"] = [[(PROGRAM_AUTHORIZE, False)]]
    box = {"imap_host": "h.example.com", "imap_port": 993, "imap_user": "u", "imap_password": "p"}
    login = {"token": "t", "refresh_token": "r", "account_id": "acc", "kind": "oauth_login"}
    for stored in (login, {**login, "mailbox": {**box, "email": "seat@example.com"}}):
        device_record(hub, account, device, "openai_subscription", stored)
        for argv in ((), ("--device", device)):
            code, refused = tool.run("program", "login", "--wait", "5", *argv)
            assert (code, refused["error"], refused["reason"]) == (1, "no_device", "device_outdated"), argv
    assert not relay(hub).requests
    state_of(hub).options.add(device)
    code, started = tool.run("program", "login", "--wait", "5")
    assert (code, started["step"]) == (0, "authorize")
    assert opened(hub, started["request_id"]) == {"kind": "openai_subscription"}


def test_program_login_only_on_a_hub_with_multi_agent(tool: Tool, hub: HubFake, account: User) -> None:
    """While the hub has `multi_agent` off (or names no switches) the tool sends nothing: `hub_refused` with
    `multi_agent_off`, as for every part of the further programs."""
    state_of(hub).announce = True
    assign_device(tool, hub, account)
    relay(hub).script["program.login"] = [[(PROGRAM_AUTHORIZE, False)]]
    for features in ({"multi_agent": False}, {"work_management": True}, None):
        hub.features = features
        code, refused = tool.run("program", "login", "--wait", "5")
        assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", "multi_agent_off"), features
        refused = tool.run("program", "login", "--request", uuid7(), "--wait", "0")[1]
        assert refused["reason"] == "multi_agent_off"
    assert not relay(hub).requests  # nothing was sent to the device


@pytest.mark.parametrize("kind", ["anthropic_api_key", "claude_subscription", "openai_subscription"])
def test_a_stored_credential_is_checked(tool: Tool, hub: HubFake, account: User, kind: str) -> None:
    """The same request and the same answers for each kind, also a refused credential and a failure."""
    hub.features = {"multi_agent": True}
    state_of(hub).announce = True
    _org, _wg, device = assign_device(tool, hub, account)
    state_of(hub).programs.add(device)
    state_of(hub).options.add(device)
    for valid in (True, False):
        relay(hub).script["credential.check"] = [[({"step": "done", "valid": valid}, True)]]
        code, checked = tool.run("credentials", "check", "--kind", kind, "--wait", "5")
        assert code == 0, checked
        assert (checked["step"], checked["valid"], checked["device_id"]) == ("done", valid, device)
        assert opened(hub, checked["request_id"]) == {"kind": kind}
    relay(hub).script["credential.check"] = [[({"step": "failed", "code": "credential_missing"}, True)]]
    failed = tool.run("credentials", "check", "--kind", kind, "--wait", "5")[1]
    assert (failed["error"], failed["failure"]) == ("device_request_failed", "credential_missing")


def test_the_second_programs_check_goes_to_no_older_runner(tool: Tool, hub: HubFake, account: User) -> None:
    """A runner that does not know the kind (no `login.program_options`) gets no such request, named or not, and
    neither does any device while the hub has `multi_agent` off; the first program's check goes there as before."""
    hub.features = {"multi_agent": True}
    state_of(hub).announce = True
    _org, _wg, device = assign_device(tool, hub, account)
    state_of(hub).programs.add(device)
    for argv in ((), ("--device", device)):
        code, refused = tool.run("credentials", "check", "--kind", "openai_subscription", "--wait", "5", *argv)
        assert (code, refused["error"], refused["reason"]) == (1, "no_device", "device_outdated"), argv
    state_of(hub).options.add(device)
    hub.features = {"multi_agent": False}
    refused = tool.run("credentials", "check", "--kind", "openai_subscription", "--wait", "5")[1]
    assert (refused["error"], refused["reason"]) == ("hub_refused", "multi_agent_off")
    assert not relay(hub).requests  # nothing was sent to the device
    state_of(hub).options.clear()
    started = tool.run("credentials", "check", "--kind", "claude_subscription", "--wait", "0")[1]
    assert opened(hub, started["request_id"]) == {"kind": "claude_subscription"}


def test_credential_checks(tool: Tool, hub: HubFake, account: User) -> None:
    assign_device(tool, hub, account)
    started = tool.run("credentials", "check", "--kind", "mailbox", "--wait", "0")[1]
    assert opened(hub, started["request_id"]) == {}
    respond(hub, started["request_id"], {"step": "done", "valid": False}, final=True)
    resumed = tool.run("credentials", "check", "--request", started["request_id"], "--wait", "0")[1]
    assert resumed["valid"] is False
    assert tool.run("credentials", "check")[1]["error"] == "invalid_argument"


def test_device_choice(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, device = assign_device(tool, hub, account)
    second, seq = hub.certify_device()
    hub.candidates[wg] = [{"device_id": second, "platform_seq": seq}]
    tool.run("device", "assign", "--wg", wg)
    relay(hub).offline.add(min(device, second))
    online = max(device, second)
    # the hub's preferred device (E-58: online first), the purpose `github_sign_in` for the device flow
    assert tool.run("github", "connect", "--wait", "0")[1]["device_id"] == online
    assert [request.query.get("purpose") for request in hub.requests if request.path == "/v1/me/devices"][-1] == (
        "github_sign_in"
    )
    relay(hub).offline.add(online)  # none online: the hub prefers none, as the web preselects none
    assert tool.run("github", "connect", "--wait", "0")[1]["error"] == "no_device"
    # the hub prefers a device the logs do not know: the tool does not use it (its own zero-trust check)
    row = {"kind": "platform", "org_id": org, "wg_ids": [wg], "last_seen_at": None}
    hub.devices[account.id] = [
        {**row, "device_id": uuid7(), "online": True},
        {**row, "device_id": device, "online": False},
    ]
    assert tool.run("github", "connect", "--wait", "0")[1]["error"] == "no_device"
    assert tool.run("github", "connect", "--wait", "0", "--device", second)[1]["device_id"] == second
    hub.devices[account.id] = [{**row, "device_id": device, "online": True}]
    assert tool.run("github", "connect", "--wait", "0")[1]["device_id"] == device
    for refused in (uuid7(), account.id):
        assert tool.run("github", "connect", "--device", refused)[1]["reason"] == "device_not_assigned"
    assert tool.run("github", "connect", "--device", "x")[1]["error"] == "invalid_argument"
    # an org whose log does not verify is skipped
    original = hub.r_me
    hub.override(
        "r_me",
        lambda request, body: (
            200,
            {**original(request, body)[1], "orgs": [{"org_id": uuid7()}, *original(request, body)[1]["orgs"]]},
        ),
    )
    started = tool.run("github", "connect", "--wait", "0", "--device", device)[1]
    assert started["device_id"] == device
    # nobody looked after its keys, and the answer says so
    assert {item["step"].split(".")[0] for item in started["refused"]} == {"credentials", "upkeep"}
    hub.override("r_me", original)
    # a device whose platform certification ended is no recipient any more
    head = hub.platform_entries[-1]
    hub._platform_append(
        {
            "seq": len(hub.platform_entries),
            "prev": entry_hash(head),
            "type": "device_decertify",
            "device": device,
            "by": "platform-root",
            "ts": now_ms_text(),
            "v": 1,
        }
    )
    assert tool.run("github", "connect", "--device", device)[1]["reason"] == "device_not_assigned"
    assert org


def test_a_missing_device_is_assigned_first(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    assert tool.run("github", "connect")[1]["error"] == "no_device"
    device, seq = hub.certify_device()
    hub.candidates[wg] = [{"device_id": device, "platform_seq": seq}]
    started = tool.run("github", "connect", "--wait", "0")[1]
    assert started["device_id"] == device
    assert hub.orgs[private_org(hub, account)].log.state.assigned(device, wg)


def test_no_org_no_device(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user(private_org=False)
    other = make_tool(tool.root.parent / "lonely")
    pair_user(other, hub, user)
    assert other.run("github", "connect")[1]["error"] == "no_device"


def test_malformed_request_answers(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    hub.hooks[("POST", "/v1/device-requests")] = lambda body, request: (200, {"request_id": uuid7(), "state": "x"})
    assert tool.run("github", "connect")[1]["reason"] == "response_invalid"
    del hub.hooks[("POST", "/v1/device-requests")]
    request = tool.run("github", "connect", "--wait", "0")[1]["request_id"]
    path = f"/v1/device-requests/{request}"
    view = {"request_id": request, "kind": "github.connect", "device_id": device, "state": "pending", "responses": []}
    hub.hooks[("GET", path)] = lambda body, r: (200, {**view, "kind": "claude.login"})
    assert tool.run("github", "connect", "--request", request)[1]["reason"] == "request_kind"
    hub.hooks[("GET", path)] = lambda body, r: (200, {**view, "device_id": uuid7()})
    assert tool.run("github", "connect", "--request", request)[1]["reason"] == "device_not_assigned"
    calls: list[int] = []

    def first_good_then_bad(body: Any, r: Any) -> tuple[int, Any]:
        calls.append(1)
        return 200, view if len(calls) == 1 else {**view, "state": None}

    hub.hooks[("GET", path)] = first_good_then_bad
    assert tool.run("github", "connect", "--request", request)[1]["reason"] == "response_invalid"


def test_a_login_that_waits_for_memory_shows_its_place(tool: Tool, hub: HubFake, account: User) -> None:
    """`waits` of the request's view: the hub stored both values, the tool only shows them."""
    _org, _wg, device = assign_device(tool, hub, account)
    request = uuid7()
    since = "2026-11-21T12:00:00.000Z"
    view = {"request_id": request, "kind": "claude.login", "device_id": device, "state": "pending", "responses": []}
    shown_waits: list[object] = [{"since": since, "place": 3}]
    hub.hooks[("GET", f"/v1/device-requests/{request}")] = lambda body, r: (200, {**view, "waits": shown_waits[-1]})
    code, shown = tool.run("subscriptions", "check", "--request", request, "--wait", "0")
    assert code == 0, shown
    assert (shown["step"], shown["place"], shown["since"]) == ("queued", 3, since)
    assert request in shown["next"]
    for none in (None, {"since": since}, {"since": 1, "place": 3}, {"since": since, "place": True}):
        shown_waits.append(none)
        assert tool.run("subscriptions", "check", "--request", request, "--wait", "0")[1]["step"] == "waiting"


def test_the_steps_of_a_login_come_before_its_wait() -> None:
    waits = {"place": 1, "since": "2026-11-21T12:00:00.000Z"}
    step = {"step": "progress", "stage": "browser_started"}
    answered = [{"seq": 1, "status": "verified", "final": False, "body": step}]
    assert devicereq.progress({"state": "delivered", "responses": answered, "waits": waits}) == step
    assert devicereq.progress({"state": "expired", "responses": [], "waits": waits})["code"] == "timeout"
    assert devicereq.progress({"state": "pending", "responses": [], "waits": waits}) == {"step": "queued", **waits}


def test_credentials_list_and_records(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    assert tool.run("credentials", "list")[1]["credentials"] == []
    tool.run("credentials", "set-api-key", stdin="sk-ant-x\n")
    code, mailbox = tool.run(
        "credentials",
        "set-mailbox",
        "--imap-host",
        "imap.example.com",
        "--imap-user",
        "ada",
        "--email",
        "ada@example.com",
        stdin="pass word\n",
    )
    assert code == 0, mailbox
    subscription = {"token": "t", "email": None, "kind": "login_token", "expires_at": now_ms_text()}
    device_record(hub, account, device, "claude_subscription", subscription)
    device_record(hub, account, device, "github", GITHUB_BODY)
    code, listed = tool.run("credentials", "list")
    assert code == 0, listed
    rows = {row["kind"]: row for row in listed["credentials"]}
    assert [row["kind"] for row in listed["credentials"]] == [
        "github",
        "anthropic_api_key",
        "claude_subscription",
        "mailbox",
    ]
    assert (rows["mailbox"]["email"], rows["mailbox"]["host"]) == ("ada@example.com", "imap.example.com")
    assert rows["claude_subscription"]["origin"] == "login_token"
    assert {row["status"] for row in rows.values()} == {"verified"}
    text = json.dumps(listed)
    assert all(secret not in text for secret in ("pass word", "sk-ant-x", "gho_x"))
    # records that do not open
    for body, epoch, expected in (
        ({**GITHUB_BODY, "login": "bad login"}, 1, "params_invalid"),
        ({"key": "x"}, 1, "params_invalid"),
        ({**GITHUB_BODY, "created_at": "yesterday"}, 1, "params_invalid"),
        ({**GITHUB_BODY, "source": "other"}, 1, "params_invalid"),
        ({**GITHUB_BODY, "extra": 1}, 1, "params_invalid"),
        (GITHUB_BODY, 9, "epoch_stale"),
    ):
        device_record(hub, account, device, "github", body, epoch=epoch)
        assert tool.run("github", "status")[1] == {"ok": True, "status": "unverifiable", "code": expected}
    stranger, _seq = hub.certify_device()
    device_record(hub, account, stranger, "github", GITHUB_BODY)
    assert tool.run("github", "status")[1]["code"] == "author_not_writer"
    # a foreign author: no repair is named (the rotation re-signs only what a replaced agent of the user wrote)
    [refused] = [row for row in tool.run("credentials", "list")[1]["credentials"] if row["kind"] == "github"]
    assert refused["code"] == "author_not_writer"
    assert "next" not in refused
    record = hub.credentials[(account.id, "github")]["record"]
    record["header"]["author"] = device
    assert tool.run("github", "status")[1]["code"] == "signature_invalid"
    record["header"]["owner"] = uuid7()
    assert tool.run("credentials", "list")[1]["credentials"][0]["code"] == "header_invalid"
    cases: list[tuple[object, str]] = [
        ("x", "header_invalid"),
        ({"owner": account.id, "kind": "github", "author": 5}, "author_not_writer"),
    ]
    for header, expected in cases:

        def served(body: Any, request: Any, header: object = header) -> tuple[int, Any]:
            return 200, {"record": {**record, "header": header}}

        hub.hooks[("GET", "/v1/me/credentials/github")] = served
        assert tool.run("github", "status")[1]["code"] == expected
    del hub.hooks[("GET", "/v1/me/credentials/github")]
    # the list names kinds the tool does not know, or a record that is gone
    hub.hooks[("GET", "/v1/me/credentials")] = lambda body, request: (
        200,
        {"credentials": [{"kind": "other"}, {"kind": "github"}]},
    )
    hub.credentials.pop((account.id, "github"))
    assert tool.run("credentials", "list")[1]["credentials"] == []
    hub.hooks[("GET", "/v1/me/credentials/github")] = lambda body, request: (500, {"error": "unavailable"})
    assert tool.run("credentials", "list")[1]["hub_error"] == "unavailable"
    del hub.hooks[("GET", "/v1/me/credentials")]
    # delete
    assert tool.run("credentials", "delete", "--kind", "mailbox")[1] == {"ok": True, "kind": "mailbox", "deleted": True}
    assert (account.id, "mailbox") not in hub.credentials
    assert tool.run("credentials", "delete", "--kind", "mailbox")[1]["error"] == "not_found"  # nothing was deleted
    hub.hooks[("DELETE", "/v1/me/credentials/mailbox")] = lambda body, request: (500, {"error": "unavailable"})
    assert tool.run("credentials", "delete", "--kind", "mailbox")[1]["hub_error"] == "unavailable"
    assert tool.run("credentials", "delete", "--kind", "other")[1]["error"] == "invalid_argument"


def test_mailbox_input(tool: Tool, hub: HubFake, account: User) -> None:
    base = ["credentials", "set-mailbox", "--imap-host", "imap.example.com", "--imap-user", "ada"]
    for extra, stdin in (
        (["--email", "not-an-email"], "pw"),
        (["--email", "ada@example.com", "--imap-port", "0"], "pw"),
        (["--email", "ada@example.com"], ""),
        (["--email", "ada@example.com", "--imap-host", "bad host"], "pw"),
    ):
        assert tool.run(*base, *extra, stdin=stdin)[1]["error"] == "invalid_argument", extra
    assert tool.run(*base, "--email", "ada@example.com", "--imap-port", "143", stdin="pw")[1]["version"] == 1


def test_contract_checks() -> None:
    assert devicereq.response_body("github.connect", "x") is None
    done = {"step": "done", "login": "octo"}
    assert devicereq.response_body("github.connect", {**done, "scopes": [], "source": "device_flow"}) is not None
    assert devicereq.response_body("github.connect", {**done, "source": "other"}) is None
    assert devicereq.response_body("github.connect", {**done, "scopes": ["Repo"]}) is None
    assert devicereq.response_body("github.connect", {**done, "scopes": "repo"}) is None
    assert devicereq.response_body("github.connect", {**done, "extra": 1}) is None
    assert devicereq.response_body("github.connect", {**DEVICE_CODE, "expires_in": 0}) is None
    assert devicereq.response_body("github.connect", {**DEVICE_CODE, "verification_uri": "ftp://x"}) is None
    assert devicereq.response_body("claude.login", {"step": "authorize", "url": "https://x", "automation": "x"}) is None
    assert devicereq.response_body("claude.login", {"step": "progress", "stage": "x"}) is None
    assert devicereq.response_body("credential.check", {"step": "done", "valid": True, "x": 1}) is None
    assert devicereq.response_body("mailbox.check", {"step": "done", "valid": False}) == {
        "step": "done",
        "valid": False,
    }


def fake_gh(tmp_path: Path, script: str) -> str:
    """A stand-in for the GitHub CLI: a shell script that answers `gh auth token --hostname github.com`."""
    program = tmp_path / "gh"
    program.write_text(f"#!/bin/sh\n{script}\n")
    program.chmod(0o755)
    return str(program)


def test_github_connect_from_the_github_cli_login(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    _org, _wg, _device = assign_device(tool, hub, account)
    done = {"step": "done", "login": "octo", "scopes": ["repo", "workflow"], "source": "token"}
    relay(hub).script["github.connect"] = [[(done, True)]]
    gh = fake_gh(tmp_path, 'test "$*" = "auth token --hostname github.com" && printf "gho_fromcli\\n"')
    code, connected = tool.run("github", "connect", "--from-gh", "--wait", "5", env={"AGENT_PLATFORM_GH": gh})
    assert code == 0, connected
    assert (connected["step"], connected["login"]) == ("done", "octo")
    # the token of the login goes only into the request sealed to the device; nothing is opened in a browser
    assert opened(hub, connected["request_id"]) == {"token": "gho_fromcli"}
    assert "gho_fromcli" not in json.dumps(connected)


@pytest.mark.parametrize(
    "case",
    [(None, "gh_missing"), ("echo 'not logged in' >&2; exit 1", "gh_not_logged_in"), ("printf ''", "gh_not_logged_in")],
)
def test_github_connect_from_gh_without_a_login(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, case: tuple[str | None, str]
) -> None:
    script, reason = case
    assign_device(tool, hub, account)
    if script is None:  # a file that is not a program
        (tmp_path / "gh").write_text("")
        program = str(tmp_path / "gh")
    else:
        program = fake_gh(tmp_path, script)
    code, failed = tool.run("github", "connect", "--from-gh", env={"AGENT_PLATFORM_GH": program})
    assert code != 0
    assert (failed["error"], failed["reason"]) == ("github_login_missing", reason)
    assert "gh auth login" in failed["next"]


def test_github_connect_from_gh_that_cannot_start(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    assign_device(tool, hub, account)
    broken = tmp_path / "gh"
    broken.write_text("#!/nonexistent/interpreter\n")
    broken.chmod(0o755)
    failed = tool.run("github", "connect", "--from-gh", env={"AGENT_PLATFORM_GH": str(broken)})[1]
    assert (failed["error"], failed["reason"]) == ("github_login_missing", "gh_failed")


def test_github_connect_names_the_device_flow(tool: Tool, hub: HubFake, account: User) -> None:
    assign_device(tool, hub, account)
    relay(hub).script["github.connect"] = [[(DEVICE_CODE, False)]]
    started = tool.run("github", "connect", "--app", "github_app", "--wait", "5")[1]
    assert opened(hub, started["request_id"]) == {"app": "github_app"}


@pytest.mark.parametrize(
    "argv",
    [
        ("--from-gh", "--token", "-"),
        ("--from-gh", "--app", "oauth_app"),
        ("--app", "oauth_app", "--request", "0193002d-0000-7000-8000-000000000001"),
        ("--token", "x"),
    ],
)
def test_github_connect_takes_one_way(tool: Tool, hub: HubFake, account: User, argv: tuple[str, ...]) -> None:
    assign_device(tool, hub, account)
    assert tool.run("github", "connect", *argv)[1]["error"] == "invalid_argument"
